"""Offline regression tests. No daemon, credentials or real user files required."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('dev_envs', SOURCE / 'lib/dev_envs.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'repo with spaces $literal'
        self.root.mkdir()
        self.root_patch = patch.object(app, 'ROOT', self.root)
        self.root_patch.start()
        self.ports_patch = patch.object(app, 'port_available', return_value=True)
        self.ports_patch.start()
        app.atomic_json(self.root / '.dev-envs/settings.json',
                        {'namespace': 'unit-test', 'image': 'unit-test:latest', 'version': 1})
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()

    def tearDown(self):
        self.output.__exit__(None, None, None)
        self.ports_patch.stop()
        self.root_patch.stop()
        self.temp.cleanup()

    def new(self, env='pessoal', **kwargs):
        app.new_env(env, **kwargs)

    def test_arbitrary_profiles_and_inheritance(self):
        self.new('cliente-a', profiles={'codex': 'pesquisa'})
        self.new('cliente-b', base='cliente-a')
        self.assertEqual(app.active_profiles('cliente-b')['codex'], 'pesquisa')
        self.assertEqual(app.active_profiles('cliente-b')['gh'], 'cliente-a')
        self.assertTrue((self.root / 'vault/agy/cliente-a/.gemini').is_dir())

    def test_legacy_google_association_is_read_as_agy_without_mutating_config(self):
        self.new()
        path = self.root / 'envs/pessoal/config.json'
        config = json.loads(path.read_text())
        config['profiles']['gemini'] = config['profiles'].pop('agy')
        app.atomic_json(path, config)
        (self.root / 'vault/_state/pessoal.env').write_text('GEMINI_PROFILE=old-profile\n')
        self.assertEqual(app.active_profiles('pessoal')['agy'], 'old-profile')
        self.assertIn('gemini', json.loads(path.read_text())['profiles'])

    def test_state_overrides_configuration_without_execution(self):
        self.new()
        state = self.root / 'vault/_state/pessoal.env'
        state.write_text('CODEX_PROFILE=pesquisa\n')
        self.assertEqual(app.active_profiles('pessoal')['codex'], 'pesquisa')
        state.write_text('CODEX_PROFILE=$(touch /tmp/never-run-dev-envs)\n')
        with self.assertRaises(ValueError): app.active_profiles('pessoal')

    def test_reject_path_traversal_and_shell_names(self):
        for bad in ('../outside', '.', '-bad', 'a/b', 'name;true', 'UPPER', '', '_template', 'all'):
            with self.subTest(bad=bad), self.assertRaises(ValueError): app.name(bad)

    def test_allocation_checks_all_configurations_after_removal(self):
        self.new('one'); self.new('two'); self.new('three')
        shutil.rmtree(self.root / 'envs/two')
        self.new('four')
        configs = [app.env_config(e) for e in app.env_names()]
        ports = [c['web_port'] for c in configs] + [c['port_start'] for c in configs]
        self.assertEqual(len(ports), len(set(ports)))

    def test_explicit_port_overlap_fails_before_creation(self):
        self.new()
        with self.assertRaises(ValueError): self.new('other', port_start=3101)
        self.assertFalse((self.root / 'envs/other').exists())

    def test_automatic_compose_network_and_loopback_ports(self):
        self.new()
        model = app.compose_model('pessoal')
        self.assertNotIn('networks', model)
        self.assertEqual(model['services']['dev']['network_mode'], 'service:docker')
        self.assertFalse(model['services']['dev'].get('privileged', False))
        self.assertTrue(model['services']['docker']['privileged'])
        self.assertTrue(all(p['host_ip'] == '127.0.0.1' for p in model['services']['docker']['ports']))
        sources = [v.get('source', '') for v in model['services']['dev']['volumes']]
        self.assertNotIn('/var/run/docker.sock', sources)
        self.assertFalse(any('.ssh' in s for s in sources))

    def test_host_identity_is_quoted_by_git(self):
        self.new()
        app.identity('pessoal', 'Pessoa "Com Aspas"', 'dev@example.com')
        file = self.root / 'vault/gh/pessoal/.gitconfig'
        value = subprocess.check_output(['git', 'config', '--file', str(file), 'user.name'], text=True).strip()
        self.assertEqual(value, 'Pessoa "Com Aspas"')
        self.assertNotIn('safe', file.read_text())

    def test_mounts_match_client_and_daemon_with_spaces(self):
        self.new()
        external = Path(self.temp.name) / 'folder with spaces'; external.mkdir()
        app.mount('pessoal', str(external), 'projeto')
        model = app.compose_model('pessoal')
        for service in model['services'].values():
            volume = next(v for v in service['volumes'] if v['target'] == '/ext/projeto')
            self.assertEqual(volume['source'], str(external))
        app.unmount('pessoal', 'projeto')
        self.assertTrue(external.exists())
        self.assertFalse(app.env_config('pessoal')['mounts'])

    def test_path_resolution_is_exact_and_creates_only_workspace_projects(self):
        self.new()
        external = Path(self.temp.name) / 'external'; (external / 'a/b').mkdir(parents=True)
        app.mount('pessoal', str(external), 'external')
        self.assertEqual(app.resolve_path('pessoal', str(external / 'a/b')), '/ext/external/a/b')
        self.assertEqual(app.resolve_path('pessoal', 'new project'), '/workspace/new project')
        with self.assertRaises(ValueError): app.resolve_path('pessoal', str(external.parent))
        with self.assertRaises(ValueError): app.resolve_path('pessoal', '/workspace/../outside')

    def test_commands_keep_literal_arguments(self):
        self.new()
        args = ['printf', '%s', '$(not-a-command) with spaces']
        with patch.object(app, 'ensure_running'), patch.object(app, 'execute') as run:
            app.exec_container('pessoal', args)
        self.assertEqual(run.call_args.args[0][-3:], args)

    def test_host_context_clears_provider_and_ssh_overrides(self):
        self.new()
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'sentinel', 'GH_TOKEN': 'sentinel'}):
            with patch.object(app, 'execute') as run:
                app.host_command('pessoal', ['program', 'literal arg'])
        env = run.call_args.kwargs['env']
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('GH_TOKEN', env)
        self.assertEqual(env['CODEX_HOME'], str(self.root / 'vault/codex/pessoal'))

    def test_status_does_not_create_or_change_files(self):
        self.new()
        before = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        with patch.object(app, 'running', return_value=False): app.status(True)
        after = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        self.assertEqual(before, after)

    def test_setup_is_idempotent_and_does_not_overwrite_customizations(self):
        self.new()
        cfg = app.env_config('pessoal'); cfg['profiles']['codex'] = 'custom'
        app.atomic_json(self.root / 'envs/pessoal/config.json', cfg)
        app.setup(['--env', 'pessoal', '--no-build', '--no-commands'])
        self.assertEqual(app.env_config('pessoal')['profiles']['codex'], 'custom')

    def test_setup_without_environment_has_actionable_error(self):
        with patch('sys.stdin.isatty', return_value=False), self.assertRaises(ValueError):
            app.setup(['--no-build', '--no-commands'])

    def test_commands_support_spaces_are_automatic_and_preserve_shell(self):
        self.new()
        home = Path(self.temp.name) / 'home'; home.mkdir()
        old = '# Keep my existing setup\n# >>> dev-ctl multi-cli environments >>>\nalias dev-pessoal="old-command"\n# <<< dev-ctl multi-cli environments <<<\n'
        (home / '.bashrc').write_text(old)
        shutil.copytree(SOURCE / 'bin', self.root / 'bin')
        shutil.copytree(SOURCE / 'lib', self.root / 'lib', ignore=shutil.ignore_patterns('__pycache__'))
        with patch.object(Path, 'home', return_value=home):
            app.install_commands(); app.install_commands()
            self.new('cliente')
        data = (home / '.bashrc').read_text()
        self.assertEqual(data.count('# >>> dev-envs >>>'), 1)
        self.assertNotIn('old-command', data)
        self.assertIn('# Keep my existing setup', data)
        result = subprocess.check_output(['bash', '-c', 'source "$1"; dev-ctl status --json', '_', str(home / '.bashrc')], text=True)
        self.assertEqual(json.loads(result)['root'], str(self.root))
        self.assertEqual((home / '.bashrc.dev-envs.bak').read_text(), old)
        for command in ('dev-ctl', 'code-pessoal', 'dev-pessoal', 'cli-status', 'cli-run', 'switch-cli', 'code-cliente'):
            self.assertTrue((home / '.local/bin' / command).is_symlink(), command)

    def test_installer_refuses_unmanaged_program_before_modifying_anything(self):
        self.new()
        home = Path(self.temp.name) / 'home'; (home / '.local/bin').mkdir(parents=True)
        file = home / '.local/bin/dev-ctl'; file.write_text('My own program')
        with patch.object(Path, 'home', return_value=home), self.assertRaises(ValueError):
            app.install_commands()
        self.assertEqual(file.read_text(), 'My own program')
        self.assertFalse((home / '.bashrc').exists())

    def test_host_cli_wrappers_use_default_env_and_allow_override(self):
        self.new('one'); self.new('two')
        with patch.object(app, 'exec_container') as run:
            app.command_dispatch('cli-status', ['--env', 'two'])
        self.assertEqual(run.call_args.args, ('two', ['cli-status']))
        with patch.object(app, 'exec_container') as run:
            app.command_dispatch('cli-run', ['codex', 'one', 'printf', '%s', 'literal arg'])
        self.assertEqual(run.call_args.args, ('one', ['cli-run', 'codex', 'one', 'printf', '%s', 'literal arg']))

    def test_codex_login_preserves_local_callback_and_supports_remote_code(self):
        with patch.object(app, 'docker_ready'), patch.object(app, 'execute') as run, \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            app.main(['login', 'codex', 'pessoal'])
            command = run.call_args.args[0]
            self.assertEqual(command[command.index('--network') + 1], 'host')
            self.assertIn('HOST_NETWORK_LOGIN=true', command)
            self.assertIn('-t', command)
            self.assertEqual(command[-3:], ['unit-test:latest', 'codex', 'pessoal'])
            app.main(['login', 'codex', 'pessoal', '--device-auth'])
            command = run.call_args.args[0]
            self.assertEqual(command[command.index('--network') + 1], 'bridge')
            self.assertIn('HOST_NETWORK_LOGIN=false', command)
            self.assertIn('-t', command)
            self.assertEqual(command[-4:], ['unit-test:latest', 'codex', 'pessoal', '--device-auth'])
            self.assertEqual(command[command.index('--entrypoint') + 1], '/usr/local/bin/cli-login')
            self.assertTrue(any('dst=/usr/local/bin/cli-login,readonly' in arg for arg in command))

    def test_login_secret_modes_keep_stdin_open_without_allocating_tty(self):
        cases = [('codex', '--with-api-key'), ('codex', '--with-access-token'), ('gh', '--with-token')]
        with patch.object(app, 'docker_ready'), patch.object(app, 'execute') as run, \
                patch('sys.stdin.isatty', return_value=False), patch('sys.stdout.isatty', return_value=True):
            for cli, mode in cases:
                with self.subTest(cli=cli, mode=mode):
                    app.main(['login', cli, 'pessoal', mode])
                    command = run.call_args.args[0]
                    self.assertIn('-i', command)
                    self.assertNotIn('-t', command)
                    self.assertIn('HOST_NETWORK_LOGIN=false', command)
                    self.assertEqual(command[-1], mode)
                    self.assertEqual(run.call_args.kwargs, {})

    def test_login_wrapper_forwards_options_and_uses_active_profile(self):
        self.new('one'); self.new('two', profiles={'codex': 'pesquisa'})
        app.main(['default-env', 'one'])
        with patch.object(app, 'docker_ready'), patch.object(app, 'execute') as run:
            app.command_dispatch('cli-login', ['codex', '--device-auth'])
            self.assertEqual(run.call_args.args[0][-3:], ['codex', 'one', '--device-auth'])
            app.command_dispatch('cli-login', ['--env', 'two', 'codex', '--code'])
            self.assertEqual(run.call_args.args[0][-3:], ['codex', 'pesquisa', '--device-auth'])
            app.command_dispatch('cli-login', ['codex', 'explicit', '--device-auth'])
            self.assertEqual(run.call_args.args[0][-3:], ['codex', 'explicit', '--device-auth'])

    def test_login_forwards_provider_specific_options(self):
        with patch.object(app, 'docker_ready'), patch.object(app, 'execute') as run:
            app.main(['login', 'claude', 'pessoal', '--console', '--sso', '--email', 'dev@example.com'])
            self.assertEqual(run.call_args.args[0][-6:],
                             ['claude', 'pessoal', '--console', '--sso', '--email', 'dev@example.com'])
            self.assertIn('HOST_NETWORK_LOGIN=false', run.call_args.args[0])
            app.main(['login', 'github', 'pessoal', '--git-protocol', 'ssh',
                      '--hostname', 'github.example.com', '--scopes', 'repo,read:org', '--web'])
            self.assertEqual(run.call_args.args[0][-9:],
                             ['gh', 'pessoal', '--git-protocol', 'ssh', '--hostname',
                              'github.example.com', '--scopes', 'repo,read:org', '--web'])
            app.main(['login', 'agy', 'pessoal'])
            self.assertEqual(run.call_args.args[0][-2:], ['agy', 'pessoal'])
            self.assertIn('HOST_NETWORK_LOGIN=false', run.call_args.args[0])

    def test_login_rejects_invalid_options_before_accessing_docker_or_profiles(self):
        cases = [
            ['login', 'codex', 'pessoal', '--invalid'],
            ['login', 'codex', 'pessoal', '--device-auth', '--with-api-key'],
            ['login', 'claude', 'pessoal', '--device-auth'],
            ['login', 'gh', 'pessoal', '--git-protocol', 'ftp'],
            ['login', 'gh', 'pessoal', '--with-token', '--scopes', 'repo'],
            ['login', 'agy', 'pessoal', '--device-auth'],
            ['login', 'codex'],
        ]
        with patch.object(app, 'docker_ready') as ready:
            for args in cases:
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as errors:
                    with self.assertRaises(SystemExit) as result:
                        app.main(args)
                    self.assertEqual(result.exception.code, 2)
                    self.assertIn('usage: dev-ctl login', errors.getvalue())
                    self.assertNotIn('Ambiente não encontrado', errors.getvalue())
            with contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
                app.command_dispatch('cli-login', ['codex', '--invalid'])
            self.assertIn('usage: cli-login', errors.getvalue())
            ready.assert_not_called()
        self.assertFalse((self.root / 'vault').exists())

    def test_login_help_and_explicit_wrapper_profile_do_not_require_environment(self):
        with patch.object(app, 'docker_ready') as ready:
            with self.assertRaises(SystemExit) as result:
                app.command_dispatch('cli-login', ['codex', '--help'])
            self.assertEqual(result.exception.code, 0)
            ready.assert_not_called()
        with patch.object(app, 'docker_ready'), patch.object(app, 'execute') as run:
            app.command_dispatch('cli-login', ['codex', 'pessoal', '--device-auth'])
        self.assertEqual(run.call_args.args[0][-3:], ['codex', 'pessoal', '--device-auth'])

    def test_login_secret_modes_reject_tty_stdin(self):
        with patch.object(app, 'docker_ready') as ready, patch('sys.stdin.isatty', return_value=True), \
                contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
            app.main(['login', 'codex', 'pessoal', '--with-api-key'])
        ready.assert_not_called()
        self.assertIn('stdin', errors.getvalue())

    def test_gitignore_covers_arbitrary_profiles_and_encrypted_backups(self):
        shutil.copyfile(SOURCE / '.gitignore', self.root / '.gitignore')
        subprocess.run(['git', 'init', '--quiet', '--template=', str(self.root)], check=True)
        ignored = ['vault/codex/any-new-account/auth.json', 'vault/ssh/new/id_ed25519',
                   'envs/arbitrary/config.json', 'workspaces/arbitrary/project/.env',
                   'backups/private.age', '.dev-envs/settings.json', 'config.local.json']
        for path in ignored:
            result = subprocess.run(['git', '-C', str(self.root), 'check-ignore', '--quiet', path])
            self.assertEqual(result.returncode, 0, path)
        for path in ('vault/README.md', 'envs/_template/config.example.json', 'config.example.json'):
            result = subprocess.run(['git', '-C', str(self.root), 'check-ignore', '--quiet', path])
            self.assertEqual(result.returncode, 1, path)

    def test_public_export_never_includes_runtime_or_git(self):
        self.new()
        (self.root / 'README.md').write_text('Public content')
        (self.root / 'vault/codex/pessoal/auth.json').write_text('PRIVATE_SENTINEL')
        (self.root / 'backups/private.enc').write_text('PRIVATE_SENTINEL')
        (self.root / 'workspaces/pessoal/project.txt').write_text('PRIVATE_SENTINEL')
        (self.root / '.git').mkdir(); (self.root / '.git/config').write_text('PRIVATE_SENTINEL')
        (self.root / 'envs/_template').mkdir(); (self.root / 'envs/_template/config.example.json').write_text('{}')
        output = self.root / 'backups/public.tar.gz'
        app.archive(output, public=True)
        with tarfile.open(output) as tar:
            self.assertIn('dev-envs/README.md', tar.getnames())
            self.assertIn('dev-envs/envs/_template/config.example.json', tar.getnames())
            self.assertNotIn('PRIVATE_SENTINEL', ''.join(tar.extractfile(m).read().decode() for m in tar))
            self.assertFalse(any('/.git/' in p for p in tar.getnames()))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_private_backup_round_trip_and_refuse_overwrite(self):
        self.new()
        (self.root / 'vault/codex/pessoal/auth.json').write_text('PRIVATE_SENTINEL')
        (self.root / 'envs/README.md').write_text('Public documentation')
        (self.root / 'vault/README.md').write_text('Public documentation')
        output = Path(self.temp.name) / 'private.tar.gz'; app.archive(output)
        with self.assertRaises(ValueError): app.restore(output)
        other = Path(self.temp.name) / 'fresh'; other.mkdir()
        (other / 'envs').mkdir()
        (other / 'envs/README.md').write_text('Public documentation')
        (other / 'vault').mkdir()
        (other / 'vault/README.md').write_text('Public documentation')
        with patch.object(app, 'ROOT', other):
            app.restore(output)
            self.assertEqual((other / 'vault/codex/pessoal/auth.json').read_text(), 'PRIVATE_SENTINEL')
            self.assertEqual(app.env_names(), ['pessoal'])

    def test_restore_rejects_traversal_and_symlinks_before_writing(self):
        for bad, kind in [('vault/../../outside', tarfile.REGTYPE), ('vault/link', tarfile.SYMTYPE)]:
            with self.subTest(bad=bad):
                output = Path(self.temp.name) / 'bad.tar.gz'
                with tarfile.open(output, 'w:gz') as tar:
                    member = tarfile.TarInfo(bad); member.type = kind
                    tar.addfile(member, io.BytesIO(b'') if kind == tarfile.REGTYPE else None)
                with self.assertRaises(ValueError): app.restore(output)
                self.assertFalse((Path(self.temp.name) / 'outside').exists())

    def test_ssh_alias_add_update_list_remove_and_rewrite(self):
        self.new('pessoal')
        self.new('trabalho')
        (self.root / 'vault/ssh/pessoal').mkdir(parents=True, exist_ok=True)
        (self.root / 'vault/ssh/pessoal/id_ed25519').write_text('PRIVATE-KEY')
        app.main(['ssh-alias', 'add', 'pessoal', 'github-pessoal'])
        app.main(['ssh-alias', 'add', 'pessoal', 'github-pessoal'])  # Idempotent
        app.main(['ssh-alias', 'add', 'pessoal', 'gitlab-custom', 'gitlab.com'])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            app.main(['ssh-alias', 'add', 'trabalho', 'github-trabalho', 'https://github.com/'])
        self.assertEqual(err.getvalue(), '')
        gitfile = self.root / 'vault/gh/pessoal/.gitconfig'
        self.assertEqual(app.git_ssh_aliases(gitfile), [
            ('git@github.com:', 'git@github-pessoal:'),
            ('ssh://git@github.com/', 'ssh://git@github-pessoal/'),
            ('git@gitlab.com:', 'git@gitlab-custom:'),
            ('ssh://git@gitlab.com/', 'ssh://git@gitlab-custom/'),
        ])
        # Updating an existing alias to a new target replaces the old mapping cleanly.
        app.main(['ssh-alias', 'add', 'pessoal', 'github-pessoal', 'git@git.example.com:'])
        self.assertEqual(app.git_ssh_aliases(gitfile), [
            ('ssh://git@github.com/', 'ssh://git@github-pessoal/'),
            ('git@gitlab.com:', 'git@gitlab-custom:'),
            ('ssh://git@gitlab.com/', 'ssh://git@gitlab-custom/'),
            ('git@git.example.com:', 'git@github-pessoal:'),
        ])
        # Verify real Git URL rewriting under GIT_CONFIG_GLOBAL without network.
        app.main(['ssh-alias', 'add', 'pessoal', 'github-pessoal'])
        log = Path(self.temp.name) / 'ssh-args.log'
        stub = Path(self.temp.name) / 'ssh-stub.sh'
        stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "{log}"\nexit 1\n')
        stub.chmod(0o755)
        env = dict(os.environ, GIT_CONFIG_GLOBAL=str(gitfile), GIT_SSH_COMMAND=str(stub))
        subprocess.run(['git', 'ls-remote', 'git@github-pessoal:org/repo.git'], env=env, capture_output=True)
        self.assertIn('git@github.com', log.read_text())

        # List and remove work without modifying unrelated entries.
        listed = io.StringIO()
        with contextlib.redirect_stdout(listed):
            app.main(['ssh-alias', 'list', 'pessoal'])
        self.assertIn('pessoal: git@github-pessoal: -> git@github.com:', listed.getvalue())
        app.main(['ssh-alias', 'remove', 'pessoal', 'github-pessoal'])
        self.assertEqual(app.git_ssh_aliases(gitfile), [
            ('git@gitlab.com:', 'git@gitlab-custom:'),
            ('ssh://git@gitlab.com/', 'ssh://git@gitlab-custom/'),
        ])

    def test_ssh_alias_validation_warning_and_list_no_side_effects(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            app.main(['ssh-alias', 'add', 'novo', 'github-novo'])
        self.assertIn('dev-ctl ssh-key novo', err.getvalue())
        for bad in (['add', 'novo', '-bad'], ['add', 'novo', 'bad space'],
                    ['add', 'novo', 'github.com'], ['add', 'novo', 'git@a:b'],
                    ['remove', 'novo', 'inexistente'], ['list', 'ausente']):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app.main(['ssh-alias', *bad])
        self.assertFalse((self.root / 'vault/gh/ausente').exists())

    def test_dind_daemon_config_defaults_custom_and_disabled(self):
        self.new('pessoal')
        model = app.compose_model('pessoal')
        daemon = model['services']['docker']
        self.assertEqual(daemon['environment']['DOCKER_HOST'], app.DIND_SOCKET)
        self.assertIn('entrypoint', daemon)
        gc = json.loads(daemon['environment']['DEV_DIND_DAEMON_CONFIG'])['builder']['gc']
        self.assertTrue(gc['enabled'])
        self.assertEqual(gc['defaultKeepStorage'], '10GB')
        self.assertEqual(gc['policy'], [
            {'keepStorage': '5GB', 'filter': ['unused-for=168h']},
            {'keepStorage': '10GB', 'all': True},
        ])
        with patch.object(app, 'execute'):
            app.compose('pessoal', 'config')
        generated = (self.root / 'envs/pessoal/compose.generated.json').read_text()
        entry_cmd = json.loads(generated)['services']['docker']['entrypoint'][2]
        self.assertIn('$$DEV_DIND_DAEMON_CONFIG', entry_cmd)
        self.assertIn('"$$@"', entry_cmd)

        cfg = app.env_config('pessoal')
        cfg['docker_build_cache_limit'] = '5gb'
        app.atomic_json(self.root / 'envs/pessoal/config.json', cfg)
        custom_gc = json.loads(app.compose_model('pessoal')['services']['docker']['environment']['DEV_DIND_DAEMON_CONFIG'])['builder']['gc']
        self.assertEqual(custom_gc['defaultKeepStorage'], '5GB')
        self.assertEqual(custom_gc['policy'][0]['keepStorage'], '2500MB')

        for disabled in ('off', False):
            cfg['docker_build_cache_limit'] = disabled
            app.atomic_json(self.root / 'envs/pessoal/config.json', cfg)
            d = app.compose_model('pessoal')['services']['docker']
            self.assertEqual(d['environment']['DOCKER_HOST'], app.DIND_SOCKET)
            self.assertNotIn('DEV_DIND_DAEMON_CONFIG', d['environment'])
            self.assertNotIn('entrypoint', d)

        for bad in ('10XB', '-5GB', True, 123):
            cfg['docker_build_cache_limit'] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app.validate_env(cfg)

    def test_ensure_dirs_creates_shared_cache_and_backup_excludes_it(self):
        self.new('pessoal')
        app.ensure_dirs()
        for sub in ('uv', 'pip', 'npm'):
            self.assertTrue((self.root / 'vault/shared/cache' / sub).is_dir())
        (self.root / 'vault/shared/cache/uv/wheel.whl').write_text('CACHE_SENTINEL')
        (self.root / 'vault/_local/pessoal/cargo/bin').mkdir(parents=True)
        (self.root / 'vault/_local/pessoal/cargo/bin/tool').write_text('LOCAL_SENTINEL')
        (self.root / 'vault/codex/pessoal/auth.json').write_text('AUTH_OK')
        output = Path(self.temp.name) / 'backup.tar.gz'
        app.archive(output)
        with tarfile.open(output) as tar:
            names = tar.getnames()
            self.assertIn('vault/codex/pessoal/auth.json', names)
            self.assertFalse(any('shared/cache' in n or '_local/' in n for n in names))

    def test_disk_reports_sizes_without_side_effects(self):
        self.new('pessoal')
        (self.root / 'workspaces/pessoal/data.bin').write_bytes(b'x' * 4096)
        before = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        df_json = '\n'.join([
            json.dumps({'Type': 'Images', 'TotalCount': '2', 'Active': '0', 'Size': '1.2GB', 'Reclaimable': '1.2GB'}),
            json.dumps({'Type': 'Build Cache', 'TotalCount': '5', 'Active': '0', 'Size': '4.5GB', 'Reclaimable': '4.5GB'}),
        ])
        def fake_capture(cmd):
            if cmd[:3] == ['docker', 'volume', 'ls']:
                return 0, 'vol1\nvol2', ''
            if 'system' in cmd and 'df' in cmd:
                return 0, df_json, ''
            if 'ps' in cmd:
                return 0, 'stuck_build', ''
            if 'image' in cmd:
                return 0, 'sha256:abc', ''
            return 0, '', ''
        buf = io.StringIO()
        with patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=fake_capture), \
             contextlib.redirect_stdout(buf):
            app.main(['disk', 'pessoal', '--json'])
        after = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        self.assertEqual(before, after)
        report = json.loads(buf.getvalue())
        self.assertEqual(report['host_docker']['dangling_volumes'], 2)
        self.assertEqual(report['environments'][0]['dind']['stopped_containers'], ['stuck_build'])
        self.assertEqual(report['environments'][0]['dind']['dangling_images'], 1)
        self.assertGreaterEqual(report['environments'][0]['workspace_bytes'], 4096)

    def test_dir_size_uses_du_and_falls_back_on_error_or_missing(self):
        target = self.root / 'vault/dir-size-sample'
        target.mkdir(parents=True)
        main_file = target / 'data.bin'
        main_file.write_bytes(b'x' * 8192)
        os.link(main_file, target / 'hardlink.bin')

        external = Path(self.temp.name) / 'external-large.bin'
        external.write_bytes(b'y' * 65536)
        (target / 'sym-file').symlink_to(external)
        (target / 'broken-sym').symlink_to(target / 'does-not-exist')
        sym_dir = self.root / 'vault/sym-dir'
        sym_dir.symlink_to(target)

        self.assertEqual(app.dir_size(self.root / 'vault/missing'), 0)
        self.assertEqual(app.dir_size(sym_dir), 0)
        self.assertEqual(app.dir_size(target / 'broken-sym'), 0)

        real_run = subprocess.run
        recorded = []

        def spy_run(cmd, *args, **kwargs):
            recorded.append(list(cmd))
            return real_run(cmd, *args, **kwargs)

        with patch.object(app.sys, 'platform', 'linux'), \
             patch.object(app.subprocess, 'run', side_effect=spy_run):
            du_bytes = app.dir_size(target)
        self.assertTrue(any(len(c) >= 5 and c[1:4] == ['-B1', '-s', '--'] and c[4] == str(target) for c in recorded))
        self.assertGreaterEqual(du_bytes, 8192)
        self.assertLess(du_bytes, 65536)

        with patch.object(app.sys, 'platform', 'linux'), \
             patch.object(app.shutil, 'which', return_value='/usr/bin/du'), \
             patch.object(app.subprocess, 'run',
                          return_value=subprocess.CompletedProcess(['du'], 1, '', 'Permission denied')):
            fallback_rc = app.dir_size(target)
        self.assertEqual(fallback_rc, 8192)

        with patch.object(app.sys, 'platform', 'linux'), \
             patch.object(app.shutil, 'which', return_value=None):
            fallback_none = app.dir_size(target)
        self.assertEqual(fallback_none, 8192)

        with patch.object(app.sys, 'platform', 'linux'), \
             patch.object(app.shutil, 'which', return_value='/usr/bin/du'), \
             patch.object(app.subprocess, 'run', side_effect=OSError('du failed')):
            fallback_err = app.dir_size(target)
        self.assertEqual(fallback_err, 8192)

    def test_dind_and_host_docker_dangling_volume_classification(self):
        self.new('pessoal')
        anon_a = 'a' * 64
        anon_b = '0123456789abcdef' * 4
        anon_c = 'f' * 64
        host_vols = '\n'.join([anon_a, anon_b, 'named-vol', 'b' * 63, 'A' * 64])
        dind_vols = '\n'.join([anon_c, 'pgdata', 'build-cache'])

        def fake_capture(cmd):
            if cmd[:4] == ['docker', 'volume', 'ls', '-q']:
                return 0, host_vols, ''
            if cmd[:2] == ['docker', 'exec'] and 'volume' in cmd:
                return 0, dind_vols, ''
            if cmd[:2] == ['docker', 'exec'] and 'system' in cmd:
                return 0, '', ''
            return 0, '', ''

        with patch.object(app, 'capture_optional', side_effect=fake_capture):
            host_rep = app.host_docker_report(deep=False)
        self.assertIs(type(host_rep['dangling_volumes']), int)
        self.assertEqual(host_rep['dangling_volumes'], 5)
        self.assertEqual(host_rep['anonymous_dangling_volumes'], 2)
        self.assertEqual(host_rep['named_dangling_volumes'], 3)

        with patch.object(app, 'capture_optional', return_value=(1, '', 'daemon down')):
            host_down = app.host_docker_report(deep=False)
        self.assertIsNone(host_down['dangling_volumes'])
        self.assertIsNone(host_down['anonymous_dangling_volumes'])
        self.assertIsNone(host_down['named_dangling_volumes'])

        with patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=fake_capture):
            dind_rep = app.dind_disk_report('pessoal')
        self.assertEqual(dind_rep['dangling_volumes'], 3)
        self.assertEqual(dind_rep['anonymous_dangling_volumes'], 1)
        self.assertEqual(dind_rep['named_dangling_volumes'], 2)

        with patch.object(app, 'container_is_running', return_value=False):
            dind_off = app.dind_disk_report('pessoal')
        self.assertFalse(dind_off['running'])
        self.assertEqual(dind_off['dangling_volumes'], 0)
        self.assertEqual(dind_off['anonymous_dangling_volumes'], 0)
        self.assertEqual(dind_off['named_dangling_volumes'], 0)

        human_buf = io.StringIO()
        with patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=fake_capture), \
             contextlib.redirect_stdout(human_buf):
            app.main(['disk', 'pessoal'])
        human_text = human_buf.getvalue()
        self.assertIn('Docker do host: 5 volume(s) sem vínculo (2 anônimo(s), 3 nomeado(s))', human_text)
        self.assertIn('Aviso DinD: 3 volume(s) sem vínculo (1 anônimo(s), 2 nomeado(s)).', human_text)

    def test_disk_deep_reports_container_tops_and_vault_breakdowns_without_side_effects(self):
        self.new('pessoal')
        vault_root = self.root / 'vault'
        (vault_root / 'shared/cache/uv').mkdir(parents=True, exist_ok=True)
        (vault_root / 'shared/cache/uv/wheel.whl').write_bytes(b'u' * 8192)
        (vault_root / 'shared/cache/npm/pkg.tgz').write_bytes(b'n' * 4096)
        (vault_root / 'shared/cache/ms-playwright').mkdir(parents=True, exist_ok=True)
        (vault_root / 'shared/cache/ms-playwright/browser.bin').write_bytes(b'p' * 16384)
        ext_cache = Path(self.temp.name) / 'ext-cache'
        ext_cache.mkdir()
        (ext_cache / 'big.bin').write_bytes(b'e' * 65536)
        (vault_root / 'shared/cache/symlink-cache').symlink_to(ext_cache)

        (vault_root / 'shared/vscode-extensions').mkdir(parents=True, exist_ok=True)
        (vault_root / 'shared/vscode-extensions/ext.vsix').write_bytes(b'x' * 65536)
        vsc_dir = vault_root / '_local/pessoal/vscode-server/bin'
        vsc_dir.mkdir(parents=True, exist_ok=True)
        (vsc_dir / 'server').write_bytes(b'v' * 12288)
        (vault_root / '_local/pessoal/vscode-server/extensions').symlink_to(
            vault_root / 'shared/vscode-extensions')

        (vault_root / 'claude/pessoal/projects').mkdir(parents=True, exist_ok=True)
        (vault_root / 'claude/pessoal/projects/session.jsonl').write_bytes(b'c' * 8192)
        (vault_root / 'codex/pessoal/packages').mkdir(parents=True, exist_ok=True)
        (vault_root / 'codex/pessoal/packages/tool.bin').write_bytes(b'd' * 8192)

        before = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        df_json = json.dumps({
            'Type': 'Images', 'TotalCount': '1', 'Active': '1', 'Size': '1.0GB', 'Reclaimable': '0B',
        })
        anon_vol = '0123456789abcdef' * 4
        top_tmp_out = '\n'.join([
            '1024\t/tmp',
            '500\t/tmp/pip-build',
            '400\t/tmp/archive.tar',
            '300\t/tmp/.hidden-dir',
            '200\t/tmp/with spaces',
            '100\t/tmp/fifth',
            '50\t/tmp/sixth',
            '0\t/tmp/symlink-zero',
        ])
        top_cache_out = '\n'.join([
            '1500\t/home/vscode/.cache',
            '800\t/home/vscode/.cache/ms-playwright',
            '300\t/home/vscode/.npm',
            '100\t/home/vscode/.cache/pip',
            '50\t/home/vscode/.pnpm-store',
            '20\t/home/vscode/.cache/uv',
            '10\t/home/vscode/.cache/extra',
        ])

        def fake_capture(cmd):
            if cmd[:4] == ['docker', 'volume', 'ls', '-q']:
                return 0, anon_vol, ''
            if cmd[:2] == ['docker', 'exec'] and 'volume' in cmd:
                return 0, f'{anon_vol}\nnamed_dind', ''
            if 'system' in cmd and 'df' in cmd:
                return 0, df_json, ''
            if cmd[:2] == ['docker', 'ps']:
                return 0, '256MB (virtual 2.4GB)', ''
            if cmd[:2] == ['docker', 'exec'] and 'du -skx /tmp "$HOME"' in cmd[-1]:
                return 0, '1024\t/tmp\n2048\t/home/vscode', ''
            if cmd[:2] == ['docker', 'exec'] and '/tmp' in cmd[-1]:
                return 0, top_tmp_out, ''
            if cmd[:2] == ['docker', 'exec'] and '.cache' in cmd[-1]:
                return 0, top_cache_out, ''
            return 0, '', ''

        json_buf = io.StringIO()
        human_buf = io.StringIO()
        with patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=fake_capture):
            with contextlib.redirect_stdout(json_buf):
                app.main(['disk', 'pessoal', '--deep', '--json'])
            with contextlib.redirect_stdout(human_buf):
                app.main(['disk', 'pessoal', '--deep'])

        after = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        self.assertEqual(before, after)

        report = json.loads(json_buf.getvalue())
        vault = report['vault']
        self.assertGreaterEqual(vault['shared_cache_breakdown']['uv'], 8192)
        self.assertGreaterEqual(vault['shared_cache_breakdown']['npm'], 4096)
        self.assertGreaterEqual(vault['shared_cache_breakdown']['ms-playwright'], 16384)
        self.assertNotIn('symlink-cache', vault['shared_cache_breakdown'])
        self.assertGreaterEqual(vault['vscode_server_bytes']['pessoal'], 12288)
        self.assertLess(vault['vscode_server_bytes']['pessoal'], 65536)
        self.assertGreaterEqual(vault['claude_projects_bytes']['pessoal'], 8192)
        self.assertGreaterEqual(vault['codex_packages_bytes']['pessoal'], 8192)

        clayers = report['environments'][0]['container_layers']
        self.assertEqual(clayers['docker_size'], '256MB (virtual 2.4GB)')
        self.assertEqual(clayers['paths_bytes'], {'/tmp': 1024 * 1024, '/home/vscode': 2048 * 1024})
        self.assertEqual(len(clayers['top_tmp']), 5)
        self.assertEqual(clayers['top_tmp'][0], {'path': '/tmp/pip-build', 'bytes': 500 * 1024})
        self.assertEqual(clayers['top_tmp'][3], {'path': '/tmp/with spaces', 'bytes': 200 * 1024})
        self.assertTrue(all(item['path'] not in ('/tmp', '/tmp/sixth', '/tmp/symlink-zero') for item in clayers['top_tmp']))
        self.assertEqual(len(clayers['top_cache']), 5)
        self.assertEqual(clayers['top_cache'][0], {'path': '/home/vscode/.cache/ms-playwright', 'bytes': 800 * 1024})
        self.assertTrue(all(item['path'] not in ('/home/vscode/.cache', '/home/vscode/.cache/extra') for item in clayers['top_cache']))

        human_out = human_buf.getvalue()
        self.assertIn('Shared cache:', human_out)
        self.assertIn('ms-playwright:', human_out)
        self.assertIn('VS Code Server (_local):', human_out)
        self.assertIn('Claude projects:', human_out)
        self.assertIn('Codex packages:', human_out)
        self.assertIn('Aviso DinD: 2 volume(s) sem vínculo (1 anônimo(s), 1 nomeado(s)).', human_out)
        self.assertIn('Top /tmp: /tmp/pip-build:', human_out)
        self.assertIn('Top caches HOME: /home/vscode/.cache/ms-playwright:', human_out)

    def test_container_deep_report_shell_queries_exclude_symlinks(self):
        self.new('pessoal')
        fake_root = Path(self.temp.name) / 'container-fs'
        fake_tmp = fake_root / 'tmp'
        fake_home = fake_root / 'home'
        fake_tmp.mkdir(parents=True)
        (fake_home / '.cache/pip').mkdir(parents=True)
        (fake_home / '.cache/pip/wheel.whl').write_bytes(b'w' * 16384)
        (fake_home / '.pnpm-store').mkdir(parents=True)
        (fake_home / '.pnpm-store/pkg.tgz').write_bytes(b'p' * 32768)
        ext_dir = fake_root / 'vault-npm'
        ext_dir.mkdir(parents=True)
        (ext_dir / 'huge.tgz').write_bytes(b'h' * 131072)
        (fake_home / '.npm').symlink_to(ext_dir)
        (fake_tmp / 'big.bin').write_bytes(b't' * 24576)
        (fake_tmp / '.dot').write_bytes(b'd' * 12288)
        (fake_tmp / 'sym').symlink_to(ext_dir)

        def local_sh(cmd):
            if cmd[:2] == ['docker', 'ps']:
                return 0, '12MB', ''
            if cmd[:2] == ['docker', 'exec']:
                script = cmd[-1].replace('/tmp', str(fake_tmp))
                res = subprocess.run(
                    ['sh', '-c', script],
                    env={'HOME': str(fake_home), 'PATH': os.environ.get('PATH', '/usr/bin:/bin')},
                    capture_output=True, text=True,
                )
                return res.returncode, res.stdout.strip(), res.stderr.strip()
            return 0, '', ''

        with patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=local_sh):
            deep = app.container_deep_report('pessoal')
        self.assertEqual(deep['docker_size'], '12MB')
        tmp_paths = [item['path'] for item in deep['top_tmp']]
        self.assertIn(str(fake_tmp / 'big.bin'), tmp_paths)
        self.assertIn(str(fake_tmp / '.dot'), tmp_paths)
        self.assertNotIn(str(fake_tmp), tmp_paths)
        self.assertNotIn(str(fake_tmp / 'sym'), tmp_paths)
        cache_paths = [item['path'] for item in deep['top_cache']]
        self.assertIn(str(fake_home / '.pnpm-store'), cache_paths)
        self.assertIn(str(fake_home / '.cache/pip'), cache_paths)
        self.assertNotIn(str(fake_home / '.npm'), cache_paths)
        self.assertNotIn(str(fake_home / '.cache'), cache_paths)

    def test_prune_defaults_dry_run_and_confirmation(self):
        self.new('pessoal')
        buf = io.StringIO()
        with patch.object(app, 'execute') as run, contextlib.redirect_stdout(buf):
            app.main(['prune', 'pessoal', '--dry-run'])
        run.assert_not_called()
        preview = buf.getvalue()
        self.assertIn('image prune -f', preview)
        self.assertNotIn('image prune -af', preview)
        self.assertIn('builder prune -af', preview)
        self.assertIn('uv cache prune', preview)

        calls = []
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', 'pessoal', '--keep-storage', '5gb'])
        self.assertTrue(any(c[-3:] == ['image', 'prune', '-f'] for c in calls))
        self.assertTrue(any(c[-5:] == ['builder', 'prune', '-af', '--reserved-space', '5GB'] for c in calls))
        self.assertFalse(any('container' in c and 'prune' in c for c in calls))

        for bad_flags in (['--all'], ['--stopped-containers'], ['--volumes']):
            with self.subTest(flags=bad_flags), patch('sys.stdin.isatty', return_value=False), \
                 self.assertRaises(ValueError):
                app.main(['prune', 'pessoal', *bad_flags])

        calls.clear()
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', 'pessoal', '--all', '--volumes', '--host', '--yes'])
        self.assertTrue(any('container' in c and 'prune' in c for c in calls))
        self.assertTrue(any(c[-3:] == ['image', 'prune', '-af'] and '-H' in c for c in calls))
        self.assertTrue(any(c[-3:] == ['volume', 'prune', '-f'] and '-H' in c for c in calls))
        self.assertIn(['docker', 'image', 'prune', '-af'], calls)
        self.assertIn(['docker', 'volume', 'prune', '-f'], calls)

        host_only = io.StringIO()
        with contextlib.redirect_stdout(host_only):
            app.main(['prune', '--host', '--dry-run'])
        self.assertNotIn('pessoal DinD', host_only.getvalue())
        self.assertIn('host Docker imagens', host_only.getvalue())

    def test_ensure_dirs_includes_pnpm_and_playwright_without_heavy_subdirs(self):
        self.new('pessoal')
        app.ensure_dirs()
        for sub in ('uv', 'pip', 'npm', 'pnpm', 'ms-playwright'):
            self.assertTrue((self.root / 'vault/shared/cache' / sub).is_dir(), sub)
        self.assertFalse((self.root / 'vault/shared/cache/mise').exists())
        self.assertFalse((self.root / 'vault/shared/cache/go').exists())

    def test_prune_tmp_flag_dry_run_execution_and_validation(self):
        self.new('pessoal')
        buf = io.StringIO()
        with patch.object(app, 'execute') as run, contextlib.redirect_stdout(buf):
            app.main(['prune', '--tmp', '--dry-run'])
        run.assert_not_called()
        preview = buf.getvalue()
        self.assertIn('dev-tmp-clean --max-age-hours 48', preview)
        self.assertNotIn('image prune', preview)
        self.assertNotIn('uv cache', preview)

        calls = []
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', 'pessoal', '--tmp', '--tmp-max-age', '24h'])
        self.assertEqual(calls, [['docker', 'exec', 'unit-test-pessoal', 'dev-tmp-clean', '--max-age-hours', '24']])

        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=False), \
             patch.object(app, 'execute') as run:
            app.main(['prune', 'pessoal', '--tmp'])
        run.assert_not_called()

        for bad in ('-5', 'abc', '10d', ''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app.main(['prune', 'pessoal', '--tmp', '--tmp-max-age', bad])

    def test_prune_caches_cleans_pnpm_legacy_dirs_and_agy_old(self):
        self.new('pessoal')
        bin_dir = self.root / 'vault/shared/bin'
        bin_dir.mkdir(parents=True, exist_ok=True)
        agy_bin = bin_dir / 'agy'
        agy_bin.write_text('#!/bin/sh\n')
        agy_old_1 = bin_dir / 'agy.1234.old'
        agy_old_1.write_text('old1')
        agy_old_2 = bin_dir / 'agy.5678.old'
        agy_old_2.write_text('old2')
        agy_link_old = bin_dir / 'agy.9999.old'
        agy_link_old.symlink_to(agy_bin)

        buf = io.StringIO()
        with patch.object(app, 'execute') as run, contextlib.redirect_stdout(buf):
            app.main(['prune', 'pessoal', '--caches', '--dry-run'])
        run.assert_not_called()
        preview = buf.getvalue()
        self.assertIn('pnpm store prune --store-dir /vault/shared/cache/pnpm', preview)
        self.assertIn('$HOME/.npm/_cacache', preview)
        self.assertIn('$HOME/.pnpm-store', preview)
        self.assertIn('agy.1234.old', preview)
        self.assertTrue(agy_old_1.exists())
        self.assertTrue(agy_old_2.exists())

        calls = []
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', 'pessoal', '--caches'])
        self.assertEqual(len(calls), 1)
        script = calls[0][-1]
        self.assertIn('pnpm store prune --store-dir /vault/shared/cache/pnpm || true', script)
        self.assertIn('[ ! -L "$HOME/.npm/_cacache" ]', script)
        self.assertIn('[ ! -L "$HOME/.pnpm-store" ]', script)
        self.assertFalse(agy_old_1.exists())
        self.assertFalse(agy_old_2.exists())
        self.assertTrue(agy_bin.exists())
        self.assertTrue(agy_link_old.is_symlink())

    def test_prune_anonymous_volumes_safety_dry_run_and_host(self):
        self.new('pessoal')
        anon_dind_1 = 'a' * 64
        anon_dind_2 = '0123456789abcdef' * 4
        anon_host = 'f' * 64
        bad_short = 'a' * 63
        bad_long = 'a' * 65
        bad_upper = 'A' * 64
        named_vol = 'app_postgres_data'

        with patch('sys.stdin.isatty', return_value=False), self.assertRaises(ValueError):
            app.main(['prune', 'pessoal', '--anonymous-volumes'])
        with patch('sys.stdin.isatty', return_value=True), patch('builtins.input', return_value='n'), \
             patch.object(app, 'execute') as run:
            app.main(['prune', 'pessoal', '--anonymous-volumes'])
        run.assert_not_called()

        def fake_capture(cmd):
            cmd = [str(c) for c in cmd]
            if cmd[0:3] == ['docker', 'exec', 'unit-test-pessoal-docker'] and 'volume' in cmd:
                return 0, '\n'.join([anon_dind_1, named_vol, bad_short, bad_long, bad_upper, anon_dind_2]), ''
            if cmd == ['docker', 'volume', 'ls', '-q', '-f', 'dangling=true']:
                return 0, '\n'.join([anon_host, 'host_named_vol']), ''
            return 1, '', ''

        buf = io.StringIO()
        with patch.object(app, 'capture_optional', side_effect=fake_capture), \
             patch.object(app, 'execute') as run, \
             contextlib.redirect_stdout(buf):
            app.main(['prune', 'pessoal', '--anonymous-volumes', '--host', '--dry-run'])
        run.assert_not_called()
        preview = buf.getvalue()
        self.assertIn(anon_dind_1, preview)
        self.assertIn(anon_dind_2, preview)
        self.assertIn(anon_host, preview)
        self.assertNotIn(named_vol, preview)
        self.assertNotIn('host_named_vol', preview)
        self.assertNotIn(bad_upper, preview)

        calls = []
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=fake_capture), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', '--anonymous-volumes', '--host', '--yes'])
        self.assertIn([
            'docker', 'exec', 'unit-test-pessoal-docker', 'docker', '-H', app.DIND_SOCKET,
            'volume', 'rm', anon_dind_1, anon_dind_2,
        ], calls)
        self.assertIn(['docker', 'image', 'prune', '-f'], calls)
        self.assertIn(['docker', 'volume', 'rm', anon_host], calls)
        self.assertFalse(any(named_vol in c or 'host_named_vol' in c for c in calls))
        self.assertFalse(any('volume' in c and 'prune' in c for c in calls))

        calls.clear()
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', return_value=(0, named_vol + '\n', '')), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', 'pessoal', '--anonymous-volumes', '--yes'])
        self.assertEqual(calls, [])

    def test_prune_vscode_cache_extensions_and_bins(self):
        self.new('pessoal')
        self.new('trabalho')
        shared_ext = self.root / 'vault/shared/vscode-extensions'
        shared_ext.mkdir(parents=True, exist_ok=True)
        (shared_ext / 'ext.txt').write_text('KEEP')

        vs_pessoal = self.root / 'vault/_local/pessoal/vscode-server'
        ext_cache = vs_pessoal / 'extensionsCache'
        (ext_cache / 'nested').mkdir(parents=True)
        (ext_cache / 'cached.vsix').write_bytes(b'zip')
        (ext_cache / 'nested/data.json').write_text('{}')
        (vs_pessoal / 'extensions').symlink_to(shared_ext)

        bin_dir = vs_pessoal / 'bin'
        c_old = bin_dir / 'commit_old'
        c_active = bin_dir / 'commit_active'
        c_new = bin_dir / 'commit_new'
        for d in (c_old, c_active, c_new):
            (d / 'bin').mkdir(parents=True)
            (d / 'bin/code-server').write_text('bin')
        now = time.time()
        os.utime(c_old, (now - 3000, now - 3000))
        os.utime(c_active, (now - 2000, now - 2000))
        os.utime(c_new, (now - 10, now - 10))

        vs_trabalho_cache = self.root / 'vault/_local/trabalho/vscode-server/extensionsCache'
        vs_trabalho_cache.mkdir(parents=True)
        (vs_trabalho_cache / 'other.vsix').write_bytes(b'keep')

        with patch.object(app, 'container_is_running', return_value=False):
            app.main(['prune', 'pessoal', '--vscode-cache', '--dry-run'])
        self.assertTrue((ext_cache / 'cached.vsix').exists())
        self.assertTrue(c_old.exists())
        self.assertTrue(c_active.exists())

        def fake_ps(cmd):
            if cmd[:3] == ['docker', 'exec', 'unit-test-pessoal'] and 'ps' in cmd:
                return 0, 'node /home/vscode/.vscode-server/bin/commit_active/out/server-main.js\n', ''
            return 1, '', ''

        with patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'capture_optional', side_effect=fake_ps):
            app.main(['prune', 'pessoal', '--vscode-cache'])
        self.assertTrue(ext_cache.is_dir())
        self.assertEqual(list(ext_cache.iterdir()), [])
        self.assertTrue((shared_ext / 'ext.txt').is_file())
        self.assertFalse(c_old.exists())
        self.assertTrue(c_active.exists())
        self.assertTrue(c_new.exists())
        self.assertTrue((vs_trabalho_cache / 'other.vsix').is_file())

        # When container is stopped, only newest by mtime is retained.
        with patch.object(app, 'container_is_running', return_value=False):
            app.main(['prune', 'pessoal', '--vscode-cache'])
        self.assertFalse(c_active.exists())
        self.assertTrue(c_new.exists())

    def test_prune_agent_data_and_retention_safety(self):
        self.new('pessoal')
        self.new('trabalho')
        now = time.time()
        old_ts = now - (45 * 86400)
        mid_ts = now - (15 * 86400)
        fresh_ts = now - (2 * 86400)

        shared_bin = self.root / 'vault/shared/bin'
        shared_bin.mkdir(parents=True, exist_ok=True)
        (shared_bin / 'agy').write_text('ACTIVE')
        (shared_bin / 'agy.1.5.24.old').write_text('OLD1')
        (shared_bin / 'agy.tmp.old').write_text('OLD2')

        # Codex daemon releases: symlink 'current' (container path), file 'current', and mtime fallback.
        rel_pessoal = self.root / 'vault/codex/pessoal/packages/app-server-daemon/releases'
        for ver, ts in (('0.1.0', old_ts), ('0.2.0', mid_ts), ('0.3.0', fresh_ts)):
            (rel_pessoal / ver).mkdir(parents=True)
            (rel_pessoal / ver / 'daemon').write_text(ver)
            os.utime(rel_pessoal / ver, (ts, ts))
        (self.root / 'vault/codex/pessoal/packages/app-server-daemon/current').symlink_to(
            '/home/vscode/.codex/packages/app-server-daemon/releases/0.2.0'
        )

        rel_trabalho = self.root / 'vault/codex/trabalho/packages/app-server-daemon/releases'
        for ver, ts in (('1.0.0', old_ts), ('2.0.0', fresh_ts)):
            (rel_trabalho / ver).mkdir(parents=True)
            os.utime(rel_trabalho / ver, (ts, ts))
        (self.root / 'vault/codex/trabalho/packages/app-server-daemon/current').write_text('1.0.0\n')

        rel_extra = self.root / 'vault/codex/extra/packages/app-server-daemon/releases'
        for ver, ts in (('0.9.0', old_ts), ('1.1.0', fresh_ts)):
            (rel_extra / ver).mkdir(parents=True)
            os.utime(rel_extra / ver, (ts, ts))

        # Critical files that must NEVER be removed even with ancient mtime.
        protected_paths = [
            self.root / 'vault/claude/pessoal/.credentials.json',
            self.root / 'vault/claude/pessoal/.claude.json',
            self.root / 'vault/claude/pessoal/settings.json',
            self.root / 'vault/claude/pessoal/skills/my-skill/SKILL.md',
            self.root / 'vault/claude/pessoal/memories/notes.md',
            self.root / 'vault/codex/pessoal/auth.json',
            self.root / 'vault/codex/pessoal/config.toml',
            self.root / 'vault/codex/pessoal/skills/my-skill/SKILL.md',
            self.root / 'vault/codex/pessoal/memories/mem.md',
            self.root / 'vault/gh/pessoal/hosts.yml',
            self.root / 'vault/gh/pessoal/.gitconfig',
        ]
        for p in protected_paths:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('PROTECTED')
            os.utime(p, (old_ts, old_ts))

        claude_proj = self.root / 'vault/claude/pessoal/projects/proj-a'
        (claude_proj / 'subagents').mkdir(parents=True)
        (claude_proj / 'empty-old').mkdir(parents=True)
        (claude_proj / 'memory').mkdir(parents=True)
        (claude_proj / 'memories').mkdir(parents=True)
        (claude_proj / 'skills').mkdir(parents=True)

        c_old = claude_proj / 'old-sess.jsonl'
        c_sub_old = claude_proj / 'subagents/agent-1.jsonl'
        c_mid = claude_proj / 'mid-sess.jsonl'
        c_fresh = claude_proj / 'fresh-sess.jsonl'
        c_idx = claude_proj / 'sessions-index.json'
        c_mem = claude_proj / 'memory/MEMORY.md'
        c_mems = claude_proj / 'memories/keep.jsonl'
        c_skl = claude_proj / 'skills/keep.jsonl'
        for p, ts in ((c_old, old_ts), (c_sub_old, old_ts), (c_mid, mid_ts), (c_fresh, fresh_ts),
                      (c_idx, old_ts), (c_mem, old_ts), (c_mems, old_ts), (c_skl, old_ts)):
            p.write_text('data')
            os.utime(p, (ts, ts))
        os.utime(claude_proj / 'empty-old', (old_ts, old_ts))

        codex_sess = self.root / 'vault/codex/pessoal/sessions'
        x_old = codex_sess / '2025/01/01/rollout-old.jsonl'
        x_mid = codex_sess / '2026/01/01/rollout-mid.jsonl'
        x_fresh = codex_sess / '2026/02/01/rollout-fresh.jsonl'
        for p, ts in ((x_old, old_ts), (x_mid, mid_ts), (x_fresh, fresh_ts)):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('rollout')
            os.utime(p, (ts, ts))

        with patch('sys.stdin.isatty', return_value=False), self.assertRaises(ValueError):
            app.main(['prune', '--agent-data'])
        self.assertTrue((shared_bin / 'agy.1.5.24.old').exists())
        self.assertTrue(c_old.exists())

        for bad in (['--older-than', '10d'], ['--agent-data', '--older-than', '0'],
                    ['--agent-data', '--older-than', '-3'], ['--agent-data', '--older-than', 'abc']):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app.main(['prune', *bad, '--yes'])

        app.main(['prune', '--agent-data', '--dry-run'])
        self.assertTrue((shared_bin / 'agy.1.5.24.old').exists())
        self.assertTrue((rel_pessoal / '0.1.0').exists())
        self.assertTrue(c_old.exists())
        self.assertTrue(x_old.exists())

        app.main(['prune', '--agent-data', '--yes'])
        self.assertTrue((shared_bin / 'agy').is_file())
        self.assertFalse((shared_bin / 'agy.1.5.24.old').exists())
        self.assertFalse((shared_bin / 'agy.tmp.old').exists())
        self.assertEqual(sorted(p.name for p in rel_pessoal.iterdir()), ['0.2.0'])
        self.assertEqual(sorted(p.name for p in rel_trabalho.iterdir()), ['1.0.0'])
        self.assertEqual(sorted(p.name for p in rel_extra.iterdir()), ['1.1.0'])

        self.assertFalse(c_old.exists())
        self.assertFalse(c_sub_old.exists())
        self.assertFalse((claude_proj / 'subagents').exists())
        self.assertFalse((claude_proj / 'empty-old').exists())
        self.assertTrue(c_mid.exists())
        self.assertTrue(c_fresh.exists())
        self.assertTrue(c_idx.exists())
        self.assertTrue(c_mem.exists())
        self.assertTrue(c_mems.exists())
        self.assertTrue(c_skl.exists())

        self.assertFalse(x_old.exists())
        self.assertFalse((codex_sess / '2025').exists())
        self.assertTrue(x_mid.exists())
        self.assertTrue(x_fresh.exists())

        app.main(['prune', '--agent-data', '--older-than', '10d', '--yes'])
        self.assertFalse(c_mid.exists())
        self.assertFalse(x_mid.exists())
        self.assertTrue(c_fresh.exists())
        self.assertTrue(x_fresh.exists())

        for p in protected_paths:
            self.assertTrue(p.exists(), str(p))

    def test_prune_safe_auto_non_destructive_and_help(self):
        self.new('pessoal')
        self.new('nolimit')
        cfg_p = app.env_config('pessoal')
        cfg_p['docker_build_cache_limit'] = '5gb'
        app.atomic_json(self.root / 'envs/pessoal/config.json', cfg_p)
        cfg_n = app.env_config('nolimit')
        cfg_n['docker_build_cache_limit'] = 'off'
        app.atomic_json(self.root / 'envs/nolimit/config.json', cfg_n)

        vs_cache = self.root / 'vault/_local/pessoal/vscode-server/extensionsCache'
        vs_cache.mkdir(parents=True)
        (vs_cache / 'ext.vsix').write_bytes(b'123')
        vs_bin_old = self.root / 'vault/_local/pessoal/vscode-server/bin/old_commit'
        vs_bin_new = self.root / 'vault/_local/pessoal/vscode-server/bin/new_commit'
        vs_bin_old.mkdir(parents=True)
        vs_bin_new.mkdir(parents=True)

        shared_bin = self.root / 'vault/shared/bin'
        shared_bin.mkdir(parents=True, exist_ok=True)
        (shared_bin / 'agy').write_text('BIN')
        (shared_bin / 'agy.0.1.old').write_text('OLD')

        rel_dir = self.root / 'vault/codex/pessoal/packages/app-server-daemon/releases'
        (rel_dir / '0.1.0').mkdir(parents=True)
        (rel_dir / '0.2.0').mkdir(parents=True)
        now = time.time()
        os.utime(rel_dir / '0.1.0', (now - 1000, now - 1000))
        os.utime(rel_dir / '0.2.0', (now - 10, now - 10))

        old_ts = now - (90 * 86400)
        claude_old = self.root / 'vault/claude/pessoal/projects/p/old.jsonl'
        claude_old.parent.mkdir(parents=True)
        claude_old.write_text('keep')
        os.utime(claude_old, (old_ts, old_ts))

        calls = []
        with patch('sys.stdin.isatty', return_value=False), \
             patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', '--safe-auto'])

        self.assertIn(['docker', 'exec', 'unit-test-pessoal-docker', 'docker', '-H', app.DIND_SOCKET, 'image', 'prune', '-f'], calls)
        self.assertIn(['docker', 'exec', 'unit-test-pessoal-docker', 'docker', '-H', app.DIND_SOCKET,
                       'builder', 'prune', '-af', '--reserved-space', '5GB'], calls)
        self.assertIn(['docker', 'exec', 'unit-test-nolimit-docker', 'docker', '-H', app.DIND_SOCKET,
                       'builder', 'prune', '-af'], calls)
        self.assertFalse(any('container' in c and 'prune' in c for c in calls))
        self.assertFalse(any('volume' in c for c in calls))
        self.assertFalse(any('-af' in c and 'image' in c for c in calls))
        self.assertFalse(any('uv cache clean' in ' '.join(c) for c in calls))
        self.assertTrue(any('uv cache prune' in ' '.join(c) for c in calls))

        self.assertEqual(list(vs_cache.iterdir()), [])
        self.assertTrue(vs_bin_old.is_dir())
        self.assertTrue(vs_bin_new.is_dir())
        self.assertTrue((shared_bin / 'agy').is_file())
        self.assertFalse((shared_bin / 'agy.0.1.old').exists())
        self.assertEqual(sorted(p.name for p in rel_dir.iterdir()), ['0.2.0'])
        self.assertTrue(claude_old.is_file())

        # Explicit --reserved-space overrides configured docker_build_cache_limit under --safe-auto.
        calls.clear()
        with patch('sys.stdin.isatty', return_value=False), \
             patch.object(app, 'docker_ready'), \
             patch.object(app, 'container_is_running', return_value=True), \
             patch.object(app, 'execute', side_effect=lambda cmd, **kw: calls.append(list(map(str, cmd)))):
            app.main(['prune', 'pessoal', '--safe-auto', '--reserved-space', '2gb'])
        self.assertIn(['docker', 'exec', 'unit-test-pessoal-docker', 'docker', '-H', app.DIND_SOCKET,
                       'builder', 'prune', '-af', '--reserved-space', '2GB'], calls)

        for flag in ('--all', '--volumes', '--stopped-containers', '--anonymous-volumes'):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                app.main(['prune', '--safe-auto', flag])

        help_buf = io.StringIO()
        with contextlib.redirect_stdout(help_buf):
            app.main(['help'])
        help_text = help_buf.getvalue()
        for token in ('--safe-auto', '--tmp', '--anonymous-volumes', '--vscode-cache', '--agent-data', '--older-than'):
            self.assertIn(token, help_text)


if __name__ == '__main__':
    unittest.main()
