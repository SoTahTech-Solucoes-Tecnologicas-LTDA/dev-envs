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


if __name__ == '__main__':
    unittest.main()
