"""Global pytest isolation from live runtime databases and maintenance tasks."""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest


def pytest_configure(config):
    """Redirect live runtime SQLite paths before test collection imports app modules."""
    runtime_dir = Path(tempfile.mkdtemp(prefix="pytest-camstar-runtime-"))
    config._camstar_runtime_dir = runtime_dir
    defaults = {
        "CHAT_RUN_DB": str(runtime_dir / "chat_runs.sqlite"),
        "LANGGRAPH_CHECKPOINT_DB": str(runtime_dir / "langgraph_checkpoints.sqlite"),
        "EXPERIENCE_DB": str(runtime_dir / "agent_experience.sqlite"),
        "CHAT_CHART_DB": str(runtime_dir / "chat_charts.sqlite3"),
        "CHAT_TABLE_DB": str(runtime_dir / "chat_tables.sqlite3"),
    }
    config._camstar_env_restore = {key: os.environ.get(key) for key in defaults}
    for key, value in defaults.items():
        os.environ[key] = value
    if "config" in sys.modules:
        cfg = sys.modules["config"]
        for key, value in defaults.items():
            if hasattr(cfg, key):
                setattr(cfg, key, value)


def pytest_unconfigure(config):
    restore = getattr(config, "_camstar_env_restore", None)
    if restore:
        for key, previous in restore.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous
    runtime_dir = getattr(config, "_camstar_runtime_dir", None)
    if runtime_dir:
        shutil.rmtree(runtime_dir, ignore_errors=True)


async def _noop_maintenance_loop(_runs):
    await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def _isolate_web_runtime(monkeypatch, tmp_path):
    """Prevent TestClient(create_app()) lifespans from touching live data/ state."""
    import core.retention as retention

    monkeypatch.setattr(retention, "maintenance_loop", _noop_maintenance_loop)
    if "web.app" in sys.modules:
        monkeypatch.setattr(sys.modules["web.app"], "maintenance_loop", _noop_maintenance_loop)

    if "web.chat_runs" in sys.modules:
        chat_runs_module = sys.modules["web.chat_runs"]
        isolated = chat_runs_module.ChatRuns(tmp_path / "chat_runs.sqlite")
        monkeypatch.setattr(chat_runs_module, "RUNS", isolated)
        if "web.app" in sys.modules:
            monkeypatch.setattr(sys.modules["web.app"], "RUNS", isolated)
        if "web.routes" in sys.modules:
            monkeypatch.setattr(sys.modules["web.routes"], "RUNS", isolated)
