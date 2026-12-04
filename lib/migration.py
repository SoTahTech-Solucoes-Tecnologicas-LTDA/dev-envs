"""Explicit migration from the former Compose/.env layout; public code has no user data."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile


def discover(source, app):
    entries = []
    for compose in sorted((source / 'envs').glob('*/docker-compose.yml')):
        env = compose.parent.name
        if env.startswith('_'):
            continue
        app.name(env)
        command = ['docker', 'compose', '--project-directory', str(compose.parent), '-f', str(compose)]
        override = compose.parent / 'docker-compose.override.yml'
        if override.exists():
            command += ['-f', str(override)]
        model = json.loads(app.execute([*command, 'config', '--format', 'json'], capture=True))
        dev = model['services']['dev']
        environment = dev['environment']
        profiles = {}
        for cli in app.CLIS:
            value = environment.get(app.PROFILE_KEYS[cli])
            if value is None and cli == 'agy':
                value = environment.get('GEMINI_PROFILE')
            profiles[cli] = app.name(value)
        state = app.read_env(source / 'vault/_state' / (env + '.env'))
        profiles.update({c: state[k] for c, k in app.PROFILE_KEYS.items() if k in state})
        workspace = None; mounts = []
        for volume in dev.get('volumes', []):
            if volume['type'] != 'bind':
                continue
            if volume['target'] == '/workspace':
                workspace = volume['source']
            elif volume['target'].startswith('/ext/'):
                alias = app.name(volume['target'][5:])
                mounts.append({'alias': alias, 'source': volume['source']})
        containers = [s['container_name'] for s in model['services'].values() if s.get('container_name')]
        entries.append({'name': env, 'profiles': profiles, 'workspace': workspace,
                        'mounts': mounts, 'containers': containers})
    if not entries:
        app.fail('Não há ambientes Compose compatíveis nessa pasta.')
    return entries


def running_sources(entries, app):
    active = []
    for entry in entries:
        for container in entry['containers']:
            result = subprocess.run(['docker', 'inspect', '-f', '{{.State.Running}}', container],
                                    capture_output=True, text=True)
            if result.returncode == 0 and result.stdout.strip() == 'true':
                active.append(container)
    return list(dict.fromkeys(active))


def migrate(args, app):
    parser = argparse.ArgumentParser(description='Copiar contas, ferramentas, projetos e associações da instalação anterior')
    parser.add_argument('source', type=Path)
    parser.add_argument('--apply', action='store_true', help='Executar a cópia; sem essa opção, somente mostrar o plano')
    parser.add_argument('--stop-source', action='store_true', help='Parar containers antigos antes de copiar (sem removê-los)')
    parser.add_argument('--start', action='store_true', help='Construir e iniciar os ambientes novos após copiar')
    parser.add_argument('--no-commands', action='store_true')
    parser.add_argument('--default-env')
    opts = parser.parse_args(args)
    source = opts.source.expanduser().resolve()
    if source == app.ROOT.resolve() or not (source / 'vault').is_dir():
        app.fail('Origem inválida: informe a pasta da instalação anterior, diferente do destino.')
    if opts.start and not opts.apply:
        app.fail('--start exige --apply.')
    entries = discover(source, app)
    chosen = opts.default_env or ('pessoal' if any(e['name'] == 'pessoal' for e in entries) else entries[0]['name'])
    if chosen not in [e['name'] for e in entries]:
        app.fail('O ambiente padrão precisa estar na migração.')
    plan = {'source': str(source), 'destination': str(app.ROOT), 'default_env': chosen,
            'environments': entries, 'workspace_mode': 'copy', 'vault_mode': 'copy',
            'docker_data': 'fresh volumes; source Docker data is preserved',
            'external_folders': 'same host folders; shared, not duplicated',
            'ssh_keys': 'only keys referenced by the legacy Git profiles'}
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    if not opts.apply:
        print('Somente plano. Para copiar, acrescente --apply; --stop-source permite parar os containers antigos sem removê-los.')
        return
    if app.settings(required=False) or app.env_names():
        app.fail('O destino já está configurado. Use uma instalação nova; nada será sobrescrito.')
    for folder in ('vault', 'workspaces'):
        existing = [p for p in (app.ROOT / folder).iterdir() if p.name != 'README.md'] if (app.ROOT / folder).exists() else []
        if existing:
            app.fail('Destino contém dados locais em ' + folder + '; nada será sobrescrito.')
    for entry in entries:
        expected = source / 'workspaces' / entry['name']
        if entry['workspace'] and Path(entry['workspace']).resolve() != expected.resolve():
            app.fail('Workspace personalizado fora da estrutura padrão: copie-o separadamente e configure uma montagem no destino.')
    active = running_sources(entries, app)
    if active and not opts.stop_source:
        app.fail('Há containers antigos ativos. Feche suas sessões e repita com --stop-source, ou pare-os manualmente.')
    # Validate available space before stopping anything. No tokens are printed.
    required = 0
    for base in (source / 'vault', source / 'workspaces'):
        for directory, _, files in os.walk(base, followlinks=False):
            for filename in files:
                p = Path(directory) / filename
                if not p.is_symlink():
                    required += p.stat().st_size
    if shutil.disk_usage(app.ROOT).free < required + 512 * 1024 * 1024:
        app.fail('Espaço insuficiente para uma cópia independente e margem de 512 MiB.')
    if active:
        app.execute(['docker', 'stop', *active])
    private = app.ROOT / '.dev-envs'
    private.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='migration-', dir=private) as temp:
        stage = Path(temp)
        shutil.copytree(source / 'vault', stage / 'vault', symlinks=True,
                        ignore=shutil.ignore_patterns('.gitkeep', '*.lock', '*.sock'))
        (stage / 'vault/README.md').unlink(missing_ok=True)
        if (source / 'workspaces').exists():
            shutil.copytree(source / 'workspaces', stage / 'workspaces', symlinks=True)
        # Rebase host symlinks that referred to files inside the copied installation.
        for directory, dirs, files in os.walk(stage, followlinks=False):
            for filename in dirs + files:
                path = Path(directory) / filename
                if path.is_symlink():
                    target = Path(os.readlink(path))
                    if target.is_absolute() and target.is_relative_to(source):
                        path.unlink(); path.symlink_to(app.ROOT / target.relative_to(source))
        # Keep keys dedicated to each Git profile; never mount or copy the whole host ~/.ssh.
        for profile in (stage / 'vault/gh').glob('*'):
            gitfile = profile / '.gitconfig'
            if not gitfile.is_file():
                continue
            old = subprocess.run(['git', 'config', '--file', str(gitfile), '--get', 'core.sshCommand'],
                                 capture_output=True, text=True).stdout.strip()
            tokens = shlex.split(old) if old else []
            if '-i' in tokens:
                keypath = Path(tokens[tokens.index('-i') + 1]).expanduser()
                image_ssh = Path('/home/vscode/.ssh')
                if keypath.is_relative_to(image_ssh):
                    keypath = Path.home() / '.ssh' / keypath.relative_to(image_ssh)
                if keypath.is_file():
                    dest = stage / 'vault/ssh' / profile.name / 'id_ed25519'
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(keypath, dest); dest.chmod(0o600)
                    if Path(str(keypath) + '.pub').is_file():
                        shutil.copyfile(Path(str(keypath) + '.pub'), Path(str(dest) + '.pub'))
            subprocess.run(['git', 'config', '--file', str(gitfile), '--unset-all', 'core.sshCommand'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            key = '/vault/ssh/' + profile.name + '/id_ed25519'
            app.execute(['git', 'config', '--file', gitfile, 'core.sshCommand',
                         'ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -i ' + shlex.quote(key)])
            for host in ('github.com', 'gist.github.com'):
                field = 'credential.https://' + host + '.helper'
                subprocess.run(['git', 'config', '--file', str(gitfile), '--unset-all', field],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for value in ('', '!gh auth git-credential'):
                    app.execute(['git', 'config', '--file', gitfile, '--add', field, value])
        home_links = {}
        for dest, src in {'.config/n8n-agent': 'shared/n8n-agent/config', '.n8n-agent': 'shared/n8n-agent/home'}.items():
            if (stage / 'vault' / src).is_dir():
                home_links[dest] = '/vault/' + src
        if home_links:
            app.atomic_json(stage / 'vault/shared/home-links.json', home_links)
        for child in (stage / 'vault').iterdir():
            shutil.move(str(child), app.ROOT / 'vault' / child.name)
        if (stage / 'workspaces').exists():
            for child in (stage / 'workspaces').iterdir():
                if child.name != 'README.md':
                    shutil.move(str(child), app.ROOT / 'workspaces' / child.name)
    app.setup(['--env', entries[0]['name'], '--no-build', '--no-commands'])
    for entry in entries:
        env = entry['name']
        if env not in app.env_names():
            app.new_env(env, profiles=entry['profiles'])
        cfg = app.env_config(env)
        cfg['profiles'] = entry['profiles']
        cfg['mounts'] = entry['mounts']
        if str(Path.home()) != '/home/vscode' and re.fullmatch(r'/home/[A-Za-z0-9_-]+', str(Path.home())):
            cfg['compat_home'] = str(Path.home())
        app.atomic_json(app.ROOT / 'envs' / env / 'config.json', cfg)
    common = app.settings(); common['default_env'] = chosen
    app.atomic_json(app.ROOT / '.dev-envs/settings.json', common)
    app.atomic_json(app.ROOT / '.dev-envs/migration.json', plan)
    if not opts.no_commands:
        app.install_commands()
    if opts.start:
        app.build()
        for env in app.env_names():
            app.up(env)
    print('Cópia concluída. Origem, containers antigos e volumes antigos preservados.')
    print('Pastas externas continuam compartilhadas; dados Docker aninhados não foram copiados.')
    print('Evite usar a mesma conta simultaneamente nas duas instalações: provedores podem rotacionar tokens.')
