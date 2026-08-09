"""On-disk state: the poll watchlist, dedupe records, and message rotation."""

from __future__ import annotations

import fcntl
import json
import os
import time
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


def notes_path() -> Path:
    return ensure_dir() / "notes.json"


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


def set_note(job_id: str, description: str = "", next_steps: str = "") -> None:
    """Remember what a job is for, so the notification can say so.

    Written on the login node at submit time; read later by whatever process
    renders the notification (a companion job on another node, or the daemon),
    which is why it lives in the shared state directory rather than in memory.
    """
    if not (description or next_steps):
        return
    with file_lock("notes.lock"):
        data = _read_json(notes_path(), {})
        data[str(job_id)] = {
            "description": description or "",
            "next_steps": next_steps or "",
            "added": time.time(),
        }
        if len(data) > 2000:
            data = dict(sorted(data.items(), key=lambda kv: kv[1].get("added", 0))[-1000:])
        _write_json(notes_path(), data)


def get_note(job_id: str) -> dict:
    """Look up a job's note. Array tasks inherit the parent job's note."""
    data = _read_json(notes_path(), {})
    job_id = str(job_id)
    return data.get(job_id) or data.get(job_id.split("_")[0]) or {}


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
