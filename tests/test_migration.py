"""Migration uses a fake legacy installation, never the user's real vault."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('migrated_controller', ROOT / 'lib/dev_envs.py')
app = importlib.util.module_from_spec(spec); spec.loader.exec_module(app)
spec = importlib.util.spec_from_file_location('migration', ROOT / 'lib/migration.py')
migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.source = self.base / 'legacy'; self.dest = self.base / 'new'
        self.dest.mkdir()
        for d in ('vault', 'workspaces', 'envs'):
            (self.dest / d).mkdir(); (self.dest / d / 'README.md').write_text('Public doc')
        for d in ('envs/client', 'vault/codex/research', 'vault/gh/client', 'workspaces/client'):
            (self.source / d).mkdir(parents=True)
        (self.source / 'envs/client/docker-compose.yml').write_text('services: {}')
        (self.source / 'vault/codex/research/auth.json').write_text('SENTINEL-AUTH')
        (self.source / 'workspaces/client/project.txt').write_text('Original project')
        (self.source / 'vault/codex/research/local-link').symlink_to(self.source / 'workspaces/client/project.txt')
        self.model = {'services': {'dev': {'container_name': 'legacy-client', 'environment': {
            'CLAUDE_PROFILE': 'client', 'CODEX_PROFILE': 'research', 'GEMINI_PROFILE': 'client', 'GH_PROFILE': 'client'},
            'volumes': [{'type': 'bind', 'source': str(self.source / 'workspaces/client'), 'target': '/workspace'},
                        {'type': 'bind', 'source': str(self.base), 'target': '/ext/external'}]}}}
        self.root_patch = patch.object(app, 'ROOT', self.dest); self.root_patch.start()
        self.port_patch = patch.object(app, 'port_available', return_value=True); self.port_patch.start()
        self.execute = app.execute
        def execute(args, **kwargs):
            if args[:2] == ['docker', 'compose']:
                return json.dumps(self.model)
            return self.execute(args, **kwargs)
        self.exec_patch = patch.object(app, 'execute', side_effect=execute); self.exec_patch.start()
        self.running_patch = patch.object(migration, 'running_sources', return_value=[]); self.running_patch.start()
        self.output = contextlib.redirect_stdout(io.StringIO()); self.output.__enter__()

    def tearDown(self):
        self.output.__exit__(None, None, None)
        self.running_patch.stop(); self.exec_patch.stop(); self.port_patch.stop(); self.root_patch.stop()
        self.temp.cleanup()

    def test_preview_never_writes_or_copies_credentials(self):
        migration.migrate([str(self.source)], app)
        self.assertFalse((self.dest / '.dev-envs').exists())
        self.assertFalse((self.dest / 'vault/codex').exists())
        self.assertEqual((self.source / 'vault/codex/research/auth.json').read_text(), 'SENTINEL-AUTH')

    def test_independent_copy_preserves_source_and_translates_associations(self):
        migration.migrate([str(self.source), '--apply', '--no-commands'], app)
        self.assertEqual(app.active_profiles('client')['codex'], 'research')
        copied = self.dest / 'workspaces/client/project.txt'
        copied.write_text('Changed copied project')
        self.assertEqual((self.source / 'workspaces/client/project.txt').read_text(), 'Original project')
        self.assertEqual((self.dest / 'vault/codex/research/auth.json').read_text(), 'SENTINEL-AUTH')
        self.assertEqual((self.dest / 'vault/codex/research/local-link').resolve(), copied)
        self.assertEqual(app.env_config('client')['mounts'][0]['alias'], 'external')
        self.assertEqual(app.settings()['default_env'], 'client')
        self.assertFalse((self.dest / '.git').exists())

    def test_existing_destination_is_not_overwritten(self):
        app.atomic_json(self.dest / '.dev-envs/settings.json', {'namespace': 'existing', 'image': 'test'})
        with self.assertRaises(ValueError): migration.migrate([str(self.source), '--apply'], app)
        self.assertFalse((self.dest / 'vault/codex').exists())

    def test_running_source_requires_explicit_stop_flag(self):
        with patch.object(migration, 'running_sources', return_value=['legacy-client']), self.assertRaises(ValueError):
            migration.migrate([str(self.source), '--apply'], app)
        self.assertFalse((self.dest / 'vault/codex').exists())

    def test_optional_home_links_are_confined_and_recreated(self):
        vault = self.base / 'vault'; home = self.base / 'home'
        (vault / 'shared/tool').mkdir(parents=True); home.mkdir()
        config = vault / 'shared/home-links.json'
        config.write_text(json.dumps({'.config/tool': str(vault / 'shared/tool')}))
        env = dict(os.environ, VAULT_ROOT=str(vault), DEV_HOME=str(home))
        subprocess.run(['python3', str(ROOT / 'docker/home-links.py')], env=env, check=True)
        self.assertEqual((home / '.config/tool').resolve(), vault / 'shared/tool')
        config.write_text(json.dumps({'../escape': str(vault / 'shared/tool')}))
        result = subprocess.run(['python3', str(ROOT / 'docker/home-links.py')], env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.base / 'escape').exists())


if __name__ == '__main__':
    unittest.main()
