"""Application version derived from Git committer timestamp (YY.MMDD.SSSSS).

Resolution priority:
1. APP_VERSION environment variable (explicit CI/CD override)
2. Latest Git commit committer timestamp (`git log -1 --format=%ct %h`), formatted in
   UTC+8 as `YY.MMDD.SSSSS` where SSSSS is seconds since 00:00:00 (00000..86399)
3. Static root `VERSION` file (used by offline zip / `git archive` deployments without .git)
4. Safe fallback (`00.0000.00000`)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import threading

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "VERSION"
VERSION_TZ = timezone(timedelta(hours=8))

_LOCK = threading.Lock()
_CACHED: dict[str, str] | None = None


def format_timestamp_version(
    epoch_seconds: int | float,
    tz: timezone = VERSION_TZ,
) -> str:
    """Format a Unix timestamp as YY.MMDD.SSSSS (seconds since local midnight)."""
    dt = datetime.fromtimestamp(int(epoch_seconds), tz=tz)
    seconds_of_day = dt.hour * 3600 + dt.minute * 60 + dt.second
    return f"{dt.year % 100:02d}.{dt.month:02d}{dt.day:02d}.{seconds_of_day:05d}"


def _read_git_version(repo_dir: Path = ROOT) -> dict[str, str] | None:
    try:
        proc = subprocess.run(
            ["git", "log", "-1", "--format=%ct %h"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    parts = proc.stdout.strip().split()
    if not parts or not parts[0].isdigit():
        return None
    ts = int(parts[0])
    commit = parts[1] if len(parts) > 1 else ""
    dt = datetime.fromtimestamp(ts, tz=VERSION_TZ)
    return {
        "version": format_timestamp_version(ts),
        "commit": commit,
        "committed_at": dt.strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "source": "git",
    }


def _read_version_file(path: Path | None = None) -> dict[str, str] | None:
    target = path if path is not None else VERSION_FILE
    try:
        raw = target.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not lines:
        return None
    parts = lines[0].split()
    version = parts[0]
    commit = parts[1] if len(parts) > 1 else ""
    committed_at = " ".join(parts[2:]) if len(parts) > 2 else ""
    return {
        "version": version,
        "commit": commit,
        "committed_at": committed_at,
        "source": "version_file",
    }


def get_version_info(*, refresh: bool = False) -> dict[str, str]:
    """Return cached version metadata: version, commit, committed_at, source."""
    global _CACHED
    with _LOCK:
        if _CACHED is not None and not refresh:
            return dict(_CACHED)

    env_version = os.getenv("APP_VERSION", "").strip()
    if env_version:
        info = {
            "version": env_version,
            "commit": os.getenv("APP_COMMIT", "").strip(),
            "committed_at": os.getenv("APP_COMMITTED_AT", "").strip(),
            "source": "env",
        }
    else:
        info = _read_git_version() or _read_version_file() or {
            "version": "00.0000.00000",
            "commit": "",
            "committed_at": "",
            "source": "unknown",
        }

    with _LOCK:
        _CACHED = dict(info)
    return info


def get_app_version(*, refresh: bool = False) -> str:
    """Return the current YY.MMDD.SSSSS application version string."""
    return get_version_info(refresh=refresh)["version"]
