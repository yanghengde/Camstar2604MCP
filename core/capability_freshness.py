"""Detect code edits that a running Python process has not loaded.

This is a deployment check, never a new claim of MES transaction acceptance.
Snapshots contain relative paths and hashes only, no configuration or secrets.
"""
import hashlib
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CACHE_LOCK = threading.Lock()
_STAT_CACHE: dict[tuple[str, str], tuple[int, int, int, str | None]] = {}
_RECENT_WINDOW_NS = 2_000_000_000


def source_snapshot():
    result = {}
    root_key = str(ROOT)
    now_ns = time.time_ns()
    seen: set[tuple[str, str]] = set()
    for folder in ('agent', 'tools', 'core'):
        base = ROOT / folder
        if not base.exists():
            continue
        for path in sorted(base.rglob('*.py')):
            relative = path.relative_to(ROOT).as_posix()
            cache_key = (root_key, relative)
            seen.add(cache_key)
            try:
                st = path.stat()
                sig = (st.st_mtime_ns, st.st_size, getattr(st, 'st_ctime_ns', 0))
                with _CACHE_LOCK:
                    cached = _STAT_CACHE.get(cache_key)
                if (cached is not None and cached[:3] == sig
                        and (now_ns - st.st_mtime_ns) >= _RECENT_WINDOW_NS):
                    result[relative] = cached[3]
                    continue
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                with _CACHE_LOCK:
                    _STAT_CACHE[cache_key] = (*sig, digest)
                result[relative] = digest
            except OSError:
                result[relative] = None
    with _CACHE_LOCK:
        for stale in [k for k in _STAT_CACHE if k[0] == root_key and k not in seen]:
            del _STAT_CACHE[stale]
    return result


LOADED_SOURCES = source_snapshot()


def catalog_freshness():
    current = source_snapshot()
    changed = sorted(path for path in current.keys() | LOADED_SOURCES.keys()
                     if current.get(path) != LOADED_SOURCES.get(path))
    return {'registry_scope': 'current_running_process',
            'metadata_refresh': 'read_on_every_request',
            'reload_required': bool(changed), 'changed_source_files': changed,
            'acceptance_is_automatic': False}
