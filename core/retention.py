"""Retain authoritative conversations/plans; expire only configured auxiliary data."""
import asyncio
import logging
from pathlib import Path
import re
import sqlite3
import time

from config import UPLOAD_RETENTION_DAYS, PERF_RETENTION_DAYS, LANGGRAPH_CHECKPOINT_DB, CHECKPOINT_RETENTION_DAYS
from core.perf_logger import prune_perf_logs
from core.async_io import durable_io


def prune_uploads(runs, directory='data/uploads', days=UPLOAD_RETENTION_DAYS):
    if not days:
        return 0
    root = Path(directory).resolve()
    if not root.exists():
        return 0
    with runs.db() as db:
        protected = [row[0] for row in db.execute(
            "SELECT message FROM runs WHERE status NOT IN ('completed','cancelled','failed')")]
    removed = 0
    for path in root.iterdir():
        if (path.is_symlink() or not path.is_file() or path.resolve().parent != root
                or not re.match(r'^[0-9a-f]{32}_', path.name)
                or any(path.name in message for message in protected)):
            continue
        if path.stat().st_mtime < time.time() - days*86400:
            path.unlink()
            removed += 1
    return removed


def prune_langgraph_checkpoints(runs=None, db_path=LANGGRAPH_CHECKPOINT_DB, days=CHECKPOINT_RETENTION_DAYS):
    """Prune intermediate step checkpoints for non-active threads, keeping each thread's latest snapshot."""
    if not days or not Path(db_path).exists():
        return 0
    protected = set()
    if runs is not None:
        with runs.db() as rdb:
            for row in rdb.execute("SELECT username, session_id FROM runs WHERE status NOT IN ('completed','cancelled','failed')"):
                protected.add(f"{row[0]}:{row[1]}")
    db = sqlite3.connect(db_path, timeout=10)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'").fetchone():
            return 0
        has_writes = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='writes'").fetchone())
        latest = db.execute("SELECT thread_id, checkpoint_ns, MAX(checkpoint_id) FROM checkpoints GROUP BY thread_id, checkpoint_ns").fetchall()
        if has_writes:
            for tid, cns, cid in latest:
                if tid in protected:
                    continue
                if db.execute(
                    "SELECT 1 FROM writes WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id=? AND channel='__interrupt__' LIMIT 1",
                    (tid, cns, cid),
                ).fetchone():
                    protected.add(tid)
        deleted = 0
        with db:
            for tid, cns, cid in latest:
                if tid in protected:
                    continue
                cur = db.execute(
                    "DELETE FROM checkpoints WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id!=?",
                    (tid, cns, cid),
                )
                deleted += cur.rowcount
                if has_writes and cur.rowcount:
                    db.execute(
                        "DELETE FROM writes WHERE thread_id=? AND checkpoint_ns=? AND checkpoint_id!=?",
                        (tid, cns, cid),
                    )
        if deleted:
            db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        return deleted
    finally:
        db.close()


def maintain(runs):
    from agent.experience import prune_events
    return {'perf_groups': prune_perf_logs(), 'chat_events': runs.prune_events(),
            'uploads': prune_uploads(runs), 'experience_events': prune_events(PERF_RETENTION_DAYS),
            'langgraph_checkpoints': prune_langgraph_checkpoints(runs)}


async def maintenance_loop(runs):
    while True:
        try:
            await durable_io(maintain, runs)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).exception('Auxiliary data retention failed')
        await asyncio.sleep(86400)
