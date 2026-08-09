"""The two ways a notification gets triggered: a companion job, or a poller."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from . import config, jobinfo, notify, state

REPO_ROOT = Path(__file__).resolve().parent.parent

# How long to keep waiting for a watched job to appear in accounting.
GRACE_SECONDS = 300


def entry_command() -> list[str]:
    """How to re-invoke this tool from another process or node.

    Prefers the launcher script, which sets PYTHONPATH itself and so survives
    being run by Slurm on another node with a bare environment.
    """
    launcher = REPO_ROOT / "bin" / "happy-slurm-notify"
    if launcher.exists():
        return [str(launcher)]
    return [sys.executable, "-m", "happy_slurm_notify"]


def _child_env() -> dict:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing}" if existing else str(REPO_ROOT)
    # Without this the daemon's log file stays empty until the process exits.
    env["PYTHONUNBUFFERED"] = "1"
    return env


# --------------------------------------------------------------------------
# Dependency backend: Slurm itself triggers the notification.
# --------------------------------------------------------------------------

def submit_notifier(job_id: str, cfg: dict) -> str:
    """Queue a tiny companion job that runs when job_id reaches any end state.

    Nothing has to stay alive on the login node: Slurm holds the companion in
    PENDING(Dependency) and releases it the moment the target terminates. For
    email it must land on a node with a working mail transport, which is what
    the optional partition/nodelist pin is for.
    """
    dep = cfg["dependency"]
    inner = entry_command()
    if cfg.get("_path"):
        inner += ["--config", cfg["_path"]]
    inner += ["report", str(job_id), "--send", "--wait"]

    log_dir = state.ensure_dir() / "notifier-logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    args = [
        "sbatch",
        "--parsable",
        f"--job-name=notify_{job_id}",
        f"--dependency=afterany:{job_id}",
        "--kill-on-invalid-dep=yes",
        f"--time={dep['time']}",
        "--ntasks=1",
        "--cpus-per-task=1",
        f"--output={log_dir}/notify-%j.log",
        *([f"--partition={dep['partition']}"] if dep.get("partition") else []),
        *([f"--nodelist={dep['nodelist']}"] if dep.get("nodelist") else []),
        *dep.get("extra_args", []),
        f"--wrap={' '.join(inner)}",
    ]
    proc = subprocess.run(args, capture_output=True, text=True, env=_child_env())
    if proc.returncode != 0:
        raise jobinfo.SlurmError(f"could not submit notifier job: {proc.stderr.strip()}")
    return proc.stdout.strip().split(";")[0]


# --------------------------------------------------------------------------
# Poll backend: a background watcher on the login node.
# --------------------------------------------------------------------------

def daemon_running() -> int | None:
    """Return the PID of a live daemon, if one holds the lock."""
    pid_file = state.ensure_dir() / "daemon.pid"
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def ensure_daemon(cfg: dict) -> int:
    """Start the watcher if it isn't already running; return its PID."""
    pid = daemon_running()
    if pid:
        return pid
    log = state.ensure_dir() / "daemon.log"
    cmd = entry_command()
    if cfg.get("_path"):
        cmd += ["--config", cfg["_path"]]
    cmd += ["daemon", "--foreground"]
    with open(log, "a") as fh:
        proc = subprocess.Popen(
            cmd,
            stdout=fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,  # survives logout
            env=_child_env(),
            cwd=str(REPO_ROOT),
        )
    # Give it a moment to claim the PID file before reporting success.
    for _ in range(20):
        time.sleep(0.1)
        if daemon_running():
            break
    return proc.pid


def _timestamped_log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def daemon_loop(cfg: dict, log=_timestamped_log) -> None:
    """Poll every watched job until it ends, then notify and drop it."""
    import fcntl

    pid_file = state.ensure_dir() / "daemon.pid"
    lock = open(state.ensure_dir() / "daemon.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another daemon already holds the lock; exiting")
        lock.close()
        return
    pid_file.write_text(str(os.getpid()))
    try:
        _loop_body(cfg, log)
    finally:
        try:
            pid_file.unlink()
        except OSError:
            pass
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _loop_body(cfg: dict, log) -> None:
    interval = cfg["poll"]["interval"]
    idle_exit = cfg["poll"]["idle_exit"]
    idle_since = None

    while True:
        watchlist = state.load_watchlist()
        if not watchlist:
            idle_since = idle_since or time.monotonic()
            if time.monotonic() - idle_since > idle_exit:
                log("watchlist empty; daemon exiting")
                return
        else:
            idle_since = None

        for job_id, record in list(watchlist.items()):
            try:
                report = jobinfo.fetch(job_id)
            except jobinfo.SlurmError as exc:
                log(f"[{job_id}] sacct error: {exc}")
                continue
            if not report.tasks:
                # Accounting lags submission, so give a new job a grace period
                # before concluding it never existed.
                age = time.time() - record.get("added", 0)
                if age > GRACE_SECONDS:
                    log(f"[{job_id}] no accounting record after {age:.0f}s; dropping")
                    state.remove_watch(job_id)
                continue
            if not report.all_terminal:
                continue
            for sub in notify.reports_to_send(report, cfg):
                result = notify.dispatch(sub, cfg)
                for line in result.get("sent", []):
                    log(f"[{sub.job_id}] sent {line}")
                for line in result.get("errors", []):
                    log(f"[{sub.job_id}] ERROR {line}")
                if result.get("skipped"):
                    log(f"[{sub.job_id}] skipped: {result['skipped']}")
            state.remove_watch(job_id)

        time.sleep(interval)


# --------------------------------------------------------------------------

def attach(job_id: str, cfg: dict, description: str = "", next_steps: str = "") -> str:
    """Arrange for job_id to be reported on, using the configured backend."""
    state.set_note(job_id, description, next_steps)
    if cfg["backend"] == "poll":
        state.add_watch(job_id, {"added": time.time()})
        pid = ensure_daemon(cfg)
        return f"watching {job_id} via poll daemon (pid {pid})"
    notifier = submit_notifier(job_id, cfg)
    return f"watching {job_id} via notifier job {notifier}"
