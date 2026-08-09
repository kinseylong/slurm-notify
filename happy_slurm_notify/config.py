"""Configuration loading and defaults."""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path

DEFAULTS = {
    # "dependency": a companion Slurm job fires when yours ends (no daemon needed).
    # "poll": a background process on the login node watches sacct.
    "backend": "dependency",
    # Notify only on these outcomes; "all" means every terminal state.
    "notify_on": ["all"],
    # "summary" sends one notification once every array task is done;
    # "each" sends one per task.
    "array": "summary",
    "log_tail_lines": 25,
    "log_tail_on_success": False,
    "email": {"enabled": True, "to": [], "from": "", "html": True},
    "sms": {"enabled": False, "to": []},
    "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": "", "token": ""},
    "pushover": {"enabled": False, "token": "", "user": ""},
    "dependency": {
        # Empty means "use the cluster default". On clusters where only some
        # nodes can send mail, pin these to one that can — `happy-slurm-notify probe`
        # finds out which.
        "partition": "",
        "nodelist": "",
        "time": "10",
        "extra_args": [],
    },
    "poll": {"interval": 30, "idle_exit": 300},
}


class ConfigError(RuntimeError):
    pass


def config_path() -> Path:
    env = os.environ.get("HAPPY_SLURM_NOTIFY_CONFIG")
    if env:
        return Path(env)
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "happy-slurm-notify" / "config.toml"


def state_dir() -> Path:
    env = os.environ.get("HAPPY_SLURM_NOTIFY_STATE")
    if env:
        return Path(env)
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "happy-slurm-notify"


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _as_list(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


def load(path: Path | None = None) -> dict:
    # Absolute, because this path is handed to the poll daemon and to notifier
    # jobs, which run with a different working directory than the caller.
    path = (path or config_path()).expanduser().resolve()
    if path.exists():
        try:
            user = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"could not read config {path}: {exc}") from exc
    else:
        user = {}
    cfg = _merge(DEFAULTS, user)
    cfg["email"]["to"] = _as_list(cfg["email"].get("to"))
    cfg["sms"]["to"] = _as_list(cfg["sms"].get("to"))
    cfg["notify_on"] = [s.upper() for s in _as_list(cfg.get("notify_on")) or ["ALL"]]
    cfg["_path"] = str(path)
    return cfg


def active_channels(cfg: dict) -> list[str]:
    names = []
    if cfg["email"]["enabled"] and cfg["email"]["to"]:
        names.append("email")
    if cfg["sms"]["enabled"] and cfg["sms"]["to"]:
        names.append("sms")
    if cfg["ntfy"]["enabled"] and cfg["ntfy"]["topic"]:
        names.append("ntfy")
    if cfg["pushover"]["enabled"] and cfg["pushover"]["token"] and cfg["pushover"]["user"]:
        names.append("pushover")
    return names


def should_notify(cfg: dict, state: str) -> bool:
    wanted = cfg["notify_on"]
    if "ALL" in wanted:
        return True
    if "FAIL" in wanted or "FAILED" in wanted:
        # Treat any non-success terminal state as a failure for this purpose.
        if state != "COMPLETED":
            return True
    return state.upper() in wanted


TEMPLATE = """# happy-slurm-notify configuration
# Docs: https://github.com/kinseylong/happy-slurm-notify

# "dependency" attaches a companion Slurm job that fires the moment your job
# ends — nothing needs to stay running on the login node.
# "poll" instead runs a background watcher on the login node.
backend = "dependency"

# Which outcomes to notify about: ["all"], ["fail"], or explicit states like
# ["COMPLETED", "TIMEOUT"].
notify_on = ["all"]

# "summary" = one notification when a whole array finishes; "each" = per task.
array = "summary"

# Lines of the job log to include. Always shown on failure.
log_tail_lines = 25
log_tail_on_success = false

[email]
enabled = true
to = ["{email}"]
# from = "me@example.org"   # optional; defaults to your local user address
html = true

[sms]
# Free carrier email-to-SMS gateway, e.g. "5105551234@vtext.com" (Verizon),
# "@txt.att.net" (AT&T), "@tmomail.net" (T-Mobile).
enabled = false
to = []

[ntfy]
# Free push to your phone: install the ntfy app, subscribe to a private topic.
enabled = false
server = "https://ntfy.sh"
topic = ""

[pushover]
enabled = false
token = ""
user = ""

[dependency]
# Where the companion notifier job runs. Leave empty for the cluster default.
# If only some nodes can send mail, pin these — `happy-slurm-notify probe` reports
# which partitions work.
partition = "{partition}"
nodelist = "{nodelist}"
time = "10"

[poll]
interval = 30
idle_exit = 300
"""


def write_template(
    path: Path, email: str = "you@example.org", partition: str = "", nodelist: str = ""
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(email=email, partition=partition, nodelist=nodelist))
