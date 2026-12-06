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
                        AGY_PROFILE='account-a', GH_PROFILE='account-a',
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

    def test_agy_switch_persists_and_temporary_mismatch_is_rejected(self):
        self.start()
        self.run_script(SCRIPTS / 'cli-profile', 'add', 'agy', 'account-b')
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_script(SCRIPTS / 'cli-run', 'agy', 'account-b', 'true')
        self.run_script(SCRIPTS / 'switch-cli', 'agy', 'account-b')
        self.start()
        self.assertEqual((self.home / '.gemini').resolve(), self.vault / 'agy/account-b/.gemini')
        self.env['GEMINI_API_KEY'] = 'sentinel'
        self.run_script(SCRIPTS / 'cli-run', 'agy', 'account-b', 'bash', '-c',
                        'test "$AGY_CLI_FORCE_FILE_TOKEN_STORAGE" = 1; test -z "${GEMINI_API_KEY:-}"')
        self.assertEqual((self.home / '.codex').resolve(), self.vault / 'codex/account-a')

    def test_agy_login_passes_explicit_profile_without_switching_active_account(self):
        self.start()
        binary = self.bin / 'agy'
        binary.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$AGY_CLI_FORCE_FILE_TOKEN_STORAGE" "$@"\n')
        binary.chmod(0o755)
        result = self.run_script(SCRIPTS / 'cli-login', 'agy', 'account-b')
        self.assertIn('1\nacp\n--gemini-dir\n' + str(self.vault / 'agy/account-b/.gemini') + '\n--login', result)
        self.assertEqual((self.home / '.gemini').resolve(), self.vault / 'agy/account-a/.gemini')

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

    def test_ssh_alias_insteadof_works_with_container_git_ssh_command(self):
        self.start()
        gitfile = self.vault / 'gh/account-a/.gitconfig'
        subprocess.run(['git', 'config', '--file', str(gitfile), '--add',
                        'url.git@github.com:.insteadOf', 'git@github-alias:'], check=True)
        log = self.base / 'ssh-call.log'
        ssh_stub = self.bin / 'ssh'
        ssh_stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "{log}"\nexit 1\n')
        ssh_stub.chmod(0o755)
        command = 'source "$1"; git ls-remote git@github-alias:org/repo.git'
        subprocess.run(['bash', '-c', command, '_', str(SCRIPTS / 'dev-bashrc.sh')],
                       env=self.env, capture_output=True)
        recorded = log.read_text()
        self.assertIn('-F /dev/null', recorded)
        self.assertIn(str(self.home / '.ssh/id_ed25519'), recorded)
        self.assertIn('git@github.com', recorded)

    def test_entrypoint_and_bashrc_configure_shared_caches_and_local_rust(self):
        self.start()
        for sub in ('uv', 'pip', 'npm'):
            self.assertTrue((self.vault / 'shared/cache' / sub).is_dir())
        command = (
            'source "$1"; '
            'printf "%s\\n%s\\n%s\\n%s\\n%s\\n%s\\n%s" '
            '"$UV_CACHE_DIR" "$UV_LINK_MODE" "$PIP_CACHE_DIR" '
            '"$NPM_CONFIG_CACHE" "$CARGO_HOME" "$RUSTUP_HOME" "$PATH"'
        )
        out = subprocess.check_output(
            ['bash', '-c', command, '_', str(SCRIPTS / 'dev-bashrc.sh')],
            env=self.env, text=True,
        ).splitlines()
        self.assertEqual(out[0], str(self.vault / 'shared/cache/uv'))
        self.assertEqual(out[1], 'copy')
        self.assertEqual(out[2], str(self.vault / 'shared/cache/pip'))
        self.assertEqual(out[3], str(self.vault / 'shared/cache/npm'))
        self.assertEqual(out[4], str(self.vault / '_local/sample/cargo'))
        self.assertEqual(out[5], str(self.vault / '_local/sample/rustup'))
        self.assertIn(str(self.vault / '_local/sample/cargo/bin'), out[6].split(':'))


if __name__ == '__main__':
    unittest.main()
