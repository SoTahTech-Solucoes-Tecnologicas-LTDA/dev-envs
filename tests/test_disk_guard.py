"""Offline unit tests for low-disk warnings, disk state tracking, and safe autoprune."""
import contextlib
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
if str(SOURCE / 'lib') not in sys.path:
    sys.path.insert(0, str(SOURCE / 'lib'))

spec = importlib.util.spec_from_file_location('dev_envs', SOURCE / 'lib/dev_envs.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
import disk_guard  # noqa: E402


def fake_usage(total_gb, used_gb):
    total = int(total_gb * (1000 ** 3))
    used = int(used_gb * (1000 ** 3))
    free = max(0, total - used)
    return types.SimpleNamespace(total=total, used=used, free=free)


class DiskGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'kit com espacos $1'
        self.root.mkdir()
        self.home = Path(self.temp.name) / 'home'
        self.home.mkdir()
        self.root_patch = patch.object(app, 'ROOT', self.root)
        self.root_patch.start()
        self.ports_patch = patch.object(app, 'port_available', return_value=True)
        self.ports_patch.start()
        # Legacy settings.json without autoprune/disk keys to verify backward-compatible defaults.
        app.atomic_json(
            self.root / '.dev-envs/settings.json',
            {'namespace': 'devenvs-test', 'image': 'devenvs-test:local', 'version': 1},
        )
        with contextlib.redirect_stdout(io.StringIO()):
            app.new_env('pessoal')

    def tearDown(self):
        self.ports_patch.stop()
        self.root_patch.stop()
        self.temp.cleanup()

    def test_legacy_settings_defaults_and_validation(self):
        common = app.settings()
        self.assertNotIn('auto_prune_mode', common)
        self.assertNotIn('disk_warn_free_gb', common)
        self.assertNotIn('disk_warn_used_percent', common)
        self.assertEqual(disk_guard.auto_prune_mode(common), 'notify')
        self.assertEqual(disk_guard.disk_warn_free_gb(common), 20)
        self.assertEqual(disk_guard.disk_warn_used_percent(common), 85)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            info = disk_guard.cmd_autoprune(
                ['status', '--json'],
                app,
                home=self.home,
                disk_usage=lambda _p: fake_usage(200, 100),
            )
        self.assertEqual(info['mode'], 'notify')
        self.assertEqual(info['disk_warn_free_gb'], 20)
        self.assertEqual(info['disk_warn_used_percent'], 85)
        self.assertFalse(info['units_installed'])
        self.assertNotIn('auto_prune_mode', app.settings())

        for bad_patch in (
            {'auto_prune_mode': 'invalid'},
            {'disk_warn_free_gb': 0},
            {'disk_warn_free_gb': -5},
            {'disk_warn_free_gb': True},
            {'disk_warn_used_percent': 0},
            {'disk_warn_used_percent': 100},
            {'disk_warn_used_percent': False},
        ):
            bad_settings = dict(common, **bad_patch)
            app.atomic_json(self.root / '.dev-envs/settings.json', bad_settings)
            with self.subTest(bad=bad_patch), self.assertRaises(ValueError):
                app.settings()

        # Restore valid settings and test setup() initializes new defaults on fresh root.
        fresh = Path(self.temp.name) / 'fresh-setup'
        fresh.mkdir()
        with patch.object(app, 'ROOT', fresh), contextlib.redirect_stdout(io.StringIO()):
            app.setup(['--env', 'demo', '--no-build', '--no-commands'])
            fresh_settings = app.settings()
        self.assertEqual(fresh_settings['auto_prune_mode'], 'notify')
        self.assertEqual(fresh_settings['disk_warn_free_gb'], 20)
        self.assertEqual(fresh_settings['disk_warn_used_percent'], 85)

    def test_maybe_warn_low_disk_thresholds_and_command_hooks(self):
        before = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}

        # Healthy disk -> silent
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            warned = disk_guard.maybe_warn_low_disk(app, disk_usage=lambda _p: fake_usage(200, 100))
        self.assertFalse(warned)
        self.assertEqual(err.getvalue(), '')

        # Low free GB (< 20 GB) even when used% < 85%
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            warned = disk_guard.maybe_warn_low_disk(app, disk_usage=lambda _p: fake_usage(50, 35))
        self.assertTrue(warned)
        self.assertIn('dev-ctl disk', err.getvalue())
        self.assertIn('dev-ctl prune', err.getvalue())

        # High used% (>= 85%) even when free GB >= 20 GB
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            warned = disk_guard.maybe_warn_low_disk(app, disk_usage=lambda _p: fake_usage(500, 425))
        self.assertTrue(warned)
        self.assertIn('85.0%', err.getvalue())

        # Present disk.json adds reclaimable hint; corrupt disk.json does not break check
        disk_state_path = self.root / 'vault/_state/disk.json'
        disk_guard.write_private_json(disk_state_path, {'reclaimable': {'total_bytes': 4_500_000_000}})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            warned = disk_guard.maybe_warn_low_disk(app, disk_usage=lambda _p: fake_usage(50, 35))
        self.assertTrue(warned)
        self.assertIn('4.5 GB liberáveis', err.getvalue())
        disk_state_path.unlink()
        before = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}

        # status --json must have zero side effects and zero stderr warnings even under low disk
        out = io.StringIO()
        err = io.StringIO()
        with patch.object(app, 'running', return_value=False), \
             patch.object(shutil, 'disk_usage', return_value=fake_usage(50, 45)), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            app.main(['status', '--json'])
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(json.loads(out.getvalue())['root'], str(self.root))
        after = {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')}
        self.assertEqual(before, after)

        # status (human), enter, and up all trigger maybe_warn_low_disk without writing files
        out = io.StringIO()
        err = io.StringIO()
        with patch.object(app, 'running', return_value=False), \
             patch.object(shutil, 'disk_usage', return_value=fake_usage(50, 45)), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            app.main(['status'])
        self.assertIn('Aviso de disco baixo', err.getvalue())
        self.assertEqual(before, {str(p): p.stat().st_mtime_ns for p in self.root.rglob('*')})

        err = io.StringIO()
        with patch.object(app, 'exec_container') as exec_mock, \
             patch.object(shutil, 'disk_usage', return_value=fake_usage(50, 45)), \
             contextlib.redirect_stderr(err):
            app.main(['enter', 'pessoal'])
        exec_mock.assert_called_once()
        self.assertIn('Aviso de disco baixo', err.getvalue())

        with contextlib.redirect_stdout(io.StringIO()):
            app.new_env('trabalho')
        err = io.StringIO()
        with patch.object(app, 'docker_ready'), \
             patch.object(app, 'execute'), \
             patch.object(app, 'compose'), \
             patch.object(shutil, 'disk_usage', return_value=fake_usage(50, 45)), \
             contextlib.redirect_stderr(err):
            app.main(['up', 'all'])
        self.assertEqual(err.getvalue().count('Aviso de disco baixo'), 1)

    def test_autoprune_status_enable_disable_modes_and_systemd_escaping(self):
        systemctl_calls = []

        def fake_systemctl(args):
            systemctl_calls.append(list(args))
            if args[:1] == ['is-active']:
                return 0, 'active', ''
            if args[:1] == ['is-enabled']:
                return 0, 'enabled', ''
            return 0, '', ''

        with contextlib.redirect_stdout(io.StringIO()):
            info = disk_guard.cmd_autoprune(
                ['enable', '--json'],
                app,
                home=self.home,
                systemctl_runner=fake_systemctl,
                disk_usage=lambda _p: fake_usage(200, 100),
            )
        self.assertTrue(info['units_installed'])
        self.assertTrue(info['timer_active'])
        self.assertTrue(info['timer_enabled'])
        self.assertIn(['daemon-reload'], systemctl_calls)
        self.assertIn(['enable', '--now', 'dev-envs-autoprune.timer'], systemctl_calls)

        service_txt = Path(info['service_path']).read_text(encoding='utf-8')
        timer_txt = Path(info['timer_path']).read_text(encoding='utf-8')
        self.assertIn('$$1', service_txt)
        self.assertIn('kit com espacos $$1', service_txt)
        self.assertIn('autoprune run --scheduled', service_txt)
        self.assertIn('OnBootSec=10min', timer_txt)
        self.assertIn('OnUnitActiveSec=6h', timer_txt)
        self.assertIn('Persistent=true', timer_txt)

        # Switch modes cleanly
        with contextlib.redirect_stdout(io.StringIO()):
            mode_info = disk_guard.cmd_autoprune(
                ['mode', 'safe', '--json'],
                app,
                home=self.home,
                systemctl_runner=fake_systemctl,
                disk_usage=lambda _p: fake_usage(200, 100),
            )
        self.assertEqual(mode_info['mode'], 'safe')
        self.assertEqual(app.settings()['auto_prune_mode'], 'safe')

        with self.assertRaises(ValueError):
            disk_guard.cmd_autoprune(['mode', 'auto'], app, home=self.home)

        with contextlib.redirect_stdout(io.StringIO()):
            dis_info = disk_guard.cmd_autoprune(
                ['disable', '--json'],
                app,
                home=self.home,
                systemctl_runner=fake_systemctl,
                disk_usage=lambda _p: fake_usage(200, 100),
            )
        self.assertEqual(dis_info['mode'], 'off')
        self.assertIn(['disable', '--now', 'dev-envs-autoprune.timer'], systemctl_calls)

        # Sandboxed home must prevent maybe_setup_systemd_on_install from touching live user units
        with patch.object(Path, 'home', return_value=self.home):
            self.assertFalse(disk_guard.maybe_setup_systemd_on_install(app))
        self.assertTrue(disk_guard.maybe_setup_systemd_on_install(app, home=self.home, systemctl_runner=fake_systemctl) is False)
        with contextlib.redirect_stdout(io.StringIO()):
            disk_guard.cmd_autoprune(['mode', 'notify'], app, home=self.home, systemctl_runner=fake_systemctl,
                                     disk_usage=lambda _p: fake_usage(200, 100))
        self.assertTrue(disk_guard.maybe_setup_systemd_on_install(app, home=self.home, systemctl_runner=fake_systemctl))

    def test_notify_mode_writes_0600_disk_json_notifies_via_gdbus_and_excludes_from_archive(self):
        # Seed artifacts that notify mode must NOT delete
        old_bin = self.root / 'vault/shared/bin/agy.1234.old'
        old_bin.parent.mkdir(parents=True, exist_ok=True)
        old_bin.write_bytes(b'old-binary')
        (self.root / 'vault/codex/pessoal').mkdir(parents=True, exist_ok=True)
        (self.root / 'vault/codex/pessoal/auth.json').write_text('AUTH_OK', encoding='utf-8')

        df_json = '\n'.join([
            json.dumps({'Type': 'Images', 'TotalCount': '2', 'Active': '0', 'Size': '1.2GB', 'Reclaimable': '1.2GB'}),
            json.dumps({'Type': 'Build Cache', 'TotalCount': '5', 'Active': '0', 'Size': '4.5GB', 'Reclaimable': '4.5GB'}),
        ])

        def fake_probe(cmd):
            if cmd[:3] == ['docker', 'inspect', '-f']:
                return 0, 'true', ''
            if 'system' in cmd and 'df' in cmd:
                return 0, df_json, ''
            return 1, '', ''

        notifications = []

        def fake_notifier(cmd):
            notifications.append(list(cmd))
            if cmd[0] == 'notify-send':
                return 127, '', 'not found'
            return 0, '', ''

        with contextlib.redirect_stdout(io.StringIO()):
            rep = disk_guard.cmd_autoprune(
                ['run', '--scheduled', '--json'],
                app,
                home=self.home,
                probe=fake_probe,
                runner=lambda _c: (_ for _ in ()).throw(AssertionError('notify mode must not run cleanup')),
                notifier=fake_notifier,
                disk_usage=lambda _p: fake_usage(200, 100),  # disk OK, but DinD reclaimable >= 2GB
            )

        self.assertEqual(rep['mode'], 'notify')
        self.assertTrue(rep['reclaimable']['high_reclaimable'])
        self.assertEqual(rep['reclaimable']['dind_bytes'], 5_700_000_000)
        self.assertTrue(rep['notified'])
        self.assertEqual([c[0] for c in notifications], ['notify-send', 'gdbus'])
        self.assertTrue(old_bin.exists())

        disk_json_path = self.root / 'vault/_state/disk.json'
        self.assertTrue(disk_json_path.is_file())
        self.assertEqual(disk_json_path.stat().st_mode & 0o777, 0o600)
        saved = json.loads(disk_json_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['schema_version'], 1)

        # Private backup must exclude transient vault/_state/disk.json and prune.lock
        backup_tar = Path(self.temp.name) / 'private-backup.tar.gz'
        with contextlib.redirect_stdout(io.StringIO()):
            app.archive(backup_tar, public=False)
        with tarfile.open(backup_tar, 'r:gz') as tf:
            names = tf.getnames()
        self.assertIn('vault/codex/pessoal/auth.json', names)
        self.assertNotIn('vault/_state/disk.json', names)
        self.assertNotIn('vault/_state/prune.lock', names)

    def test_safe_mode_executes_only_non_destructive_cleanup(self):
        cfg = app.env_config('pessoal')
        cfg['docker_build_cache_limit'] = '5GB'
        app.atomic_json(self.root / 'envs/pessoal/config.json', cfg)

        # Seed safe cleanup targets and protected files that must NEVER be deleted
        agy_bin = self.root / 'vault/shared/bin/agy'
        agy_bin.parent.mkdir(parents=True, exist_ok=True)
        agy_bin.write_bytes(b'active-agy')
        old_shared = self.root / 'vault/shared/bin/agy.99.old'
        old_shared.write_bytes(b'x' * 2048)

        old_local = self.root / 'vault/_local/pessoal/local/bin/agy.100.old'
        old_local.parent.mkdir(parents=True, exist_ok=True)
        old_local.write_bytes(b'y' * 1024)

        ext_cache = self.root / 'vault/_local/pessoal/vscode-server/extensionsCache'
        (ext_cache / 'nested').mkdir(parents=True, exist_ok=True)
        (ext_cache / 'cached.vsix').write_bytes(b'z' * 4096)
        (ext_cache / 'nested/temp.bin').write_bytes(b'w' * 512)

        ext_installed = self.root / 'vault/_local/pessoal/vscode-server/extensions/keep.txt'
        ext_installed.parent.mkdir(parents=True, exist_ok=True)
        ext_installed.write_text('keep-extension', encoding='utf-8')

        workspace_file = self.root / 'workspaces/pessoal/project.txt'
        workspace_file.parent.mkdir(parents=True, exist_ok=True)
        workspace_file.write_text('keep-workspace', encoding='utf-8')

        df_before = json.dumps(
            {'Type': 'Build Cache', 'TotalCount': '4', 'Active': '0', 'Size': '3.0GB', 'Reclaimable': '3.0GB'}
        )
        df_after = json.dumps(
            {'Type': 'Build Cache', 'TotalCount': '1', 'Active': '0', 'Size': '500MB', 'Reclaimable': '0B'}
        )
        probe_phase = {'pruned': False}

        def fake_probe(cmd):
            if cmd[:3] == ['docker', 'inspect', '-f']:
                return 0, 'true', ''
            if 'system' in cmd and 'df' in cmd:
                return 0, (df_after if probe_phase['pruned'] else df_before), ''
            return 1, '', ''

        runner_calls = []

        def fake_runner(cmd):
            runner_calls.append([str(c) for c in cmd])
            probe_phase['pruned'] = True
            if 'image' in cmd and 'prune' in cmd:
                return 0, 'Total reclaimed space: 500MB\n', ''
            if 'builder' in cmd and 'prune' in cmd:
                return 0, 'Total reclaimed space: 2.5GB\n', ''
            return 0, '', ''

        notifications = []

        def fake_notifier(cmd):
            notifications.append(list(cmd))
            return 0, '', ''

        with contextlib.redirect_stdout(io.StringIO()):
            disk_guard.cmd_autoprune(['mode', 'safe'], app, home=self.home)
            rep = disk_guard.cmd_autoprune(
                ['run', '--json'],
                app,
                home=self.home,
                probe=fake_probe,
                runner=fake_runner,
                notifier=fake_notifier,
                disk_usage=lambda _p: fake_usage(200, 100),
            )

        self.assertEqual(rep['mode'], 'safe')
        self.assertIsNotNone(rep['pruned_at'])
        self.assertGreater(rep['freed_bytes'], 3_000_000_000)
        self.assertTrue(rep['notified'])
        self.assertEqual(len(notifications), 1)
        self.assertIn('Limpeza segura liberou', notifications[0][-1])

        # Strictly non-destructive commands only
        self.assertTrue(any(c[-3:] == ['image', 'prune', '-f'] for c in runner_calls))
        self.assertTrue(any(c[-5:] == ['builder', 'prune', '-af', '--reserved-space', '5GB'] for c in runner_calls))
        self.assertTrue(any('uv cache prune' in ' '.join(c) and 'npm cache clean --force' in ' '.join(c) for c in runner_calls))
        self.assertTrue(any('dev-tmp-clean --max-age-hours 48' in ' '.join(c) for c in runner_calls))
        self.assertFalse(any('volume' in c and 'prune' in c for c in runner_calls))
        self.assertFalse(any('container' in c and 'prune' in c for c in runner_calls))
        self.assertFalse(any('-af' in c and 'image' in c for c in runner_calls))

        # Target artifacts cleaned; protected files untouched
        self.assertFalse(old_shared.exists())
        self.assertFalse(old_local.exists())
        self.assertTrue(ext_cache.is_dir())
        self.assertEqual(list(ext_cache.iterdir()), [])
        self.assertTrue(agy_bin.is_file())
        self.assertEqual(ext_installed.read_text(encoding='utf-8'), 'keep-extension')
        self.assertEqual(workspace_file.read_text(encoding='utf-8'), 'keep-workspace')

    def test_off_mode_and_flock_concurrency_guard(self):
        with contextlib.redirect_stdout(io.StringIO()):
            disk_guard.cmd_autoprune(['mode', 'off'], app, home=self.home)
            off_rep = disk_guard.cmd_autoprune(
                ['run', '--scheduled', '--json'],
                app,
                home=self.home,
                probe=lambda _c: (_ for _ in ()).throw(AssertionError('off mode must not probe')),
                runner=lambda _c: (_ for _ in ()).throw(AssertionError('off mode must not execute')),
                notifier=lambda _c: (_ for _ in ()).throw(AssertionError('off mode must not notify')),
            )
        self.assertTrue(off_rep['skipped'])
        self.assertEqual(off_rep['reason'], 'auto_prune_mode=off')
        self.assertFalse((self.root / 'vault/_state/disk.json').exists())

        with contextlib.redirect_stdout(io.StringIO()):
            disk_guard.cmd_autoprune(['mode', 'notify'], app, home=self.home)

        lock_path = self.root / 'vault/_state/prune.lock'
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a+') as holder:
            fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    locked_rep = disk_guard.cmd_autoprune(
                        ['run', '--json'],
                        app,
                        home=self.home,
                        probe=lambda _c: (_ for _ in ()).throw(AssertionError('locked run must not probe')),
                    )
            finally:
                fcntl.flock(holder.fileno(), fcntl.LOCK_UN)

        self.assertTrue(locked_rep['skipped'])
        self.assertTrue(locked_rep['locked'])
        self.assertEqual(locked_rep['reason'], 'lock_busy')
        self.assertFalse((self.root / 'vault/_state/disk.json').exists())

        # Once lock is released, run succeeds normally; healthy + 0 freed does not notify
        with contextlib.redirect_stdout(io.StringIO()):
            ok_rep = disk_guard.cmd_autoprune(
                ['run', '--json'],
                app,
                home=self.home,
                probe=lambda _c: (1, '', ''),
                notifier=lambda _c: (0, '', ''),
                disk_usage=lambda _p: fake_usage(200, 100),
            )
        self.assertFalse(ok_rep['skipped'])
        self.assertFalse(ok_rep['notified'])
        self.assertTrue((self.root / 'vault/_state/disk.json').is_file())

    def test_cli_dispatch_help_and_human_outputs(self):
        help_out = io.StringIO()
        with contextlib.redirect_stdout(help_out):
            app.main(['help'])
        self.assertIn('autoprune [status|enable|disable|mode <notify|safe|off>|run]', help_out.getvalue())

        # dev-ctl autoprune status (human output) through dev_envs.main
        status_out = io.StringIO()
        with patch.object(Path, 'home', return_value=self.home), \
             patch.object(shutil, 'disk_usage', return_value=fake_usage(200, 100)), \
             contextlib.redirect_stdout(status_out):
            app.main(['autoprune', 'status'])
        self.assertIn('Auto-prune: notify', status_out.getvalue())
        self.assertIn('Limites de alerta: livre < 20 GB ou uso >= 85%', status_out.getvalue())

        # Safe mode with stopped containers & 0 freed sends notification ONLY if low disk persists
        with contextlib.redirect_stdout(io.StringIO()):
            disk_guard.cmd_autoprune(['mode', 'safe'], app, home=self.home)
        calls = []
        with contextlib.redirect_stdout(io.StringIO()):
            rep_ok = disk_guard.cmd_autoprune(
                ['run'],
                app,
                home=self.home,
                probe=lambda _c: (1, '', ''),
                notifier=lambda cmd: (calls.append(list(cmd)) or (0, '', '')),
                disk_usage=lambda _p: fake_usage(200, 100),
            )
        self.assertFalse(rep_ok['notified'])
        self.assertEqual(calls, [])

        with contextlib.redirect_stdout(io.StringIO()):
            rep_low = disk_guard.cmd_autoprune(
                ['run'],
                app,
                home=self.home,
                probe=lambda _c: (1, '', ''),
                notifier=lambda cmd: (calls.append(list(cmd)) or (0, '', '')),
                disk_usage=lambda _p: fake_usage(50, 45),
            )
        self.assertTrue(rep_low['notified'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 'notify-send')


if __name__ == '__main__':
    unittest.main()
