"""Domain-independent validation, file locking, and durable JSON storage."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterator

try:
    from opl_client.helpers import exclusive_file_lock as _sdk_file_lock
except ModuleNotFoundError:
    _sdk_file_lock = None


@contextmanager
def exclusive_lock(lock_path: Path, timeout_seconds: float = 10.0) -> Iterator[None]:
    """Acquire an exclusive process lock via opl_client/filelock or POSIX fcntl floor."""
    if _sdk_file_lock is not None:
        with _sdk_file_lock(lock_path, timeout_seconds=timeout_seconds):
            yield
        return
    try:
        from filelock import FileLock  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        FileLock = None
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if FileLock is not None:
        with FileLock(str(lock_path), timeout=timeout_seconds):
            yield
        return
    import fcntl

    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def text(value: object, name: str, limit: int = 4096) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{name} must be a non-empty string of at most {limit} characters")
    return value.strip()


def item_digest(value: dict[str, Any]) -> str:
    material = {key: item for key, item in value.items() if key not in {"digest", "actions"}}
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".persona-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
