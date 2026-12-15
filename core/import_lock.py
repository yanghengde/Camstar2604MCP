"""Nonblocking OS locks shared by import workers on the same filesystem."""
from contextlib import contextmanager, ExitStack
import hashlib
import os
import unicodedata


def _lock_key(entity_type: str, identity: str) -> str:
    normalized = unicodedata.normalize("NFC", identity).casefold()
    if entity_type == "Workflows":
        # Preserve identical lock key hash with workflow_locks so legacy and universal
        # Workflow imports mutually exclude each other on the same route.
        return hashlib.sha256(normalized.encode()).hexdigest()
    raw = unicodedata.normalize("NFC", entity_type).casefold() + "\0" + normalized
    return hashlib.sha256(raw.encode()).hexdigest()


@contextmanager
def entity_locks(directory, targets):
    """Acquire nonblocking OS locks for an iterable of (entity_type, identity) pairs."""
    directory.mkdir(parents=True, exist_ok=True)
    keys = sorted({_lock_key(entity_type, identity) for entity_type, identity in targets})
    with ExitStack() as stack:
        for key in keys:
            handle = stack.enter_context(open(directory / (key + ".lock"), "a+b"))
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("目标对象正在被另一导入任务处理；本次未领取计划，稍后重试或重新预览。") from exc
        yield


@contextmanager
def workflow_locks(directory, workflows):
    targets = [("Workflows", f"{w['name']}\0{w['revision']}") for w in workflows]
    try:
        with entity_locks(directory, targets):
            yield
    except RuntimeError as exc:
        raise RuntimeError("该路线正在被另一导入任务处理；本次未领取计划，稍后重试或重新预览。") from exc
