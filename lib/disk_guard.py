"""Fast host low-disk warnings, disk state tracking, and safe background autoprune.

Standard library only (Python 3.10+). Passive checks (`maybe_warn_low_disk` and
`autoprune status`) never perform slow directory walks or write to `app.ROOT`.
"""
import contextlib
import datetime as dt
import errno
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

SCHEMA_VERSION = 1
AUTO_PRUNE_MODES = ('notify', 'safe', 'off')
DEFAULT_AUTO_PRUNE_MODE = 'notify'
DEFAULT_DISK_WARN_FREE_GB = 20
DEFAULT_DISK_WARN_USED_PERCENT = 85
HIGH_RECLAIMABLE_BYTES = 2 * 1000 ** 3  # 2 GB
SYSTEMD_SERVICE_NAME = 'dev-envs-autoprune.service'
SYSTEMD_TIMER_NAME = 'dev-envs-autoprune.timer'

DOCKER_SIZE_RE = re.compile(
    r'^\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)\b',
    re.IGNORECASE,
)
RECLAIMED_LINE_RE = re.compile(r'Total reclaimed space:\s*([^\r\n]+)', re.IGNORECASE)
SIZE_MULTIPLIERS = {
    'b': 1,
    'kb': 1000,
    'mb': 1000 ** 2,
    'gb': 1000 ** 3,
    'tb': 1000 ** 4,
    'kib': 1024,
    'mib': 1024 ** 2,
    'gib': 1024 ** 3,
    'tib': 1024 ** 4,
}


def utc_now_iso():
    """Return current UTC timestamp formatted as ISO-8601 Z."""
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')


def read_json_safe(path):
    """Read a JSON file safely without raising on missing or malformed data."""
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding='utf-8', errors='replace'))
    except (OSError, json.JSONDecodeError):
        return None
    return None


def write_private_json(path, data):
    """Atomically write JSON with strict 0600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        'w', dir=path.parent, prefix=f'.{path.name}.tmp.', delete=False, encoding='utf-8',
    ) as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
        tmp_name = handle.name
    try:
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def auto_prune_mode(common):
    """Return validated auto_prune_mode from settings dict, defaulting to 'notify'."""
    if not common:
        return DEFAULT_AUTO_PRUNE_MODE
    mode = common.get('auto_prune_mode', DEFAULT_AUTO_PRUNE_MODE)
    if mode is None:
        return DEFAULT_AUTO_PRUNE_MODE
    if mode not in AUTO_PRUNE_MODES:
        raise ValueError(
            f'Modo de auto-prune inválido em settings.json: {mode!r} (use notify, safe ou off).'
        )
    return mode


def disk_warn_free_gb(common):
    """Return validated disk_warn_free_gb threshold (> 0), defaulting to 20."""
    if not common:
        return DEFAULT_DISK_WARN_FREE_GB
    val = common.get('disk_warn_free_gb', DEFAULT_DISK_WARN_FREE_GB)
    if val is None:
        return DEFAULT_DISK_WARN_FREE_GB
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0:
        raise ValueError(f'Valor inválido para disk_warn_free_gb em settings.json: {val!r} (use número > 0).')
    return val


def disk_warn_used_percent(common):
    """Return validated disk_warn_used_percent threshold (1..99), defaulting to 85."""
    if not common:
        return DEFAULT_DISK_WARN_USED_PERCENT
    val = common.get('disk_warn_used_percent', DEFAULT_DISK_WARN_USED_PERCENT)
    if val is None:
        return DEFAULT_DISK_WARN_USED_PERCENT
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or not (1 <= val <= 99):
        raise ValueError(
            f'Valor inválido para disk_warn_used_percent em settings.json: {val!r} (use número entre 1 e 99).'
        )
    return val


def set_autoprune_mode(app, new_mode):
    """Persist auto_prune_mode ('notify', 'safe', or 'off') in .dev-envs/settings.json."""
    if new_mode not in AUTO_PRUNE_MODES:
        app.fail(f'Modo inválido: {new_mode!r}. Use notify, safe ou off.')
    common = app.settings()
    common['auto_prune_mode'] = new_mode
    app.atomic_json(app.ROOT / '.dev-envs/settings.json', common)
    return common


def default_probe_command(args, env=None, timeout=5.0):
    """Run a subprocess safely without raising, returning (rc, stdout, stderr)."""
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


def format_bytes(num_bytes):
    """Format a byte count using decimal SI units matching Docker CLI output."""
    value = float(max(0, num_bytes))
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1000 or unit == 'TB':
            return f'{int(value)} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1000
    return f'{int(value)} B'


def parse_docker_size_bytes(raw):
    """Parse a Docker human size string (e.g., '4.5GB (100%)', '512MiB') into integer bytes."""
    if not raw or not isinstance(raw, str):
        return 0
    cleaned = raw.split('(', 1)[0].strip()
    match = DOCKER_SIZE_RE.match(cleaned)
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).lower()
    return int(round(value * SIZE_MULTIPLIERS[unit]))


def parse_reclaimed_space_bytes(output):
    """Sum byte sizes from Docker 'Total reclaimed space: ...' output lines."""
    if not output or not isinstance(output, str):
        return 0
    total = 0
    for match in RECLAIMED_LINE_RE.finditer(output):
        total += parse_docker_size_bytes(match.group(1))
    return total


def _host_disk_metrics(app, disk_usage=None, warn_free_gb=DEFAULT_DISK_WARN_FREE_GB,
                       warn_used_pct=DEFAULT_DISK_WARN_USED_PERCENT):
    """Compute fast host filesystem metrics via shutil.disk_usage without side effects."""
    usage_fn = disk_usage or shutil.disk_usage
    usage = usage_fn(app.ROOT)
    total = int(usage.total)
    used = int(usage.used)
    free = int(usage.free)
    free_gb = round(free / (1000 ** 3), 2) if total > 0 else 0.0
    used_percent = round(used * 100 / total, 1) if total > 0 else 0.0
    low_disk = bool(total > 0 and (free_gb < warn_free_gb or used_percent >= warn_used_pct))
    return {
        'root': str(app.ROOT),
        'total_bytes': total,
        'used_bytes': used,
        'free_bytes': free,
        'free_gb': free_gb,
        'used_percent': used_percent,
        'low_disk': low_disk,
    }


def maybe_warn_low_disk(app, force_check=False, disk_usage=None):
    """Fast, read-only check that warns to stderr if free GB or used% crosses thresholds.

    Never walks directories and never writes files under `app.ROOT`.
    """
    if not force_check and os.environ.get('DEV_ENVS_NO_DISK_WARN', '').strip().lower() in ('1', 'true', 'yes'):
        return False
    common = app.settings(required=False)
    warn_free_gb = disk_warn_free_gb(common)
    warn_used_pct = disk_warn_used_percent(common)
    try:
        metrics = _host_disk_metrics(
            app, disk_usage=disk_usage, warn_free_gb=warn_free_gb, warn_used_pct=warn_used_pct,
        )
    except OSError:
        return False
    if not metrics['low_disk']:
        return False

    disk_state = read_json_safe(app.ROOT / 'vault/_state/disk.json')
    extra = ''
    if isinstance(disk_state, dict):
        recl = disk_state.get('reclaimable')
        if isinstance(recl, dict):
            recl_total = recl.get('total_bytes', 0)
            if isinstance(recl_total, (int, float)) and recl_total >= 100 * 1000 ** 2:
                extra = f'; ~{format_bytes(int(recl_total))} liberáveis'

    print(
        f"Aviso de disco baixo em {app.ROOT}: {format_bytes(metrics['free_bytes'])} livres "
        f"({metrics['used_percent']}% usado; limites: < {warn_free_gb} GB ou >= {warn_used_pct}%{extra}). "
        "Verifique com 'dev-ctl disk' ou limpe caches com 'dev-ctl prune'.",
        file=sys.stderr,
    )
    return True


@contextlib.contextmanager
def acquire_prune_lock(app):
    """Acquire an exclusive non-blocking flock on vault/_state/prune.lock."""
    lock_path = app.ROOT / 'vault/_state/prune.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                yield False, lock_path
                return
            raise
        yield True, lock_path
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


def _stat_bytes(st):
    return st.st_blocks * 512 if getattr(st, 'st_blocks', 0) > 0 else st.st_size


def _safe_dir_bytes(root_dir):
    """Sum file bytes inside root_dir without following symlinks."""
    if not root_dir.is_dir() or root_dir.is_symlink():
        return 0
    total = 0
    stack = [root_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += _stat_bytes(entry.stat(follow_symlinks=False))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _clear_directory_contents(root_dir):
    """Delete all files, symlinks, and subdirectories inside root_dir without deleting root_dir."""
    freed = 0
    removed_entries = 0
    if not root_dir.is_dir() or root_dir.is_symlink():
        return freed, removed_entries
    try:
        entries = list(os.scandir(root_dir))
    except OSError:
        return freed, removed_entries
    for entry in entries:
        entry_path = Path(entry.path)
        try:
            if entry.is_symlink():
                entry_path.unlink(missing_ok=True)
                removed_entries += 1
            elif entry.is_dir(follow_symlinks=False):
                freed += _safe_dir_bytes(entry_path)
                shutil.rmtree(entry_path, ignore_errors=False)
                removed_entries += 1
            elif entry.is_file(follow_symlinks=False):
                freed += _stat_bytes(entry.stat(follow_symlinks=False))
                entry_path.unlink(missing_ok=True)
                removed_entries += 1
        except OSError:
            continue
    return freed, removed_entries


def _host_artifact_targets(app):
    """Return exact candidate paths for agy.*.old files and extensionsCache dirs under vault/."""
    vault = app.ROOT / 'vault'
    old_files = []
    cache_dirs = []
    shared_bin = vault / 'shared/bin'
    if shared_bin.is_dir() and not shared_bin.is_symlink():
        old_files.extend(
            sorted(p for p in shared_bin.glob('agy.*.old') if p.is_file() and not p.is_symlink())
        )
    shared_ext_cache = vault / 'shared/vscode-extensions/extensionsCache'
    if shared_ext_cache.is_dir() and not shared_ext_cache.is_symlink():
        cache_dirs.append(shared_ext_cache)
    local_root = vault / '_local'
    if local_root.is_dir() and not local_root.is_symlink():
        for env_dir in sorted(local_root.iterdir(), key=lambda p: p.name):
            if not env_dir.is_dir() or env_dir.is_symlink() or env_dir.name.startswith('.'):
                continue
            local_bin = env_dir / 'local/bin'
            if local_bin.is_dir() and not local_bin.is_symlink():
                old_files.extend(
                    sorted(p for p in local_bin.glob('agy.*.old') if p.is_file() and not p.is_symlink())
                )
            for rel_cache in ('vscode-server/extensionsCache', 'vscode-server/data/extensionsCache'):
                cdir = env_dir / rel_cache
                if cdir.is_dir() and not cdir.is_symlink():
                    cache_dirs.append(cdir)
    return old_files, cache_dirs


def scan_host_vault_artifacts(app):
    """Read-only measurement of agy.*.old files and extensionsCache directories."""
    old_files, cache_dirs = _host_artifact_targets(app)
    old_bytes = 0
    for path in old_files:
        with contextlib.suppress(OSError):
            old_bytes += _stat_bytes(path.lstat())
    cache_bytes = sum(_safe_dir_bytes(cdir) for cdir in cache_dirs)
    return {
        'agy_old_count': len(old_files),
        'agy_old_bytes': old_bytes,
        'extensions_cache_dirs': len(cache_dirs),
        'extensions_cache_bytes': cache_bytes,
        'total_bytes': old_bytes + cache_bytes,
    }


def cleanup_host_vault_artifacts(app):
    """Safely delete agy.*.old binaries and empty extensionsCache dirs under vault/."""
    old_files, cache_dirs = _host_artifact_targets(app)
    removed_old = []
    freed_old = 0
    for path in old_files:
        try:
            size = _stat_bytes(path.lstat())
            path.unlink()
            freed_old += size
            removed_old.append(path.relative_to(app.ROOT).as_posix())
        except OSError:
            continue

    cleaned_caches = []
    freed_cache = 0
    for cdir in cache_dirs:
        freed, count = _clear_directory_contents(cdir)
        if freed > 0 or count > 0:
            freed_cache += freed
            cleaned_caches.append({
                'path': cdir.relative_to(app.ROOT).as_posix(),
                'removed_entries': count,
                'freed_bytes': freed,
            })

    return {
        'removed_agy_old': removed_old,
        'cleaned_extensions_cache': cleaned_caches,
        'freed_bytes': freed_old + freed_cache,
    }


def _probe_container_running(probe, cname):
    rc, out, _ = probe(['docker', 'inspect', '-f', '{{.State.Running}}', cname])
    return rc == 0 and out.strip() == 'true'


def _probe_dind_quick(app, env, probe):
    """Collect quick read-only DinD df summary via injectable probe."""
    cname = app.container_name(env)
    dind = cname + '-docker'
    dev_running = _probe_container_running(probe, cname)
    dind_running = _probe_container_running(probe, dind)
    df_items = []
    reclaimable_bytes = 0
    if dind_running:
        rc, df_out, _ = probe(
            ['docker', 'exec', dind, 'docker', '-H', app.DIND_SOCKET, 'system', 'df', '--format', '{{json .}}']
        )
        if rc == 0 and df_out:
            for line in df_out.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                recl_str = str(row.get('Reclaimable', ''))
                recl_bytes = parse_docker_size_bytes(recl_str)
                reclaimable_bytes += recl_bytes
                df_items.append({
                    'type': str(row.get('Type', '')),
                    'total_count': str(row.get('TotalCount', '')),
                    'active': str(row.get('Active', '')),
                    'size': str(row.get('Size', '')),
                    'reclaimable': recl_str,
                    'reclaimable_bytes': recl_bytes,
                })
    return {
        'name': env,
        'container': cname,
        'dind_container': dind,
        'running': dev_running,
        'dind_running': dind_running,
        'dind_df': df_items,
        'dind_reclaimable_bytes': reclaimable_bytes,
    }


def collect_disk_snapshot(app, probe=None, disk_usage=None):
    """Collect fast host disk, DinD df, and host cache artifact snapshot without side effects."""
    probe = probe or default_probe_command
    common = app.settings()
    warn_free_gb = disk_warn_free_gb(common)
    warn_used_pct = disk_warn_used_percent(common)
    host_disk = _host_disk_metrics(
        app, disk_usage=disk_usage, warn_free_gb=warn_free_gb, warn_used_pct=warn_used_pct,
    )
    envs_info = []
    total_dind_reclaimable = 0
    for env in app.env_names():
        cfg = app.env_config(env)
        info = _probe_dind_quick(app, env, probe)
        info['dind_cache_limit'] = app.dind_cache_limit(cfg) or 'off'
        total_dind_reclaimable += info['dind_reclaimable_bytes']
        envs_info.append(info)

    host_artifacts = scan_host_vault_artifacts(app)
    total_reclaimable = total_dind_reclaimable + host_artifacts['total_bytes']
    high_reclaimable = total_reclaimable >= HIGH_RECLAIMABLE_BYTES
    return {
        'thresholds': {
            'disk_warn_free_gb': warn_free_gb,
            'disk_warn_used_percent': warn_used_pct,
            'high_reclaimable_bytes': HIGH_RECLAIMABLE_BYTES,
        },
        'host_disk': host_disk,
        'host_artifacts': host_artifacts,
        'reclaimable': {
            'dind_bytes': total_dind_reclaimable,
            'host_artifacts_bytes': host_artifacts['total_bytes'],
            'total_bytes': total_reclaimable,
            'high_reclaimable': high_reclaimable,
        },
        'environments': envs_info,
    }


def _invoke_runner(cmd, app, runner=None):
    if runner is not None:
        res = runner(cmd)
        if isinstance(res, tuple) and len(res) == 3:
            rc, out, err = res
            if rc != 0:
                raise subprocess.CalledProcessError(rc, cmd, output=out, stderr=err)
            return out or ''
        if isinstance(res, subprocess.CompletedProcess):
            if res.returncode != 0:
                raise subprocess.CalledProcessError(res.returncode, cmd, output=res.stdout, stderr=res.stderr)
            return res.stdout or ''
        return str(res) if res is not None else ''
    return app.execute(cmd, capture=True) or ''


def cleanup_dind_safe(app, env, cfg, runner=None):
    """Run strictly non-destructive DinD cleanup (dangling images + builder cache)."""
    dind = app.container_name(env) + '-docker'
    base = ['docker', 'exec', dind, 'docker', '-H', app.DIND_SOCKET]
    actions = []
    reclaimed = 0

    img_cmd = [*base, 'image', 'prune', '-f']
    try:
        out = _invoke_runner(img_cmd, app, runner=runner)
        img_freed = parse_reclaimed_space_bytes(out)
        reclaimed += img_freed
        actions.append({'step': 'dind_image_prune', 'env': env, 'ok': True, 'freed_bytes': img_freed})
    except (OSError, subprocess.CalledProcessError) as exc:
        actions.append({'step': 'dind_image_prune', 'env': env, 'ok': False, 'error': str(exc)})

    limit = app.dind_cache_limit(cfg)
    builder_cmd = [*base, 'builder', 'prune', '-af']
    if limit:
        builder_cmd += ['--reserved-space', limit]
    try:
        out = _invoke_runner(builder_cmd, app, runner=runner)
        bld_freed = parse_reclaimed_space_bytes(out)
        reclaimed += bld_freed
        actions.append({
            'step': 'dind_builder_prune',
            'env': env,
            'reserved_space': limit or 'none',
            'ok': True,
            'freed_bytes': bld_freed,
        })
    except (OSError, subprocess.CalledProcessError) as exc:
        actions.append({'step': 'dind_builder_prune', 'env': env, 'ok': False, 'error': str(exc)})

    return actions, reclaimed


def cleanup_container_caches_safe(app, env, runner=None):
    """Run non-destructive uv/npm/pnpm shared package cache cleanup via a running dev container."""
    cname = app.container_name(env)
    script = (
        'command -v uv >/dev/null 2>&1 && uv cache prune || true; '
        'command -v npm >/dev/null 2>&1 && npm cache clean --force || true; '
        'command -v pnpm >/dev/null 2>&1 && pnpm store prune --store-dir /vault/shared/cache/pnpm || true'
    )
    cmd = ['docker', 'exec', cname, 'bash', '-lc', script]
    try:
        _invoke_runner(cmd, app, runner=runner)
        return {'step': 'package_caches', 'env': env, 'ok': True}
    except (OSError, subprocess.CalledProcessError) as exc:
        return {'step': 'package_caches', 'env': env, 'ok': False, 'error': str(exc)}


def cleanup_container_tmp_safe(app, env, max_age_hours=48, runner=None):
    """Run non-destructive inactive /tmp cleanup inside a running dev container."""
    cname = app.container_name(env)
    script = (
        f'command -v dev-tmp-clean >/dev/null 2>&1 '
        f'&& dev-tmp-clean --max-age-hours {int(max_age_hours)} --quiet || true'
    )
    cmd = ['docker', 'exec', cname, 'bash', '-lc', script]
    try:
        _invoke_runner(cmd, app, runner=runner)
        return {'step': 'tmp_clean', 'env': env, 'ok': True}
    except (OSError, subprocess.CalledProcessError) as exc:
        return {'step': 'tmp_clean', 'env': env, 'ok': False, 'error': str(exc)}


def _build_warning_summary(snapshot):
    hd = snapshot['host_disk']
    recl = snapshot['reclaimable']
    parts = []
    if hd['low_disk']:
        parts.append(
            f"disco baixo ({format_bytes(hd['free_bytes'])} livres, {hd['used_percent']}% usado)"
        )
    if recl['high_reclaimable']:
        parts.append(f"{format_bytes(recl['total_bytes'])} liberáveis em DinD/caches")
    return '; '.join(parts) if parts else None


def run_autoprune(app, scheduled=False, probe=None, runner=None, notifier=None, disk_usage=None):
    """Execute autoprune check/notify/safe-prune workflow and record vault/_state/disk.json."""
    common = app.settings()
    mode = auto_prune_mode(common)
    if mode == 'off':
        return {
            'schema_version': SCHEMA_VERSION,
            'mode': 'off',
            'scheduled': bool(scheduled),
            'skipped': True,
            'reason': 'auto_prune_mode=off',
            'actions': [],
            'freed_bytes': 0,
            'notified': False,
        }

    probe = probe or default_probe_command
    with acquire_prune_lock(app) as (acquired, lock_path):
        if not acquired:
            return {
                'schema_version': SCHEMA_VERSION,
                'mode': mode,
                'scheduled': bool(scheduled),
                'skipped': True,
                'locked': True,
                'lock_path': str(lock_path),
                'reason': 'lock_busy',
                'actions': [],
                'freed_bytes': 0,
                'notified': False,
            }

        disk_path = app.ROOT / 'vault/_state/disk.json'
        prev = read_json_safe(disk_path)
        pruned_at = prev.get('pruned_at') if isinstance(prev, dict) else None

        before = collect_disk_snapshot(app, probe=probe, disk_usage=disk_usage)
        checked_at = utc_now_iso()
        actions = []
        warnings = []
        freed_bytes = 0
        final_snapshot = before

        if mode == 'safe':
            dind_stdout_reclaimed = 0
            shared_caches_cleaned = False
            for env_item in before['environments']:
                env = env_item['name']
                cfg = app.env_config(env)
                if env_item['dind_running']:
                    dind_actions, dind_rec = cleanup_dind_safe(app, env, cfg, runner=runner)
                    actions.extend(dind_actions)
                    dind_stdout_reclaimed += dind_rec
                    for act in dind_actions:
                        if not act['ok']:
                            warnings.append(f"{env} ({act['step']}): {act['error']}")
                if env_item['running']:
                    if not shared_caches_cleaned:
                        cache_act = cleanup_container_caches_safe(app, env, runner=runner)
                        actions.append(cache_act)
                        if cache_act['ok']:
                            shared_caches_cleaned = True
                        else:
                            warnings.append(f"{env} ({cache_act['step']}): {cache_act['error']}")
                    tmp_act = cleanup_container_tmp_safe(app, env, runner=runner)
                    actions.append(tmp_act)
                    if not tmp_act['ok']:
                        warnings.append(f"{env} ({tmp_act['step']}): {tmp_act['error']}")

            host_cleanup = cleanup_host_vault_artifacts(app)
            if host_cleanup['removed_agy_old']:
                actions.append({
                    'step': 'agy_old_cleanup',
                    'files': host_cleanup['removed_agy_old'],
                    'ok': True,
                })
            if host_cleanup['cleaned_extensions_cache']:
                actions.append({
                    'step': 'extensions_cache_cleanup',
                    'dirs': host_cleanup['cleaned_extensions_cache'],
                    'ok': True,
                })

            after = collect_disk_snapshot(app, probe=probe, disk_usage=disk_usage)
            pruned_at = utc_now_iso()
            host_free_delta = max(0, after['host_disk']['free_bytes'] - before['host_disk']['free_bytes'])
            dind_delta = max(0, before['reclaimable']['dind_bytes'] - after['reclaimable']['dind_bytes'])
            dind_freed = max(dind_delta, dind_stdout_reclaimed)
            freed_bytes = max(host_free_delta, dind_freed + host_cleanup['freed_bytes'])
            final_snapshot = after

        warning_summary = _build_warning_summary(final_snapshot)
        if warning_summary and warning_summary not in warnings:
            warnings.append(warning_summary)

        notified = False
        if mode == 'notify':
            if warning_summary:
                hd = final_snapshot['host_disk']
                body = (
                    f"{format_bytes(hd['free_bytes'])} livres ({hd['used_percent']}% usado). "
                    "Execute: dev-ctl disk / dev-ctl prune"
                )
                if final_snapshot['reclaimable']['high_reclaimable']:
                    body = (
                        f"{format_bytes(final_snapshot['reclaimable']['total_bytes'])} liberáveis; "
                        + body
                    )
                notified = notify_desktop('dev-envs: alerta de disco', body, runner=notifier)
        elif mode == 'safe':
            if freed_bytes > 0 or warning_summary:
                hd = final_snapshot['host_disk']
                if freed_bytes > 0 and warning_summary:
                    body = (
                        f"Liberados {format_bytes(freed_bytes)}, mas alerta persiste: "
                        f"{format_bytes(hd['free_bytes'])} livres ({hd['used_percent']}% usado). "
                        "Use dev-ctl disk / dev-ctl prune."
                    )
                elif freed_bytes > 0:
                    body = (
                        f"Limpeza segura liberou {format_bytes(freed_bytes)}. "
                        f"Espaço livre atual: {format_bytes(hd['free_bytes'])} ({hd['used_percent']}% usado)."
                    )
                else:
                    body = (
                        f"Alerta de disco persiste ({format_bytes(hd['free_bytes'])} livres, "
                        f"{hd['used_percent']}% usado). Use dev-ctl disk / dev-ctl prune."
                    )
                notified = notify_desktop('dev-envs: limpeza de disco', body, runner=notifier)

        report = {
            'schema_version': SCHEMA_VERSION,
            'checked_at': checked_at,
            'pruned_at': pruned_at,
            'mode': mode,
            'scheduled': bool(scheduled),
            'skipped': False,
            'thresholds': final_snapshot['thresholds'],
            'host_disk': final_snapshot['host_disk'],
            'host_artifacts': final_snapshot['host_artifacts'],
            'reclaimable': final_snapshot['reclaimable'],
            'environments': final_snapshot['environments'],
            'actions': actions,
            'freed_bytes': freed_bytes,
            'warning': warning_summary,
            'warnings': warnings,
            'notified': notified,
        }
        write_private_json(disk_path, report)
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
    """Render (service_text, timer_text) for user-level periodic disk check and safe prune."""
    controller = systemd_escape_arg(app.ROOT / 'lib/dev_envs.py')
    python_bin = systemd_escape_arg(sys.executable or '/usr/bin/python3')
    service = (
        '[Unit]\n'
        'Description=dev-envs automatic disk alerts and safe prune\n'
        'After=default.target\n\n'
        '[Service]\n'
        'Type=oneshot\n'
        f'ExecStart={python_bin} {controller} autoprune run --scheduled\n'
    )
    timer = (
        '[Unit]\n'
        'Description=Periodic dev-envs disk monitor and safe prune (every 6h)\n\n'
        '[Timer]\n'
        'OnBootSec=10min\n'
        'OnUnitActiveSec=6h\n'
        'RandomizedDelaySec=10min\n'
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
    """Write dev-envs-autoprune.service and .timer atomically."""
    service_path, timer_path = systemd_unit_paths(home)
    service_path.parent.mkdir(parents=True, exist_ok=True)
    service_txt, timer_txt = render_systemd_units(app)
    for path, content in ((service_path, service_txt), (timer_path, timer_txt)):
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as handle:
            handle.write(content)
            tmp_name = handle.name
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    return service_path, timer_path


def maybe_setup_systemd_on_install(app, home=None, systemctl_runner=None):
    """Safely configure user systemd timer during install_commands when available."""
    common = app.settings(required=False)
    if not common or auto_prune_mode(common) == 'off':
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


def autoprune_status(app, home=None, systemctl_runner=None, disk_usage=None):
    """Collect side-effect-free status of autoprune configuration, timer, and last report."""
    common = app.settings()
    mode = auto_prune_mode(common)
    warn_free_gb = disk_warn_free_gb(common)
    warn_used_pct = disk_warn_used_percent(common)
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

    host_disk = _host_disk_metrics(
        app, disk_usage=disk_usage, warn_free_gb=warn_free_gb, warn_used_pct=warn_used_pct,
    )
    prev = read_json_safe(app.ROOT / 'vault/_state/disk.json')
    last_summary = None
    if isinstance(prev, dict):
        recl = prev.get('reclaimable') if isinstance(prev.get('reclaimable'), dict) else {}
        last_summary = {
            'checked_at': prev.get('checked_at'),
            'pruned_at': prev.get('pruned_at'),
            'mode': prev.get('mode'),
            'freed_bytes': prev.get('freed_bytes', 0),
            'reclaimable_bytes': recl.get('total_bytes', 0),
            'warning': prev.get('warning'),
        }

    return {
        'mode': mode,
        'disk_warn_free_gb': warn_free_gb,
        'disk_warn_used_percent': warn_used_pct,
        'units_installed': units_installed,
        'service_path': str(service_path),
        'timer_path': str(timer_path),
        'timer_enabled': timer_enabled,
        'timer_active': timer_active,
        'report_path': str(app.ROOT / 'vault/_state/disk.json'),
        'lock_path': str(app.ROOT / 'vault/_state/prune.lock'),
        'host_disk': host_disk,
        'last_report': last_summary,
    }


def _format_status_human(info):
    mode_desc = {
        'notify': 'notify (apenas monitora, grava estado e notifica; sem apagar automaticamente)',
        'safe': 'safe (limpeza não destrutiva automática + notificação)',
        'off': 'off (monitoramento automático desativado)',
    }[info['mode']]
    timer_txt = (
        'ativo' if info['timer_active']
        else ('instalado (systemd indisponível/inativo)' if info['units_installed'] else 'não instalado')
    )
    hd = info['host_disk']
    lines = [
        f"Auto-prune: {mode_desc}",
        f"Limites de alerta: livre < {info['disk_warn_free_gb']} GB ou uso >= {info['disk_warn_used_percent']}%",
        f"Disco atual ({hd['root']}): {format_bytes(hd['used_bytes'])} / {format_bytes(hd['total_bytes'])} "
        f"({hd['used_percent']}%, livre: {format_bytes(hd['free_bytes'])})",
        f"Timer systemd (--user): {timer_txt} [{info['timer_path']}]",
    ]
    lr = info.get('last_report')
    if lr:
        lines.append(
            f"Último relatório: verificado={lr['checked_at'] or '-'} | "
            f"limpo={lr['pruned_at'] or '-'} | liberado={format_bytes(lr['freed_bytes'] or 0)}"
        )
        if lr.get('warning'):
            lines.append(f"Aviso registrado: {lr['warning']}")
    else:
        lines.append('Último relatório: nenhum registrado ainda (rode: dev-ctl autoprune run)')
    return '\n'.join(lines)


def _format_run_human(report):
    if report.get('skipped'):
        if report.get('locked'):
            return f"Auto-prune ignorado: outra execução está ativa ({report.get('lock_path')})."
        return f"Auto-prune ignorado (modo: {report.get('mode')})."
    hd = report['host_disk']
    recl = report['reclaimable']
    lines = [
        f"Auto-prune ({report['mode']}): {format_bytes(hd['free_bytes'])} livres ({hd['used_percent']}% usado)",
        f"Liberável estimado (DinD/caches): {format_bytes(recl['total_bytes'])}",
    ]
    if report['mode'] == 'safe':
        lines.append(
            f"Limpeza segura concluída: {len(report['actions'])} etapa(s), "
            f"liberado={format_bytes(report['freed_bytes'])}"
        )
    if report.get('warning'):
        lines.append(f"Aviso: {report['warning']}")
    lines.append(f"Estado gravado em: vault/_state/disk.json")
    return '\n'.join(lines)


def cmd_autoprune(args, app, home=None, systemctl_runner=None, probe=None,
                  runner=None, notifier=None, disk_usage=None):
    """CLI handler for `dev-ctl autoprune [status|enable|disable|mode <notify|safe|off>|run] [--json]`."""
    as_json = False
    cleaned = []
    for arg in args:
        if arg == '--json':
            as_json = True
        else:
            cleaned.append(arg)
    usage = 'Uso: dev-ctl autoprune [status | enable | disable | mode <notify|safe|off> | run] [--json]'
    if cleaned[:1] in (['help'], ['--help'], ['-h']):
        print(usage)
        return None

    sub = cleaned[0] if cleaned else 'status'
    rest = cleaned[1:]
    target_home = home or Path.home()

    if sub == 'status':
        if rest:
            app.fail(usage)
        info = autoprune_status(
            app, home=target_home, systemctl_runner=systemctl_runner, disk_usage=disk_usage,
        )
        print(json.dumps(info, ensure_ascii=False, indent=2) if as_json else _format_status_human(info))
        return info

    if sub == 'mode':
        if len(rest) != 1 or rest[0] not in AUTO_PRUNE_MODES:
            app.fail('Uso: dev-ctl autoprune mode <notify|safe|off> [--json]')
        chosen = rest[0]
        set_autoprune_mode(app, chosen)
        if chosen == 'off' and (systemctl_runner is not None or systemd_user_bus_available(target_home)):
            sys_run = systemctl_runner or default_systemctl_runner
            sys_run(['disable', '--now', SYSTEMD_TIMER_NAME])
        info = autoprune_status(
            app, home=target_home, systemctl_runner=systemctl_runner, disk_usage=disk_usage,
        )
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(f'Modo de auto-prune definido como: {chosen}.')
        return info

    if sub == 'enable':
        if rest:
            app.fail(usage)
        common = app.settings()
        cur_mode = auto_prune_mode(common)
        if cur_mode == 'off':
            set_autoprune_mode(app, DEFAULT_AUTO_PRUNE_MODE)
        elif 'auto_prune_mode' not in common:
            set_autoprune_mode(app, cur_mode)
        write_systemd_units(app, home=target_home)
        if systemctl_runner is not None or systemd_user_bus_available(target_home):
            sys_run = systemctl_runner or default_systemctl_runner
            sys_run(['daemon-reload'])
            sys_run(['enable', '--now', SYSTEMD_TIMER_NAME])
        info = autoprune_status(
            app, home=target_home, systemctl_runner=systemctl_runner, disk_usage=disk_usage,
        )
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(f"Auto-prune habilitado (modo: {info['mode']}). Unidades gravadas em {info['timer_path']}.")
        return info

    if sub == 'disable':
        if rest:
            app.fail(usage)
        set_autoprune_mode(app, 'off')
        if systemctl_runner is not None or systemd_user_bus_available(target_home):
            sys_run = systemctl_runner or default_systemctl_runner
            sys_run(['disable', '--now', SYSTEMD_TIMER_NAME])
        info = autoprune_status(
            app, home=target_home, systemctl_runner=systemctl_runner, disk_usage=disk_usage,
        )
        if as_json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print('Auto-prune em background desativado (modo: off).')
        return info

    if sub == 'run':
        scheduled = False
        unknown = []
        for item in rest:
            if item == '--scheduled':
                scheduled = True
            else:
                unknown.append(item)
        if unknown:
            app.fail(usage)
        report = run_autoprune(
            app,
            scheduled=scheduled,
            probe=probe,
            runner=runner,
            notifier=notifier,
            disk_usage=disk_usage,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2) if as_json else _format_run_human(report))
        return report

    app.fail(usage)
