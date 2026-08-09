"""Command-line interface."""

from __future__ import annotations

import argparse
import getpass
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from . import backends, channels, config, jobinfo, notify, render, state
from .jobinfo import Report, Task
from .messages import Bag


def _load(args) -> dict:
    path = Path(args.config) if getattr(args, "config", None) else None
    return config.load(path)


def _note(args) -> tuple[str, str]:
    """The human description of what a job is for, and what to do afterwards."""
    return (getattr(args, "note", None) or "", getattr(args, "next_steps", None) or "")


def _report_result(result: dict, job_id: str) -> int:
    if result.get("skipped"):
        print(f"⏭  {job_id}: {result['skipped']}")
    for line in result.get("sent", []):
        print(f"✅ {job_id}: sent {line}")
    for line in result.get("errors", []):
        print(f"❌ {job_id}: {line}", file=sys.stderr)
    return 1 if result.get("errors") else 0


# --------------------------------------------------------------------------

def cmd_init(args) -> int:
    path = Path(args.config) if args.config else config.config_path()
    if path.exists() and not args.force:
        print(f"Config already exists at {path} (use --force to overwrite).")
        return 1
    config.write_template(
        path, args.email or "you@example.org", args.partition or "", args.nodelist or ""
    )
    print(f"🎀 Wrote {path}")
    if not args.email:
        print("Edit it to set your email address under [email].to")
    return 0


def cmd_watch(args) -> int:
    cfg = _load(args)
    if not config.active_channels(cfg):
        print("⚠️  No channels configured. Run `happy-slurm-notify init --email you@example.edu` first.",
              file=sys.stderr)
        return 1
    description, next_steps = _note(args)
    if not description:
        print("💡 tip: add --note \"what this job is for\" so the email says what finished.")
    status = 0
    for job_id in args.jobids:
        if not jobinfo.job_exists(job_id):
            print(f"❌ job {job_id} not found in the accounting database", file=sys.stderr)
            status = 1
            continue
        try:
            print(f"👀 {backends.attach(job_id, cfg, description, next_steps)}")
        except jobinfo.SlurmError as exc:
            print(f"❌ {job_id}: {exc}", file=sys.stderr)
            status = 1
    return status


def cmd_unwatch(args) -> int:
    for job_id in args.jobids:
        print(f"{'🗑  removed' if state.remove_watch(job_id) else '❔ not watched:'} {job_id}")
    return 0


def cmd_list(args) -> int:
    cfg = _load(args)
    watchlist = state.load_watchlist()
    pid = backends.daemon_running()
    print(f"backend: {cfg['backend']}   channels: {', '.join(config.active_channels(cfg)) or 'none'}")
    print(f"poll daemon: {'running (pid %d)' % pid if pid else 'not running'}")
    if watchlist:
        print("\npolled jobs:")
        for job_id in watchlist:
            note = state.get_note(job_id).get("description", "")
            print(f"  • {job_id}{' — ' + note if note else ''}")
    # Pending notifier jobs are visible in the queue by name.
    out = subprocess.run(
        ["squeue", "-h", "-u", getpass.getuser(), "-o", "%i|%j|%T|%r"],
        capture_output=True, text=True,
    ).stdout
    # Our companion jobs are named notify_<target jobid>; don't catch a user
    # job that merely happens to start with "notify_".
    rows = []
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) == 4 and re.fullmatch(r"notify_[0-9_]+", parts[1]):
            rows.append(parts)
    if rows:
        print("\npending notifier jobs:")
        for jid, name, st, reason in rows:
            target = name[len("notify_"):]
            note = state.get_note(target).get("description", "")
            print(f"  • job {target} → notifier {jid} [{st}: {reason}]")
            if note:
                print(f"      {note}")
    return 0


def cmd_note(args) -> int:
    """Attach or replace the description for a job already being watched."""
    description, next_steps = _note(args)
    if not (description or next_steps):
        print("usage: happy-slurm-notify note <jobid> --note \"...\" [--next-steps \"...\"]",
              file=sys.stderr)
        return 1
    state.set_note(args.jobid, description, next_steps)
    print(f"📝 noted for job {args.jobid}: {description or next_steps}")
    return 0


def cmd_report(args) -> int:
    cfg = _load(args)
    description, next_steps = _note(args)
    if description or next_steps:
        state.set_note(args.jobid, description, next_steps)
    if args.wait:
        report = notify.wait_for_terminal(args.jobid, timeout=args.wait_timeout)
    else:
        report = jobinfo.fetch(args.jobid)
    if not report.tasks:
        print(f"❌ no accounting record for job {args.jobid}", file=sys.stderr)
        return 1

    if not args.send:
        rendered = render.build(report, cfg, Bag(state.bag_path()))
        print(rendered["subject"])
        print()
        print(rendered["text"])
        return 0

    status = 0
    for sub in notify.reports_to_send(report, cfg):
        status |= _report_result(
            notify.dispatch(sub, cfg, force=args.force, dedupe=not args.force), sub.job_id
        )
    return status


def cmd_daemon(args) -> int:
    cfg = _load(args)
    if args.foreground:
        backends.daemon_loop(cfg)
        return 0
    pid = backends.ensure_daemon(cfg)
    print(f"🌀 poll daemon running (pid {pid})")
    return 0


def cmd_sbatch(args) -> int:
    """Submit through sbatch, then attach a notifier to whatever comes back."""
    cfg = _load(args)
    if not args.sbatch_args:
        print("usage: happy-slurm-notify sbatch [sbatch args...] script.sh", file=sys.stderr)
        return 1
    proc = subprocess.run(
        ["sbatch", "--parsable", *args.sbatch_args], capture_output=True, text=True
    )
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return proc.returncode
    job_id = proc.stdout.strip().split(";")[0]
    print(f"Submitted batch job {job_id}")
    description, next_steps = _note(args)
    if not description:
        print("💡 tip: add --note \"what this job is for\" so the email says what finished.")
    try:
        print(f"👀 {backends.attach(job_id, cfg, description, next_steps)}")
    except jobinfo.SlurmError as exc:
        print(f"⚠️  submitted, but could not attach notifier: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_ping(args) -> int:
    """Send an ad-hoc message — works from compute nodes if push is configured."""
    cfg = _load(args)
    sent, errors = channels.push_simple(cfg, args.title, args.message)
    for line in sent:
        print(f"✅ sent {line}")
    for line in errors:
        print(f"❌ {line}", file=sys.stderr)
    return 1 if errors else 0


def cmd_test(args) -> int:
    """Render (and optionally send) a sample notification with fake job data."""
    cfg = _load(args)
    if args.jobid:
        report = jobinfo.fetch(args.jobid)
        if not report.tasks:
            print(f"❌ no accounting record for job {args.jobid}", file=sys.stderr)
            return 1
    else:
        report = Report(
            job_id="1234567",
            tasks=[
                Task(
                    job_id="1234567", name="demo_folding", state=args.state,
                    state_detail=args.state, exit_code="0:0" if args.state == "COMPLETED" else "1:0",
                    elapsed=8130.0, start="2026-08-08T09:00:00", end="2026-08-08T11:15:30",
                    submit="2026-08-08T08:58:12", partition="standard", nodelist="node-007",
                    req_cpus="32", req_mem=64 * 1024**3, workdir=str(Path.cwd()),
                    timelimit=14400.0, max_rss=41 * 1024**3, total_cpu=210000.0, cpu_time=260160.0,
                )
            ],
        )
    description, next_steps = _note(args)
    if not args.jobid and not (description or next_steps):
        description = "Sample job — folding 4,000 predicted STAND NTPase domains with ESMFold."
        next_steps = "Check the per-domain pLDDT table, then pick candidates for the cosine run."
    note = {"description": description, "next_steps": next_steps}
    if args.send:
        if description or next_steps:
            state.set_note(report.job_id, description, next_steps)
        return _report_result(notify.dispatch(report, cfg, force=True, dedupe=False), report.job_id)
    rendered = render.build(report, cfg, Bag(state.bag_path()), note=note)
    if args.html:
        print(rendered["html"])
    else:
        print(rendered["subject"] + "\n")
        print(rendered["text"])
    return 0


PROBE_SCRIPT = (
    'echo "host=$(hostname)"; '
    'for m in /usr/sbin/sendmail /usr/lib/sendmail; do '
    '[ -x "$m" ] && { echo "mail=yes ($m)"; exit 0; }; done; echo "mail=no"'
)


def cmd_probe(args) -> int:
    """Submit throwaway jobs to see which partitions can send email.

    Each probe is one CPU for a couple of seconds — negligible, but it does
    occupy a queue slot, so only the partitions you name are tested.
    """
    local = channels._sendmail_bin()
    print(f"{'✅' if local else '❌'} this host ({socket.gethostname()}): "
          f"{'mail transport at ' + local if local else 'no mail transport'}")

    partitions = args.partition or [""]
    results = {}
    for part in partitions:
        label = part or "(cluster default)"
        cmd = ["sbatch", "--parsable", "--job-name=notify_probe", "--ntasks=1",
               "--cpus-per-task=1", "--time=2", "--output=/dev/null", "--wait"]
        if part:
            cmd.append(f"--partition={part}")
        cmd.append(f"--wrap={PROBE_SCRIPT}")
        # --wait blocks until the probe finishes; capture its output separately.
        out_file = state.ensure_dir() / f"probe-{part or 'default'}.log"
        cmd[cmd.index("--output=/dev/null")] = f"--output={out_file}"
        print(f"⏳ probing {label} …", flush=True)
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
            text = out_file.read_text() if out_file.exists() else ""
        except (subprocess.TimeoutExpired, OSError) as exc:
            print(f"❔ {label}: probe did not finish ({exc})")
            continue
        ok = "mail=yes" in text
        host = next((l.split("=", 1)[1] for l in text.splitlines() if l.startswith("host=")), "?")
        results[label] = ok
        print(f"{'✅' if ok else '❌'} {label}: ran on {host}, "
              f"{'can send mail' if ok else 'cannot send mail'}")

    good = [p for p, ok in results.items() if ok]
    print()
    if good:
        print(f"👉 Set dependency.partition to one of: {', '.join(good)}")
    elif local:
        print("👉 No tested partition can send mail. Either pin the notifier job to a\n"
              "   partition containing this host, or switch to backend = \"poll\",\n"
              "   or use a push channel (ntfy/pushover) which works over HTTPS anywhere.")
    else:
        print("👉 No mail transport found anywhere tested — use ntfy or pushover instead.")
    return 0


def cmd_doctor(args) -> int:
    """Check that this machine can actually deliver notifications."""
    cfg = _load(args)
    ok = True

    def check(label, good, detail=""):
        nonlocal ok
        ok = ok and good
        print(f"{'✅' if good else '❌'} {label}{(' — ' + detail) if detail else ''}")

    path = Path(cfg["_path"])
    check(f"config {path}", path.exists(), "" if path.exists() else "run `happy-slurm-notify init`")
    active = config.active_channels(cfg)
    check("channels configured", bool(active), ", ".join(active) or "none enabled")

    for tool in ("sbatch", "sacct", "squeue", "scontrol"):
        check(f"{tool} available", shutil.which(tool) is not None)

    mailer = channels._sendmail_bin()
    if "email" in active or "sms" in active:
        check(
            "mail transport", mailer is not None,
            mailer or "none on this host — run `happy-slurm-notify probe` to find a "
            "partition that can send mail, or use a push channel",
        )

    if cfg["backend"] == "dependency" and cfg["dependency"].get("partition"):
        dep = cfg["dependency"]
        out = subprocess.run(
            ["sinfo", "-h", "-p", dep["partition"], "-o", "%n %a %T"],
            capture_output=True, text=True,
        ).stdout.strip()
        nodes = [l.split() for l in out.splitlines()]
        up = [n for n in nodes if len(n) > 2 and n[2] not in ("down", "drained", "draining")]
        check(
            f"partition {dep['partition']} usable", bool(up),
            ", ".join(f"{n[0]}={n[2]}" for n in nodes) or "partition not found",
        )
        if dep.get("nodelist"):
            named = [n for n in up if n[0] == dep["nodelist"]]
            check(f"notifier node {dep['nodelist']} up", bool(named))

    print()
    print("🎉 All good — notifications should work." if ok else "⚠️  Fix the ❌ items above.")
    return 0 if ok else 1


# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="happy-slurm-notify",
        description="Cheerful email/SMS/push notifications when your Slurm jobs finish. 🎉",
    )
    # Shared so --config works either before or after the subcommand. The
    # SUPPRESS default keeps an absent subcommand flag from clobbering a value
    # already parsed at the top level.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config", default=argparse.SUPPRESS,
        help="path to config.toml (default ~/.config/happy-slurm-notify/config.toml)",
    )
    p.add_argument("--config", default=None, help=argparse.SUPPRESS)
    note_opts = argparse.ArgumentParser(add_help=False)
    # No short alias: -N is sbatch's --nodes, and the implicit-sbatch shorthand
    # would have no way to tell the two apart.
    note_opts.add_argument(
        "--note", default=argparse.SUPPRESS,
        help="one or two sentences on what this job is for; shown in the notification",
    )
    note_opts.add_argument(
        "--next-steps", dest="next_steps", default=argparse.SUPPRESS,
        help="what to do once it finishes; shown in the notification",
    )
    # Also accepted before the subcommand, so `happy-slurm-notify --note "..." job.sh`
    # works with the implicit-sbatch shorthand.
    p.add_argument("--note", default=None, help=argparse.SUPPRESS)
    p.add_argument("--next-steps", dest="next_steps", default=None, help=argparse.SUPPRESS)
    _sub = p.add_subparsers(dest="command", required=True)

    class sub:  # noqa: N801 — tiny shim so every subparser inherits `common`
        @staticmethod
        def add_parser(name, notes=False, **kwargs):
            parents = [common, note_opts] if notes else [common]
            return _sub.add_parser(name, parents=parents, **kwargs)

    s = sub.add_parser("init", help="write a starter config file")
    s.add_argument("--email", help="address to notify")
    s.add_argument("--partition", help="partition for the notifier job")
    s.add_argument("--nodelist", help="node the notifier job must run on")
    s.add_argument("--force", action="store_true", help="overwrite an existing config")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("probe", help="find where notifier jobs can send mail")
    s.add_argument("--partition", action="append", default=[],
                   help="partition to test (repeatable; default: the cluster default)")
    s.add_argument("--timeout", type=float, default=180, help="seconds to wait per probe")
    s.set_defaults(func=cmd_probe)

    s = sub.add_parser("watch", notes=True,
                       help="notify me when these already-submitted jobs finish")
    s.add_argument("jobids", nargs="+")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("unwatch", help="stop polling these jobs")
    s.add_argument("jobids", nargs="+")
    s.set_defaults(func=cmd_unwatch)

    s = sub.add_parser("list", help="show what is currently being watched")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("sbatch", notes=True, help="submit a job and watch it in one step")
    s.add_argument("sbatch_args", nargs=argparse.REMAINDER)
    s.set_defaults(func=cmd_sbatch)

    s = sub.add_parser("note", notes=True, help="describe a job you are already watching")
    s.add_argument("jobid")
    s.set_defaults(func=cmd_note)

    s = sub.add_parser("report", notes=True, help="render or send the notification for a job")
    s.add_argument("jobid")
    s.add_argument("--send", action="store_true", help="deliver it (default: print it)")
    s.add_argument("--wait", action="store_true", help="wait for the job to reach a final state")
    s.add_argument("--wait-timeout", type=float, default=300)
    s.add_argument("--force", action="store_true", help="ignore notify_on filters and dedupe")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("daemon", help="run or start the poll watcher")
    s.add_argument("--foreground", action="store_true")
    s.set_defaults(func=cmd_daemon)

    s = sub.add_parser("ping", help="send an ad-hoc message (works mid-job)")
    s.add_argument("message")
    s.add_argument("--title", default="📣 Ping from your job")
    s.set_defaults(func=cmd_ping)

    s = sub.add_parser("test", notes=True, help="preview a notification")
    s.add_argument("--jobid", help="use a real job instead of sample data")
    s.add_argument("--state", default="COMPLETED", help="sample job state to render")
    s.add_argument("--send", action="store_true", help="actually deliver it")
    s.add_argument("--html", action="store_true", help="print the HTML body")
    s.set_defaults(func=cmd_test)

    s = sub.add_parser("doctor", help="check that notifications can be delivered here")
    s.set_defaults(func=cmd_doctor)
    # Derived rather than hard-coded, so the implicit-sbatch router can never
    # fall out of sync with the subcommands that actually exist.
    p.subcommand_names = set(_sub.choices)
    return p


def _implicit_sbatch(argv: list[str], subcommands: set[str]) -> list[str]:
    """Let `happy-slurm-notify script.sh` mean `happy-slurm-notify sbatch script.sh`.

    Only triggers when the first non-flag token is not a subcommand, so an
    ambiguous name can still be disambiguated by saying `sbatch` explicitly.
    """
    # Our own options may precede the script; everything else belongs to sbatch.
    ours = ("--config", "--note", "--next-steps")
    i = 0
    while i < len(argv):
        token = argv[i]
        if token in ("-h", "--help"):
            return argv
        if token in ours:
            i += 2  # skip the flag and its value
            continue
        if any(token.startswith(opt + "=") for opt in ours):
            i += 1
            continue
        if token in subcommands:
            return argv
        # Anything else here is meant for sbatch — a script name, or a flag
        # like -p memory that precedes it.
        return argv[:i] + ["sbatch"] + argv[i:]
    return argv


def _split_sbatch(argv: list[str], subcommands: set[str]) -> tuple[list[str], list[str] | None]:
    """Peel sbatch's own arguments off before argparse sees them.

    argparse.REMAINDER still tries to interpret a leading -p as one of our
    flags, so everything after the `sbatch` token is captured by hand.
    """
    # Skip the values of our own options, so a note that happens to read
    # "list" is not mistaken for the subcommand.
    skip_next = False
    for i, token in enumerate(argv):
        if skip_next:
            skip_next = False
            continue
        if token in ("--config", "--note", "--next-steps"):
            skip_next = True
            continue
        if token in subcommands:
            if token == "sbatch":
                head, tail = _peel_note_flags(argv[i + 1:])
                return argv[: i + 1] + head, tail
            return argv, None
    return argv, None


NOTE_FLAGS = ("--note", "--next-steps")
SCRIPT_SUFFIXES = (".sh", ".sbatch", ".slurm", ".bash", ".py")


def _peel_note_flags(tail: list[str]) -> tuple[list[str], list[str]]:
    """Pull our own --note/--next-steps out of an explicit `sbatch ...` tail.

    Only up to the script name — past that the arguments belong to the user's
    script, which is free to have a --note of its own.
    """
    ours, rest = [], []
    i, done = 0, False
    while i < len(tail):
        token = tail[i]
        if not done and token in NOTE_FLAGS and i + 1 < len(tail):
            ours += [token, tail[i + 1]]
            i += 2
            continue
        if not done and any(token.startswith(f + "=") for f in NOTE_FLAGS):
            ours.append(token)
            i += 1
            continue
        if token.endswith(SCRIPT_SUFFIXES) or Path(token).is_file():
            done = True
        rest.append(token)
        i += 1
    return ours, rest


def main(argv=None) -> int:
    parser = build_parser()
    names = parser.subcommand_names
    argv = _implicit_sbatch(list(sys.argv[1:] if argv is None else argv), names)
    parse_argv, sbatch_args = _split_sbatch(argv, names)
    args = parser.parse_args(parse_argv)
    if sbatch_args is not None:
        args.sbatch_args = sbatch_args
    try:
        return args.func(args)
    except config.ConfigError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    except jobinfo.SlurmError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
