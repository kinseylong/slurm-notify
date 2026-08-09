"""Wait for a job to finish, render it, and send it out."""

from __future__ import annotations

import time

from . import channels, config, jobinfo, render, state
from .jobinfo import Report
from .messages import Bag


def wait_for_terminal(job_id: str, timeout: float = 300, interval: float = 5) -> Report:
    """Poll sacct until every task is terminal.

    Accounting rows lag a few seconds behind the job actually ending, so a
    notifier that fires the instant the job exits must give the database a
    moment to catch up.
    """
    deadline = time.monotonic() + timeout
    report = jobinfo.fetch(job_id)
    while not report.all_terminal and time.monotonic() < deadline:
        time.sleep(interval)
        report = jobinfo.fetch(job_id)
    return report


def reports_to_send(report: Report, cfg: dict) -> list[Report]:
    """Split an array into per-task reports when array mode is "each"."""
    if not report.is_array or cfg.get("array") != "each":
        return [report]
    out = []
    for task in report.tasks:
        out.append(
            Report(
                job_id=task.job_id,
                tasks=[task],
                stdout_path=report.stdout_path,
                stderr_path=report.stderr_path,
                command=report.command,
            )
        )
    return out


def dispatch(report: Report, cfg: dict, force: bool = False, dedupe: bool = True) -> dict:
    """Render and deliver one report. Returns a result summary dict."""
    if not force and not config.should_notify(cfg, report.lead.state):
        return {"skipped": f"state {report.lead.state} not in notify_on", "sent": [], "errors": []}

    active = config.active_channels(cfg)
    rendered = render.build(report, cfg, Bag(state.bag_path()))
    if not active:
        # Checked before the dedupe ledger, so a misconfigured run does not
        # burn the one chance to notify about this job.
        return {
            "skipped": f"no channels configured in {cfg.get('_path')} — run `happy-slurm-notify init`",
            "sent": [],
            "errors": [],
            "rendered": rendered,
        }

    key = f"{report.job_id}:{report.lead.state}"
    if dedupe and not state.mark_sent(key):
        return {"skipped": f"already notified for {key}", "sent": [], "errors": []}

    sent, errors = channels.deliver(cfg, rendered, active)
    return {"sent": sent, "errors": errors, "rendered": rendered}
