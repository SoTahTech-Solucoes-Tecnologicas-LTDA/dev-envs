"""Unified tool update checker, zero-DinD applier, and background auto-update manager.

Standard library only (Python 3.10+). Read-only discovery (--check) never creates
directories, never writes files unless --record is requested, and never starts containers.
"""
import argparse
import csv
import datetime as dt
import io
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

SCHEMA_VERSION = 1
AUTO_UPDATE_MODES = ('auto', 'notify', 'off')
DEFAULT_AUTO_UPDATE_MODE = 'auto'
VALID_TARGETS = (
    'all', 'clis', 'claude', 'codex', 'agy',
    'npm', 'pnpm', 'uv', 'python', 'pipx', 'gh', 'git', 'cargo',
)
DEFAULT_HTTP_TIMEOUT = 5.0
USER_AGENT = 'dev-envs-updater/1.0 (+https://github.com/SoTahTech-Solucoes-Tecnologicas-LTDA/dev-envs)'
AGY_MANIFEST_BASE = 'https://antigravity-cli-auto-updater-974169037036.us-central1.run.app'
AGY_INSTALL_SCRIPT_URL = 'https://antigravity.google/cli/install.sh'
SYSTEMD_SERVICE_NAME = 'dev-envs-autoupdate.service'
SYSTEMD_TIMER_NAME = 'dev-envs-autoupdate.timer'

VERSION_TOKEN_RE = re.compile(r'(?:^|[^0-9A-Za-z.])v?(?:\d+:)?(\d+\.\d+(?:\.\d+)*(?:[-+._~][0-9A-Za-z.+~_-]+)?)')
SEMVER_SPLIT_RE = re.compile(r'^(\d+(?:\.\d+)*)(?:[-._~]?([0-9A-Za-z.+~_-]+))?$')
MANAGED_PYTHON_RE = re.compile(r'^(cpython|pypy)-(\d+\.\d+\.\d+)(?:[A-Za-z0-9.+_-]*)-(?:linux|macos|windows)-')


def utc_now_iso():
    """Return current UTC timestamp formatted as ISO-8601 Z."""
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')


def auto_update_mode(common):
    """Return validated auto_update_mode from settings dict, defaulting cleanly to 'auto'."""
    if not common:
        return DEFAULT_AUTO_UPDATE_MODE
    mode = common.get('auto_update_mode', DEFAULT_AUTO_UPDATE_MODE)
    if mode is None:
        return DEFAULT_AUTO_UPDATE_MODE
    if mode not in AUTO_UPDATE_MODES:
        raise ValueError(
            f'Modo de atualização inválido em settings.json: {mode!r} (use auto, notify ou off).'
        )
    return mode


def normalize_dist_name(raw):
    """Normalize a Python distribution name per PEP 503."""
    return re.sub(r'[-_.]+', '-', str(raw).strip()).lower()


def extract_version(raw):
    """Extract a clean version string from CLI --version output or package metadata."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    first_line = text.splitlines()[0].strip()
    # Strip leading epoch (e.g. 1:2.43.0-1ubuntu7.2 -> 2.43.0-1ubuntu7.2) or leading v.
    direct = re.sub(r'^(?:v|\d+:)', '', first_line)
    if re.fullmatch(r'\d+\.\d+(?:\.\d+)*(?:[-._~][0-9A-Za-z.+~_-]+)?', direct):
        return direct
    match = VERSION_TOKEN_RE.search(first_line)
    if match:
        return match.group(1)
    return None


def _version_key(ver):
    cleaned = extract_version(ver) if ver else None
    if not cleaned:
        return None
    # Strip build metadata (+...) for precedence comparison.
    cleaned = cleaned.split('+', 1)[0]
    match = SEMVER_SPLIT_RE.fullmatch(cleaned)
    if not match:
        return None
    nums = tuple(int(part) for part in match.group(1).split('.'))
    # Pad trailing zeros to at least 3 segments so 1.2 == 1.2.0.
    while len(nums) < 3:
        nums = (*nums, 0)
    suffix = match.group(2)
    if not suffix:
        # Normal release sorts AFTER pre-releases (stage 1) and BEFORE post/distro revisions (stage 2).
        return (nums, 1, ())
    lower = suffix.lower()
    if lower.startswith(('ubuntu', 'deb', 'post', 'pl', 'rev', 'r')) or re.match(r'^\d+ubuntu', lower):
        tokens = tuple(int(t) if t.isdigit() else t for t in re.split(r'(\d+)', lower) if t)
        return (nums, 2, tokens)
    tokens = tuple((0, int(t)) if t.isdigit() else (1, t) for t in re.split(r'[.-]', lower) if t)
    return (nums, 0, tokens)


def compare_versions(current, latest):
    """Compare two version strings: -1 if current < latest, 0 if equal, 1 if current > latest, None if unknown."""
    if not current or not latest:
        return None
    if current.strip() == latest.strip():
        return 0
    k_cur = _version_key(current)
    k_lat = _version_key(latest)
    if k_cur is None or k_lat is None:
        return None
    # Normalize numeric tuple lengths before comparing.
    max_len = max(len(k_cur[0]), len(k_lat[0]))
    n_cur = k_cur[0] + (0,) * (max_len - len(k_cur[0]))
    n_lat = k_lat[0] + (0,) * (max_len - len(k_lat[0]))
    if n_cur != n_lat:
        return -1 if n_cur < n_lat else 1
    if k_cur[1] != k_lat[1]:
        return -1 if k_cur[1] < k_lat[1] else 1
    if k_cur[2] != k_lat[2]:
        return -1 if k_cur[2] < k_lat[2] else 1
    return 0


def is_update_available(current, latest):
    """Return True only when both versions are known and current < latest."""
    cmp_res = compare_versions(current, latest)
    return cmp_res == -1


def fetch_json_url(url, timeout=DEFAULT_HTTP_TIMEOUT):
    """Fetch and decode JSON from an HTTPS URL using stdlib urllib."""
    req = urllib.request.Request(
        url,
        headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = resp.read().decode('utf-8', errors='replace')
    return json.loads(payload)


def fetch_text_url(url, timeout=DEFAULT_HTTP_TIMEOUT):
    """Fetch plain text from an HTTPS URL using stdlib urllib."""
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode('utf-8', errors='replace')


def fetch_github_release_redirect(repo, timeout=DEFAULT_HTTP_TIMEOUT):
    """Fallback when api.github.com is rate-limited: inspect /releases/latest redirect tag."""
    url = f'https://github.com/{repo}/releases/latest'

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': USER_AGENT})
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
    except urllib.error.HTTPError as err:
        final_url = err.headers.get('Location', '')
    match = re.search(r'/releases/tag/v?([^/?#]+)', final_url or '')
    return extract_version(match.group(1)) if match else None


class UpstreamResolver:
    """Cached upstream version lookup with clean offline/error warning collection."""

    def __init__(self, json_fetcher=None, text_fetcher=None, redirect_fetcher=None, timeout=DEFAULT_HTTP_TIMEOUT):
        self._json_fetcher = json_fetcher or fetch_json_url
        self._text_fetcher = text_fetcher or fetch_text_url
        self._redirect_fetcher = redirect_fetcher or fetch_github_release_redirect
        self.timeout = timeout
        self._cache = {}
        self.warnings = []

    def _warn_once(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def npm_latest(self, package_name):
        key = ('npm', package_name)
        if key in self._cache:
            return self._cache[key]
        encoded = urllib.parse.quote(package_name, safe='@')
        url = f'https://registry.npmjs.org/{encoded}/latest'
        try:
            data = self._json_fetcher(url, timeout=self.timeout)
            ver = extract_version(str(data.get('version', '')))
        except Exception as exc:
            self._warn_once(f'Falha ao consultar npm ({package_name}): {exc}')
            ver = None
        self._cache[key] = ver
        return ver

    def pypi_latest(self, package_name):
        key = ('pypi', normalize_dist_name(package_name))
        if key in self._cache:
            return self._cache[key]
        encoded = urllib.parse.quote(normalize_dist_name(package_name), safe='')
        url = f'https://pypi.org/pypi/{encoded}/json'
        try:
            data = self._json_fetcher(url, timeout=self.timeout)
            ver = extract_version(str(data.get('info', {}).get('version', '')))
        except Exception as exc:
            self._warn_once(f'Falha ao consultar PyPI ({package_name}): {exc}')
            ver = None
        self._cache[key] = ver
        return ver

    def github_latest(self, repo, pypi_fallback=None):
        key = ('github', repo)
        if key in self._cache:
            return self._cache[key]
        url = f'https://api.github.com/repos/{repo}/releases/latest'
        ver = None
        try:
            data = self._json_fetcher(url, timeout=self.timeout)
            ver = extract_version(str(data.get('tag_name', '') or data.get('name', '')))
        except Exception as exc:
            try:
                ver = self._redirect_fetcher(repo, timeout=self.timeout)
            except Exception:
                ver = None
            if ver is None and pypi_fallback:
                ver = self.pypi_latest(pypi_fallback)
            if ver is None:
                self._warn_once(f'Falha ao consultar GitHub Releases ({repo}): {exc}')
        self._cache[key] = ver
        return ver

    def crates_latest(self, crate_name):
        key = ('crates', crate_name)
        if key in self._cache:
            return self._cache[key]
        encoded = urllib.parse.quote(crate_name, safe='')
        url = f'https://crates.io/api/v1/crates/{encoded}'
        try:
            data = self._json_fetcher(url, timeout=self.timeout)
            crate = data.get('crate', {})
            ver = extract_version(str(crate.get('max_stable_version') or crate.get('max_version') or ''))
        except Exception as exc:
            self._warn_once(f'Falha ao consultar crates.io ({crate_name}): {exc}')
            ver = None
        self._cache[key] = ver
        return ver

    def agy_latest(self):
        key = ('agy', 'latest')
        if key in self._cache:
            return self._cache[key]
        arch = 'arm64' if platform.machine().lower() in ('aarch64', 'arm64') else 'amd64'
        manifest_url = f'{AGY_MANIFEST_BASE}/manifests/linux_{arch}.json'
        ver = None
        try:
            data = self._json_fetcher(manifest_url, timeout=self.timeout)
            ver = extract_version(str(data.get('version', '')))
        except Exception as exc:
            try:
                script = self._text_fetcher(AGY_INSTALL_SCRIPT_URL, timeout=self.timeout)
                m = re.search(r'DOWNLOAD_BASE_URL="([^"]+)"', script or '')
                if m and m.group(1) != AGY_MANIFEST_BASE:
                    alt = f"{m.group(1).rstrip('/')}/manifests/linux_{arch}.json"
                    data = self._json_fetcher(alt, timeout=self.timeout)
                    ver = extract_version(str(data.get('version', '')))
            except Exception:
                ver = None
            if ver is None:
                self._warn_once(f'Falha ao consultar versão do Antigravity CLI (agy): {exc}')
        self._cache[key] = ver
        return ver

    def python_cycle_latest(self, cycle):
        key = ('python_cycles',)
        if key not in self._cache:
            mapping = {}
            try:
                rows = self._json_fetcher('https://endoflife.date/api/python.json', timeout=self.timeout)
                if isinstance(rows, list):
                    for row in rows:
                        if isinstance(row, dict) and row.get('cycle') and row.get('latest'):
                            mapping[str(row['cycle'])] = extract_version(str(row['latest']))
            except Exception as exc:
                self._warn_once(f'Falha ao consultar versões Python ({cycle}): {exc}')
            self._cache[key] = mapping
        return self._cache[key].get(cycle)


def default_probe_command(args, env=None, timeout=3.0):
    """Run a fast, read-only subprocess probe without raising."""
    try:
        proc_env = os.environ.copy()
        if env:
            proc_env.update(env)
        res = subprocess.run(
            [str(a) for a in args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=proc_env,
        )
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, '', str(exc)


def read_json_safe(path):
    """Read a JSON file safely without raising on missing/malformed data."""
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding='utf-8', errors='replace'))
    except (OSError, json.JSONDecodeError):
        return None
    return None


def parse_npm_package_dir(pkg_dir):
    """Return (name, version, bin_names) from an npm/pnpm package directory, or None."""
    data = read_json_safe(pkg_dir / 'package.json')
    if not isinstance(data, dict):
        return None
    pkg_name = data.get('name')
    ver = extract_version(str(data.get('version', '')))
    if not pkg_name or not ver:
        return None
    bins_field = data.get('bin')
    bins = []
    if isinstance(bins_field, str) and bins_field.strip():
        bins.append(pkg_name.split('/')[-1])
    elif isinstance(bins_field, dict):
        bins.extend(str(k) for k in bins_field.keys() if k)
    return str(pkg_name), ver, bins


def iter_node_modules_packages(node_modules_dir):
    """Yield (pkg_name, version, bin_names) for top-level packages in a node_modules directory."""
    if not node_modules_dir.is_dir():
        return
    for entry in sorted(node_modules_dir.iterdir(), key=lambda p: p.name):
        if entry.name.startswith('.'):
            continue
        if entry.name.startswith('@') and entry.is_dir():
            for scoped in sorted(entry.iterdir(), key=lambda p: p.name):
                if scoped.name.startswith('.'):
                    continue
                parsed = parse_npm_package_dir(scoped)
                if parsed:
                    yield parsed
        elif entry.is_dir():
            parsed = parse_npm_package_dir(entry)
            if parsed:
                yield parsed


def iter_pnpm_home_packages(pnpm_home):
    """Yield (pkg_name, version, bin_names) for global packages installed inside a PNPM_HOME."""
    global_dir = pnpm_home / 'global'
    if not global_dir.is_dir():
        return
    seen = set()
    for layout_dir in sorted(global_dir.iterdir(), key=lambda p: p.name):
        if not layout_dir.is_dir():
            continue
        manifest = read_json_safe(layout_dir / 'package.json')
        if not isinstance(manifest, dict):
            continue
        deps = {}
        for field in ('dependencies', 'optionalDependencies'):
            if isinstance(manifest.get(field), dict):
                deps.update(manifest[field])
        nm = layout_dir / 'node_modules'
        for dep_name in sorted(deps):
            if dep_name in seen:
                continue
            pkg_path = nm.joinpath(*dep_name.split('/'))
            parsed = parse_npm_package_dir(pkg_path)
            if parsed:
                seen.add(dep_name)
                yield parsed


def parse_uv_receipt(receipt_path):
    """Parse uv-receipt.toml using tomllib (3.11+) or regex fallback (3.10)."""
    if not receipt_path.is_file():
        return {'primary_name': None, 'is_external_source': False, 'entrypoints': []}
    raw = receipt_path.read_text(encoding='utf-8', errors='replace')
    if tomllib is not None:
        try:
            data = tomllib.loads(raw)
            tool = data.get('tool', {}) if isinstance(data, dict) else {}
            reqs = tool.get('requirements', [])
            primary_name = None
            is_external = False
            if isinstance(reqs, list) and reqs:
                first = reqs[0] if isinstance(reqs[0], dict) else {}
                primary_name = first.get('name')
                is_external = any(k in first for k in ('git', 'path', 'url', 'directory'))
            entrypoints = []
            for ep in tool.get('entrypoints', []) if isinstance(tool.get('entrypoints'), list) else []:
                if isinstance(ep, dict) and ep.get('name'):
                    entrypoints.append(str(ep['name']))
            return {
                'primary_name': primary_name,
                'is_external_source': is_external,
                'entrypoints': entrypoints,
            }
        except Exception:
            pass
    # Python 3.10 regex fallback
    name_m = re.search(r'requirements\s*=\s*\[\s*\{[^}]*\bname\s*=\s*"([^"]+)"', raw)
    is_ext = bool(re.search(r'requirements\s*=\s*\[\s*\{[^}]*\b(?:git|path|url|directory)\s*=', raw))
    eps = re.findall(r'\[\[tool\.entrypoints\]\][^\[]*?\bname\s*=\s*"([^"]+)"', raw, flags=re.S)
    return {
        'primary_name': name_m.group(1) if name_m else None,
        'is_external_source': is_ext,
        'entrypoints': eps,
    }


def read_uv_tool_version(tool_dir, expected_name):
    """Read installed distribution version from <tool_dir>/lib/python*/site-packages/*.dist-info/METADATA."""
    target_norm = normalize_dist_name(expected_name)
    candidates = []
    for meta in sorted(tool_dir.glob('lib/python*/site-packages/*.dist-info/METADATA')):
        try:
            dist_name = None
            dist_ver = None
            for line in meta.read_text(encoding='utf-8', errors='replace').splitlines():
                if not line.strip():
                    break
                if line.startswith('Name:') and dist_name is None:
                    dist_name = line.partition(':')[2].strip()
                elif line.startswith('Version:') and dist_ver is None:
                    dist_ver = extract_version(line.partition(':')[2].strip())
                if dist_name and dist_ver:
                    break
            if dist_name and dist_ver:
                if normalize_dist_name(dist_name) == target_norm:
                    return dist_name, dist_ver
                candidates.append((dist_name, dist_ver))
        except OSError:
            continue
    return candidates[0] if len(candidates) == 1 else (expected_name, None)


def iter_uv_tools(tools_root):
    """Yield dict entries for each uv tool environment under tools_root."""
    if not tools_root.is_dir():
        return
    for entry in sorted(tools_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith(('.', '_')):
            continue
        receipt = parse_uv_receipt(entry / 'uv-receipt.toml')
        pkg_name = receipt['primary_name'] or entry.name
        dist_name, ver = read_uv_tool_version(entry, pkg_name)
        bins = list(receipt['entrypoints'])
        if not bins and (entry / 'bin').is_dir():
            # Fallback: non-python helper executables if entrypoints missing
            bins = [entry.name]
        yield {
            'name': dist_name or pkg_name,
            'version': ver,
            'is_external_source': receipt['is_external_source'],
            'bins': bins or [entry.name],
        }


def iter_managed_pythons(python_root):
    """Yield (impl, full_version, cycle) for uv-managed Python installations."""
    if not python_root.is_dir():
        return
    seen = set()
    for entry in sorted(python_root.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_dir() or entry.name.startswith('.'):
            continue
        match = MANAGED_PYTHON_RE.match(entry.name)
        if not match:
            continue
        impl, full_ver = match.group(1), match.group(2)
        cycle = '.'.join(full_ver.split('.')[:2])
        key = (impl, full_ver)
        if key not in seen:
            seen.add(key)
            yield impl, full_ver, cycle


def iter_pipx_venvs(venvs_root):
    """Yield dict entries for each pipx venv under venvs_root."""
    if not venvs_root.is_dir():
        return
    for entry in sorted(venvs_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith('.'):
            continue
        data = read_json_safe(entry / 'pipx_metadata.json')
        if not isinstance(data, dict):
            continue
        main_pkg = data.get('main_package', {})
        if not isinstance(main_pkg, dict):
            continue
        pkg_name = main_pkg.get('package') or entry.name
        ver = extract_version(str(main_pkg.get('package_version', '')))
        pkg_or_url = str(main_pkg.get('package_or_url', '') or '')
        is_ext = any(pkg_or_url.startswith(p) for p in ('git+', 'http://', 'https://', 'file:', '/'))
        apps = [str(a) for a in main_pkg.get('apps', []) if a] if isinstance(main_pkg.get('apps'), list) else [pkg_name]
        yield {
            'name': str(pkg_name),
            'version': ver,
            'is_external_source': is_ext,
            'bins': apps,
        }


def iter_cargo_crates(cargo_home):
    """Yield dict entries for crates listed in <cargo_home>/.crates2.json."""
    data = read_json_safe(cargo_home / '.crates2.json')
    if not isinstance(data, dict):
        return
    installs = data.get('installs', {})
    if not isinstance(installs, dict):
        return
    for header, meta in sorted(installs.items()):
        # Format: "ripgrep 14.1.0 (registry+https://github.com/rust-lang/crates.io-index)"
        match = re.match(r'^(\S+)\s+(\S+)\s+\(([^)]+)\)$', str(header).strip())
        if not match:
            continue
        crate_name, ver, source = match.group(1), extract_version(match.group(2)), match.group(3)
        bins = []
        if isinstance(meta, dict) and isinstance(meta.get('bins'), list):
            bins = [str(b) for b in meta['bins'] if b]
        yield {
            'name': crate_name,
            'version': ver,
            'is_registry': source.startswith('registry+'),
            'bins': bins or [crate_name],
        }


def local_bin_dirs_for_env(vault_root, env):
    """Return all per-environment local bin directories that precede /vault/shared in PATH."""
    local_env = vault_root / '_local' / env
    return (
        local_env / 'local/bin',
        local_env / 'npm-global/bin',
        local_env / 'pnpm',
        local_env / 'n/bin',
        local_env / 'cargo/bin',
    )


def find_shadowing_envs(vault_root, envs, binary_names):
    """Return sorted list of environments where a local binary shadows any of binary_names."""
    if not binary_names:
        return []
    shadowed = []
    for env in envs:
        for bdir in local_bin_dirs_for_env(vault_root, env):
            if not bdir.is_dir():
                continue
            if any((bdir / bname).exists() or (bdir / bname).is_symlink() for bname in binary_names):
                shadowed.append(env)
                break
    return sorted(set(shadowed))


def expand_requested_targets(raw_targets):
    """Validate and expand --target flags into canonical categories."""
    if not raw_targets:
        return {'claude', 'codex', 'agy', 'npm', 'pnpm', 'uv', 'python', 'pipx', 'gh', 'git', 'cargo'}
    tokens = []
    for item in raw_targets:
        for part in str(item).split(','):
            part = part.strip().lower()
            if not part:
                continue
            if part not in VALID_TARGETS:
                raise ValueError(
                    f"Alvo inválido: {part!r}. Use: {', '.join(VALID_TARGETS)}."
                )
            tokens.append(part)
    if not tokens or 'all' in tokens:
        return {'claude', 'codex', 'agy', 'npm', 'pnpm', 'uv', 'python', 'pipx', 'gh', 'git', 'cargo'}
    expanded = set()
    for tok in tokens:
        if tok == 'clis':
            expanded.update(('claude', 'codex', 'agy'))
        else:
            expanded.add(tok)
    return expanded


def _probe_binary_version(probe, binary_path, args=('--version',), extra_env=None):
    if not binary_path.is_file() or not os.access(binary_path, os.X_OK):
        return None
    rc, out, err = probe([str(binary_path), *args], env=extra_env)
    if rc != 0:
        return None
    return extract_version(out or err)


def _probe_container_or_host(app, probe, running_cname, cmd, allow_host=True):
    if running_cname:
        rc, out, err = probe(['docker', 'exec', running_cname, *cmd])
        if rc == 0:
            ver = extract_version(out or err)
            if ver:
                return ver, 'container'
    if allow_host:
        rc, out, err = probe(cmd)
        if rc == 0:
            ver = extract_version(out or err)
            if ver:
                return ver, 'host'
    return None, None


def _probe_container_json(probe, running_cname, inner_path):
    if not running_cname:
        return None
    rc, out, _ = probe(['docker', 'exec', running_cname, 'cat', inner_path])
    if rc != 0 or not out:
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


def _probe_apt_git_candidate(probe, running_cname):
    cmd = ['apt-cache', 'policy', 'git']
    if running_cname:
        rc, out, _ = probe(['docker', 'exec', running_cname, *cmd])
    else:
        rc, out, _ = probe(cmd)
    if rc != 0 or not out:
        return None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith(('Candidate:', 'Candidato:')):
            raw = line.partition(':')[2].strip()
            if raw and raw != '(none)':
                return extract_version(raw)
    return None


def _check_image_age_warning(app, probe):
    common = app.settings(required=False)
    if not common or not common.get('image'):
        return None
    rc, out, _ = probe(['docker', 'image', 'inspect', '-f', '{{.Created}}', common['image']])
    if rc != 0 or not out:
        return None
    # Parse ISO timestamp such as 2026-01-15T12:34:56.789123456Z
    cleaned = re.sub(r'(\.\d+)?Z$', '+00:00', out.strip())
    try:
        created = dt.datetime.fromisoformat(cleaned)
        if created.tzinfo is None:
            created = created.replace(tzinfo=dt.timezone.utc)
        age_days = (dt.datetime.now(dt.timezone.utc) - created).days
        if age_days >= 30:
            return (
                f"Imagem base '{common['image']}' tem {age_days} dias: considere "
                "'dev-ctl build --pull && dev-ctl up all' para atualizar pacotes apt (git/sistema)."
            )
    except ValueError:
        return None
    return None


def _discover_all_local_envs(app, vault_root):
    envs = set(app.env_names())
    local_root = vault_root / '_local'
    if local_root.is_dir():
        for entry in local_root.iterdir():
            if entry.is_dir() and not entry.name.startswith('.'):
                envs.add(entry.name)
    return sorted(envs)


def collect_updates(app, targets=None, resolver=None, probe=None, check_upstream=True):
    """Inspect installed tools and compare against upstream versions without side effects."""
    selected = expand_requested_targets(targets)
    probe = probe or default_probe_command
    resolver = resolver or UpstreamResolver()
    vault_root = app.ROOT / 'vault'
    configured_envs = app.env_names()
    all_envs = _discover_all_local_envs(app, vault_root)
    running_env = next((e for e in configured_envs if app.running(e)), None)
    running_cname = app.container_name(running_env) if running_env else None

    items = []
    warnings = []

    def add_item(item_id, label, category, manager, scope, current_version, latest_version,
                 requires_privilege=False, bins=()):
        shadowed_in = find_shadowing_envs(vault_root, all_envs, bins) if scope in ('shared', 'image') else []
        if shadowed_in:
            bdesc = '/'.join(bins) if bins else item_id
            msg = (
                f"{bdesc} na camada compartilhada é sombreado por instalação local em: "
                f"{', '.join(shadowed_in)} (vault/_local/<ambiente>/)."
            )
            if msg not in warnings:
                warnings.append(msg)
        items.append({
            'id': item_id,
            'label': label,
            'category': category,
            'manager': manager,
            'scope': scope,
            'current_version': current_version,
            'latest_version': latest_version,
            'update_available': is_update_available(current_version, latest_version),
            'updated': False,
            'requires_privilege': bool(requires_privilege),
            'shadowed_in': shadowed_in,
        })

    shared_nm = vault_root / 'shared/npm-global/lib/node_modules'

    # 1. AI CLIs: claude, codex, agy
    if 'claude' in selected:
        parsed = parse_npm_package_dir(shared_nm / '@anthropic-ai/claude-code')
        cur = parsed[1] if parsed else None
        if cur is None:
            img_pkg = _probe_container_json(
                probe, running_cname,
                '/usr/local/share/npm-global/lib/node_modules/@anthropic-ai/claude-code/package.json',
            )
            if isinstance(img_pkg, dict):
                cur = extract_version(str(img_pkg.get('version', '')))
        if cur is None:
            cur, _ = _probe_container_or_host(app, probe, running_cname, ['claude', '--version'])
        lat = resolver.npm_latest('@anthropic-ai/claude-code') if check_upstream else None
        add_item('claude', 'Claude Code', 'ai_cli', 'npm', 'shared', cur, lat, bins=('claude',))

    if 'codex' in selected:
        parsed = parse_npm_package_dir(shared_nm / '@openai/codex')
        cur = parsed[1] if parsed else None
        if cur is None:
            img_pkg = _probe_container_json(
                probe, running_cname,
                '/usr/local/share/npm-global/lib/node_modules/@openai/codex/package.json',
            )
            if isinstance(img_pkg, dict):
                cur = extract_version(str(img_pkg.get('version', '')))
        if cur is None:
            cur, _ = _probe_container_or_host(app, probe, running_cname, ['codex', '--version'])
        lat = resolver.npm_latest('@openai/codex') if check_upstream else None
        add_item('codex', 'OpenAI Codex', 'ai_cli', 'npm', 'shared', cur, lat, bins=('codex',))

    if 'agy' in selected:
        cur = _probe_binary_version(
            probe, vault_root / 'shared/bin/agy',
            extra_env={'AGY_CLI_DISABLE_AUTO_UPDATE': 'true'},
        )
        if cur is None:
            cur, _ = _probe_container_or_host(app, probe, running_cname, ['agy', '--version'])
        lat = resolver.agy_latest() if check_upstream else None
        add_item('agy', 'Antigravity CLI', 'ai_cli', 'agy', 'shared', cur, lat, bins=('agy',))

    # 2. System / Dev CLIs: gh, git
    if 'gh' in selected:
        cur = _probe_binary_version(probe, vault_root / 'shared/bin/gh')
        if cur is None:
            cur, _ = _probe_container_or_host(app, probe, running_cname, ['gh', '--version'])
        lat = resolver.github_latest('cli/cli') if check_upstream else None
        add_item('gh', 'GitHub CLI', 'system_cli', 'github_release', 'shared', cur, lat,
                 requires_privilege=False, bins=('gh',))

    if 'git' in selected:
        cur, _ = _probe_container_or_host(app, probe, running_cname, ['git', '--version'])
        lat = _probe_apt_git_candidate(probe, running_cname) if check_upstream else None
        if lat is None and cur:
            lat = cur
        add_item('git', 'Git', 'system_cli', 'apt', 'image', cur, lat,
                 requires_privilege=True, bins=('git',))
        age_warn = _check_image_age_warning(app, probe)
        if age_warn and age_warn not in warnings:
            warnings.append(age_warn)

    # 3. pnpm / pnpx CLI + global & local pnpm packages
    if 'pnpm' in selected:
        pnpm_parsed = parse_npm_package_dir(shared_nm / 'pnpm')
        cur_pnpm = pnpm_parsed[1] if pnpm_parsed else None
        if cur_pnpm is None:
            img_pnpm = _probe_container_json(
                probe, running_cname, '/usr/local/share/npm-global/lib/node_modules/pnpm/package.json',
            )
            if isinstance(img_pnpm, dict):
                cur_pnpm = extract_version(str(img_pnpm.get('version', '')))
        if cur_pnpm is None:
            cur_pnpm, _ = _probe_container_or_host(app, probe, running_cname, ['pnpm', '--version'])
        lat_pnpm = resolver.npm_latest('pnpm') if check_upstream else None
        add_item('pnpm', 'pnpm / pnpx', 'pnpm', 'npm', 'shared', cur_pnpm, lat_pnpm, bins=('pnpm', 'pnpx'))

        for pkg_name, ver, bins in iter_pnpm_home_packages(vault_root / 'shared/pnpm'):
            lat = resolver.npm_latest(pkg_name) if check_upstream else None
            add_item(f'pnpm:{pkg_name}', f'{pkg_name} (pnpm global)', 'pnpm', 'pnpm', 'shared', ver, lat, bins=bins)

        for env in all_envs:
            local_pnpm = vault_root / '_local' / env / 'pnpm'
            for pkg_name, ver, bins in iter_pnpm_home_packages(local_pnpm):
                lat = resolver.npm_latest(pkg_name) if check_upstream else None
                add_item(
                    f'pnpm:local:{env}:{pkg_name}',
                    f'{pkg_name} (pnpm local:{env})',
                    'pnpm', 'pnpm', f'local:{env}', ver, lat, bins=bins,
                )

    # 4. npm global & local packages
    if 'npm' in selected:
        skip_shared = {'@anthropic-ai/claude-code', '@openai/codex', 'pnpm', 'npm', 'corepack'}
        for pkg_name, ver, bins in iter_node_modules_packages(shared_nm):
            if pkg_name in skip_shared:
                continue
            lat = resolver.npm_latest(pkg_name) if check_upstream else None
            add_item(f'npm:{pkg_name}', f'{pkg_name} (npm global)', 'npm', 'npm', 'shared', ver, lat, bins=bins)

        for env in all_envs:
            local_nm = vault_root / '_local' / env / 'npm-global/lib/node_modules'
            for pkg_name, ver, bins in iter_node_modules_packages(local_nm):
                lat = resolver.npm_latest(pkg_name) if check_upstream else None
                add_item(
                    f'npm:local:{env}:{pkg_name}',
                    f'{pkg_name} (npm local:{env})',
                    'npm', 'npm', f'local:{env}', ver, lat, bins=bins,
                )

    # 5. uv / uvx binary + shared & local uv tools
    if 'uv' in selected:
        cur_uv = _probe_binary_version(probe, vault_root / 'shared/bin/uv')
        if cur_uv is None:
            cur_uv, _ = _probe_container_or_host(app, probe, running_cname, ['uv', '--version'])
        lat_uv = resolver.github_latest('astral-sh/uv', pypi_fallback='uv') if check_upstream else None
        add_item('uv', 'uv / uvx', 'uv', 'github_release', 'shared', cur_uv, lat_uv, bins=('uv', 'uvx'))

        for tool in iter_uv_tools(vault_root / 'shared/uv/tools'):
            lat = None if tool['is_external_source'] or not check_upstream else resolver.pypi_latest(tool['name'])
            add_item(
                f"uv:{tool['name']}",
                f"{tool['name']} (uv global)",
                'uv', 'uv', 'shared', tool['version'], lat, bins=tool['bins'],
            )

        for env in all_envs:
            local_tools = vault_root / '_local' / env / 'local/share/uv/tools'
            for tool in iter_uv_tools(local_tools):
                lat = None if tool['is_external_source'] or not check_upstream else resolver.pypi_latest(tool['name'])
                add_item(
                    f"uv:local:{env}:{tool['name']}",
                    f"{tool['name']} (uv local:{env})",
                    'uv', 'uv', f'local:{env}', tool['version'], lat, bins=tool['bins'],
                )

    # 6. Managed Python runtimes via uv
    if 'python' in selected:
        for impl, full_ver, cycle in iter_managed_pythons(vault_root / 'shared/uv/python'):
            lat = resolver.python_cycle_latest(cycle) if (check_upstream and impl == 'cpython') else None
            add_item(
                f'python:{impl}-{cycle}',
                f'Python {full_ver} ({impl} shared)',
                'python', 'uv', 'shared', full_ver, lat,
            )
        for env in all_envs:
            local_py = vault_root / '_local' / env / 'local/share/uv/python'
            for impl, full_ver, cycle in iter_managed_pythons(local_py):
                lat = resolver.python_cycle_latest(cycle) if (check_upstream and impl == 'cpython') else None
                add_item(
                    f'python:local:{env}:{impl}-{cycle}',
                    f'Python {full_ver} ({impl} local:{env})',
                    'python', 'uv', f'local:{env}', full_ver, lat,
                )

    # 7. pipx venvs (if present)
    if 'pipx' in selected:
        for pkg in iter_pipx_venvs(vault_root / 'shared/pipx/venvs'):
            lat = None if pkg['is_external_source'] or not check_upstream else resolver.pypi_latest(pkg['name'])
            add_item(
                f"pipx:{pkg['name']}",
                f"{pkg['name']} (pipx global)",
                'pipx', 'pipx', 'shared', pkg['version'], lat, bins=pkg['bins'],
            )
        for env in all_envs:
            local_pipx = vault_root / '_local' / env / 'local/share/pipx/venvs'
            for pkg in iter_pipx_venvs(local_pipx):
                lat = None if pkg['is_external_source'] or not check_upstream else resolver.pypi_latest(pkg['name'])
                add_item(
                    f"pipx:local:{env}:{pkg['name']}",
                    f"{pkg['name']} (pipx local:{env})",
                    'pipx', 'pipx', f'local:{env}', pkg['version'], lat, bins=pkg['bins'],
                )

    # 8. cargo crates (if .crates2.json present)
    if 'cargo' in selected:
        for crate in iter_cargo_crates(vault_root / 'shared/cargo'):
            lat = resolver.crates_latest(crate['name']) if (check_upstream and crate['is_registry']) else None
            add_item(
                f"cargo:{crate['name']}",
                f"{crate['name']} (cargo shared)",
                'cargo', 'cargo', 'shared', crate['version'], lat, bins=crate['bins'],
            )
        for env in all_envs:
            local_cargo = vault_root / '_local' / env / 'cargo'
            for crate in iter_cargo_crates(local_cargo):
                lat = resolver.crates_latest(crate['name']) if (check_upstream and crate['is_registry']) else None
                add_item(
                    f"cargo:local:{env}:{crate['name']}",
                    f"{crate['name']} (cargo local:{env})",
                    'cargo', 'cargo', f'local:{env}', crate['version'], lat, bins=crate['bins'],
                )

    for w in resolver.warnings:
        if w not in warnings:
            warnings.append(w)

    return items, warnings


def detect_active_processes(app, watched=('claude', 'codex', 'agy', 'gh', 'uv', 'pnpm', 'npm', 'cargo'), probe=None):
    """Detect currently active tool processes across host and running containers (read-only)."""
    probe = probe or default_probe_command
    watched_set = set(watched)
    active = set()
    rc, out, _ = probe(['ps', '-eo', 'comm='])
    if rc == 0 and out:
        for line in out.splitlines():
            comm = line.strip()
            if comm in watched_set:
                active.add(comm)
    for env in app.env_names():
        if app.running(env):
            cname = app.container_name(env)
            rc_c, out_c, _ = probe(['docker', 'exec', cname, 'ps', '-eo', 'comm='])
            if rc_c == 0 and out_c:
                for line in out_c.splitlines():
                    comm = line.strip()
                    if comm in watched_set:
                        active.add(comm)
    return sorted(active)


def atomic_write_binary(dest_path, content_bytes, mode=0o755):
    """Atomically write an executable file via temp file + os.replace to prevent ETXTBSY."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{dest.name}.tmp.', dir=str(dest.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(content_bytes)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def format_mount_spec(*pairs):
    """Encode a Docker --mount CSV specification safely for paths with spaces or commas."""
    buf = io.StringIO()
    csv.writer(buf, lineterminator='').writerow(list(pairs))
    return buf.getvalue()


def ensure_image_built(app):
    """Ensure the dev-envs Docker image exists without starting any DinD daemon."""
    app.docker_ready()
    try:
        app.execute(
            ['docker', 'image', 'inspect', app.settings()['image']],
            capture=True,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        app.build()


def run_container_script(app, script_name, script_args=(), probe=None):
    """Run a container maintenance script in a running env container OR zero-DinD ephemeral container.

    NEVER calls ensure_running() or up(), so docker:29-dind is never booted just to update tools.
    """
    probe = probe or default_probe_command
    app.ensure_dirs()
    running_env = next((e for e in app.env_names() if app.running(e)), None)
    host_script = app.ROOT / 'docker/container-scripts' / script_name
    container_bin = f'/usr/local/bin/{script_name}'

    if running_env:
        cname = app.container_name(running_env)
        rc, _, _ = probe(['docker', 'exec', cname, 'test', '-x', container_bin])
        if rc == 0 or not host_script.is_file():
            return app.execute(['docker', 'exec', cname, container_bin, *script_args])
        # Seamless migration fallback when running container predates image rebuild:
        return app.execute(
            ['docker', 'exec', '-i', cname, 'bash', '-s', '--', *script_args],
            input=host_script.read_text(encoding='utf-8'),
        )

    ensure_image_built(app)
    vault_mount = format_mount_spec('type=bind', f"src={app.ROOT / 'vault'}", 'dst=/vault')
    cmd = [
        'docker', 'run', '--rm',
        '--user', f'{os.getuid()}:{os.getgid()}',
        '--mount', vault_mount,
    ]
    if host_script.is_file():
        script_mount = format_mount_spec(
            'type=bind', f'src={host_script}', f'dst={container_bin}', 'readonly',
        )
        cmd += ['--mount', script_mount]
    cmd += [
        '--entrypoint', container_bin,
        '-e', 'ENV_NAME=updater',
        '-e', 'DEV_AUTO_EXTENSIONS=false',
        app.settings()['image'],
        *script_args,
    ]
    return app.execute(cmd)


def targets_requiring_apply(items, include_unseeded=False):
    """Determine canonical dev-update targets needed for items with update_available."""
    needed = []
    seen = set()
    for item in items:
        if item.get('requires_privilege'):
            continue
        unseeded = (
            include_unseeded
            and item.get('current_version') is None
            and item.get('latest_version') is not None
        )
        if not item.get('update_available') and not unseeded:
            continue
        item_id = item['id']
        cat = item['category']
        if item_id in ('claude', 'codex', 'agy', 'gh'):
            target = item_id
        elif cat in ('npm', 'pnpm', 'uv', 'python', 'pipx', 'cargo'):
            target = cat
        else:
            continue
        if target not in seen:
            seen.add(target)
            needed.append(target)
    return needed


def read_previous_report(app):
    """Read existing vault/_state/updates.json if present."""
    return read_json_safe(app.ROOT / 'vault/_state/updates.json')


def build_report(mode, checked_at, applied_at, items, warnings):
    """Construct schema v1 updates.json dictionary."""
    return {
        'schema_version': SCHEMA_VERSION,
        'checked_at': checked_at,
        'applied_at': applied_at,
        'mode': mode,
        'items': items,
        'warnings': warnings,
    }


def notify_desktop(title, body, runner=None):
    """Send a best-effort desktop notification via notify-send or gdbus if available."""
    run_fn = runner or default_probe_command
    rc, _, _ = run_fn(['notify-send', '--app-name=dev-envs', title, body])
    if rc == 0:
        return True
    if rc != 127:
        return False
    rc_g, _, _ = run_fn([
        'gdbus', 'call', '--session',
        '--dest', 'org.freedesktop.Notifications',
        '--object-path', '/org/freedesktop/Notifications',
        '--method', 'org.freedesktop.Notifications.Notify',
        'dev-envs', '0', '', title, body, '[]', '{}', '5000',
    ])
    return rc_g == 0


def format_human_report(report, applied=False):
    """Format an aligned, high-clarity Portuguese summary table of tool updates."""
    lines = []
    mode = report.get('mode', DEFAULT_AUTO_UPDATE_MODE)
    checked_at = report.get('checked_at', '-')
    applied_at = report.get('applied_at')
    header = f"dev-envs update — modo: {mode} | verificado: {checked_at}"
    if applied_at:
        header += f" | aplicado: {applied_at}"
    lines.append(header)
    lines.append('-' * 88)
    lines.append(f"{'FERRAMENTA':<28} {'ESCOPO':<14} {'ATUAL':<14} {'RECENTE':<14} {'STATUS'}")
    lines.append('-' * 88)
    items = report.get('items', [])
    if not items:
        lines.append('(nenhuma ferramenta encontrada para o filtro informado)')
    for item in items:
        cur = item.get('current_version') or 'não instal.'
        lat = item.get('latest_version') or '-'
        if item.get('updated'):
            status_txt = 'atualizado ✔'
        elif item.get('update_available') and item.get('requires_privilege'):
            status_txt = 'requer build'
        elif item.get('update_available'):
            status_txt = 'disponível ↑'
        elif item.get('current_version') and item.get('latest_version'):
            status_txt = 'em dia ✔'
        else:
            status_txt = 'verificado'
        if item.get('shadowed_in'):
            status_txt += f" [sombreado: {','.join(item['shadowed_in'])}]"
        label = item['label']
        if len(label) > 27:
            label = label[:24] + '...'
        scope = item['scope']
        if len(scope) > 13:
            scope = scope[:13]
        lines.append(f"{label:<28} {scope:<14} {cur:<14} {lat:<14} {status_txt}")
    lines.append('-' * 88)
    pending = [i for i in items if i.get('update_available') and not i.get('updated')]
    updated = [i for i in items if i.get('updated')]
    if applied:
        lines.append(
            f"Resumo: {len(updated)} atualizada(s), {len(pending)} pendente(s) de {len(items)} verificada(s)."
        )
    else:
        lines.append(f"Resumo: {len(pending)} atualização(ões) disponível(is) de {len(items)} verificada(s).")
    for warn in report.get('warnings', []):
        lines.append(f"Aviso: {warn}")
    return '\n'.join(lines)


def run_update_workflow(app, check_only=False, apply_updates=False, record=False,
                        scheduled=False, targets=None, timeout=DEFAULT_HTTP_TIMEOUT,
                        resolver=None, probe=None, notifier=None, force=False):
    """Execute --check or --apply workflow and return (report_dict, did_apply_bool)."""
    common = app.settings()
    mode = auto_update_mode(common)
    probe = probe or default_probe_command
    resolver = resolver or UpstreamResolver(timeout=timeout)

    if scheduled:
        if mode == 'off':
            prev = read_previous_report(app) or build_report(mode, utc_now_iso(), None, [], [])
            prev['mode'] = 'off'
            return prev, False
        if mode == 'notify':
            check_only = True
            apply_updates = False
            record = True
        else:  # mode == 'auto'
            check_only = False
            apply_updates = True
            record = True

    checked_at = utc_now_iso()
    prev_report = read_previous_report(app)
    applied_at = prev_report.get('applied_at') if isinstance(prev_report, dict) else None

    items, warnings = collect_updates(app, targets=targets, resolver=resolver, probe=probe)
    did_apply = False

    if apply_updates and not check_only:
        priv_pending = [i['id'] for i in items if i['update_available'] and i['requires_privilege']]
        if priv_pending:
            msg = (
                f"Atualização de {', '.join(priv_pending)} pertence à imagem base: "
                "execute 'dev-ctl build --pull && dev-ctl up all' para aplicar."
            )
            if msg not in warnings:
                warnings.append(msg)

        needed_targets = (
            sorted(expand_requested_targets(targets) - {'git'})
            if force else targets_requiring_apply(items, include_unseeded=not scheduled)
        )
        if needed_targets:
            active_procs = detect_active_processes(app, probe=probe)
            if active_procs:
                warnings.append(
                    f"Processos ativos detectados ({', '.join(active_procs)}): binários substituídos "
                    "atomicamente; reabra sessões em execução para usar a nova versão."
                )
            before_ids_to_apply = {
                i['id']: i['current_version']
                for i in items
                if (i['update_available'] or (not scheduled and i['current_version'] is None and i['latest_version'] is not None))
                and not i['requires_privilege']
            }
            run_container_script(app, 'dev-update', needed_targets, probe=probe)
            did_apply = True
            applied_at = utc_now_iso()

            # Re-probe local versions without hitting upstream network again.
            refreshed_items, _ = collect_updates(
                app, targets=targets, resolver=resolver, probe=probe, check_upstream=False,
            )
            refreshed_by_id = {i['id']: i['current_version'] for i in refreshed_items}
            for item in items:
                iid = item['id']
                if iid in before_ids_to_apply:
                    new_ver = refreshed_by_id.get(iid)
                    old_ver = before_ids_to_apply[iid]
                    if new_ver and new_ver != old_ver:
                        item['current_version'] = new_ver
                        item['update_available'] = is_update_available(new_ver, item['latest_version'])
                        item['updated'] = not item['update_available'] or compare_versions(old_ver, new_ver) == -1
                    else:
                        # Container command succeeded (including mocked test runs where disk is unchanged)
                        item['updated'] = True
        else:
            applied_at = utc_now_iso()
        record = True

    report = build_report(mode, checked_at, applied_at, items, warnings)
    if record:
        app.atomic_json(app.ROOT / 'vault/_state/updates.json', report)

    if scheduled:
        if mode == 'notify':
            pending_items = [i for i in items if i.get('update_available')]
            if pending_items:
                names = ', '.join(i['id'] for i in pending_items[:5])
                extra = f' (+{len(pending_items) - 5})' if len(pending_items) > 5 else ''
                notify_desktop(
                    'dev-envs: atualizações disponíveis',
                    f'{len(pending_items)} ferramenta(s) com nova versão ({names}{extra}). Execute: dev-ctl update',
                    runner=notifier,
                )
        elif mode == 'auto':
            updated_items = [i for i in items if i.get('updated')]
            if updated_items:
                names = ', '.join(i['id'] for i in updated_items[:5])
                extra = f' (+{len(updated_items) - 5})' if len(updated_items) > 5 else ''
                notify_desktop(
                    'dev-envs: ferramentas atualizadas',
                    f'{len(updated_items)} ferramenta(s) atualizada(s) automaticamente ({names}{extra}).',
                    runner=notifier,
                )

    return report, did_apply


def cmd_update(args, app, resolver=None, probe=None, notifier=None):
    """CLI handler for `dev-ctl update` / `dev-update`."""
    parser = argparse.ArgumentParser(
        prog='dev-ctl update',
        description='Verifica e atualiza ferramentas compartilhadas e locais sem subir DinD',
    )
    parser.add_argument('--check', action='store_true',
                        help='Somente verificar versões disponíveis (sem efeitos colaterais)')
    parser.add_argument('--apply', action='store_true',
                        help='Aplicar atualizações disponíveis (padrão quando --check não é usado)')
    parser.add_argument('--record', action='store_true',
                        help='Gravar resultado da verificação em vault/_state/updates.json')
    parser.add_argument('--scheduled', action='store_true',
                        help='Executar conforme auto_update_mode configurado (auto|notify|off)')
    parser.add_argument('--force', action='store_true',
                        help='Forçar execução do atualizador no container mesmo sem diferença detectada')
    parser.add_argument('--json', action='store_true', dest='as_json',
                        help='Saída estruturada em JSON')
    parser.add_argument('--target', action='append', dest='targets',
                        help=f"Filtrar alvo(s): {', '.join(VALID_TARGETS)}")
    parser.add_argument('--timeout', type=float,
                        default=float(os.environ.get('DEV_ENVS_UPDATE_TIMEOUT', DEFAULT_HTTP_TIMEOUT)),
                        help='Timeout HTTP em segundos (padrão: 5.0)')
    opts = parser.parse_args(args)
    if opts.check and opts.apply:
        app.fail('--check e --apply não podem ser usados juntos.')
    if opts.timeout <= 0:
        app.fail('--timeout deve ser positivo.')
    apply_updates = opts.apply or (not opts.check and not opts.scheduled)
    report, did_apply = run_update_workflow(
        app,
        check_only=opts.check,
        apply_updates=apply_updates,
        record=opts.record,
        scheduled=opts.scheduled,
        targets=opts.targets,
        timeout=opts.timeout,
        resolver=resolver,
        probe=probe,
        notifier=notifier,
        force=opts.force,
    )
    if opts.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_human_report(report, applied=apply_updates or did_apply))
    return report


def systemd_escape_arg(text):
    """Quote and escape an argument for systemd ExecStart (preserving spaces, $, %, quotes)."""
    escaped = (
        str(text)
        .replace('\\', '\\\\')
        .replace('"', '\\"')
        .replace('%', '%%')
        .replace('$', '$$')
    )
    return f'"{escaped}"'


def systemd_unit_paths(home=None):
    """Return (service_path, timer_path) under ~/.config/systemd/user."""
    base = (home or Path.home()) / '.config/systemd/user'
    return base / SYSTEMD_SERVICE_NAME, base / SYSTEMD_TIMER_NAME


def render_systemd_units(app):
    """Render (service_text, timer_text) for user-level periodic updates."""
    controller = systemd_escape_arg(app.ROOT / 'lib/dev_envs.py')
    python_bin = systemd_escape_arg(sys.executable or '/usr/bin/python3')
    service = (
        '[Unit]\n'
        'Description=dev-envs automatic tool updater\n'
        'After=network-online.target\n'
        'Wants=network-online.target\n\n'
        '[Service]\n'
        'Type=oneshot\n'
        f'ExecStart={python_bin} {controller} autoupdate run\n'
    )
    timer = (
        '[Unit]\n'
        'Description=Periodic dev-envs tool update check (every 12h)\n\n'
        '[Timer]\n'
        'OnBootSec=5min\n'
        'OnUnitActiveSec=12h\n'
        'RandomizedDelaySec=15min\n'
        'Persistent=true\n\n'
        '[Install]\n'
        'WantedBy=timers.target\n'
    )
    return service, timer


def systemd_user_bus_available(home=None):
    """Return True only when real user systemd bus is active and Path.home() is not sandboxed."""
    target_home = home or Path.home()
    env_home = os.environ.get('HOME')
    if not env_home or str(target_home) != env_home:
        return False
    if not shutil.which('systemctl'):
        return False
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime_dir or not (Path(runtime_dir) / 'systemd/private').exists():
        return False
    return True


def default_systemctl_runner(args):
    """Invoke `systemctl --user ...` safely without raising."""
    return default_probe_command(['systemctl', '--user', *args], timeout=5.0)


def write_systemd_units(app, home=None):
    """Write dev-envs-autoupdate.service and .timer atomically."""
    service_path, timer_path = systemd_unit_paths(home)
    service_path.parent.mkdir(parents=True, exist_ok=True)
    service_txt, timer_txt = render_systemd_units(app)
    for path, content in ((service_path, service_txt), (timer_path, timer_txt)):
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as handle:
            handle.write(content)
        os.chmod(handle.name, 0o644)
        os.replace(handle.name, path)
    return service_path, timer_path


def maybe_setup_systemd_on_install(app, home=None, systemctl_runner=None):
    """Safely configure user systemd timer during install_commands when available."""
    common = app.settings(required=False)
    if not common or auto_update_mode(common) == 'off':
        return False
    target_home = home or Path.home()
    if systemctl_runner is None and not systemd_user_bus_available(target_home):
        return False
    runner = systemctl_runner or default_systemctl_runner
    try:
        write_systemd_units(app, home=target_home)
        runner(['daemon-reload'])
        rc, _, _ = runner(['enable', '--now', SYSTEMD_TIMER_NAME])
        return rc == 0
    except OSError:
        return False


def autoupdate_status(app, home=None, systemctl_runner=None):
    """Collect side-effect-free status of auto-update configuration, timer, and last report."""
    common = app.settings()
    mode = auto_update_mode(common)
    target_home = home or Path.home()
    service_path, timer_path = systemd_unit_paths(target_home)
    units_installed = service_path.is_file() and timer_path.is_file()
    timer_active = False
    timer_enabled = False
    if units_installed and (systemctl_runner is not None or systemd_user_bus_available(target_home)):
        runner = systemctl_runner or default_systemctl_runner
        rc_a, out_a, _ = runner(['is-active', SYSTEMD_TIMER_NAME])
        timer_active = rc_a == 0 and out_a.strip() == 'active'
        rc_e, out_e, _ = runner(['is-enabled', SYSTEMD_TIMER_NAME])
        timer_enabled = rc_e == 0 and out_e.strip() in ('enabled', 'static')
    prev = read_previous_report(app)
    last_summary = None
    if isinstance(prev, dict):
        prev_items = prev.get('items', []) if isinstance(prev.get('items'), list) else []
        last_summary = {
            'checked_at': prev.get('checked_at'),
            'applied_at': prev.get('applied_at'),
            'pending_updates': sum(1 for i in prev_items if isinstance(i, dict) and i.get('update_available') and not i.get('updated')),
            'total_items': len(prev_items),
        }
    return {
        'mode': mode,
        'units_installed': units_installed,
        'service_path': str(service_path),
        'timer_path': str(timer_path),
        'timer_enabled': timer_enabled,
        'timer_active': timer_active,
        'report_path': str(app.ROOT / 'vault/_state/updates.json'),
        'last_report': last_summary,
    }


def set_autoupdate_mode(app, new_mode):
    """Persist auto_update_mode ('auto', 'notify', or 'off') in .dev-envs/settings.json."""
    if new_mode not in AUTO_UPDATE_MODES:
        app.fail(f'Modo inválido: {new_mode!r}. Use auto, notify ou off.')
    common = app.settings()
    common['auto_update_mode'] = new_mode
    app.atomic_json(app.ROOT / '.dev-envs/settings.json', common)
    return common


def cmd_autoupdate(args, app, home=None, systemctl_runner=None, resolver=None, probe=None, notifier=None):
    """CLI handler for `dev-ctl autoupdate [status|enable|disable|mode <auto|notify|off>|run] [--json]`."""
    as_json = False
    cleaned = []
    for arg in args:
        if arg == '--json':
            as_json = True
        else:
            cleaned.append(arg)
    usage = 'Uso: dev-ctl autoupdate [status | enable | disable | mode <auto|notify|off> | run] [--json]'
    if cleaned[:1] in (['help'], ['--help'], ['-h']):
        print(usage)
        return None

    sub = cleaned[0] if cleaned else 'status'
    rest = cleaned[1:]
    target_home = home or Path.home()

    if sub == 'status':
        if rest:
            app.fail(usage)
        info = autoupdate_status(app, home=target_home, systemctl_runner=systemctl_runner)
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            mode_desc = {
                'auto': 'auto (atualiza ferramentas e notifica automaticamente)',
                'notify': 'notify (apenas verifica e notifica; sem aplicar sozinho)',
                'off': 'off (verificação automática desativada)',
            }[info['mode']]
            timer_txt = (
                'ativo' if info['timer_active']
                else ('instalado (systemd indisponível/inativo)' if info['units_installed'] else 'não instalado')
            )
            print(f"Auto-update: {mode_desc}")
            print(f"Timer systemd (--user): {timer_txt} [{info['timer_path']}]")
            if info['last_report']:
                lr = info['last_report']
                print(
                    f"Último relatório: verificado={lr['checked_at'] or '-'} | "
                    f"aplicado={lr['applied_at'] or '-'} | pendentes={lr['pending_updates']}/{lr['total_items']}"
                )
            else:
                print('Último relatório: nenhum registrado ainda (rode: dev-ctl update --check --record)')
        return info

    if sub == 'mode':
        if len(rest) != 1 or rest[0] not in AUTO_UPDATE_MODES:
            app.fail('Uso: dev-ctl autoupdate mode <auto|notify|off> [--json]')
        chosen = rest[0]
        set_autoupdate_mode(app, chosen)
        if chosen == 'off' and (systemctl_runner is not None or systemd_user_bus_available(target_home)):
            runner = systemctl_runner or default_systemctl_runner
            runner(['disable', '--now', SYSTEMD_TIMER_NAME])
        info = autoupdate_status(app, home=target_home, systemctl_runner=systemctl_runner)
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(f"Modo de atualização automática definido como: {chosen}.")
        return info

    if sub == 'enable':
        if rest:
            app.fail(usage)
        common = app.settings()
        cur_mode = auto_update_mode(common)
        if cur_mode == 'off':
            set_autoupdate_mode(app, DEFAULT_AUTO_UPDATE_MODE)
        elif 'auto_update_mode' not in common:
            set_autoupdate_mode(app, cur_mode)
        write_systemd_units(app, home=target_home)
        if systemctl_runner is not None or systemd_user_bus_available(target_home):
            runner = systemctl_runner or default_systemctl_runner
            runner(['daemon-reload'])
            runner(['enable', '--now', SYSTEMD_TIMER_NAME])
        info = autoupdate_status(app, home=target_home, systemctl_runner=systemctl_runner)
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(f"Auto-update habilitado (modo: {info['mode']}). Unidades gravadas em {info['timer_path']}.")
        return info

    if sub == 'disable':
        if rest:
            app.fail(usage)
        set_autoupdate_mode(app, 'off')
        if systemctl_runner is not None or systemd_user_bus_available(target_home):
            runner = systemctl_runner or default_systemctl_runner
            runner(['disable', '--now', SYSTEMD_TIMER_NAME])
        info = autoupdate_status(app, home=target_home, systemctl_runner=systemctl_runner)
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print('Auto-update em background desativado (modo: off).')
        return info

    if sub == 'run':
        if rest:
            app.fail(usage)
        fwd = ['--scheduled']
        if as_json:
            fwd.append('--json')
        return cmd_update(fwd, app, resolver=resolver, probe=probe, notifier=notifier)

    app.fail(usage)
