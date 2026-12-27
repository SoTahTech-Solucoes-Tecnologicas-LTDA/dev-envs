#!/usr/bin/env python3
"""dev-envs host controller. Standard library only; configuration is data."""
import argparse
import concurrent.futures
import csv
import io
import datetime as dt
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import types
from urllib.parse import quote

LIB_DIR = Path(__file__).resolve().parent
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

ROOT = LIB_DIR.parents[0]
CLIS = ('claude', 'codex', 'agy', 'gh')
AUTO_UPDATE_MODES = ('auto', 'notify', 'off')
DEFAULT_AUTO_UPDATE_MODE = 'auto'
AUTO_PRUNE_MODES = ('notify', 'safe', 'off')
DEFAULT_AUTO_PRUNE_MODE = 'notify'
DEFAULT_DISK_WARN_FREE_GB = 20
DEFAULT_DISK_WARN_USED_PERCENT = 85
PROFILE_KEYS = {cli: cli.upper() + '_PROFILE' for cli in CLIS}
HOST_ALIAS_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
ANON_VOLUME_RE = re.compile(r'^[0-9a-f]{64}$')
DEFAULT_DIND_CACHE_LIMIT = '10GB'
DIND_SOCKET = 'unix:///run/dev-docker/docker.sock'
SIZE_RE = re.compile(r'^([1-9]\d*)(B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)$', re.IGNORECASE)
SIZE_ZERO_RE = re.compile(r'^0(?:B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)?$', re.IGNORECASE)
DAYS_SPEC_RE = re.compile(r'^([1-9]\d*)d?$', re.IGNORECASE)
DEFAULT_AGENT_RETENTION_DAYS = 30
PROTECTED_AGENT_NAMES = frozenset({
    '.credentials.json', 'auth.json', '.claude.json', 'config.toml',
    'settings.json', 'hosts.yml', '.gitconfig', 'skills', 'memories',
})
SIZE_UNIT_MAP = {
    'b': 'B', 'kb': 'KB', 'mb': 'MB', 'gb': 'GB', 'tb': 'TB',
    'kib': 'KiB', 'mib': 'MiB', 'gib': 'GiB', 'tib': 'TiB',
}
SIZE_STEP_DOWN = {
    'TB': ('GB', 1000), 'GB': ('MB', 1000), 'MB': ('KB', 1000), 'KB': ('B', 1000),
    'TiB': ('GiB', 1024), 'GiB': ('MiB', 1024), 'MiB': ('KiB', 1024), 'KiB': ('B', 1024),
}
PUBLIC_DIRS = ('bin', 'lib', 'docker', 'docs', 'tests', '.github')
PUBLIC_FILES = ('README.md', 'GUIA-RAPIDO.md', 'CONTRIBUTING.md', 'LICENSE',
                '.gitignore', '.gitattributes', 'setup.sh', 'config.example.json',
                'envs/README.md', 'envs/_template/config.example.json', 'vault/README.md', 'workspaces/README.md', 'backups/README.md')


def _self_module():
    mod = sys.modules.get(__name__)
    return mod if mod is not None else types.SimpleNamespace(**globals())


def fail(message):
    raise ValueError(message)


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,39}', value):
        fail('Nome inválido: use letra minúscula inicial, números e hífens (até 40 caracteres).')
    if value in ('all', 'default', 'help'):
        fail('Nome reservado: ' + value)
    return value


def cli_name(value):
    value = {'git': 'gh', 'github': 'gh'}.get(value, value)
    if value not in CLIS:
        fail('CLI inválida: use claude, codex, agy ou gh.')
    return value


def execute(args, capture=False, **kwargs):
    result = subprocess.run([str(a) for a in args], text=True, check=True,
                            stdout=subprocess.PIPE if capture else None, **kwargs)
    return result.stdout.strip() if capture else None


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write('\n')
    os.replace(file.name, path)


def read_env(path):
    """State is a strict four-key data format, never sourced as shell code."""
    result = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if not line or line.startswith('#'):
                continue
            key, separator, value = line.partition('=')
            if key == 'GEMINI_PROFILE': key = 'AGY_PROFILE'  # Older installations
            if not separator or key not in PROFILE_KEYS.values():
                fail('Estado inválido em ' + str(path))
            result[key] = name(value)
    return result


def settings(required=True):
    path = ROOT / '.dev-envs/settings.json'
    if not path.exists():
        if required:
            fail('Execute ./setup.sh primeiro.')
        return None
    data = json.loads(path.read_text())
    name(data['namespace'])
    mode = data.get('auto_update_mode')
    if mode is not None and mode not in AUTO_UPDATE_MODES:
        fail('Modo de auto-update inválido em settings.json: use auto, notify ou off.')
    prune_mode = data.get('auto_prune_mode')
    if prune_mode is not None and prune_mode not in AUTO_PRUNE_MODES:
        fail('Modo de auto-prune inválido em settings.json: use notify, safe ou off.')
    free_gb = data.get('disk_warn_free_gb')
    if free_gb is not None and (
        isinstance(free_gb, bool) or not isinstance(free_gb, (int, float))
        or not math.isfinite(free_gb) or free_gb <= 0
    ):
        fail('Valor inválido para disk_warn_free_gb em settings.json: informe número > 0.')
    used_pct = data.get('disk_warn_used_percent')
    if used_pct is not None and (
        isinstance(used_pct, bool) or not isinstance(used_pct, (int, float))
        or not math.isfinite(used_pct) or not (1 <= used_pct <= 99)
    ):
        fail('Valor inválido para disk_warn_used_percent em settings.json: informe número entre 1 e 99.')
    return data


def env_names():
    return sorted(p.parent.name for p in (ROOT / 'envs').glob('*/config.json')
                  if not p.parent.name.startswith('_'))


def env_config(env):
    name(env)
    path = ROOT / 'envs' / env / 'config.json'
    if not path.exists():
        fail('Ambiente não encontrado: ' + env)
    data = json.loads(path.read_text())
    profiles = data.get('profiles', {})
    if 'gemini' in profiles:
        profiles.setdefault('agy', profiles.pop('gemini'))
    validate_env(data)
    return data


def validate_env(data):
    name(data['name'])
    for value in data['profiles'].values():
        name(value)
    if set(data['profiles']) != set(CLIS):
        fail('Defina os quatro perfis: claude, codex, agy e gh.')
    for key in ('port_start', 'web_port'):
        if type(data[key]) is not int or not 1024 <= data[key] <= 65530:
            fail('Porta inválida: ' + key)
    ports = set(range(data['port_start'], data['port_start'] + 6))
    if data['web_port'] in ports:
        fail('Porta web colide com a faixa de portas.')
    if data.get('subnet'):
        ipaddress.ip_network(data['subnet'])
    for mount in data.get('mounts', []):
        name(mount['alias'])
        if not Path(mount['source']).is_absolute():
            fail('Montagens precisam de caminhos absolutos.')
    if 'docker_build_cache_limit' in data:
        dind_cache_limit(data)


def normalize_size(value, label='Tamanho', allow_zero=False):
    """Validate and normalize a Docker byte-size string (e.g., 10GB, 512MiB)."""
    if not isinstance(value, str):
        fail(f'{label} inválido: informe um texto como 10GB ou 512MiB.')
    text = value.strip()
    if allow_zero and SIZE_ZERO_RE.fullmatch(text):
        return '0B'
    match = SIZE_RE.fullmatch(text)
    if not match:
        fail(f'{label} inválido: use inteiro positivo seguido de B, KB, MB, GB, TB, KiB, MiB, GiB ou TiB.')
    return match.group(1) + SIZE_UNIT_MAP[match.group(2).lower()]


def dind_cache_limit(cfg):
    """Return normalized BuildKit GC limit for DinD, or None when explicitly disabled."""
    raw = cfg.get('docker_build_cache_limit', DEFAULT_DIND_CACHE_LIMIT)
    if raw is None:
        return DEFAULT_DIND_CACHE_LIMIT
    if raw is False or (isinstance(raw, str) and raw.strip().lower() in ('off', 'false', '0', '0b')):
        return None
    if isinstance(raw, bool):
        fail('Limite de cache DinD inválido: use um tamanho como "10GB" ou "off".')
    return normalize_size(raw, 'Limite de cache DinD')


def halve_size(spec):
    """Compute half of a normalized size string for stale-cache GC policy."""
    match = SIZE_RE.fullmatch(spec)
    num, unit = int(match.group(1)), match.group(2)
    if num % 2 == 0:
        return f'{num // 2}{unit}'
    if unit in SIZE_STEP_DOWN:
        next_unit, factor = SIZE_STEP_DOWN[unit]
        return f'{(num * factor) // 2}{next_unit}'
    return f'{max(1, num // 2)}{unit}'


def dind_daemon_config(cfg):
    """Build DinD daemon.json payload for BuildKit garbage collection, if enabled."""
    limit = dind_cache_limit(cfg)
    if limit is None:
        return None
    return {
        'builder': {
            'gc': {
                'enabled': True,
                'defaultKeepStorage': limit,
                'policy': [
                    {'keepStorage': halve_size(limit), 'filter': ['unused-for=168h']},
                    {'keepStorage': limit, 'all': True},
                ],
            }
        }
    }


def active_profiles(env):
    profiles = env_config(env)['profiles'].copy()
    state = read_env(ROOT / 'vault/_state' / (env + '.env'))
    for cli, key in PROFILE_KEYS.items():
        profiles[cli] = state.get(key, profiles[cli])
    return profiles


def profile_dir(cli, profile):
    return ROOT / 'vault' / cli_name(cli) / name(profile)


def ensure_profile(cli, profile):
    path = profile_dir(cli, profile)
    (path / '.gemini' if cli == 'agy' else path).mkdir(parents=True, exist_ok=True)
    if cli == 'gh':
        gitfile = path / '.gitconfig'
        if not gitfile.exists():
            # Resolve gh from PATH, valid both inside the image and on the host.
            for host in ('github.com', 'gist.github.com'):
                execute(['git', 'config', '--file', gitfile, '--add',
                         f'credential.https://{host}.helper', ''])
                execute(['git', 'config', '--file', gitfile, '--add',
                         f'credential.https://{host}.helper', '!gh auth git-credential'])
    return path


def ensure_dirs():
    for directory in ('vault/shared/bin', 'vault/shared/pnpm', 'vault/shared/skills',
                      'vault/shared/cache/uv', 'vault/shared/cache/pip',
                      'vault/shared/cache/npm', 'vault/shared/cache/pnpm',
                      'vault/shared/cache/ms-playwright',
                      'vault/_state', 'vault/_local', 'vault/_history',
                      'workspaces/_transfer', 'backups'):
        (ROOT / directory).mkdir(parents=True, exist_ok=True)
    for env in env_names():
        (ROOT / 'workspaces' / env).mkdir(parents=True, exist_ok=True)
        for cli, profile in active_profiles(env).items():
            ensure_profile(cli, profile)


def container_name(env):
    return settings()['namespace'] + '-' + name(env)


def compose_model(env):
    cfg, common = env_config(env), settings()
    cname = container_name(env)
    workspace = ROOT / 'workspaces' / env
    bind = lambda source, target: {'type': 'bind', 'source': str(source), 'target': target}
    projects = [bind(workspace, '/workspace'), bind(ROOT / 'workspaces/_transfer', '/transfer')]
    projects += [bind(m['source'], '/ext/' + m['alias']) for m in cfg.get('mounts', [])]
    dev = {
        'image': common['image'], 'build': {'context': str(ROOT / 'docker'),
        'args': {'USER_UID': str(os.getuid()), 'USER_GID': str(os.getgid())}},
        'container_name': cname, 'user': f'{os.getuid()}:{os.getgid()}',
        'group_add': ['2375'], 'network_mode': 'service:docker',
        'depends_on': {'docker': {'condition': 'service_healthy'}},
        'init': True, 'restart': 'unless-stopped', 'working_dir': '/workspace',
        'volumes': projects + [bind(ROOT / 'vault', '/vault'),
            {'type': 'volume', 'source': 'docker-socket', 'target': '/run/dev-docker'}],
        'environment': {'DOCKER_HOST': 'unix:///run/dev-docker/docker.sock', 'ENV_NAME': env,
            **{PROFILE_KEYS[k]: v for k, v in cfg['profiles'].items()},
            **({'DEV_COMPAT_HOME': cfg['compat_home']} if cfg.get('compat_home') else {})},
        'tty': True, 'stdin_open': True,
    }
    daemon_env = {'DOCKER_TLS_CERTDIR': '', 'DOCKER_HOST': DIND_SOCKET}
    daemon_cfg = dind_daemon_config(cfg)
    if daemon_cfg is not None:
        daemon_env['DEV_DIND_DAEMON_CONFIG'] = json.dumps(daemon_cfg, separators=(',', ':'))
    daemon = {
        'image': 'docker:29-dind', 'container_name': cname + '-docker',
        'hostname': (cname + '-docker')[:63], 'privileged': True, 'restart': 'unless-stopped',
        'environment': daemon_env,
        'command': ['dockerd', f'--host={DIND_SOCKET}', '--group=docker'],
        'volumes': projects + [
            {'type': 'volume', 'source': 'docker-data', 'target': '/var/lib/docker'},
            {'type': 'volume', 'source': 'docker-socket', 'target': '/run/dev-docker'}],
        'healthcheck': {'test': ['CMD', 'docker', f'--host={DIND_SOCKET}', 'info'],
                        'interval': '2s', 'timeout': '5s', 'retries': 30, 'start_period': '10s'},
        'ports': [{'target': 3000 + i, 'published': str(cfg['port_start'] + i),
                   'host_ip': '127.0.0.1', 'protocol': 'tcp'} for i in range(6)] + [
                      {'target': 8080, 'published': str(cfg['web_port']), 'host_ip': '127.0.0.1', 'protocol': 'tcp'}]
    }
    if daemon_cfg is not None:
        daemon['entrypoint'] = [
            '/bin/sh', '-c',
            'mkdir -p /etc/docker && printf "%s\\n" "$DEV_DIND_DAEMON_CONFIG" > /etc/docker/daemon.json '
            '&& exec /usr/local/bin/dockerd-entrypoint.sh "$@"',
            'docker-entrypoint',
        ]
    model = {'name': cname, 'services': {'dev': dev, 'docker': daemon},
             'volumes': {'docker-data': {}, 'docker-socket': {}}}
    if cfg.get('subnet'):
        model['networks'] = {'default': {'ipam': {'config': [{'subnet': cfg['subnet']}]}}}
    return model


def compose(env, *args):
    model_path = ROOT / 'envs' / name(env) / 'compose.generated.json'
    model = compose_model(env)
    # Compose interpolates dollars even in JSON strings. Preserve literal host paths.
    encoded = json.dumps(model, ensure_ascii=False, indent=2).replace('$', '$$')
    model_path.write_text(encoded + '\n')
    execute(['docker', 'compose', '-p', container_name(env), '-f', model_path, *args])


def docker_ready():
    if sys.platform != 'linux':
        fail('Suporte atual: Linux e WSL2 com Docker Engine no mesmo sistema de arquivos.')
    if not shutil.which('docker'):
        fail('Instale Docker Engine e o plugin Docker Compose. Veja o README.')
    execute(['docker', 'compose', 'version'], capture=True)
    execute(['docker', 'info'], capture=True, stderr=subprocess.DEVNULL)


def capture_optional(args):
    """Run a subprocess safely, returning (returncode, stdout, stderr) without raising."""
    try:
        result = subprocess.run([str(a) for a in args], capture_output=True, text=True)
        return result.returncode, result.stdout.strip(), result.stderr.strip()
    except OSError as error:
        return 127, '', str(error)


def container_is_running(cname):
    """Return True if a Docker container with the given name is running."""
    rc, out, _ = capture_optional(['docker', 'inspect', '-f', '{{.State.Running}}', cname])
    return rc == 0 and out == 'true'


def running(env):
    return container_is_running(container_name(env))


def build(extra=()):
    docker_ready()
    execute(['docker', 'build', '-t', settings()['image'],
             '--build-arg', f'USER_UID={os.getuid()}', '--build-arg', f'USER_GID={os.getgid()}',
             *extra, ROOT / 'docker'])


def up(env, warn_disk=True):
    if warn_disk:
        import disk_guard
        disk_guard.maybe_warn_low_disk(_self_module())
    docker_ready()
    ensure_dirs()
    try:
        execute(['docker', 'image', 'inspect', settings()['image']], capture=True, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        build()
    compose(env, 'up', '-d', '--wait', '--wait-timeout', '180')


def ensure_running(env, warn_disk=True):
    env_config(env)
    if not running(env):
        up(env, warn_disk=warn_disk)


def used_ports():
    result = set()
    for env in env_names():
        cfg = env_config(env)
        result.update(range(cfg['port_start'], cfg['port_start'] + 6))
        result.add(cfg['web_port'])
    return result


def port_available(port):
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def new_env(env, base=None, profiles=None, port_start=None, web_port=None):
    name(env)
    if (ROOT / 'envs' / env).exists():
        fail('Ambiente já existe: ' + env)
    inherited = active_profiles(base) if base else {cli: env for cli in CLIS}
    inherited.update(profiles or {})
    busy = used_ports()
    if port_start is None:
        port_start = next((p for p in range(3100, 65000, 10)
                           if all(x not in busy and port_available(x) for x in range(p, p + 6))), None)
    if web_port is None:
        web_port = next((p for p in range(8081, 65000) if p not in busy
                         and p not in range(port_start or 0, (port_start or 0) + 6)
                         and port_available(p)), None)
    data = {'name': env, 'profiles': inherited, 'port_start': port_start,
            'web_port': web_port, 'subnet': None,
            'docker_build_cache_limit': DEFAULT_DIND_CACHE_LIMIT, 'mounts': []}
    validate_env(data)
    selected = set(range(port_start, port_start + 6)) | {web_port}
    if selected & busy or not all(port_available(p) for p in selected):
        fail('Portas ocupadas. Escolha outra faixa com --port-start e --web-port.')
    atomic_json(ROOT / 'envs' / env / 'config.json', data)
    ensure_dirs()
    refresh_commands()
    print(f'Ambiente {env} criado: localhost:{port_start}-{port_start + 5}, web:{web_port}.')


def identity(profile, git_name, email):
    dest = ensure_profile('gh', profile) / '.gitconfig'
    for key, value in [('user.name', git_name), ('user.email', email)]:
        if value:
            if '\n' in value or '\x00' in value:
                fail('Identidade Git inválida.')
            execute(['git', 'config', '--file', dest, key, value])


def validate_ssh_token(value, label):
    """Reject empty values, leading hyphens, whitespace or control characters."""
    if not isinstance(value, str) or not value or value.startswith('-'):
        fail(label + ' inválido.')
    if any(ord(ch) < 32 or ch == '\x7f' or ch.isspace() for ch in value):
        fail(label + ' inválido: não use espaços ou caracteres de controle.')
    return value


def ssh_alias_pairs(alias, target=None):
    """Build (target_prefix, alias_prefix) URL rewrite pairs for git url.<base>.insteadOf."""
    validate_ssh_token(alias, 'Alias SSH')
    if target is not None:
        validate_ssh_token(target, 'Destino SSH')
    bare_host = lambda s: '@' not in s and ':' not in s and '/' not in s
    if bare_host(alias):
        if not HOST_ALIAS_RE.fullmatch(alias):
            fail('Alias SSH inválido: use letras, números, ponto, hífen ou sublinhado.')
        target = 'github.com' if target is None else target
        if bare_host(target):
            if not HOST_ALIAS_RE.fullmatch(target):
                fail('Destino SSH inválido: informe um host (ex.: github.com) ou prefixo completo.')
            pairs = [(f'git@{target}:', f'git@{alias}:'),
                     (f'ssh://git@{target}/', f'ssh://git@{alias}/')]
        elif re.fullmatch(r'https://[^/]+/.*', target) and target.endswith('/'):
            pairs = [(target, f'git@{alias}:'), (target, f'ssh://git@{alias}/')]
        elif re.fullmatch(r'ssh://[^/]+/.*', target) and target.endswith('/'):
            pairs = [(target, f'ssh://git@{alias}/')]
        elif re.fullmatch(r'[^@:/]+@[^@:/]+:', target):
            pairs = [(target, f'git@{alias}:')]
        else:
            fail('Destino SSH inválido: use um host (ex.: github.com) ou prefixo terminado em : ou /.')
    else:
        if not alias.endswith((':', '/')):
            fail('Prefixo de alias SSH deve terminar em : ou / (ex.: git@github-pessoal:).')
        scp = re.fullmatch(r'([^@:/]+)@[^@:/]+:', alias)
        ssh_url = re.fullmatch(r'ssh://([^@:/]+)@[^@:/]+/', alias)
        if target is None:
            if scp:
                target = scp.group(1) + '@github.com:'
            elif ssh_url:
                target = f'ssh://{ssh_url.group(1)}@github.com/'
            else:
                fail('Informe o destino para prefixos personalizados (ex.: git@github.com:).')
        elif bare_host(target) and HOST_ALIAS_RE.fullmatch(target):
            if scp:
                target = f'{scp.group(1)}@{target}:'
            elif ssh_url:
                target = f'ssh://{ssh_url.group(1)}@{target}/'
            else:
                fail('Informe o prefixo completo de destino (ex.: git@github.com:).')
        elif not target.endswith((':', '/')) or ('@' not in target and '://' not in target):
            fail('Destino SSH inválido: informe um prefixo completo terminado em : ou /.')
        pairs = [(target, alias)]
    for dest, src in pairs:
        if dest == src:
            fail('Alias e destino SSH são iguais: ' + src)
    return pairs


def git_ssh_aliases(gitfile):
    """Return [(target_prefix, alias_prefix), ...] configured in a Git config file."""
    if not gitfile.is_file():
        return []
    result = subprocess.run(
        ['git', 'config', '--file', str(gitfile), '--null', '--get-regexp', r'^url\..*\.insteadof$'],
        capture_output=True, text=True)
    if result.returncode == 1 and not result.stdout:
        return []
    if result.returncode != 0:
        fail('Falha ao ler configuração Git em ' + str(gitfile))
    entries = []
    for record in result.stdout.split('\x00'):
        if not record:
            continue
        key, _, value = record.partition('\n')
        if key.startswith('url.') and key.endswith('.insteadof'):
            entries.append((key[len('url.'):-len('.insteadof')], value))
    return entries


def unset_ssh_alias_entry(gitfile, target_prefix, alias_prefix):
    """Remove all matching url.<target>.insteadOf values from gitfile."""
    execute(['git', 'config', '--file', gitfile, '--unset-all',
             f'url.{target_prefix}.insteadOf', f'^{re.escape(alias_prefix)}$'])


def ssh_alias_add(profile, alias, target=None):
    """Map a host SSH alias inside a gh profile .gitconfig via url.<target>.insteadOf."""
    profile = name(profile)
    pairs = ssh_alias_pairs(alias, target)
    gitfile = ensure_profile('gh', profile) / '.gitconfig'
    sources = {src for _, src in pairs}
    for existing_dest, existing_src in dict.fromkeys(git_ssh_aliases(gitfile)):
        if existing_src in sources:
            unset_ssh_alias_entry(gitfile, existing_dest, existing_src)
    for dest, src in pairs:
        execute(['git', 'config', '--file', gitfile, '--add', f'url.{dest}.insteadOf', src])
        print(f'{profile}: {src} -> {dest}')
    if any(not dest.startswith('https://') for dest, _ in pairs) and not (ROOT / 'vault/ssh' / profile / 'id_ed25519').is_file():
        print(f'Aviso: nenhuma chave SSH dedicada em vault/ssh/{profile}/id_ed25519; '
              f'copie com: dev-ctl ssh-key {profile} ARQUIVO', file=sys.stderr)


def ssh_alias_remove(profile, alias):
    """Remove mapped url.<target>.insteadOf entries for an alias from a gh profile."""
    profile = name(profile)
    validate_ssh_token(alias, 'Alias SSH')
    gitfile = profile_dir('gh', profile) / '.gitconfig'
    if not gitfile.is_file():
        fail('Perfil gh não encontrado: ' + profile)
    targets = {f'git@{alias}:', f'ssh://git@{alias}/'} if '@' not in alias and ':' not in alias and '/' not in alias else {alias}
    removed = False
    for existing_dest, existing_src in dict.fromkeys(git_ssh_aliases(gitfile)):
        if existing_src in targets:
            unset_ssh_alias_entry(gitfile, existing_dest, existing_src)
            print(f'{profile}: removido {existing_src} -> {existing_dest}')
            removed = True
    if not removed:
        fail('Alias SSH não encontrado no perfil ' + profile + ': ' + alias)


def ssh_alias_list(profile=None):
    """Print configured SSH alias rewrites without creating missing profiles."""
    if profile is not None:
        profile = name(profile)
        if not profile_dir('gh', profile).is_dir():
            fail('Perfil gh não encontrado: ' + profile)
        profiles = [profile]
    else:
        profiles = sorted(p.name for p in (ROOT / 'vault/gh').glob('*') if p.is_dir())
    found = False
    for prof in profiles:
        for dest, src in git_ssh_aliases(profile_dir('gh', prof) / '.gitconfig'):
            print(f'{prof}: {src} -> {dest}')
            found = True
    if not found:
        print('Nenhum alias SSH configurado.')


def ssh_alias(args):
    """Manage Git url.<base>.insteadOf rules for host SSH aliases in gh profiles."""
    usage = 'Uso: ssh-alias add PERFIL ALIAS [DESTINO] | ssh-alias remove PERFIL ALIAS | ssh-alias list [PERFIL]'
    if args[:1] in (['help'], ['--help'], ['-h']):
        print(usage)
        return
    if not args or args[0] in ('list', 'ls'):
        if len(args) > 2:
            fail('Uso: ssh-alias list [PERFIL]')
        return ssh_alias_list(args[1] if len(args) == 2 else None)
    if args[0] == 'add' and len(args) in (3, 4):
        return ssh_alias_add(args[1], args[2], args[3] if len(args) == 4 else None)
    if args[0] in ('remove', 'rm') and len(args) == 3:
        return ssh_alias_remove(args[1], args[2])
    fail(usage)


def setup(args):
    parser = argparse.ArgumentParser(description='Configuração inicial de dev-envs')
    parser.add_argument('--env', action='append', help='Nome do ambiente; pode repetir')
    parser.add_argument('--config', type=Path, help='Configuração JSON baseada em config.example.json')
    parser.add_argument('--git-name')
    parser.add_argument('--git-email')
    parser.add_argument('--namespace')
    parser.add_argument('--no-build', action='store_true', help='Somente preparar arquivos locais')
    parser.add_argument('--start', action='store_true')
    parser.add_argument('--install-alias', action='store_true', help='Compatibilidade: os comandos agora são instalados por padrão')
    parser.add_argument('--no-commands', action='store_true', help='Preparar sem instalar comandos no usuário')
    opts = parser.parse_args(args)
    if opts.no_build and opts.start:
        fail('--start e --no-build não podem ser usados juntos.')
    config = json.loads(opts.config.read_text()) if opts.config else {}
    entries = config.get('environments', [])
    if opts.env:
        entries += [{'name': e} for e in opts.env]
    if not entries and not env_names():
        if sys.stdin.isatty():
            answer = input('Ambientes separados por vírgula [pessoal,trabalho]: ').strip()
            entries = [{'name': e.strip()} for e in (answer or 'pessoal,trabalho').split(',')]
            opts.git_name = opts.git_name or input('Nome para commits Git (opcional): ').strip()
            opts.git_email = opts.git_email or input('E-mail para commits Git (opcional): ').strip()
        else:
            fail('Sem terminal interativo: informe --env NOME ou --config ARQUIVO.')
    # Validate the whole brief before writing anything.
    seen = set()
    for entry in entries:
        env = name(entry['name'])
        if env in seen:
            fail('Ambiente repetido na configuração: ' + env)
        seen.add(env)
        for cli, profile in entry.get('profiles', {}).items():
            if cli not in CLIS:
                fail('Chave de perfil inválida: ' + cli)
            name(profile)
    common = settings(required=False)
    if common and opts.namespace and opts.namespace != common['namespace']:
        fail('Namespace já configurado; preserve-o para manter nomes e volumes.')
    if not common:
        namespace = opts.namespace or 'dev-envs-' + hashlib.sha256(str(ROOT).encode()).hexdigest()[:6]
        common = {'version': 1, 'namespace': name(namespace), 'image': namespace + ':latest',
                  'auto_update_mode': DEFAULT_AUTO_UPDATE_MODE,
                  'auto_prune_mode': DEFAULT_AUTO_PRUNE_MODE,
                  'disk_warn_free_gb': DEFAULT_DISK_WARN_FREE_GB,
                  'disk_warn_used_percent': DEFAULT_DISK_WARN_USED_PERCENT}
        atomic_json(ROOT / '.dev-envs/settings.json', common)
    for entry in entries:
        env = entry['name']
        if env in env_names():
            print('Ambiente preservado: ' + env)
            continue
        new_env(env, profiles=entry.get('profiles'), port_start=entry.get('port_start'),
                web_port=entry.get('web_port'))
        git_info = entry.get('git', config.get('git', {}))
        profile = env_config(env)['profiles']['gh']
        identity(profile, opts.git_name or git_info.get('name'), opts.git_email or git_info.get('email'))
    ensure_dirs()
    if not opts.no_commands:
        install_commands()
    if not opts.no_build:
        build()
    if opts.start:
        for idx, env in enumerate(env_names()):
            up(env, warn_disk=(idx == 0))
    print('Configuração pronta. Veja ./bin/dev-ctl status e ./bin/dev-ctl help.')


HOST_COMMANDS = ('dev-ctl', 'dev-status', 'dev-pkg', 'dev-update', 'with-env', 'cli-status',
                 'cli-login', 'cli-run', 'cli-profile', 'cli-update', 'switch-cli', 'dev-extensions')


def selected_env(explicit=None):
    env = explicit or os.environ.get('DEV_ENVS_ENV') or settings().get('default_env')
    if not env:
        env = next(iter(env_names()), None)
    if not env:
        fail('Crie um ambiente e selecione-o com dev-ctl default-env NOME.')
    env_config(env)
    return env


def command_dispatch(invoked, args):
    if invoked == 'dev-ctl':
        return main(args)
    if invoked == 'dev-status':
        return main(['status', *args])
    if invoked == 'dev-pkg':
        return main(['pkg', *args])
    if invoked == 'dev-update':
        return main(['update', *args])
    if invoked == 'with-env':
        return main(['with-env', *args])
    if invoked.startswith('code-'):
        return main(['code', invoked[5:], *args])
    if invoked.startswith('dev-') and invoked not in HOST_COMMANDS:
        return main(['env', invoked[4:], *args])
    explicit = None
    if args[:1] == ['--env']:
        if len(args) < 2:
            fail('Informe o ambiente depois de --env.')
        explicit, args = args[1], args[2:]
    if invoked == 'cli-update':
        if explicit is not None:
            env_config(explicit)
        return main(['update-cli', *args])
    if invoked == 'cli-login':
        return login(args, wrapper=True, explicit=explicit)
    env = selected_env(explicit)
    if invoked == 'switch-cli':
        return main(['switch', env, *args])
    if invoked == 'cli-profile':
        return main(['profile', *args])
    if invoked in ('cli-status', 'cli-run', 'dev-extensions'):
        return exec_container(env, [invoked, *args],
                              interactive=invoked == 'cli-run' and sys.stdin.isatty() and sys.stdout.isatty())
    fail('Comando desconhecido: ' + invoked)


def install_commands():
    """Install managed symlinks without replacing unrelated programs or shell text."""
    home = Path.home()
    bindir = home / '.local/bin'
    registry = home / '.local/state/dev-envs/commands.json'
    prior = json.loads(registry.read_text()) if registry.exists() else {}
    old_commands = prior.get('commands', {})
    launcher = ROOT / 'bin/dev-envs-command'
    desired = [*HOST_COMMANDS]
    for env in env_names():
        desired += ['dev-' + env, 'code-' + env]
    # Validate every collision before changing any links or shell configuration.
    for command in desired:
        path = bindir / command
        if path.exists() or path.is_symlink():
            managed = path.is_symlink() and (os.readlink(path) == str(launcher)
                                            or old_commands.get(command) == os.readlink(path))
            if not managed:
                fail('Comando já existe e não pertence ao instalador: ' + str(path))
    shell = home / '.bashrc'
    current = shell.read_text() if shell.exists() else ''
    pairs = [('# >>> dev-envs >>>', '# <<< dev-envs <<<'),
             ('# >>> dev-ctl multi-cli environments >>>', '# <<< dev-ctl multi-cli environments <<<')]
    for start, end in pairs:
        if current.count(start) != current.count(end) or current.count(start) > 1:
            fail('Bloco de atalhos incompleto em ~/.bashrc; corrija antes de instalar.')
    # Save the pre-install shell exactly, including the former managed shortcuts.
    if shell.exists():
        backup = home / '.bashrc.dev-envs.bak'
        if not backup.exists():
            shutil.copy2(shell, backup)
    for start, end in pairs:
        current = re.sub(re.escape(start) + r'.*?' + re.escape(end) + r'\n?', '', current, flags=re.S)
    start, end = pairs[0]
    lines = [start, 'export PATH=' + shlex.quote(str(bindir)) + ':"$PATH"',
             '# Remove old managed aliases when this file is sourced in an existing terminal.']
    lines += ['unalias ' + shlex.quote(command) + ' 2>/dev/null || true' for command in sorted(set(desired) | set(old_commands))]
    lines += [end, '']
    bindir.mkdir(parents=True, exist_ok=True)
    for command in desired:
        path = bindir / command
        if path.is_symlink():
            path.unlink()
        path.symlink_to(launcher)
    for command, target in old_commands.items():
        path = bindir / command
        if command not in desired and path.is_symlink() and os.readlink(path) == target:
            path.unlink()
    atomic_json(registry, {'root': str(ROOT), 'commands': {c: str(launcher) for c in desired}})
    shell.write_text(current.rstrip() + '\n\n' + '\n'.join(lines))
    common = settings()
    common['commands_installed'] = True
    if common.get('default_env') not in env_names():
        common['default_env'] = next(iter(env_names()), None)
    atomic_json(ROOT / '.dev-envs/settings.json', common)
    import updater
    updater.maybe_setup_systemd_on_install(_self_module())
    import disk_guard
    disk_guard.maybe_setup_systemd_on_install(_self_module())
    print('Comandos instalados em ~/.local/bin. Abra outro terminal ou execute: source ~/.bashrc')


def install_alias():
    # Backwards-compatible spelling from the first public version.
    return install_commands()


def refresh_commands():
    common = settings(required=False)
    if common and common.get('commands_installed'):
        install_commands()


def switch(env, cli, profile):
    cli, profile = cli_name(cli), name(profile)
    cfg = env_config(env)
    if not profile_dir(cli, profile).is_dir():
        fail('Crie primeiro: dev-ctl profile add ' + cli + ' ' + profile)
    if running(env):
        execute(['docker', 'exec', container_name(env), 'switch-cli', cli, profile])
    else:
        profiles = active_profiles(env)
        profiles[cli] = profile
        path = ROOT / 'vault/_state' / (env + '.env')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(f'{PROFILE_KEYS[c]}={p}\n' for c, p in profiles.items()))
    cfg['profiles'][cli] = profile
    atomic_json(ROOT / 'envs' / env / 'config.json', cfg)
    print(f'{env}: {cli} -> {profile}. Novos processos usarão o perfil selecionado.')


def exec_container(env, command, interactive=False, workdir=None, warn_disk=True):
    ensure_running(env, warn_disk=warn_disk)
    args = ['docker', 'exec']
    if interactive:
        args += ['-it']
    if workdir:
        args += ['-w', workdir]
    execute([*args, container_name(env), 'bash', '-lc', 'exec "$@"', 'dev-envs', *command])


def resolve_path(env, request):
    mounts = [(ROOT / 'workspaces' / env, '/workspace'),
              (ROOT / 'workspaces/_transfer', '/transfer')]
    mounts += [(Path(m['source']), '/ext/' + m['alias']) for m in env_config(env).get('mounts', [])]
    if request == '--root':
        return '/workspace'
    if request and any(request == p or request.startswith(p + '/') for _, p in mounts):
        pure = PurePosixPath(request)
        if '..' in pure.parts:
            fail('Caminho interno não pode conter ..')
        return str(pure)
    if not request:
        host = Path.cwd().resolve()
    elif request.startswith(('/', '.', '~')):
        host = Path(request).expanduser().resolve()
    else:
        pure = PurePosixPath(request)
        if '..' in pure.parts:
            fail('Projeto não pode conter ..')
        host = (ROOT / 'workspaces' / env / request).resolve()
    for source, target in sorted(mounts, key=lambda m: len(str(m[0])), reverse=True):
        try:
            relative = host.relative_to(source.resolve())
            host.mkdir(parents=True, exist_ok=True)
            return target + ('/' + relative.as_posix() if str(relative) != '.' else '')
        except ValueError:
            continue
    if request:
        fail('Pasta externa não montada. Use: dev-ctl mount ' + env + ' ' + shlex.quote(str(host)))
    return '/workspace'


def mount(env, source, alias=None):
    cfg = env_config(env)
    path = Path(source).expanduser().resolve()
    if not path.is_dir():
        fail('Pasta não encontrada: ' + str(path))
    alias = name(alias or re.sub('[^a-z0-9-]', '-', path.name.lower()).strip('-'))
    mounts = cfg.setdefault('mounts', [])
    if any(m['alias'] == alias or m['source'] == str(path) for m in mounts):
        fail('Apelido ou pasta já montado neste ambiente.')
    mounts.append({'source': str(path), 'alias': alias})
    atomic_json(ROOT / 'envs' / env / 'config.json', cfg)
    if running(env):
        compose(env, 'up', '-d', '--wait')
    print('Montagem configurada em /ext/' + alias)


def unmount(env, target):
    cfg = env_config(env)
    absolute = str(Path(target).expanduser().resolve())
    mounts = cfg.get('mounts', [])
    remaining = [m for m in mounts if m['alias'] != target.removeprefix('/ext/') and m['source'] != absolute]
    if len(remaining) == len(mounts):
        fail('Montagem não encontrada: ' + target)
    cfg['mounts'] = remaining
    atomic_json(ROOT / 'envs' / env / 'config.json', cfg)
    if running(env):
        compose(env, 'up', '-d', '--wait')
    print('Montagem removida; arquivos preservados.')


def host_command(env, command):
    if command and Path(command[0]).name == 'agy':
        fail('Use dev-ctl run ' + env + ' agy para executar com o perfil do ambiente.')
    profiles = active_profiles(env)
    if not command:
        print('agy: execute com dev-ctl run ' + env + ' agy para selecionar a conta do ambiente.', file=sys.stderr)
    context = os.environ.copy()
    # Explicit environment overrides take precedence in provider CLIs; avoid silently
    # authenticating a different account through API keys or inherited SSH commands.
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'OPENAI_API_KEY',
                'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS',
                'GH_TOKEN', 'GITHUB_TOKEN', 'GIT_SSH_COMMAND', 'GIT_CONFIG_COUNT',
                'CLAUDE_CODE_OAUTH_TOKEN', 'CODEX_API_KEY', 'GOOGLE_GENAI_USE_VERTEXAI',
                'GOOGLE_GENAI_USE_GCA', 'ANTHROPIC_BASE_URL', 'OPENAI_BASE_URL'):
        context.pop(key, None)
    context.update({
        'CLAUDE_CONFIG_DIR': str(profile_dir('claude', profiles['claude'])),
        'CODEX_HOME': str(profile_dir('codex', profiles['codex'])),
        'GH_CONFIG_DIR': str(profile_dir('gh', profiles['gh'])),
        'GIT_CONFIG_GLOBAL': str(profile_dir('gh', profiles['gh']) / '.gitconfig'),
    })
    key = ROOT / 'vault/ssh' / profiles['gh'] / 'id_ed25519'
    context['GIT_SSH_COMMAND'] = 'ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -o IdentityFile=none'
    if key.exists():
        context['GIT_SSH_COMMAND'] = 'ssh -F /dev/null -o IdentityAgent=none -i ' + shlex.quote(str(key)) + ' -o IdentitiesOnly=yes'
    execute(command or ['bash', '--noprofile', '--norc'], env=context)


def login(args, wrapper=False, explicit=None):
    prog = 'cli-login [--env AMBIENTE]' if wrapper else 'dev-ctl login'
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False,
                                     description='Autenticar um CLI no cofre em container temporário.')
    subparsers = parser.add_subparsers(dest='cli', required=True, metavar='{claude,codex,agy,gh}')
    for cli in CLIS:
        sub = subparsers.add_parser(cli, aliases=['git', 'github'] if cli == 'gh' else [],
                                    allow_abbrev=False)
        sub.set_defaults(cli=cli)
        sub.add_argument('profile', metavar='PERFIL', type=name, nargs='?' if wrapper else None)
        if cli == 'codex':
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument('--device-auth', '--code', dest='mode', action='store_const',
                              const='--device-auth', help='Autenticação remota por código')
            mode.add_argument('--with-api-key', dest='mode', action='store_const',
                              const='--with-api-key', help='Ler chave de API pelo stdin')
            mode.add_argument('--with-access-token', dest='mode', action='store_const',
                              const='--with-access-token', help='Ler access token pelo stdin')
        elif cli == 'claude':
            account = sub.add_mutually_exclusive_group()
            account.add_argument('--console', dest='account', action='store_const', const='--console')
            account.add_argument('--claudeai', dest='account', action='store_const', const='--claudeai')
            sub.add_argument('--sso', action='store_true')
            sub.add_argument('--email', metavar='EMAIL')
        elif cli == 'gh':
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument('--with-token', action='store_true', help='Ler token pelo stdin')
            mode.add_argument('--web', action='store_true', help='Autenticação pelo navegador com código')
            sub.add_argument('--git-protocol', choices=('https', 'ssh'), default='https')
            sub.add_argument('--hostname', default='github.com')
            sub.add_argument('--scopes', action='append', default=[], metavar='ESCOPO[,ESCOPO...]')

    opts = parser.parse_args(args)
    cli = opts.cli
    cli_args = []
    stdin_secret = False
    host_network = False
    if cli == 'codex':
        if opts.mode:
            cli_args.append(opts.mode)
        stdin_secret = opts.mode in ('--with-api-key', '--with-access-token')
        host_network = opts.mode is None
    elif cli == 'claude':
        if opts.account:
            cli_args.append(opts.account)
        if opts.sso:
            cli_args.append('--sso')
        if opts.email is not None:
            cli_args.extend(['--email', opts.email])
    elif cli == 'gh':
        if opts.with_token and opts.scopes:
            parser.error('--with-token não pode ser combinado com --scopes.')
        cli_args.extend(['--git-protocol', opts.git_protocol, '--hostname', opts.hostname])
        for scope in opts.scopes:
            cli_args.extend(['--scopes', scope])
        if opts.with_token:
            cli_args.append('--with-token')
        if opts.web:
            cli_args.append('--web')
        stdin_secret = opts.with_token
    if stdin_secret and sys.stdin.isatty():
        parser.error('Forneça a credencial pelo stdin com pipe ou redirecionamento de arquivo.')

    profile = opts.profile
    if profile is None or explicit is not None:
        env = selected_env(explicit)
        if profile is None:
            profile = active_profiles(env)[cli]

    docker_ready()
    ensure_profile(cli, profile)
    image = settings()['image']
    try:
        execute(['docker', 'image', 'inspect', image], capture=True, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        build()

    # Run the current login script even with an older image. The normal entrypoint
    # initializes development state and services that a temporary login does not need.
    mounts = []
    for source, target, readonly in (
        (ROOT / 'vault', '/vault', False),
        (ROOT / 'docker/container-scripts/cli-login', '/usr/local/bin/cli-login', True),
    ):
        mount_argument = io.StringIO()
        fields = ['type=bind', 'src=' + str(source), 'dst=' + target]
        if readonly:
            fields.append('readonly')
        csv.writer(mount_argument, lineterminator='').writerow(fields)
        mounts.extend(['--mount', mount_argument.getvalue()])

    terminal = ['-t'] if not stdin_secret and sys.stdin.isatty() and sys.stdout.isatty() else []
    return execute(['docker', 'run', '--rm', '-i', *terminal,
                    '--network', 'host' if host_network else 'bridge',
                    '--user', f'{os.getuid()}:{os.getgid()}', *mounts,
                    '-e', 'ENV_NAME=login', '-e', 'HOST_NETWORK_LOGIN=' + str(host_network).lower(),
                    '--entrypoint', '/usr/local/bin/cli-login', image, cli, profile, *cli_args])


def import_host(cli, profile):
    cli = cli_name(cli)
    if cli == 'agy':
        dest = ensure_profile(cli, profile) / '.gemini/antigravity-cli'
        return execute(['uv', 'run', '--no-project', '--with', 'secretstorage', 'python',
                        ROOT / 'lib/import_agy.py', dest])
    dest = ensure_profile(cli, profile)
    # Only the documented auth files, not histories, plugins, rules or project paths.
    paths = {'claude': ('.claude', ['.credentials.json']), 'codex': ('.codex', ['auth.json']),
             'gh': ('.config/gh', ['hosts.yml'])}
    source_dir, files = paths[cli]
    for filename in files:
        if (Path.home() / source_dir / filename).is_file() and (dest / filename).exists():
            fail('Destino já existe; use login para renovar: ' + str(dest / filename))
    found = False
    for filename in files:
        source = Path.home() / source_dir / filename
        if source.is_file():
            shutil.copyfile(source, dest / filename)
            (dest / filename).chmod(0o600)
            found = True
    if not found:
        fail('Nenhum arquivo de autenticação encontrado. Prefira dev-ctl login.')
    print('Arquivos de autenticação importados. Não há sincronização automática com o host.')


def public_paths():
    for filename in PUBLIC_FILES:
        path = ROOT / filename
        if path.is_file() and not path.is_symlink():
            yield path
    for directory in PUBLIC_DIRS:
        for path in sorted((ROOT / directory).rglob('*')):
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(ROOT)
            if '__pycache__' in relative.parts or path.suffix in ('.pyc', '.log'):
                continue
            yield path


def archive(output, public=False):
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        fail('Arquivo já existe: ' + str(output))
    if not public and (output.is_relative_to(ROOT / 'vault') or output.is_relative_to(ROOT / 'envs')
                       or output.is_relative_to(ROOT / '.dev-envs')):
        fail('Salve o backup fora das pastas incluídas nele.')
    with output.open('xb') as stream:
        output.chmod(0o600)
        with tarfile.open(fileobj=stream, mode='w:gz', dereference=False) as tar:
            if public:
                for path in public_paths():
                    tar.add(path, arcname='dev-envs/' + path.relative_to(ROOT).as_posix(), recursive=False)
            else:
                for directory in ('.dev-envs', 'envs', 'vault'):
                    folder = ROOT / directory
                    for path in sorted(folder.rglob('*')):
                        rel = path.relative_to(ROOT)
                        if rel.as_posix() in PUBLIC_FILES:
                            continue
                        if not path.is_file() or path.is_symlink():
                            continue
                        if rel.parts[:2] in (('vault', '_local'), ('vault', '_history'), ('vault', 'shared')):
                            continue
                        if rel.as_posix() in ('vault/_state/updates.json', 'vault/_state/disk.json', 'vault/_state/prune.lock'):
                            continue
                        if path.name == 'compose.generated.json' or any(p in ('cache', '.tmp', 'tmp') for p in rel.parts):
                            continue
                        if (any(part in ('sessions', 'projects', 'logs') for part in rel.parts)
                                or path.name in ('history.jsonl', 'session_index.jsonl', '.bash_history')
                                or re.search(r'\.sqlite(?:-wal|-shm)?$', path.name)):
                            continue
                        tar.add(path, arcname=rel.as_posix(), recursive=False)
    print(('Exportação pública sem configurações e contas: ' if public else 'Backup privado com credenciais: ') + str(output))


def restore(path):
    """Validate every member and destination before restoring regular files only."""
    with tarfile.open(path.expanduser(), 'r:gz') as tar:
        members = tar.getmembers()
        seen = set()
        for member in members:
            part = PurePosixPath(member.name)
            if str(part) in seen:
                fail('Backup contém entrada repetida: ' + member.name)
            seen.add(str(part))
            if (part.is_absolute() or '..' in part.parts or not part.parts
                    or part.parts[0] not in ('.dev-envs', 'envs', 'vault')
                    or not member.isfile() or member.size > 100 * 1024 * 1024):
                fail('Backup contém entrada inválida: ' + member.name)
            target = ROOT / member.name
            if not target.resolve().is_relative_to(ROOT.resolve()):
                fail('Destino do backup aponta para fora do repositório.')
            if target.exists():
                fail('Restauração exige destino vazio; já existe: ' + str(target))
        if env_names():
            fail('Restaure em uma instalação nova.')
        for member in members:
            target = ROOT / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, target.open('xb') as dest:
                shutil.copyfileobj(source, dest)
            target.chmod(0o600)
    ensure_dirs()
    print('Backup restaurado. Revise mounts e execute ./setup.sh para a nova máquina.')


def encrypted(action, path):
    if not shutil.which('age'):
        fail('Instale age para criptografar backups: https://age-encryption.org/')
    with tempfile.TemporaryDirectory(prefix='dev-envs-backup-') as tmp:
        tarpath = Path(tmp) / 'vault.tar.gz'
        if action == 'vault-encrypt':
            if path.exists():
                fail('Arquivo já existe: ' + str(path))
            path.parent.mkdir(parents=True, exist_ok=True)
            archive(tarpath)
            try:
                execute(['age', '-p', '-o', path, tarpath])
            except BaseException:
                path.unlink(missing_ok=True)
                raise
            path.chmod(0o600)
            print('Backup criptografado: ' + str(path))
        else:
            execute(['age', '-d', '-o', tarpath, path])
            restore(tarpath)


def format_bytes(num_bytes):
    """Format a byte count using decimal SI units matching Docker CLI output."""
    value = float(num_bytes)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1000 or unit == 'TB':
            return f'{int(value)} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1000


def _dir_size_python(root):
    """Walk directory tree with os.scandir, counting physical disk blocks without following symlinks."""
    if root.is_file():
        try:
            st = root.stat(follow_symlinks=False)
            return st.st_blocks * 512 if hasattr(st, 'st_blocks') else st.st_size
        except OSError:
            return 0
    total = 0
    seen_inodes = set()
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            if st.st_nlink > 1:
                                key = (st.st_dev, st.st_ino)
                                if key in seen_inodes:
                                    continue
                                seen_inodes.add(key)
                            total += st.st_blocks * 512 if hasattr(st, 'st_blocks') else st.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def dir_size(path):
    """Return actual disk usage in bytes under path without following symlinks."""
    root = Path(path)
    if root.is_symlink() or not root.exists():
        return 0
    if sys.platform.startswith('linux'):
        du_bin = shutil.which('du')
        if du_bin:
            try:
                result = subprocess.run(
                    [du_bin, '-B1', '-s', '--', str(root)],
                    capture_output=True, text=True,
                )
                if result.returncode == 0:
                    head = result.stdout.split(None, 1)
                    if head and head[0].isdigit():
                        return int(head[0])
            except (OSError, subprocess.SubprocessError):
                pass
    return _dir_size_python(root)


def _non_symlink_subdirs(directory):
    """Return sorted non-symlink subdirectories under directory."""
    if directory.is_symlink() or not directory.is_dir():
        return []
    try:
        return sorted(p for p in directory.iterdir() if not p.is_symlink() and p.is_dir())
    except OSError:
        return []


def _classify_dangling_volumes(output):
    """Classify `docker volume ls -q -f dangling=true` lines into (total, anonymous, named)."""
    volumes = [line.strip() for line in output.splitlines() if line.strip()]
    anonymous = sum(1 for vol in volumes if ANON_VOLUME_RE.fullmatch(vol))
    return len(volumes), anonymous, len(volumes) - anonymous


def _parse_du_top(output, exclude_paths=(), limit=5):
    """Parse `du -skx` output into top entries sorted descending by byte size."""
    excluded = set(exclude_paths)
    items = []
    for line in output.splitlines():
        parts = line.rstrip('\r\n').split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        kb = int(parts[0])
        entry_path = parts[1]
        if kb <= 0 or not entry_path or entry_path in excluded:
            continue
        items.append({'path': entry_path, 'bytes': kb * 1024})
    items.sort(key=lambda item: (-item['bytes'], item['path']))
    return items[:limit]


def parse_docker_df(output):
    """Parse line-delimited JSON objects emitted by `docker system df --format '{{json .}}'`."""
    items = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        items.append({
            'type': row.get('Type', ''),
            'total_count': row.get('TotalCount', ''),
            'active': row.get('Active', ''),
            'size': row.get('Size', ''),
            'reclaimable': row.get('Reclaimable', ''),
        })
    return items


def dind_disk_report(env):
    """Collect read-only Docker disk usage inside an environment's DinD daemon."""
    dind = container_name(env) + '-docker'
    if not container_is_running(dind):
        return {
            'running': False,
            'df': [],
            'stopped_containers': [],
            'dangling_images': 0,
            'dangling_volumes': 0,
            'anonymous_dangling_volumes': 0,
            'named_dangling_volumes': 0,
        }
    base = ['docker', 'exec', dind, 'docker', '-H', DIND_SOCKET]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fut_df = pool.submit(capture_optional, [*base, 'system', 'df', '--format', '{{json .}}'])
        fut_stopped = pool.submit(
            capture_optional,
            [*base, 'ps', '-a', '--filter', 'status=created', '--filter', 'status=exited', '--format', '{{.Names}}'],
        )
        fut_img = pool.submit(capture_optional, [*base, 'image', 'ls', '-f', 'dangling=true', '-q'])
        fut_vol = pool.submit(capture_optional, [*base, 'volume', 'ls', '-q', '-f', 'dangling=true'])
        rc, df_out, _ = fut_df.result()
        _, stopped_out, _ = fut_stopped.result()
        _, dangling_out, _ = fut_img.result()
        rc_vol, vol_out, _ = fut_vol.result()
    stopped = [line for line in stopped_out.splitlines() if line.strip()]
    dangling = [line for line in dangling_out.splitlines() if line.strip()]
    if rc_vol == 0:
        dangling_vols, anon_vols, named_vols = _classify_dangling_volumes(vol_out)
    else:
        dangling_vols = anon_vols = named_vols = 0
    return {
        'running': rc == 0,
        'df': parse_docker_df(df_out) if rc == 0 else [],
        'stopped_containers': stopped,
        'dangling_images': len(dangling),
        'dangling_volumes': dangling_vols,
        'anonymous_dangling_volumes': anon_vols,
        'named_dangling_volumes': named_vols,
    }


def container_deep_report(env):
    """Collect writable-layer, internal directory usage and top /tmp/cache entries for a running container."""
    cname = container_name(env)
    if not container_is_running(cname):
        return None
    tmp_cmd = (
        '[ -d /tmp ] && [ ! -L /tmp ] && '
        'du -akx -d 1 /tmp 2>/dev/null | awk -F "\\t" \'$2 != "/tmp"\' | sort -rn | head -n 5 || true'
    )
    cache_cmd = (
        '{ '
        'if [ -d "$HOME/.cache" ] && [ ! -L "$HOME/.cache" ]; then '
        'du -akx -d 1 "$HOME/.cache" 2>/dev/null | awk -F "\\t" -v p="$HOME/.cache" \'$2 != p\' | sort -rn | head -n 5; '
        'fi; '
        'for d in "$HOME/.npm" "$HOME/.pnpm-store"; do '
        'if [ -d "$d" ] && [ ! -L "$d" ]; then du -skx "$d" 2>/dev/null; fi; '
        'done; '
        '} | sort -rn | head -n 5 || true'
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fut_sz = pool.submit(
            capture_optional,
            ['docker', 'ps', '-a', '--filter', f'name=^/{cname}$', '--size', '--format', '{{.Size}}'],
        )
        fut_paths = pool.submit(
            capture_optional,
            ['docker', 'exec', cname, 'sh', '-c', 'du -skx /tmp "$HOME" 2>/dev/null || true'],
        )
        fut_tmp = pool.submit(
            capture_optional,
            ['docker', 'exec', cname, 'sh', '-c', tmp_cmd],
        )
        fut_cache = pool.submit(
            capture_optional,
            ['docker', 'exec', cname, 'sh', '-c', cache_cmd],
        )
        rc_sz, size_out, _ = fut_sz.result()
        _, du_out, _ = fut_paths.result()
        _, top_tmp_out, _ = fut_tmp.result()
        _, top_cache_out, _ = fut_cache.result()
    paths = {}
    for line in du_out.splitlines():
        parts = line.rstrip('\r\n').split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            paths[parts[1]] = int(parts[0]) * 1024
    excluded_cache = {f'{p}/.cache' for p in paths if p != '/tmp'}
    return {
        'docker_size': size_out if rc_sz == 0 and size_out else None,
        'paths_bytes': paths,
        'top_tmp': _parse_du_top(top_tmp_out, exclude_paths={'/tmp'}, limit=5),
        'top_cache': _parse_du_top(top_cache_out, exclude_paths=excluded_cache, limit=5),
    }


def host_docker_report(deep=False):
    """Collect host Docker summary without mutating state."""
    if deep:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_vol = pool.submit(capture_optional, ['docker', 'volume', 'ls', '-q', '-f', 'dangling=true'])
            fut_df = pool.submit(capture_optional, ['docker', 'system', 'df', '--format', '{{json .}}'])
            rc_vol, vol_out, _ = fut_vol.result()
            rc_df, df_out, _ = fut_df.result()
    else:
        rc_vol, vol_out, _ = capture_optional(['docker', 'volume', 'ls', '-q', '-f', 'dangling=true'])
        rc_df, df_out = 1, ''
    if rc_vol == 0:
        dangling_volumes, anon_volumes, named_volumes = _classify_dangling_volumes(vol_out)
    else:
        dangling_volumes = anon_volumes = named_volumes = None
    df_items = parse_docker_df(df_out) if deep and rc_df == 0 else []
    return {
        'dangling_volumes': dangling_volumes,
        'anonymous_dangling_volumes': anon_volumes,
        'named_dangling_volumes': named_volumes,
        'df': df_items,
    }


def disk(args):
    """Report disk consumption across host filesystem, vault, workspaces and DinD daemons."""
    parser = argparse.ArgumentParser(prog='dev-ctl disk',
                                     description='Inspeciona uso de disco sem alterar arquivos ou containers')
    parser.add_argument('target', nargs='?', default='all', help='Ambiente ou all')
    parser.add_argument('--json', action='store_true', dest='as_json', help='Saída estruturada em JSON')
    parser.add_argument('--deep', action='store_true',
                        help='Incluir camada gravável dos containers, breakdowns do cofre e Docker do host')
    opts = parser.parse_args(args)
    settings()
    all_envs = env_names()
    targets = all_envs if opts.target == 'all' else [name(opts.target)]
    cfgs = {env: env_config(env) for env in targets}
    usage = shutil.disk_usage(ROOT)
    vault_root = ROOT / 'vault'
    max_workers = min(16, max(4, (os.cpu_count() or 4) * 2))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        vault_futures = {
            'total_bytes': pool.submit(dir_size, vault_root),
            'shared_bytes': pool.submit(dir_size, vault_root / 'shared'),
            'shared_cache_bytes': pool.submit(dir_size, vault_root / 'shared/cache'),
            'shared_extensions_bytes': pool.submit(dir_size, vault_root / 'shared/vscode-extensions'),
            'local_bytes': pool.submit(dir_size, vault_root / '_local'),
        }
        profile_futures = {cli: pool.submit(dir_size, vault_root / cli) for cli in CLIS}
        shared_cache_futures = {}
        vscode_server_futures = {}
        claude_projects_futures = {}
        codex_packages_futures = {}
        if opts.deep:
            for sub in _non_symlink_subdirs(vault_root / 'shared/cache'):
                shared_cache_futures[sub.name] = pool.submit(dir_size, sub)
            local_envs = sorted(set(all_envs) | {p.name for p in _non_symlink_subdirs(vault_root / '_local')})
            for env_name in local_envs:
                vscode_server_futures[env_name] = pool.submit(dir_size, vault_root / '_local' / env_name / 'vscode-server')
            for prof in _non_symlink_subdirs(vault_root / 'claude'):
                claude_projects_futures[prof.name] = pool.submit(dir_size, prof / 'projects')
            for prof in _non_symlink_subdirs(vault_root / 'codex'):
                codex_packages_futures[prof.name] = pool.submit(dir_size, prof / 'packages')
        host_docker_fut = pool.submit(host_docker_report, opts.deep)
        env_futures = {}
        for env in targets:
            env_futures[env] = {
                'running': pool.submit(running, env),
                'workspace_bytes': pool.submit(dir_size, ROOT / 'workspaces' / env),
                'local_bytes': pool.submit(dir_size, vault_root / '_local' / env),
                'history_bytes': pool.submit(dir_size, vault_root / '_history' / env),
                'dind': pool.submit(dind_disk_report, env),
                'container_layers': pool.submit(container_deep_report, env) if opts.deep else None,
            }

        vault_report = {k: fut.result() for k, fut in vault_futures.items()}
        vault_report['profiles_bytes'] = {cli: fut.result() for cli, fut in profile_futures.items()}
        if opts.deep:
            vault_report['shared_cache_breakdown'] = {k: fut.result() for k, fut in shared_cache_futures.items()}
            vault_report['vscode_server_bytes'] = {k: fut.result() for k, fut in vscode_server_futures.items()}
            vault_report['claude_projects_bytes'] = {k: fut.result() for k, fut in claude_projects_futures.items()}
            vault_report['codex_packages_bytes'] = {k: fut.result() for k, fut in codex_packages_futures.items()}

        environments = []
        for env in targets:
            futs = env_futures[env]
            entry = {
                'name': env,
                'container': container_name(env),
                'running': futs['running'].result(),
                'dind_cache_limit': dind_cache_limit(cfgs[env]) or 'off',
                'workspace_bytes': futs['workspace_bytes'].result(),
                'local_bytes': futs['local_bytes'].result(),
                'history_bytes': futs['history_bytes'].result(),
                'dind': futs['dind'].result(),
            }
            if opts.deep:
                entry['container_layers'] = futs['container_layers'].result()
            environments.append(entry)

        report = {
            'root': str(ROOT),
            'host_disk': {
                'total_bytes': usage.total,
                'used_bytes': usage.used,
                'free_bytes': usage.free,
                'used_percent': round(usage.used * 100 / usage.total, 1) if usage.total else 0.0,
            },
            'vault': vault_report,
            'host_docker': host_docker_fut.result(),
            'environments': environments,
        }
    if opts.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    hd = report['host_disk']
    print(f"Disco do host ({report['root']}): {format_bytes(hd['used_bytes'])} / "
          f"{format_bytes(hd['total_bytes'])} ({hd['used_percent']}%, livre: {format_bytes(hd['free_bytes'])})")
    v = report['vault']
    print(f"Cofre (vault/): {format_bytes(v['total_bytes'])} "
          f"[shared: {format_bytes(v['shared_bytes'])}, cache: {format_bytes(v['shared_cache_bytes'])}, "
          f"extensões: {format_bytes(v['shared_extensions_bytes'])}, _local: {format_bytes(v['local_bytes'])}]")
    prof_summary = ', '.join(f'{cli}: {format_bytes(sz)}' for cli, sz in v['profiles_bytes'].items())
    print(f"  Perfis: {prof_summary}")
    if opts.deep:
        if v.get('shared_cache_breakdown'):
            cache_summary = ', '.join(
                f'{k}: {format_bytes(sz)}'
                for k, sz in sorted(v['shared_cache_breakdown'].items(), key=lambda kv: (-kv[1], kv[0]))
            )
            print(f"  Shared cache: {cache_summary}")
        if v.get('vscode_server_bytes'):
            vsc_summary = ', '.join(f'{e}: {format_bytes(sz)}' for e, sz in v['vscode_server_bytes'].items())
            print(f"  VS Code Server (_local): {vsc_summary}")
        if v.get('claude_projects_bytes'):
            cp_summary = ', '.join(f'{p}: {format_bytes(sz)}' for p, sz in v['claude_projects_bytes'].items())
            print(f"  Claude projects: {cp_summary}")
        if v.get('codex_packages_bytes'):
            cx_summary = ', '.join(f'{p}: {format_bytes(sz)}' for p, sz in v['codex_packages_bytes'].items())
            print(f"  Codex packages: {cx_summary}")
    hdock = report['host_docker']
    if hdock['dangling_volumes'] is not None:
        if hdock['dangling_volumes']:
            print(f"Docker do host: {hdock['dangling_volumes']} volume(s) sem vínculo "
                  f"({hdock['anonymous_dangling_volumes']} anônimo(s), {hdock['named_dangling_volumes']} nomeado(s))")
        else:
            print(f"Docker do host: {hdock['dangling_volumes']} volume(s) sem vínculo")
    for row in hdock['df']:
        print(f"  {row['type']}: {row['size']} (total={row['total_count']}, ativos={row['active']}, liberável={row['reclaimable']})")
    if not report['environments']:
        print('Nenhum ambiente configurado.')
    for env_item in report['environments']:
        state_label = 'rodando' if env_item['running'] else 'parado'
        print(f"\n[{env_item['name']}] ({state_label}, limite cache DinD: {env_item['dind_cache_limit']})")
        print(f"  workspace: {format_bytes(env_item['workspace_bytes'])} | "
              f"_local: {format_bytes(env_item['local_bytes'])} | history: {format_bytes(env_item['history_bytes'])}")
        dind = env_item['dind']
        if dind['running']:
            for row in dind['df']:
                print(f"  DinD {row['type']}: {row['size']} (total={row['total_count']}, ativos={row['active']}, liberável={row['reclaimable']})")
            if dind['stopped_containers']:
                print(f"  Aviso: {len(dind['stopped_containers'])} container(s) parados/criados no DinD "
                      f"({', '.join(dind['stopped_containers'][:5])}); podem reter imagens e cache.")
            if dind['dangling_images']:
                print(f"  Aviso: {dind['dangling_images']} imagem(ns) <none> no DinD.")
            if dind.get('dangling_volumes'):
                print(f"  Aviso DinD: {dind['dangling_volumes']} volume(s) sem vínculo "
                      f"({dind['anonymous_dangling_volumes']} anônimo(s), {dind['named_dangling_volumes']} nomeado(s)).")
        else:
            print('  DinD: daemon parado/indisponível')
        clayers = env_item.get('container_layers')
        if clayers:
            if clayers['docker_size']:
                print(f"  Camada gravável container: {clayers['docker_size']}")
            if clayers['paths_bytes']:
                parts = ', '.join(f'{p}: {format_bytes(sz)}' for p, sz in clayers['paths_bytes'].items())
                print(f"  Pastas internas: {parts}")
            if clayers.get('top_tmp'):
                parts = ', '.join(f"{item['path']}: {format_bytes(item['bytes'])}" for item in clayers['top_tmp'])
                print(f"  Top /tmp: {parts}")
            if clayers.get('top_cache'):
                parts = ', '.join(f"{item['path']}: {format_bytes(item['bytes'])}" for item in clayers['top_cache'])
                print(f"  Top caches HOME: {parts}")
    if not opts.deep:
        print('\nDica: use --deep para inspecionar a camada gravável (/tmp e home) dos containers e o Docker do host.')


def normalize_tmp_age(value, label='Idade máxima de /tmp'):
    """Validate and normalize a /tmp retention age in hours (e.g., 48, 48h, 0, off)."""
    if not isinstance(value, str):
        fail(f'{label} inválida: informe horas como 48 ou 48h (ou 0/off para desativar).')
    text = value.strip().lower()
    if text in ('0', '0h', 'off', 'false', 'disabled'):
        return 'off' if text in ('off', 'false', 'disabled') else '0'
    match = re.fullmatch(r'(\d+(?:\.\d+)?)h?', text)
    if not match or float(match.group(1)) <= 0:
        fail(f'{label} inválida: informe horas positivas como 48 ou 48h (ou 0/off para desativar).')
    return match.group(1)


def run_prune_step(label, cmd, dry_run):
    """Execute or preview a single cleanup command."""
    if dry_run:
        print(f'[dry-run] {label}: ' + ' '.join(shlex.quote(str(part)) for part in cmd))
        return
    print(f'-> {label}')
    execute(cmd)


def parse_older_than_days(value):
    """Parse a positive day retention specification such as '30d' or '30'."""
    if isinstance(value, bool):
        fail('Prazo inválido em --older-than: informe dias positivos (ex.: 30 ou 30d).')
    text = str(value).strip()
    match = DAYS_SPEC_RE.fullmatch(text)
    if not match:
        fail('Prazo inválido em --older-than: informe um inteiro positivo de dias (ex.: 30 ou 30d).')
    return int(match.group(1))


def _remove_fs_entry(path, label, dry_run):
    """Remove a file, symlink, or directory without following symlinks."""
    if dry_run:
        print(f'[dry-run] {label}: remover {path}')
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def prune_anonymous_volumes(label, base_cmd, dry_run):
    """Remove only dangling Docker volumes matching ^[0-9a-f]{64}$ (never named volumes)."""
    rc, out, err = capture_optional([*base_cmd, 'volume', 'ls', '-q', '-f', 'dangling=true'])
    if rc != 0:
        if dry_run:
            print(f'[dry-run] {label}: removeria volumes dangling ^[0-9a-f]{{64}}$ (daemon indisponível na simulação).')
            return 0
        fail(f'Falha ao listar volumes em {label}: {err or "erro desconhecido"}')
    anon_vols = [line.strip() for line in out.splitlines() if ANON_VOLUME_RE.fullmatch(line.strip())]
    if not anon_vols:
        prefix = '[dry-run] ' if dry_run else ''
        print(f'{prefix}{label}: nenhum volume anônimo (64 hex) sem vínculo encontrado.')
        return 0
    for idx in range(0, len(anon_vols), 100):
        run_prune_step(label, [*base_cmd, 'volume', 'rm', *anon_vols[idx:idx + 100]], dry_run)
    return len(anon_vols)


def active_vscode_server_commits(cname, candidate_names):
    """Return commit dir names referenced by an active code-server or node process in cname."""
    if not candidate_names or not container_is_running(cname):
        return set()
    rc, out, _ = capture_optional(['docker', 'exec', cname, 'ps', '-eo', 'comm=,args='])
    if rc != 0 or not out:
        return set()
    candidates = set(candidate_names)
    active = set()
    for line in out.splitlines():
        text = line.strip()
        if not text:
            continue
        comm = text.split(None, 1)[0]
        for match in re.finditer(r'vscode-server/bin/([^/\s]+)', text):
            if match.group(1) in candidates:
                active.add(match.group(1))
        if comm in ('node', 'code-server') or 'code-server' in text or 'vscode-server' in text:
            for commit in candidates:
                if re.search(rf'/bin/{re.escape(commit)}(?:/|\s|$)', text):
                    active.add(commit)
    return active


def prune_vscode_extensions_cache(env, dry_run):
    """Clean cached extension packages under vault/_local/<env>/vscode-server/extensionsCache/*."""
    cache_dir = ROOT / 'vault/_local' / env / 'vscode-server/extensionsCache'
    if cache_dir.is_symlink() or not cache_dir.is_dir():
        return 0
    entries = sorted(cache_dir.iterdir(), key=lambda p: p.name)
    if not entries:
        return 0
    if not dry_run:
        print(f'-> {env} vscode extensionsCache ({len(entries)} item(ns))')
    for entry in entries:
        _remove_fs_entry(entry, f'{env} vscode extensionsCache', dry_run)
    return len(entries)


def prune_vscode_old_bins(env, dry_run):
    """Prune old commit dirs under vscode-server/bin/* keeping newest by mtime and any active one."""
    bin_dir = ROOT / 'vault/_local' / env / 'vscode-server/bin'
    if bin_dir.is_symlink() or not bin_dir.is_dir():
        return 0
    commit_dirs = [p for p in sorted(bin_dir.iterdir(), key=lambda x: x.name)
                   if not p.is_symlink() and p.is_dir()]
    if len(commit_dirs) <= 1:
        return 0
    newest = max(commit_dirs, key=lambda p: (p.lstat().st_mtime_ns, p.name))
    keep = {newest.name}
    keep.update(active_vscode_server_commits(container_name(env), [p.name for p in commit_dirs]))
    stale = [p for p in commit_dirs if p.name not in keep]
    if not stale:
        return 0
    kept_label = ', '.join(sorted(keep))
    if not dry_run:
        print(f'-> {env} vscode bin (mantendo: {kept_label})')
    for entry in stale:
        _remove_fs_entry(entry, f'{env} vscode bin (mantendo: {kept_label})', dry_run)
    return len(stale)


def prune_agy_old_binaries(dry_run):
    """Remove orphaned vault/shared/bin/agy.*.old files."""
    shared_bin = ROOT / 'vault/shared/bin'
    if shared_bin.is_symlink() or not shared_bin.is_dir():
        return 0
    stale = [p for p in sorted(shared_bin.glob('agy.*.old'), key=lambda x: x.name)
             if not p.is_symlink() and p.is_file()]
    if not stale:
        return 0
    if not dry_run:
        print(f'-> agy binários órfãos ({len(stale)} arquivo(s))')
    for entry in stale:
        _remove_fs_entry(entry, 'agy binários órfãos', dry_run)
    return len(stale)


def resolve_codex_current_release(daemon_dir, release_names):
    """Resolve the release name referenced by app-server-daemon 'current' symlink or file."""
    for cur in (daemon_dir / 'current', daemon_dir / 'releases/current'):
        if cur.is_symlink():
            raw_target = os.readlink(cur).rstrip('/')
            parts = PurePosixPath(raw_target).parts
            if 'releases' in parts:
                idx = parts.index('releases')
                if idx + 1 < len(parts) and parts[idx + 1] in release_names:
                    return parts[idx + 1]
            leaf = PurePosixPath(raw_target).name
            if leaf in release_names:
                return leaf
            try:
                rel = cur.resolve().relative_to((daemon_dir / 'releases').resolve())
                if rel.parts and rel.parts[0] in release_names:
                    return rel.parts[0]
            except (OSError, ValueError):
                pass
        elif cur.is_file():
            text = cur.read_text(encoding='utf-8', errors='replace').strip()
            if not text:
                continue
            first = text.splitlines()[0].strip().rstrip('/')
            if first in release_names:
                return first
            parts = PurePosixPath(first).parts
            if 'releases' in parts:
                idx = parts.index('releases')
                if idx + 1 < len(parts) and parts[idx + 1] in release_names:
                    return parts[idx + 1]
            leaf = PurePosixPath(first).name
            for candidate in (leaf, leaf.lstrip('v'), f'v{leaf}'):
                if candidate in release_names:
                    return candidate
    return None


def prune_codex_daemon_releases(codex_profiles, dry_run):
    """Remove old Codex app-server-daemon releases keeping current or newest by mtime."""
    removed = 0
    for profile in codex_profiles:
        daemon_dir = ROOT / 'vault/codex' / profile / 'packages/app-server-daemon'
        releases_dir = daemon_dir / 'releases'
        if daemon_dir.is_symlink() or releases_dir.is_symlink() or not releases_dir.is_dir():
            continue
        release_dirs = [p for p in sorted(releases_dir.iterdir(), key=lambda x: x.name)
                        if not p.is_symlink() and p.is_dir()]
        if len(release_dirs) <= 1:
            continue
        kept = resolve_codex_current_release(daemon_dir, {p.name for p in release_dirs})
        if kept is None:
            kept = max(release_dirs, key=lambda p: (p.lstat().st_mtime_ns, p.name)).name
        stale = [p for p in release_dirs if p.name != kept]
        if not stale:
            continue
        if not dry_run:
            print(f'-> codex ({profile}) app-server-daemon releases (mantendo: {kept})')
        for entry in stale:
            _remove_fs_entry(entry, f'codex ({profile}) releases (mantendo: {kept})', dry_run)
            removed += 1
    return removed


def _prune_session_tree(root_dir, cutoff_ts, label, dry_run, only_jsonl=False):
    """Prune expired session files and resulting empty subdirectories under root_dir."""
    if root_dir.is_symlink() or not root_dir.is_dir():
        return 0
    skip_names = PROTECTED_AGENT_NAMES | ({'memory'} if only_jsonl else set())
    removed_files = 0
    pending_dirs = []

    def _walk(directory, is_root):
        nonlocal removed_files
        orig_mtime = directory.lstat().st_mtime
        kept_any = False
        had_removed = False
        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if entry.name in skip_names or entry.is_symlink():
                kept_any = True
                continue
            if entry.is_dir():
                sub_removed, sub_had = _walk(entry, False)
                if sub_had:
                    had_removed = True
                if not sub_removed:
                    kept_any = True
            elif entry.is_file():
                if only_jsonl and entry.suffix != '.jsonl':
                    kept_any = True
                    continue
                if entry.lstat().st_mtime < cutoff_ts:
                    _remove_fs_entry(entry, label, dry_run)
                    had_removed = True
                    removed_files += 1
                else:
                    kept_any = True
            else:
                kept_any = True
        if not is_root and not kept_any and (had_removed or orig_mtime < cutoff_ts):
            pending_dirs.append(directory)
            return True, True
        return False, had_removed

    _walk(root_dir, True)
    for empty_dir in pending_dirs:
        if dry_run:
            print(f'[dry-run] {label}: remover pasta vazia {empty_dir}')
        else:
            empty_dir.rmdir()
    return removed_files + len(pending_dirs)


def target_agent_profiles(cli, target_arg):
    """Return sorted profile names for cli matching target_arg ('all' or env name)."""
    base = ROOT / 'vault' / cli
    if base.is_symlink() or not base.is_dir():
        return []
    if target_arg == 'all':
        return [p.name for p in sorted(base.iterdir(), key=lambda x: x.name)
                if not p.is_symlink() and p.is_dir()]
    prof = active_profiles(target_arg)[cli]
    pdir = base / prof
    return [prof] if (not pdir.is_symlink() and pdir.is_dir()) else []


def prune(args):
    """Clean build caches, dangling resources, package caches, /tmp, VS Code caches and agent data safely."""
    parser = argparse.ArgumentParser(
        prog='dev-ctl prune',
        description='Limpa build cache DinD, recursos órfãos, caches de pacotes, /tmp, VS Code e dados de agentes',
    )
    parser.add_argument('target', nargs='?', default='all', help='Ambiente ou all')
    parser.add_argument('--dind', action='store_true', help='Limpar build cache e imagens órfãs no DinD')
    parser.add_argument('--caches', action='store_true', help='Limpar caches de uv, pip, npm e pnpm nos containers ativos e legado agy no host')
    parser.add_argument('--tmp', action='store_true', help='Limpar arquivos antigos e inativos em /tmp nos containers ativos')
    parser.add_argument('--tmp-max-age', default='48',
                        help='Idade mínima em horas para remoção em /tmp (ex.: 48 ou 48h; padrão: 48)')
    parser.add_argument('--host', action='store_true', help='Limpar imagens órfãs no Docker do host')
    parser.add_argument('--all', action='store_true', dest='include_all',
                        help='Remover também imagens nomeadas sem uso e containers parados no DinD (requer confirmação)')
    parser.add_argument('--stopped-containers', action='store_true',
                        help='Remover containers parados ou criados no DinD (requer confirmação)')
    parser.add_argument('--volumes', action='store_true',
                        help='Remover volumes sem uso no escopo selecionado (requer confirmação)')
    parser.add_argument('--anonymous-volumes', action='store_true',
                        help='Remover apenas volumes anônimos (64 hex) sem vínculo no DinD e no host com --host (requer confirmação)')
    parser.add_argument('--vscode-cache', action='store_true',
                        help='Limpar extensionsCache e versões antigas em vscode-server/bin mantendo a mais recente e ativas')
    parser.add_argument('--agent-data', action='store_true',
                        help='Limpar agy.*.old, releases antigas do Codex e sessões antigas de Claude/Codex (requer confirmação para retenção)')
    parser.add_argument('--older-than', default=None, metavar='DIAS',
                        help='Idade mínima em dias para retenção em --agent-data (ex.: 30d ou 30; padrão: 30)')
    parser.add_argument('--safe-auto', action='store_true',
                        help='Preset não-destrutivo sem confirmação: DinD (com limite configurado), caches, extensionsCache, agy.*.old e releases antigas do Codex')
    parser.add_argument('--reserved-space', '--keep-storage', dest='reserved_space',
                        help='Espaço mínimo a manter no build cache DinD (ex.: 5GB)')
    parser.add_argument('--dry-run', action='store_true', help='Exibir comandos e remoções sem executá-los')
    parser.add_argument('-y', '--yes', action='store_true', help='Confirmar ações destrutivas sem prompt')
    opts = parser.parse_args(args)
    settings()

    if opts.reserved_space is not None:
        opts.reserved_space = normalize_size(opts.reserved_space, 'Espaço reservado', allow_zero=True)
    tmp_age = normalize_tmp_age(opts.tmp_max_age)

    if opts.older_than is not None:
        if not opts.agent_data:
            fail('--older-than só pode ser usado junto com --agent-data.')
        older_than_days = parse_older_than_days(opts.older_than)
    else:
        older_than_days = DEFAULT_AGENT_RETENTION_DAYS

    if opts.safe_auto and (opts.include_all or opts.stopped_containers or opts.volumes or opts.anonymous_volumes):
        fail('--safe-auto é não-destrutivo e não pode ser combinado com --all, --stopped-containers, --volumes ou --anonymous-volumes.')

    explicit_scope = (
        opts.dind or opts.caches or opts.tmp or opts.host
        or opts.vscode_cache or opts.agent_data
        or opts.anonymous_volumes or opts.safe_auto
    )
    if not explicit_scope:
        opts.dind = True
        opts.caches = True
        opts.tmp = True
    elif opts.target != 'all' and not (
        opts.dind or opts.caches or opts.tmp or opts.vscode_cache
        or opts.agent_data or opts.anonymous_volumes or opts.safe_auto
    ):
        opts.dind = True
        opts.caches = True
        opts.tmp = True
    elif not opts.host and not opts.dind and (opts.include_all or opts.stopped_containers or opts.volumes):
        opts.dind = True
        opts.caches = True
        opts.tmp = True

    if opts.safe_auto:
        opts.dind = True
        opts.caches = True
        opts.tmp = True
    targets = env_names() if opts.target == 'all' else [name(opts.target)]
    for env in targets:
        env_config(env)

    destructive = []
    if opts.include_all:
        destructive.append('remover TODAS as imagens sem container associado e containers parados (--all)')
    elif opts.stopped_containers:
        destructive.append('remover containers parados/criados no DinD (--stopped-containers)')
    if opts.volumes:
        destructive.append('remover volumes sem uso (--volumes)')
    elif opts.anonymous_volumes:
        destructive.append('remover volumes anônimos sem vínculo (64 hex) (--anonymous-volumes)')
    if opts.agent_data:
        destructive.append(f'remover sessões de Claude/Codex com mais de {older_than_days} dia(s) (--agent-data)')

    if destructive and not opts.dry_run and not opts.yes:
        if not sys.stdin.isatty():
            fail('Ação destrutiva sem terminal interativo; revise com --dry-run ou confirme com --yes.')
        print('Esta operação irá: ' + '; '.join(destructive) + '.')
        if input('Confirmar limpeza? [s/N] ').strip().lower() != 's':
            print('Cancelado.')
            return
    needs_docker = bool(opts.host or ((opts.dind or opts.caches or opts.tmp or opts.anonymous_volumes) and targets))
    if not opts.dry_run and needs_docker:
        docker_ready()

    has_global_work = bool(opts.host or opts.caches or opts.agent_data or opts.safe_auto)
    if not targets and not has_global_work:
        print('Nenhum ambiente configurado.')
        return

    for env in targets:
        cname = container_name(env)
        dind = cname + '-docker'
        if opts.dind or opts.anonymous_volumes:
            if not opts.dry_run and not container_is_running(dind):
                print(f'{env}: daemon DinD parado; ignorado.')
            else:
                base = ['docker', 'exec', dind, 'docker', '-H', DIND_SOCKET]
                if opts.dind:
                    if opts.stopped_containers or opts.include_all:
                        run_prune_step(f'{env} DinD containers parados', [*base, 'container', 'prune', '-f'], opts.dry_run)
                    img_flags = ['-af'] if opts.include_all else ['-f']
                    run_prune_step(f'{env} DinD imagens', [*base, 'image', 'prune', *img_flags], opts.dry_run)
                    builder_cmd = [*base, 'builder', 'prune', '-af']
                    reserved = opts.reserved_space
                    if reserved is None and opts.safe_auto:
                        reserved = dind_cache_limit(env_config(env))
                    if reserved:
                        builder_cmd += ['--reserved-space', reserved]
                    run_prune_step(f'{env} DinD build cache', builder_cmd, opts.dry_run)
                    if opts.volumes:
                        run_prune_step(f'{env} DinD volumes', [*base, 'volume', 'prune', '-f'], opts.dry_run)
                if opts.anonymous_volumes and not opts.volumes:
                    prune_anonymous_volumes(f'{env} DinD volumes anônimos', base, opts.dry_run)
        if opts.caches:
            if not opts.dry_run and not container_is_running(cname):
                print(f'{env}: container parado; ignorando limpeza de caches internos.')
            else:
                uv_cmd = 'uv cache clean' if opts.include_all else 'uv cache prune'
                script = (
                    f'command -v uv >/dev/null 2>&1 && {uv_cmd} || true; '
                    'command -v python3 >/dev/null 2>&1 && python3 -m pip cache purge || true; '
                    'command -v npm >/dev/null 2>&1 && npm cache clean --force || true; '
                    'command -v pnpm >/dev/null 2>&1 && pnpm store prune --store-dir /vault/shared/cache/pnpm || true; '
                    'if [ -e "$HOME/.npm/_cacache" ] && [ ! -L "$HOME/.npm/_cacache" ]; then rm -rf "$HOME/.npm/_cacache"; fi; '
                    'if [ -e "$HOME/.pnpm-store" ] && [ ! -L "$HOME/.pnpm-store" ]; then rm -rf "$HOME/.pnpm-store"; fi'
                )
                run_prune_step(f'{env} caches de pacotes (uv/pip/npm/pnpm)',
                               ['docker', 'exec', cname, 'bash', '-lc', script], opts.dry_run)
        if opts.tmp:
            if not opts.dry_run and not container_is_running(cname):
                print(f'{env}: container parado; ignorando limpeza de /tmp.')
            else:
                run_prune_step(f'{env} limpeza de /tmp',
                               ['docker', 'exec', cname, 'dev-tmp-clean', '--max-age-hours', tmp_age],
                               opts.dry_run)
        if opts.vscode_cache or opts.safe_auto:
            prune_vscode_extensions_cache(env, opts.dry_run)
        if opts.vscode_cache:
            prune_vscode_old_bins(env, opts.dry_run)

    if opts.caches and not (opts.agent_data or opts.safe_auto):
        prune_agy_old_binaries(opts.dry_run)
    if opts.host:
        img_flags = ['-af'] if opts.include_all else ['-f']
        run_prune_step('host Docker imagens', ['docker', 'image', 'prune', *img_flags], opts.dry_run)
        if opts.volumes:
            run_prune_step('host Docker volumes', ['docker', 'volume', 'prune', '-f'], opts.dry_run)
        elif opts.anonymous_volumes:
            prune_anonymous_volumes('host Docker volumes anônimos', ['docker'], opts.dry_run)

    if opts.agent_data or opts.safe_auto:
        prune_agy_old_binaries(opts.dry_run)
        codex_profiles = target_agent_profiles('codex', opts.target)
        prune_codex_daemon_releases(codex_profiles, opts.dry_run)

    if opts.agent_data:
        cutoff_ts = time.time() - (older_than_days * 86400)
        for profile in target_agent_profiles('claude', opts.target):
            _prune_session_tree(
                ROOT / 'vault/claude' / profile / 'projects',
                cutoff_ts,
                f'claude ({profile}) sessions',
                opts.dry_run,
                only_jsonl=True,
            )
        for profile in target_agent_profiles('codex', opts.target):
            _prune_session_tree(
                ROOT / 'vault/codex' / profile / 'sessions',
                cutoff_ts,
                f'codex ({profile}) sessions',
                opts.dry_run,
                only_jsonl=False,
            )

    if opts.dry_run:
        print('Simulação concluída (--dry-run): nenhuma alteração aplicada.')


def status(as_json=False):
    data = {'root': str(ROOT), 'environments': []}
    for env in env_names():
        data['environments'].append({'name': env, 'container': container_name(env),
            'running': running(env), 'profiles': active_profiles(env),
            'workspace': str(ROOT / 'workspaces' / env)})
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        for entry in data['environments']:
            print(f"{entry['name']}: {'rodando' if entry['running'] else 'parado/indisponível'} [{entry['container']}]")
            print('  ' + ' | '.join(f'{c}:{p}' for c, p in entry['profiles'].items()))
        if not data['environments']:
            print('Nenhum ambiente configurado. Execute ./setup.sh.')
        import disk_guard
        disk_guard.maybe_warn_low_disk(_self_module())


def main(argv=None):
    os.umask(0o077)
    args = list(sys.argv[1:] if argv is None else argv)
    action = args.pop(0) if args else 'help'
    if action == '__command__' and args:
        return command_dispatch(args.pop(0), args)
    if action == 'migrate-legacy':
        from migration import migrate
        return migrate(args, _self_module())
    if action == 'default-env':
        if len(args) != 1:
            fail('Uso: dev-ctl default-env AMBIENTE')
        env_config(args[0])
        common = settings(); common['default_env'] = args[0]
        atomic_json(ROOT / '.dev-envs/settings.json', common)
        print('Ambiente padrão dos cli-*: ' + args[0])
        return
    if action in ('help', '--help', '-h'):
        print('''dev-ctl <comando> [argumentos]
  setup | init [opções]                Assistente; veja ./setup.sh --help
  new-env NOME [BASE] [--port-start N] [--web-port N]
  up | down | restart [AMBIENTE|all]   Gerenciar containers (preserva dados)
  build [opções docker build]         Construir imagem
  enter AMBIENTE [PASTA]              Terminal no workspace, projeto ou pasta montada
  code AMBIENTE [PASTA|--root]         VS Code com Dev Containers
  run AMBIENTE COMANDO [ARGUMENTOS]    Executar argumentos literais; use bash -lc para shell
  mount AMBIENTE PASTA [APELIDO]       Montar pasta existente
  unmount AMBIENTE APELIDO|PASTA       Remover montagem
  mounts [AMBIENTE]                    Listar montagens
  status [--json]                     Descoberta sem alterar arquivos
  disk [AMBIENTE|all] [--json] [--deep]  Inspecionar uso de disco
  prune [AMBIENTE|all] [opções]       Limpar cache DinD, órfãos, caches, /tmp, VS Code e agentes
    prune --safe-auto                 Limpeza segura automática (DinD c/ limite, caches, /tmp, extensionsCache, agy.*.old, releases Codex)
    prune --tmp [--tmp-max-age 48h]   Limpar arquivos antigos e inativos em /tmp dos containers
    prune --anonymous-volumes [--host] [--yes]  Remover apenas volumes anônimos (64 hex) sem vínculo
    prune --vscode-cache              Limpar extensionsCache e versões antigas em vscode-server/bin
    prune --agent-data [--older-than 30d] [--yes]  Limpar agy.*.old, releases Codex e sessões antigas
    prune --help                      Todas as opções (--dind, --caches, --tmp, --all, --volumes, --dry-run)
  autoprune [status|enable|disable|mode <notify|safe|off>|run] [--json]
  profile add CLI PERFIL              Criar perfil (claude|codex|agy|gh)
  profile list                       Listar perfis
  switch AMBIENTE CLI PERFIL          Seleção persistente
  login CLI PERFIL [opções]           Login em container temporário
    login codex PERFIL --device-auth  Login remoto por código (alias --code)
    login codex PERFIL --with-api-key | --with-access-token (stdin)
    login claude PERFIL [--console|--claudeai] [--sso] [--email EMAIL]
    login gh PERFIL [--web|--with-token] [--git-protocol https|ssh]
                    [--hostname HOST] [--scopes ESCOPO,...]
    login agy PERFIL                  Login com código no navegador
    login CLI --help                   Opções específicas de cada CLI
  import-host CLI PERFIL              Importar só arquivos de autenticação
  identity PERFIL NOME EMAIL          Configurar identidade Git (perfil gh)
  ssh-key PERFIL ARQUIVO              Copiar chave dedicada ao cofre
  ssh-alias add|remove|list ...       Mapear alias SSH do host (perfil gh)
  with-env AMBIENTE [COMANDO...]       Usar perfis no host (sem isolamento)
  pkg [AMBIENTE] COMANDO...           Pacotes globais/locais e runtimes
  update [--check|--apply] [opções]   Verificar/atualizar ferramentas sem subir DinD
  autoupdate [status|enable|disable|mode <auto|notify|off>|run] [--json]
  update-cli [CLI|all]                Atualizar CLIs na camada compartilhada
  install-commands                   Instalar/reparar comandos em ~/.local/bin
  default-env AMBIENTE                Ambiente dos cli-* executados no host
  migrate-legacy PASTA [opções]        Planejar ou copiar uma instalação anterior
  remove-env AMBIENTE                 Remover definição; preservar projetos e volumes
  backup [ARQUIVO]                    Backup privado (contém credenciais)
  restore ARQUIVO                     Restaurar em instalação vazia
  vault-encrypt | vault-decrypt [ARQUIVO.age]  Backup privado com age
  export-kit [ARQUIVO]                Exportar apenas o projeto público''')
        return
    if action in ('setup', 'init'):
        if os.getuid() == 0:
            fail('Execute o setup com seu usuário comum, sem sudo.')
        return setup(args)
    if action == 'status':
        return status('--json' in args)
    if action == 'disk':
        return disk(args)
    if action == 'prune':
        return prune(args)
    if action == 'build':
        return build(args)
    if action in ('install-alias', 'install-commands'):
        return install_commands()
    if action == 'new-env':
        parser = argparse.ArgumentParser()
        parser.add_argument('name'); parser.add_argument('base', nargs='?')
        parser.add_argument('--port-start', type=int); parser.add_argument('--web-port', type=int)
        opts = parser.parse_args(args)
        settings()
        return new_env(opts.name, opts.base, port_start=opts.port_start, web_port=opts.web_port)
    if action in ('up', 'down', 'restart'):
        target = args[0] if args else 'all'
        targets = env_names() if target == 'all' else [name(target)]
        for idx, env in enumerate(targets):
            env_config(env)
            if action == 'up': up(env, warn_disk=(idx == 0))
            elif action == 'down': compose(env, 'down')
            else: compose(env, 'down'); up(env, warn_disk=(idx == 0))
        return
    if action == 'profile':
        if not args or args[0] in ('list', 'ls'):
            for cli in CLIS:
                profiles = sorted(p.name for p in (ROOT / 'vault' / cli).glob('*') if p.is_dir())
                print(cli + ': ' + ', '.join(profiles))
            return
        if len(args) == 3 and args[0] == 'add':
            return ensure_profile(cli_name(args[1]), args[2])
        fail('Uso: profile add CLI PERFIL | profile list')
    if action == 'identity' and len(args) == 3:
        return identity(*args)
    if action == 'switch' and len(args) == 3:
        return switch(*args)
    if action == 'import-host' and len(args) == 2:
        return import_host(*args)
    if action == 'ssh-key' and len(args) == 2:
        profile, source = name(args[0]), Path(args[1]).expanduser().resolve()
        if not source.is_file(): fail('Chave não encontrada.')
        dest = ROOT / 'vault/ssh' / profile / 'id_ed25519'
        if dest.exists(): fail('Chave de destino já existe.')
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest); dest.chmod(0o600)
        public = Path(str(source) + '.pub')
        if public.is_file(): shutil.copyfile(public, Path(str(dest) + '.pub'))
        return
    if action == 'ssh-alias':
        return ssh_alias(args)
    if action == 'login':
        return login(args)
    if action in ('backup', 'export-kit'):
        timestamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
        output = Path(args[0]) if args else ROOT / 'backups' / f'{action}-{timestamp}.tar.gz'
        return archive(output, public=action == 'export-kit')
    if action == 'restore' and len(args) == 1:
        return restore(Path(args[0]))
    if action in ('vault-encrypt', 'vault-decrypt'):
        path = Path(args[0]).expanduser().resolve() if args else ROOT / 'backups/vault.age'
        return encrypted(action, path)
    if action == 'update':
        import updater
        updater.cmd_update(args, _self_module())
        return
    if action == 'autoupdate':
        import updater
        updater.cmd_autoupdate(args, _self_module())
        return
    if action == 'autoprune':
        import disk_guard
        disk_guard.cmd_autoprune(args, _self_module())
        return
    if action == 'pkg':
        explicit_env = args.pop(0) if args and args[0] in env_names() else None
        if explicit_env is None and args and args[0] in ('local', 'node', 'python'):
            fail('Informe um ambiente: dev-pkg AMBIENTE ' + ' '.join(args))
        if (explicit_env is None and args and args[0] in ('global', 'sync-skills', 'skills')
                and not any(running(e) for e in env_names())):
            settings()
            import updater
            return updater.run_container_script(_self_module(), 'dev-pkg', args)
        target = explicit_env or next((e for e in env_names() if running(e)), next(iter(env_names()), None))
        if not target: fail('Crie um ambiente primeiro.')
        return exec_container(target, ['dev-pkg', *(args or ['status'])])
    if action == 'update-cli':
        settings()
        import updater
        if any(str(a).startswith('-') for a in args):
            updater.cmd_update(['--target', 'clis', *args], _self_module())
            return
        target = args[0] if args else 'all'
        return updater.run_container_script(_self_module(), 'cli-update', [target])
    if action == 'mounts':
        for env in args or env_names():
            for item in env_config(env).get('mounts', []):
                print(f"{env}: {item['source']} -> /ext/{item['alias']}")
        return
    if not args:
        fail('Argumentos ausentes. Use dev-ctl help.')
    env = name(args.pop(0))
    env_config(env)
    if action == 'env':
        sub = args.pop(0) if args else 'enter'
        known = ('up', 'down', 'restart', 'enter', 'code', 'mount', 'unmount', 'mounts', 'switch', 'run', 'pkg', 'status', 'disk', 'prune', 'help', '--help', '-h')
        return main([sub, env, *args] if sub in known else ['enter', env, sub, *args])
    if action == 'with-env':
        return host_command(env, args)
    if action == 'run' and args:
        return exec_container(env, args)
    if action == 'enter':
        import disk_guard
        disk_guard.maybe_warn_low_disk(_self_module())
        return exec_container(env, ['bash'], interactive=True,
                              workdir=resolve_path(env, args[0] if args else None),
                              warn_disk=False)
    if action == 'code':
        ensure_running(env)
        target = resolve_path(env, args[0] if args else None)
        return execute(['code', '--folder-uri', 'vscode-remote://attached-container+' + container_name(env).encode().hex() + quote(target, safe='/')])
    if action == 'mount' and args:
        return mount(env, *args)
    if action in ('unmount', 'umount') and len(args) == 1:
        return unmount(env, args[0])
    if action == 'remove-env':
        if input(f'Remover definição e parar {env}? Projetos e volumes serão preservados. [s/N] ').lower() != 's':
            return
        compose(env, 'down')
        shutil.rmtree(ROOT / 'envs' / env)
        (ROOT / 'vault/_state' / (env + '.env')).unlink(missing_ok=True)
        refresh_commands()
        print('Definição removida. Volumes Docker preservados; veja docs para limpeza manual.')
        return
    fail('Comando ou argumentos inválidos. Use dev-ctl help.')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
        print('Erro: ' + str(error), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
