"""On-disk state: the poll watchlist, dedupe records, and message rotation."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path

from . import config


def ensure_dir() -> Path:
    path = config.state_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def bag_path() -> Path:
    return ensure_dir() / "messages.json"


def watchlist_path() -> Path:
    return ensure_dir() / "watchlist.json"


def sent_path() -> Path:
    return ensure_dir() / "sent.json"


@contextmanager
def file_lock(name: str):
    """Advisory lock so concurrent notifiers don't corrupt shared JSON."""
    path = ensure_dir() / name
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield fh
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def load_watchlist() -> dict:
    return _read_json(watchlist_path(), {})


def save_watchlist(data: dict) -> None:
    _write_json(watchlist_path(), data)


def add_watch(job_id: str, record: dict) -> None:
    with file_lock("watchlist.lock"):
        data = load_watchlist()
        data[str(job_id)] = record
        save_watchlist(data)


def remove_watch(job_id: str) -> bool:
    with file_lock("watchlist.lock"):
        data = load_watchlist()
        existed = data.pop(str(job_id), None) is not None
        save_watchlist(data)
    return existed


def mark_sent(key: str) -> bool:
    """Record that a notification went out. Returns False if already sent.

    Guards against a doubled notification when both backends, or a retried
    companion job, cover the same job.
    """
    with file_lock("sent.lock"):
        data = _read_json(sent_path(), {})
        if key in data:
            return False
        data[key] = True
        # Keep the ledger from growing without bound.
        if len(data) > 5000:
            data = dict(list(data.items())[-2000:])
        _write_json(sent_path(), data)
    return True
