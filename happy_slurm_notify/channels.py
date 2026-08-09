"""Delivery channels: email, SMS gateway, ntfy, Pushover."""

from __future__ import annotations

import getpass
import json
import os
import shutil
import smtplib
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

SENDMAIL_CANDIDATES = ["/usr/sbin/sendmail", "/usr/lib/sendmail", "sendmail"]

# Emoji-per-category for push channels that render a single icon.
PUSH_ICON = {
    "success": "tada",
    "failed": "rotating_light",
    "timeout": "alarm_clock",
    "oom": "floppy_disk",
    "cancelled": "raised_hand",
    "node_fail": "desktop_computer",
    "mixed": "performing_arts",
    "other": "question",
}


class DeliveryError(RuntimeError):
    pass


def _sendmail_bin() -> str | None:
    for candidate in SENDMAIL_CANDIDATES:
        path = shutil.which(candidate) if "/" not in candidate else (
            candidate if os.path.exists(candidate) else None
        )
        if path:
            return path
    return None


def default_from() -> str:
    try:
        user = getpass.getuser()
    except (KeyError, OSError):
        user = os.environ.get("USER", "slurm")
    return f"{user}@{socket.getfqdn()}"


def _deliver(msg: EmailMessage, recipients: list[str]) -> None:
    """Hand the message to the local MTA, preferring the sendmail binary."""
    binary = _sendmail_bin()
    if binary:
        proc = subprocess.run(
            [binary, "-t", "-oi"], input=msg.as_bytes(), capture_output=True
        )
        if proc.returncode == 0:
            return
        error = proc.stderr.decode(errors="replace").strip()
    else:
        error = "no sendmail binary found"
    # Fall back to talking to postfix over the loopback interface.
    try:
        with smtplib.SMTP("localhost", 25, timeout=30) as smtp:
            smtp.send_message(msg, to_addrs=recipients)
    except (OSError, smtplib.SMTPException) as exc:
        raise DeliveryError(
            f"email delivery failed ({error}; SMTP fallback: {exc}). "
            "On many clusters only the login/submit host can send mail — see "
            "`happy-slurm-notify probe` to find a node that can, then pin "
            "dependency.nodelist to it."
        ) from exc


def send_email(cfg: dict, rendered: dict) -> str:
    recipients = cfg["email"]["to"]
    msg = EmailMessage()
    msg["Subject"] = rendered["subject"]
    msg["From"] = cfg["email"].get("from") or default_from()
    msg["To"] = ", ".join(recipients)
    msg.set_content(rendered["text"])
    if cfg["email"].get("html", True):
        msg.add_alternative(rendered["html"], subtype="html")
    _deliver(msg, recipients)
    return f"email → {', '.join(recipients)}"


def send_sms(cfg: dict, rendered: dict) -> str:
    """Carrier email-to-SMS gateways: plain text only, and keep it short."""
    recipients = cfg["sms"]["to"]
    msg = EmailMessage()
    msg["Subject"] = ""
    msg["From"] = cfg["email"].get("from") or default_from()
    msg["To"] = ", ".join(recipients)
    msg.set_content(rendered["short"][:300])
    _deliver(msg, recipients)
    return f"sms → {', '.join(recipients)}"


def _post(url: str, data: bytes, headers: dict) -> None:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        raise DeliveryError(f"{url} returned {exc.code}: {exc.read()[:200]!r}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DeliveryError(f"could not reach {url}: {exc}") from exc


def send_ntfy(cfg: dict, rendered: dict) -> str:
    conf = cfg["ntfy"]
    url = f"{conf['server'].rstrip('/')}/{conf['topic']}"
    headers = {
        "Title": rendered["subject"],
        "Tags": PUSH_ICON.get(rendered["category"], "question"),
        "Priority": "3" if rendered["category"] == "success" else "4",
        "Content-Type": "text/plain; charset=utf-8",
    }
    if conf.get("token"):
        headers["Authorization"] = f"Bearer {conf['token']}"
    _post(url, rendered["text"].encode("utf-8"), headers)
    return f"ntfy → {url}"


def send_pushover(cfg: dict, rendered: dict) -> str:
    conf = cfg["pushover"]
    payload = urllib.parse.urlencode(
        {
            "token": conf["token"],
            "user": conf["user"],
            "title": rendered["subject"],
            "message": rendered["short"],
            "priority": 0 if rendered["category"] == "success" else 1,
        }
    ).encode()
    _post(
        "https://api.pushover.net/1/messages.json",
        payload,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    return "pushover → phone"


SENDERS = {
    "email": send_email,
    "sms": send_sms,
    "ntfy": send_ntfy,
    "pushover": send_pushover,
}


def deliver(cfg: dict, rendered: dict, channels: list[str]) -> tuple[list[str], list[str]]:
    """Send through each channel; a failure in one never blocks the others."""
    sent, errors = [], []
    for name in channels:
        try:
            sent.append(SENDERS[name](cfg, rendered))
        except Exception as exc:  # noqa: BLE001 — one bad channel must not block the rest
            errors.append(f"{name}: {exc}")
    return sent, errors


def push_simple(cfg: dict, title: str, body: str) -> tuple[list[str], list[str]]:
    """Send an ad-hoc message (used by `happy-slurm-notify ping`)."""
    rendered = {
        "subject": title,
        "text": body,
        "html": f"<pre>{json.dumps(body)[1:-1]}</pre>",
        "short": f"{title} — {body}"[:300],
        "category": "other",
    }
    from . import config

    return deliver(cfg, rendered, config.active_channels(cfg))
