"""Exercise actual container Bash scripts against a disposable home and vault."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'docker/container-scripts'


class ContainerScripts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.home = self.base / 'home'; self.home.mkdir()
        self.vault = self.base / 'vault'; self.vault.mkdir()
        self.bin = self.base / 'bin'; self.bin.mkdir()
        # The real entrypoint is exercised; only package synchronization is stubbed
        # because dev-pkg deliberately uses production /vault paths.
        (self.bin / 'dev-pkg').write_text('#!/usr/bin/env bash\nexit 0\n')
        (self.bin / 'dev-pkg').chmod(0o755)
        self.env = dict(os.environ, DEV_HOME=str(self.home), VAULT_ROOT=str(self.vault),
                        DEV_COMMON=str(SCRIPTS / 'dev-common.sh'), ENV_NAME='sample',
                        CLAUDE_PROFILE='account-a', CODEX_PROFILE='account-a',
                        GEMINI_PROFILE='account-a', GH_PROFILE='account-a',
                        DEV_AUTO_EXTENSIONS='false', DEV_HOME_LINKS_SCRIPT=str(ROOT / 'docker/home-links.py'),
                        PATH=str(self.bin) + ':' + str(SCRIPTS) + ':' + os.environ['PATH'])

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, script, *args):
        return subprocess.check_output(['bash', str(script), *args], env=self.env, text=True, stderr=subprocess.PIPE).strip()

    def start(self):
        self.run_script(ROOT / 'docker/entrypoint.sh', 'true')

    def test_entrypoint_is_idempotent_and_creates_only_selected_accounts(self):
        self.start(); self.start()
        self.assertEqual((self.home / '.codex').resolve(), self.vault / 'codex/account-a')
        self.assertEqual([p.name for p in (self.vault / 'codex').iterdir()], ['account-a'])
        self.assertEqual((self.home / '.ssh').resolve(), self.vault / 'ssh/account-a')
        state = self.vault / '_state/sample.env'
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)

    def test_persistent_switch_survives_restart_without_changing_other_accounts(self):
        self.start()
        self.run_script(SCRIPTS / 'cli-profile', 'add', 'codex', 'account-b')
        self.run_script(SCRIPTS / 'switch-cli', 'codex', 'account-b')
        self.start()
        self.assertEqual((self.home / '.codex').resolve(), self.vault / 'codex/account-b')
        self.assertEqual((self.home / '.claude').resolve(), self.vault / 'claude/account-a')

    def test_cli_run_preserves_literal_arguments_and_clears_tokens(self):
        self.start()
        self.env['OPENAI_API_KEY'] = 'sentinel-token'
        literal = '$(never-executed) with spaces'
        result = self.run_script(SCRIPTS / 'cli-run', 'codex', 'account-a', 'bash', '-c',
                                 'test -z "${OPENAI_API_KEY:-}"; printf "%s|%s" "$CODEX_HOME" "$1"', '_', literal)
        self.assertEqual(result, str(self.vault / 'codex/account-a') + '|' + literal)

    def test_state_cannot_execute_shell(self):
        self.start()
        state = self.vault / '_state/sample.env'
        marker = self.base / 'never-created'
        state.write_text('CODEX_PROFILE=$(touch ' + str(marker) + ')\n')
        with self.assertRaises(subprocess.CalledProcessError): self.start()
        self.assertFalse(marker.exists())

    def test_profile_traversal_rejected_before_directory_creation(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_script(SCRIPTS / 'cli-profile', 'add', 'codex', '../outside')
        self.assertFalse((self.vault / 'outside').exists())

    def test_git_config_starts_without_personal_identity_or_unrestricted_trust(self):
        self.start()
        config = (self.vault / 'gh/account-a/.gitconfig').read_text()
        self.assertIn('!gh auth git-credential', config)
        self.assertNotIn('[user]', config)
        self.assertNotIn('safe', config)

    def test_use_cli_reset_returns_to_persistent_links(self):
        self.start()
        self.run_script(SCRIPTS / 'cli-profile', 'add', 'codex', 'account-b')
        self.run_script(SCRIPTS / 'switch-cli', 'codex', 'account-b')
        self.run_script(SCRIPTS / 'dev-bashrc.sh')
        command = ('source "$1"; use-cli codex account-a; test "$CODEX_HOME" = "$VAULT_ROOT/codex/account-a"; '
                   'use-cli reset; test "$CODEX_HOME" = "$DEV_HOME/.codex"; '
                   'test "$(readlink -f "$CODEX_HOME")" = "$VAULT_ROOT/codex/account-b"')
        subprocess.run(['bash', '-c', command, '_', str(SCRIPTS / 'dev-bashrc.sh')], env=self.env, check=True)


if __name__ == '__main__':
    unittest.main()
