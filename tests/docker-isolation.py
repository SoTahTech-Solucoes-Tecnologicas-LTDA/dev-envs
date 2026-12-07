#!/usr/bin/env python3
"""Full-image integration. Uses only temporary empty vaults and unique projects."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request
import uuid

SOURCE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('dev_envs', SOURCE / 'lib/dev_envs.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


def run(*args, **kwargs):
    return subprocess.check_output([str(a) for a in args], text=True, **kwargs).strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--image', default='dev-envs-validation:local')
    opts = parser.parse_args()
    tag = 'dev-envs-check-' + uuid.uuid4().hex[:8]
    projects = []
    with tempfile.TemporaryDirectory(prefix=tag) as tmp:
        base = Path(tmp)
        base.chmod(0o755)
        app.ROOT = base
        app.atomic_json(base / '.dev-envs/settings.json',
                        {'version': 1, 'namespace': tag, 'image': opts.image})
        try:
            for env in ('one', 'two'):
                app.new_env(env)
                name = app.container_name(env)
                model = app.compose_model(env)
                dev, daemon = model['services']['dev'], model['services']['docker']
                dev.pop('build')
                dev['environment']['DEV_AUTO_EXTENSIONS'] = 'false'
                # Ephemeral loopback port avoids external development services.
                daemon['ports'] = [{'target': 8080, 'published': '0', 'host_ip': '127.0.0.1', 'protocol': 'tcp'}]
                config = base / (env + '.json')
                config.write_text(json.dumps(model).replace('$', '$$'))
                compose = ['docker', 'compose', '-p', name, '-f', str(config)]
                projects.append(compose)
                run(*compose, 'up', '-d', '--wait', '--wait-timeout', '180')
                assert run('docker', 'exec', name, 'docker', 'info', '--format', '{{.Name}}') == name + '-docker'
                assert run('docker', 'exec', name + '-docker', 'docker', 'info', '--format', '{{.Name}}') == name + '-docker'
                daemon_cfg = json.loads(run('docker', 'exec', name + '-docker', 'cat', '/etc/docker/daemon.json'))
                assert daemon_cfg['builder']['gc']['defaultKeepStorage'] == '10GB'
                assert not run('docker', 'exec', name, 'docker', 'ps', '-aq')
                assert run('docker', 'exec', name, 'id', '-u') == str(os.getuid())
                for binary in ('node', 'npm', 'python3', 'uv', 'claude', 'codex', 'agy', 'gh', 'docker'):
                    result = run('docker', 'exec', name, binary, '--version')
                    assert result, binary
                print('PASS: image tools, UID and separate healthy daemon:', name, flush=True)

            name = app.container_name('one')
            second = app.container_name('two')
            run('docker', 'exec', name, 'cli-profile', 'add', 'codex', 'alternate')
            run('docker', 'exec', name, 'switch-cli', 'codex', 'alternate')
            assert app.active_profiles('one')['codex'] == 'alternate'
            assert run('docker', 'exec', name, 'readlink', '/home/vscode/.codex') == '/vault/codex/alternate'
            assert run('docker', 'exec', second, 'readlink', '/home/vscode/.codex') == '/vault/codex/two'
            run('docker', 'exec', name, 'cli-run', 'codex', 'one', 'bash', '-c',
                'test "$CODEX_HOME" = /vault/codex/one')
            run('docker', 'exec', name, 'bash', '-lc',
                'use-cli codex one; test "$CODEX_HOME" = /vault/codex/one; use-cli reset; test "$CODEX_HOME" = /home/vscode/.codex')
            literal = '$(this-is-literal) with spaces'
            assert run('docker', 'exec', name, 'cli-run', 'codex', 'one', 'printf', '%s', literal) == literal
            app.identity('one', 'Test Developer', 'dev@example.com')
            assert run('docker', 'exec', name, 'git', 'config', '--global', 'user.email') == 'dev@example.com'
            assert run('docker', 'exec', name, 'git', 'config', '--global', '--get-all', 'credential.https://github.com.helper') == '!gh auth git-credential'
            run('docker', 'exec', name, 'bash', '-lc', 'test -d "$UV_TOOL_DIR"; test -d "$NPM_CONFIG_PREFIX"; test "$UV_CACHE_DIR" = /vault/shared/cache/uv; test -d "$UV_CACHE_DIR"; command -v uv')
            # Exercise entrypoint persistence across a full dev-service recreation.
            run(*projects[0], 'up', '-d', '--force-recreate', '--no-deps', 'dev')
            for attempt in range(30):
                try:
                    assert run('docker', 'exec', name, 'readlink', '/home/vscode/.codex') == '/vault/codex/alternate'
                    break
                except (AssertionError, subprocess.CalledProcessError):
                    if attempt == 29: raise
                    time.sleep(1)
            print('PASS: profile switching, temporary context, literal arguments, Git identity, recreation', flush=True)

            workspace = base / 'workspaces/one'
            (workspace / 'index.html').write_text(tag)
            (workspace / 'Dockerfile').write_text('FROM alpine:latest\nCOPY index.html /image-marker\n')
            server = ("while true; do { printf 'HTTP/1.0 200 OK\\r\\nContent-Length: "
                      + str(len(tag)) + "\\r\\n\\r\\n'; cat /site/index.html; } | nc -l -p 8080; done")
            (workspace / 'compose.yml').write_text(json.dumps({'services': {'web': {
                'build': '.', 'image': 'isolation-check:local',
                'container_name': 'isolation-check-child', 'command': ['sh', '-c', server],
                'volumes': ['/workspace:/site:ro'], 'ports': ['8080:8080']}}}))
            archive = base / 'alpine.tar'
            run('docker', 'save', '-o', archive, 'alpine:latest')
            with archive.open('rb') as data:
                run('docker', 'exec', '-i', name, 'docker', 'load', stdin=data)
            run('docker', 'exec', name, 'docker', 'compose', '-f', '/workspace/compose.yml', 'up', '-d', '--build')
            assert run('docker', 'exec', name, 'docker', 'exec', 'isolation-check-child', 'cat', '/image-marker') == tag
            port = run(*projects[0], 'port', 'docker', '8080')
            for attempt in range(30):
                try:
                    with urllib.request.urlopen('http://' + port, timeout=2) as response:
                        assert response.read().decode() == tag
                    break
                except OSError:
                    if attempt == 29: raise
                    time.sleep(1)
            assert not run('docker', 'exec', second, 'docker', 'ps', '-aq')
            host_names = run('docker', 'ps', '-a', '--format', '{{.Names}}').splitlines()
            assert 'isolation-check-child' not in host_names
            run(*projects[0], 'restart', 'docker')
            for attempt in range(60):
                try:
                    run('docker', 'exec', name, 'docker', 'info', stderr=subprocess.DEVNULL)
                    break
                except subprocess.CalledProcessError:
                    if attempt == 59: raise
                    time.sleep(1)
            assert run('docker', 'exec', name, 'docker', 'image', 'ls', '-q', 'isolation-check:local')
            print('PASS: nested build, Compose, bind mount, HTTP, sibling/host separation, Docker persistence', flush=True)
        finally:
            for compose in reversed(projects):
                subprocess.run([*compose, 'down', '-v', '--remove-orphans'], check=True)


if __name__ == '__main__':
    main()
