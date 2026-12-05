#!/usr/bin/env python3
"""dev-envs host controller. Standard library only; configuration is data."""
import argparse
import csv
import io
import datetime as dt
import hashlib
import ipaddress
import json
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
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
CLIS = ('claude', 'codex', 'agy', 'gh')
PROFILE_KEYS = {cli: cli.upper() + '_PROFILE' for cli in CLIS}
HOST_ALIAS_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
PUBLIC_DIRS = ('bin', 'lib', 'docker', 'docs', 'tests', '.github')
PUBLIC_FILES = ('README.md', 'GUIA-RAPIDO.md', 'CONTRIBUTING.md', 'LICENSE',
                '.gitignore', '.gitattributes', 'setup.sh', 'config.example.json',
                'envs/README.md', 'envs/_template/config.example.json', 'vault/README.md', 'workspaces/README.md', 'backups/README.md')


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
    for directory in ('vault/shared/bin', 'vault/shared/skills', 'vault/_state',
                      'vault/_local', 'vault/_history', 'workspaces/_transfer', 'backups'):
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
    daemon = {
        'image': 'docker:29-dind', 'container_name': cname + '-docker',
        'hostname': (cname + '-docker')[:63], 'privileged': True, 'restart': 'unless-stopped',
        'environment': {'DOCKER_TLS_CERTDIR': ''},
        'command': ['dockerd', '--host=unix:///run/dev-docker/docker.sock', '--group=docker'],
        'volumes': projects + [
            {'type': 'volume', 'source': 'docker-data', 'target': '/var/lib/docker'},
            {'type': 'volume', 'source': 'docker-socket', 'target': '/run/dev-docker'}],
        'healthcheck': {'test': ['CMD', 'docker', '--host=unix:///run/dev-docker/docker.sock', 'info'],
                        'interval': '2s', 'timeout': '5s', 'retries': 30, 'start_period': '10s'},
        'ports': [{'target': 3000 + i, 'published': str(cfg['port_start'] + i),
                   'host_ip': '127.0.0.1', 'protocol': 'tcp'} for i in range(6)] + [
                      {'target': 8080, 'published': str(cfg['web_port']), 'host_ip': '127.0.0.1', 'protocol': 'tcp'}]
    }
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


def running(env):
    try:
        return execute(['docker', 'inspect', '-f', '{{.State.Running}}', container_name(env)],
                       capture=True, stderr=subprocess.DEVNULL) == 'true'
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def build(extra=()):
    docker_ready()
    execute(['docker', 'build', '-t', settings()['image'],
             '--build-arg', f'USER_UID={os.getuid()}', '--build-arg', f'USER_GID={os.getgid()}',
             *extra, ROOT / 'docker'])


def up(env):
    docker_ready()
    ensure_dirs()
    try:
        execute(['docker', 'image', 'inspect', settings()['image']], capture=True, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        build()
    compose(env, 'up', '-d', '--wait', '--wait-timeout', '180')


def ensure_running(env):
    env_config(env)
    if not running(env):
        up(env)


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
            'web_port': web_port, 'subnet': None, 'mounts': []}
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
        common = {'version': 1, 'namespace': name(namespace), 'image': namespace + ':latest'}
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
        for env in env_names():
            up(env)
    print('Configuração pronta. Veja ./bin/dev-ctl status e ./bin/dev-ctl help.')


HOST_COMMANDS = ('dev-ctl', 'dev-status', 'dev-pkg', 'with-env', 'cli-status',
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
    env = selected_env(explicit)
    if invoked == 'switch-cli':
        return main(['switch', env, *args])
    if invoked == 'cli-profile':
        return main(['profile', *args])
    if invoked == 'cli-update':
        return main(['update-cli', *args])
    if invoked == 'cli-login':
        if not args:
            fail('Uso: cli-login [--env AMBIENTE] CLI [PERFIL]')
        cli = cli_name(args[0])
        profile = args[1] if len(args) > 1 else active_profiles(env)[cli]
        return main(['login', cli, profile])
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


def exec_container(env, command, interactive=False, workdir=None):
    ensure_running(env)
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


def main(argv=None):
    os.umask(0o077)
    args = list(sys.argv[1:] if argv is None else argv)
    action = args.pop(0) if args else 'help'
    if action == '__command__' and args:
        return command_dispatch(args.pop(0), args)
    if action == 'migrate-legacy':
        from migration import migrate
        return migrate(args, sys.modules[__name__])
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
  profile add CLI PERFIL              Criar perfil (claude|codex|agy|gh)
  profile list                       Listar perfis
  switch AMBIENTE CLI PERFIL          Seleção persistente
  login CLI PERFIL                    Login em container temporário
  import-host CLI PERFIL              Importar só arquivos de autenticação
  identity PERFIL NOME EMAIL          Configurar identidade Git (perfil gh)
  ssh-key PERFIL ARQUIVO              Copiar chave dedicada ao cofre
  ssh-alias add|remove|list ...       Mapear alias SSH do host (perfil gh)
  with-env AMBIENTE [COMANDO...]       Usar perfis no host (sem isolamento)
  pkg [AMBIENTE] COMANDO...           Pacotes globais/locais e runtimes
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
        for env in targets:
            env_config(env)
            if action == 'up': up(env)
            elif action == 'down': compose(env, 'down')
            else: compose(env, 'down'); up(env)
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
    if action == 'login' and len(args) == 2:
        cli, profile = cli_name(args[0]), name(args[1])
        docker_ready(); ensure_profile(cli, profile)
        # Use the same image build as normal environments; never mount host credentials.
        try: execute(['docker', 'image', 'inspect', settings()['image']], capture=True, stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError: build()
        mount_argument = io.StringIO()
        csv.writer(mount_argument, lineterminator='').writerow(['type=bind', 'src=' + str(ROOT / 'vault'), 'dst=/vault'])
        return execute(['docker', 'run', '--rm', '-it', '--network', 'host',
            '--user', f'{os.getuid()}:{os.getgid()}', '--mount', mount_argument.getvalue(),
            '-e', 'ENV_NAME=login', '-e', 'HOST_NETWORK_LOGIN=true', settings()['image'], 'cli-login', cli, profile])
    if action in ('backup', 'export-kit'):
        timestamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
        output = Path(args[0]) if args else ROOT / 'backups' / f'{action}-{timestamp}.tar.gz'
        return archive(output, public=action == 'export-kit')
    if action == 'restore' and len(args) == 1:
        return restore(Path(args[0]))
    if action in ('vault-encrypt', 'vault-decrypt'):
        path = Path(args[0]).expanduser().resolve() if args else ROOT / 'backups/vault.age'
        return encrypted(action, path)
    if action == 'pkg':
        target = args.pop(0) if args and args[0] in env_names() else None
        if target is None:
            if args and args[0] in ('local', 'node', 'python'):
                fail('Informe um ambiente: dev-pkg AMBIENTE ' + ' '.join(args))
            target = next((e for e in env_names() if running(e)), next(iter(env_names()), None))
        if not target: fail('Crie um ambiente primeiro.')
        return exec_container(target, ['dev-pkg', *(args or ['status'])])
    if action == 'update-cli':
        target = args[0] if args else 'all'
        env = next((e for e in env_names() if running(e)), next(iter(env_names()), None))
        if not env: fail('Crie um ambiente primeiro.')
        return exec_container(env, ['cli-update', target])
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
        known = ('up', 'down', 'restart', 'enter', 'code', 'mount', 'unmount', 'mounts', 'switch', 'run', 'pkg', 'status', 'help', '--help', '-h')
        return main([sub, env, *args] if sub in known else ['enter', env, sub, *args])
    if action == 'with-env':
        return host_command(env, args)
    if action == 'run' and args:
        return exec_container(env, args)
    if action == 'enter':
        return exec_container(env, ['bash'], interactive=True, workdir=resolve_path(env, args[0] if args else None))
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
