"""Offline unit tests for unified tool updates, zero-DinD apply, and background autoupdate."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
if str(SOURCE / 'lib') not in sys.path:
    sys.path.insert(0, str(SOURCE / 'lib'))

spec = importlib.util.spec_from_file_location('dev_envs', SOURCE / 'lib/dev_envs.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
import updater  # noqa: E402


def write_npm_pkg(nm_root, pkg_name, version, bins=None):
    pkg_dir = nm_root.joinpath(*pkg_name.split('/'))
    pkg_dir.mkdir(parents=True, exist_ok=True)
    data = {'name': pkg_name, 'version': version}
    if bins:
        data['bin'] = {b: f'bin/{b}.js' for b in bins}
    (pkg_dir / 'package.json').write_text(json.dumps(data), encoding='utf-8')


def write_uv_tool(tools_root, name, version, entrypoints=None, git_url=None):
    tdir = tools_root / name
    meta_dir = tdir / f"lib/python3.12/site-packages/{name.replace('-', '_')}-{version}.dist-info"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / 'METADATA').write_text(f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n', encoding='utf-8')
    req_extra = f', git = "{git_url}"' if git_url else ''
    eps = entrypoints or [name]
    ep_blocks = '\n'.join(
        f'[[tool.entrypoints]]\nname = "{ep}"\ninstall-path = "/vault/shared/bin/{ep}"\n'
        for ep in eps
    )
    (tdir / 'uv-receipt.toml').write_text(
        f'[tool]\nrequirements = [{{ name = "{name}"{req_extra} }}]\n{ep_blocks}',
        encoding='utf-8',
    )


class UpdaterTests(unittest.TestCase):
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
        # Legacy settings.json without auto_update_mode to test 100% seamless migration.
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

    def _seed_full_ecosystem(self):
        vault = self.root / 'vault'
        shared_nm = vault / 'shared/npm-global/lib/node_modules'
        write_npm_pkg(shared_nm, '@anthropic-ai/claude-code', '2.1.350', ['claude'])
        write_npm_pkg(shared_nm, '@openai/codex', '0.173.0', ['codex'])
        write_npm_pkg(shared_nm, 'pnpm', '10.6.0', ['pnpm', 'pnpx'])
        write_npm_pkg(shared_nm, 'tsx', '4.19.0', ['tsx'])

        pnpm_global = vault / 'shared/pnpm/global/5'
        pnpm_global.mkdir(parents=True, exist_ok=True)
        (pnpm_global / 'package.json').write_text(
            json.dumps({'dependencies': {'typescript': '^5.7.0'}}), encoding='utf-8',
        )
        write_npm_pkg(pnpm_global / 'node_modules', 'typescript', '5.7.2', ['tsc', 'tsserver'])

        write_uv_tool(vault / 'shared/uv/tools', 'ruff', '0.9.4', ['ruff'])
        write_uv_tool(
            vault / 'shared/uv/tools',
            'n8n-agent-mcp',
            '0.2.0',
            ['n8n-agent', 'n8n-agent-mcp'],
            git_url='ssh://git@github.com/org/n8n-agent-kit.git',
        )

        py_dir = vault / 'shared/uv/python/cpython-3.12.7-linux-x86_64-gnu'
        py_dir.mkdir(parents=True, exist_ok=True)

        pipx_venv = vault / 'shared/pipx/venvs/httpie'
        pipx_venv.mkdir(parents=True, exist_ok=True)
        (pipx_venv / 'pipx_metadata.json').write_text(
            json.dumps({
                'main_package': {
                    'package': 'httpie',
                    'package_version': '3.2.3',
                    'package_or_url': 'httpie',
                    'apps': ['http', 'https'],
                }
            }),
            encoding='utf-8',
        )

        cargo_dir = vault / '_local/pessoal/cargo'
        cargo_dir.mkdir(parents=True, exist_ok=True)
        (cargo_dir / '.crates2.json').write_text(
            json.dumps({
                'installs': {
                    'ripgrep 14.1.0 (registry+https://github.com/rust-lang/crates.io-index)': {
                        'bins': ['rg'],
                    }
                }
            }),
            encoding='utf-8',
        )

        # Shadowing binary in local environment
        local_bin = vault / '_local/pessoal/npm-global/bin'
        local_bin.mkdir(parents=True, exist_ok=True)
        (local_bin / 'tsx').write_text('#!/bin/sh\n', encoding='utf-8')

    def _mock_resolver(self):
        npm_versions = {
            '@anthropic-ai/claude-code': '2.1.352',
            '@openai/codex': '0.174.0',
            'pnpm': '10.7.0',
            'tsx': '4.19.3',
            'typescript': '5.8.2',
        }
        pypi_versions = {
            'ruff': '0.9.9',
            'httpie': '3.2.4',
            'uv': '0.6.5',
        }
        gh_versions = {
            'cli/cli': '2.68.1',
            'astral-sh/uv': '0.6.5',
        }

        def fake_json(url, timeout=5.0):
            if 'registry.npmjs.org/' in url:
                for name, ver in npm_versions.items():
                    enc = updater.urllib.parse.quote(name, safe='@')
                    if f'/{enc}/latest' in url:
                        return {'version': ver}
            if 'pypi.org/pypi/' in url:
                for name, ver in pypi_versions.items():
                    if f'/{name}/json' in url:
                        return {'info': {'version': ver}}
            if 'api.github.com/repos/' in url:
                for repo, ver in gh_versions.items():
                    if f'/repos/{repo}/releases/latest' in url:
                        return {'tag_name': f'v{ver}'}
            if 'crates.io/api/v1/crates/ripgrep' in url:
                return {'crate': {'max_stable_version': '14.1.1'}}
            if 'endoflife.date/api/python.json' in url:
                return [{'cycle': '3.12', 'latest': '3.12.9'}]
            if 'manifests/linux_' in url:
                return {'version': '1.5.25'}
            raise RuntimeError(f'unexpected URL in offline test: {url}')

        return updater.UpstreamResolver(json_fetcher=fake_json)

    def _mock_probe(self, cmd, env=None, timeout=3.0):
        joined = ' '.join(str(c) for c in cmd)
        if joined.endswith('agy --version'):
            return 0, 'agy 1.5.23', ''
        if joined.endswith('gh --version'):
            return 0, 'gh version 2.65.0 (2026-01-10)', ''
        if joined.endswith('git --version'):
            return 0, 'git version 2.43.0', ''
        if 'apt-cache policy git' in joined:
            return 0, 'git:\n  Installed: 1:2.43.0-1ubuntu7.1\n  Candidate: 1:2.43.0-1ubuntu7.2\n', ''
        if joined.endswith('uv --version'):
            return 0, 'uv 0.6.1', ''
        if cmd[:3] == ['docker', 'image', 'inspect']:
            return 0, '2026-12-10T10:00:00Z', ''
        if cmd[:2] == ['ps', '-eo']:
            return 0, 'bash\npython3\n', ''
        return 1, '', ''

    def test_legacy_settings_migrate_cleanly_to_auto_mode(self):
        self.assertNotIn('auto_update_mode', app.settings())
        self.assertEqual(updater.auto_update_mode(app.settings()), 'auto')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            info = updater.cmd_autoupdate(['status', '--json'], app, home=self.home)
        self.assertEqual(info['mode'], 'auto')
        self.assertFalse(info['units_installed'])
        self.assertNotIn('auto_update_mode', app.settings())

    def test_check_covers_all_ecosystems_detects_shadowing_and_has_zero_side_effects(self):
        self._seed_full_ecosystem()
        resolver = self._mock_resolver()
        before_files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*'))

        with patch.object(app, 'running', return_value=False):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                report = updater.cmd_update(
                    ['--check', '--json'],
                    app,
                    resolver=resolver,
                    probe=self._mock_probe,
                )

        after_files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*'))
        self.assertEqual(before_files, after_files)
        self.assertFalse((self.root / 'vault/_state/updates.json').exists())

        by_id = {item['id']: item for item in report['items']}
        for expected_id in (
            'claude', 'codex', 'agy', 'gh', 'git',
            'pnpm', 'pnpm:typescript', 'npm:tsx',
            'uv', 'uv:ruff', 'uv:n8n-agent-mcp',
            'python:cpython-3.12', 'pipx:httpie', 'cargo:local:pessoal:ripgrep',
        ):
            self.assertIn(expected_id, by_id, expected_id)

        self.assertTrue(by_id['claude']['update_available'])
        self.assertTrue(by_id['codex']['update_available'])
        self.assertTrue(by_id['agy']['update_available'])
        self.assertTrue(by_id['gh']['update_available'])
        self.assertFalse(by_id['gh']['requires_privilege'])
        self.assertTrue(by_id['git']['requires_privilege'])
        self.assertTrue(by_id['pnpm']['update_available'])
        self.assertTrue(by_id['pnpm:typescript']['update_available'])
        self.assertTrue(by_id['npm:tsx']['update_available'])
        self.assertEqual(by_id['npm:tsx']['shadowed_in'], ['pessoal'])
        self.assertTrue(by_id['uv']['update_available'])
        self.assertTrue(by_id['uv:ruff']['update_available'])
        # External git+ssh uv tool must not query PyPI or report false PyPI update
        self.assertFalse(by_id['uv:n8n-agent-mcp']['update_available'])
        self.assertTrue(by_id['python:cpython-3.12']['update_available'])
        self.assertTrue(by_id['pipx:httpie']['update_available'])
        self.assertTrue(by_id['cargo:local:pessoal:ripgrep']['update_available'])
        self.assertTrue(any('tsx' in w and 'pessoal' in w for w in report['warnings']))

    def test_apply_uses_ephemeral_container_without_dind_and_records_updates_json(self):
        self._seed_full_ecosystem()
        resolver = self._mock_resolver()
        executed = []

        def fake_execute(cmd, capture=False, **kwargs):
            executed.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 0, '', '')

        with patch.object(app, 'running', return_value=False), \
             patch.object(app, 'docker_ready'), \
             patch.object(app, 'execute', side_effect=fake_execute), \
             patch.object(app, 'up', side_effect=AssertionError('must never boot DinD via up()')):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                report = updater.cmd_update(
                    ['--apply', '--json'],
                    app,
                    resolver=resolver,
                    probe=self._mock_probe,
                )

        run_cmds = [c for c in executed if c[:3] == ['docker', 'run', '--rm']]
        self.assertEqual(len(run_cmds), 1)
        self.assertIn('/usr/local/bin/dev-update', run_cmds[0])
        self.assertFalse(any('compose' in c for c in executed))

        saved = json.loads((self.root / 'vault/_state/updates.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['schema_version'], 1)
        self.assertIsNotNone(saved['applied_at'])
        by_id = {i['id']: i for i in report['items']}
        self.assertTrue(by_id['claude']['updated'])
        self.assertTrue(by_id['gh']['updated'])
        self.assertFalse(by_id['git']['updated'])

        # Private backup must exclude transient vault/_state/updates.json
        backup_tar = Path(self.temp.name) / 'private-backup.tar.gz'
        app.archive(backup_tar, public=False)
        import tarfile
        with tarfile.open(backup_tar, 'r:gz') as tf:
            names = tf.getnames()
        self.assertNotIn('vault/_state/updates.json', names)

    def test_autoupdate_modes_notify_vs_auto_and_systemd_escaping(self):
        self._seed_full_ecosystem()
        systemctl_calls = []
        notifications = []

        def fake_systemctl(args):
            systemctl_calls.append(list(args))
            if args[:1] == ['is-active']:
                return 0, 'active', ''
            if args[:1] == ['is-enabled']:
                return 0, 'enabled', ''
            return 0, '', ''

        def fake_notifier(cmd):
            notifications.append([str(c) for c in cmd])
            return 0, '', ''

        with contextlib.redirect_stdout(io.StringIO()):
            info = updater.cmd_autoupdate(
                ['enable', '--json'], app, home=self.home, systemctl_runner=fake_systemctl,
            )
        self.assertTrue(info['units_installed'])
        self.assertTrue(info['timer_active'])
        service_txt = Path(info['service_path']).read_text(encoding='utf-8')
        # Root contains spaces and '$1'; systemd ExecStart must escape '$' as '$$'
        self.assertIn('$$1', service_txt)

        # Switch to 'notify' mode (disabled auto-apply, only check + notify)
        with contextlib.redirect_stdout(io.StringIO()):
            updater.cmd_autoupdate(
                ['mode', 'notify', '--json'], app, home=self.home, systemctl_runner=fake_systemctl,
            )
        self.assertEqual(app.settings()['auto_update_mode'], 'notify')

        with patch.object(app, 'running', return_value=False), \
             patch.object(updater, 'run_container_script', side_effect=AssertionError('notify mode must not apply')):
            with contextlib.redirect_stdout(io.StringIO()):
                rep = updater.cmd_autoupdate(
                    ['run', '--json'],
                    app,
                    home=self.home,
                    resolver=self._mock_resolver(),
                    probe=self._mock_probe,
                    notifier=fake_notifier,
                )
        self.assertEqual(rep['mode'], 'notify')
        self.assertTrue((self.root / 'vault/_state/updates.json').is_file())
        self.assertEqual(len(notifications), 1)
        self.assertIn('atualizações disponíveis', ' '.join(notifications[0]))

    def test_optional_render_before_after_comparison_pngs(self):
        render_dir = os.environ.get('DEV_ENVS_RENDER_DIR', '').strip()
        if not render_dir:
            return
        from PIL import Image, ImageDraw, ImageFont

        self._seed_full_ecosystem()
        with patch.object(app, 'running', return_value=False):
            buf_check = io.StringIO()
            with contextlib.redirect_stdout(buf_check):
                check_report = updater.cmd_update(
                    ['--check'],
                    app,
                    resolver=self._mock_resolver(),
                    probe=self._mock_probe,
                )
        check_report['checked_at'] = '2026-12-20T18:30:00Z'
        human_table = updater.format_human_report(check_report, applied=False)

        before_text = (
            "$ dev-ctl update-cli all\n"
            "[!] Nenhum ambiente rodando -> subindo container + sidecar docker:29-dind...\n"
            "[->] Atualizando Claude Code (@anthropic-ai/claude-code)...\n"
            "[->] Atualizando OpenAI Codex (@openai/codex)...\n"
            "[->] Atualizando Antigravity CLI (agy)...\n"
            "\n"
            "# Limitações anteriores (manual):\n"
            "✗ Ignorava gh, git, uv/uvx, tools Python (uv/pipx), pnpm/pnpx, npm e cargo\n"
            "✗ Exigia subir daemon DinD privilegiado quando os ambientes estavam parados\n"
            "✗ Não detectava shadowing em vault/_local/<ambiente>/\n"
            "✗ Sem verificação/aplicação automática periódica nem modo 'apenas notificar'"
        )
        after_text = (
            "$ dev-ctl update --check\n"
            + human_table
            + "\n\n$ dev-ctl autoupdate status\n"
            "Auto-update: auto (atualiza ferramentas e notifica automaticamente)\n"
            "Timer systemd (--user): ativo [~/.config/systemd/user/dev-envs-autoupdate.timer]\n"
            "Execução sem containers ativos: container efêmero --rm (0 sidecars DinD iniciados)"
        )

        out_dir = Path(render_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        font_candidates = [
            '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
            '/usr/share/fonts/truetype/ubuntu/UbuntuMono-R.ttf',
            '/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf',
        ]
        font_path = next((p for p in font_candidates if Path(p).is_file()), None)
        font = ImageFont.truetype(font_path, 15) if font_path else ImageFont.load_default()
        title_font = ImageFont.truetype(font_path, 17) if font_path else font

        def save_terminal_card(filename, title, accent, body):
            lines = body.splitlines()
            width = 1040
            line_h = 22
            height = 84 + len(lines) * line_h + 24
            img = Image.new('RGB', (width, height), (15, 18, 26))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle((12, 12, width - 12, height - 12), radius=14, fill=(23, 27, 38), outline=(52, 60, 82), width=2)
            draw.rounded_rectangle((14, 14, width - 14, 54), radius=12, fill=(31, 37, 52))
            for idx, col in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
                cx = 34 + idx * 20
                draw.ellipse((cx - 6, 28, cx + 6, 40), fill=col)
            draw.text((108, 24), title, fill=accent, font=title_font)
            y = 68
            for line in lines:
                color = (226, 232, 240)
                if line.startswith('$'):
                    color = (125, 211, 252)
                elif '✗' in line or 'Aviso:' in line:
                    color = (252, 165, 165)
                elif 'disponível ↑' in line:
                    color = (253, 224, 71)
                elif '✔' in line or 'Auto-update:' in line or 'Timer systemd' in line:
                    color = (134, 239, 172)
                elif line.startswith(('-', 'FERRAMENTA', '#')):
                    color = (148, 163, 184)
                draw.text((28, y), line, fill=color, font=font)
                y += line_h
            img.save(out_dir / filename)

        save_terminal_card(
            'update-before.png',
            'ANTES — dev-envs: atualização manual restrita a 3 CLIs + subida de DinD',
            (252, 165, 165),
            before_text,
        )
        save_terminal_card(
            'update-after.png',
            'DEPOIS — dev-envs: dev-ctl update unificado + zero-DinD + autoupdate (auto/notify)',
            (134, 239, 172),
            after_text,
        )


if __name__ == '__main__':
    unittest.main()
