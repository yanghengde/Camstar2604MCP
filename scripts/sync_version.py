"""Stamp root VERSION file from the latest Git committer timestamp (YY.MMDD.SSSSS).

Run before building an offline zip / release package so deployments without `.git`
report the exact same version string as Git checkouts.
"""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.version import VERSION_FILE, _read_git_version


def main() -> int:
    info = _read_git_version()
    if info is None:
        print("Error: unable to read latest Git commit timestamp.", file=sys.stderr)
        return 1
    line = " ".join(part for part in (info["version"], info["commit"], info["committed_at"]) if part)
    VERSION_FILE.write_text(line + "\n", encoding="utf-8")
    print(f"Synced {VERSION_FILE} -> {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
