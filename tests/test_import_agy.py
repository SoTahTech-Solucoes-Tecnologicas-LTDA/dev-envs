"""Native file credential import, with fake tokens and a disposable home."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('import_agy', Path(__file__).resolve().parents[1] / 'lib/import_agy.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ImportAgyTests(unittest.TestCase):
    def test_import_is_private_preserves_source_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / '.gemini/antigravity-cli/antigravity-oauth-token'
            source.parent.mkdir(parents=True)
            raw = json.dumps({'token': {'refresh_token': 'FAKE-REFRESH-TOKEN'}})
            source.write_text(raw)
            dest = root / 'vault/agy/test/.gemini/antigravity-cli'
            with patch.object(Path, 'home', return_value=root), patch('sys.argv', ['import_agy', str(dest)]):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    module.main()
                self.assertNotIn('FAKE-REFRESH-TOKEN', output.getvalue())
                result = dest / source.name
                self.assertEqual(result.read_text(), raw)
                self.assertEqual(result.stat().st_mode & 0o777, 0o600)
                self.assertEqual(source.read_text(), raw)
                with self.assertRaises(SystemExit):
                    module.main()
                self.assertEqual(result.read_text(), raw)

    def test_invalid_credential_is_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / '.gemini/antigravity-cli/antigravity-oauth-token'
            source.parent.mkdir(parents=True)
            source.write_text('{"token": {}}')
            dest = root / 'destination'
            with patch.object(Path, 'home', return_value=root), patch('sys.argv', ['import_agy', str(dest)]):
                with self.assertRaises(SystemExit):
                    module.main()
            self.assertFalse(dest.exists())
