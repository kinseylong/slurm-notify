"""Turn a Report into a subject line, plain-text body, and HTML body."""

from __future__ import annotations

from html import escape

from . import state
from .jobinfo import Report, STATE_LABEL, human_duration, human_mem, tail_file
from .messages import Bag, pick_copy

# Header gradient + accent per outcome category.
THEME = {
    "success": ("#10b981", "#34d399", "#065f46"),
    "failed": ("#ef4444", "#f87171", "#7f1d1d"),
    "timeout": ("#f59e0b", "#fbbf24", "#78350f"),
    "oom": ("#8b5cf6", "#a78bfa", "#4c1d95"),
    "cancelled": ("#64748b", "#94a3b8", "#1e293b"),
    "node_fail": ("#0ea5e9", "#38bdf8", "#075985"),
    "mixed": ("#ec4899", "#f472b6", "#831843"),
    "other": ("#6366f1", "#818cf8", "#312e81"),
}

BADGE = {
    "COMPLETED": "✅ COMPLETED",
    "FAILED": "❌ FAILED",
    "TIMEOUT": "⏰ TIMEOUT",
    "OUT_OF_MEMORY": "💾 OUT OF MEMORY",
    "CANCELLED": "✋ CANCELLED",
    "NODE_FAIL": "🖥️ NODE FAILURE",
    "BOOT_FAIL": "🖥️ BOOT FAILURE",
    "PREEMPTED": "⏸️ PREEMPTED",
    "DEADLINE": "📅 DEADLINE MISSED",
    "REVOKED": "🚫 REVOKED",
}


def _badge(state: str) -> str:
    return BADGE.get(state, f"❔ {state or 'UNKNOWN'}")


def _summary_sentence(report: Report) -> str:
    """One line describing what ran and how it ended."""
    lead = report.lead
    name = lead.name or "your job"
    if report.is_array:
        counts = report.state_counts
        total = sum(counts.values())
        parts = ", ".join(f"{n} {s.lower().replace('_', ' ')}" for s, n in sorted(counts.items()))
        return (
            f'Array job "{name}" ({report.job_id}) finished all {total} '
            f"task{'s' if total != 1 else ''}: {parts}."
        )
    verb = STATE_LABEL.get(lead.state, f"ended in state {lead.state}")
    detail = ""
    if lead.state == "CANCELLED" and "by" in lead.state_detail:
        detail = f" ({lead.state_detail.lower()})"
    elif lead.state == "FAILED" and lead.exit_status:
        detail = f" with exit code {lead.exit_status}"
        if lead.signal:
            detail += f" (signal {lead.signal})"
    return (
        f'Your job "{name}" ({report.job_id}) on partition '
        f"{lead.partition or 'unknown'} {verb}{detail} after "
        f"{human_duration(lead.elapsed)}."
    )


def _detail_rows(report: Report) -> list[tuple[str, str]]:
    lead = report.lead
    rows = [
        ("Job name", lead.name or "—"),
        ("Job ID", report.job_id),
        ("State", lead.state_detail or "unknown"),
        ("Partition", lead.partition or "—"),
        ("Node(s)", lead.nodelist or "—"),
        ("Submitted", lead.submit or "—"),
        ("Started", lead.start or "—"),
        ("Ended", lead.end or "—"),
        ("Elapsed", human_duration(lead.elapsed)),
    ]
    if lead.timelimit:
        used = ""
        if lead.elapsed:
            used = f" ({100 * lead.elapsed / lead.timelimit:.0f}% used)"
        rows.append(("Time limit", human_duration(lead.timelimit) + used))
    rows.append(("CPUs requested", lead.req_cpus or "—"))
    if lead.cpu_efficiency is not None:
        rows.append(("CPU efficiency", f"{lead.cpu_efficiency:.1f}%"))
    if lead.req_mem is not None:
        rows.append(("Memory requested", human_mem(lead.req_mem)))
    if lead.max_rss is not None:
        peak = human_mem(lead.max_rss)
        if lead.mem_efficiency is not None:
            peak += f" ({lead.mem_efficiency:.1f}% of request)"
        rows.append(("Peak memory used", peak))
    if lead.workdir:
        rows.append(("Working directory", lead.workdir))
    if report.command:
        rows.append(("Script", report.command))
    if report.stdout_path:
        rows.append(("Log", report.stdout_path))
    if report.stderr_path and report.stderr_path != report.stdout_path:
        rows.append(("Error log", report.stderr_path))
    return rows


def gather_log(report: Report, cfg: dict) -> tuple[str, str]:
    """Return (label, text) for the log excerpt, or ("", "") if not included."""
    lines = cfg.get("log_tail_lines", 25)
    if not lines:
        return "", ""
    if report.succeeded and not cfg.get("log_tail_on_success"):
        return "", ""
    # On failure the error log is usually the interesting one.
    for path in (report.stderr_path, report.stdout_path):
        text = tail_file(path, lines)
        if text.strip():
            return path, text
    return "", ""


def build(report: Report, cfg: dict, bag: Bag | None = None, note: dict | None = None) -> dict:
    """Render subject/text/html/short for one report."""
    bag = bag or Bag()
    copy = pick_copy(report.category, bag)
    bag.save()

    if note is None:
        note = state.get_note(report.job_id)
    description = (note.get("description") or "").strip()
    next_steps = (note.get("next_steps") or "").strip()

    lead = report.lead
    name = lead.name or report.job_id
    subject = f"{copy['emoji']} {name} ({report.job_id}) — {copy['headline']}"
    summary = _summary_sentence(report)
    rows = _detail_rows(report)
    log_path, log_text = gather_log(report, cfg)

    text = _render_text(copy, summary, rows, log_path, log_text, description, next_steps)
    html = _render_html(report, copy, summary, rows, log_path, log_text, description, next_steps)
    short = f"{copy['emoji']} {name} ({report.job_id}): {_badge(lead.state)} in {human_duration(lead.elapsed)}"
    if description:
        short += f" — {_ellipsize(description, 140)}"
    return {
        "subject": subject,
        "text": text,
        "html": html,
        "short": short,
        "headline": copy["headline"],
        "emoji": copy["emoji"],
        "category": report.category,
        "description": description,
        "next_steps": next_steps,
    }


def _ellipsize(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _render_text(copy, summary, rows, log_path, log_text, description="", next_steps="") -> str:
    width = max(len(label) for label, _ in rows)
    lines = [
        f"{copy['emoji']}  {copy['headline']}",
        "",
        summary,
    ]
    if description:
        lines += ["", f"📝 About this job: {description}"]
    lines += ["", "─" * 60]
    lines += [f"{label.ljust(width)}  {value}" for label, value in rows]
    lines.append("─" * 60)
    if next_steps:
        lines += ["", f"➡️  Next steps: {next_steps}"]
    if log_text:
        lines += ["", f"📜 Last lines of {log_path}:", "", log_text, ""]
    lines += ["", copy["sign_off"]]
    return "\n".join(lines)


def _render_html(report, copy, summary, rows, log_path, log_text,
                 description="", next_steps="") -> str:
    strong, light, deep = THEME.get(report.category, THEME["other"])
    badge = _badge(report.lead.state)

    row_html = "\n".join(
        f'<tr><td style="padding:7px 14px 7px 0;color:#64748b;font-size:13px;'
        f'white-space:nowrap;vertical-align:top">{escape(label)}</td>'
        f'<td style="padding:7px 0;color:#0f172a;font-size:13px;'
        f'word-break:break-all"><strong>{escape(value)}</strong></td></tr>'
        for label, value in rows
    )

    log_html = ""
    if log_text:
        log_html = f"""
      <div style="margin:22px 0 0">
        <div style="font-size:13px;color:#64748b;margin-bottom:7px">
          📜 Last lines of <code style="color:#0f172a">{escape(log_path)}</code>
        </div>
        <pre style="margin:0;padding:14px;background:#0f172a;color:#e2e8f0;
          border-radius:10px;font-size:12px;line-height:1.5;overflow-x:auto;
          white-space:pre-wrap;word-break:break-word">{escape(log_text)}</pre>
      </div>"""

    note_html = ""
    if description:
        note_html = f"""
      <div style="margin:18px 0 0;padding:14px 16px;background:#f8fafc;
        border-left:4px solid {strong};border-radius:0 10px 10px 0">
        <div style="font-size:12px;font-weight:700;letter-spacing:0.04em;
          color:#64748b;text-transform:uppercase">📝 About this job</div>
        <div style="margin-top:6px;font-size:14px;line-height:1.6;color:#0f172a;
          white-space:pre-wrap">{escape(description)}</div>
      </div>"""

    next_html = ""
    if next_steps:
        next_html = f"""
      <div style="margin:18px 0 0;padding:14px 16px;background:#fffbeb;
        border-left:4px solid #f59e0b;border-radius:0 10px 10px 0">
        <div style="font-size:12px;font-weight:700;letter-spacing:0.04em;
          color:#92400e;text-transform:uppercase">➡️ Next steps</div>
        <div style="margin-top:6px;font-size:14px;line-height:1.6;color:#0f172a;
          white-space:pre-wrap">{escape(next_steps)}</div>
      </div>"""

    array_html = ""
    if report.is_array:
        chips = "".join(
            f'<span style="display:inline-block;margin:0 6px 6px 0;padding:4px 10px;'
            f'background:#f1f5f9;border-radius:999px;font-size:12px;color:#334155">'
            f"{escape(_badge(state))} × {count}</span>"
            for state, count in sorted(report.state_counts.items())
        )
        array_html = f'<div style="margin:16px 0 0">{chips}</div>'

    return f"""<div style="margin:0;padding:24px 12px;background:#f1f5f9;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif">
  <div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:18px;
    overflow:hidden;box-shadow:0 6px 24px rgba(15,23,42,0.10)">
    <div style="background:linear-gradient(135deg,{strong} 0%,{light} 100%);
      padding:32px 28px;text-align:center">
      <div style="font-size:44px;line-height:1.2">{copy['emoji']}</div>
      <div style="margin-top:10px;font-size:22px;font-weight:700;color:#ffffff">
        {escape(copy['headline'])}
      </div>
      <div style="display:inline-block;margin-top:14px;padding:5px 14px;
        background:rgba(255,255,255,0.92);border-radius:999px;font-size:12px;
        font-weight:700;letter-spacing:0.04em;color:{deep}">{escape(badge)}</div>
    </div>
    <div style="padding:26px 28px">
      <p style="margin:0;font-size:15px;line-height:1.6;color:#334155">{escape(summary)}</p>
      {note_html}
      {array_html}
      <table style="width:100%;margin:22px 0 0;border-collapse:collapse">{row_html}</table>
      {next_html}
      {log_html}
    </div>
    <div style="padding:16px 28px 22px;text-align:center;font-size:12px;color:#94a3b8">
      {escape(copy['sign_off'])}
    </div>
  </div>
</div>"""
