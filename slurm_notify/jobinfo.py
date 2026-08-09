"""Query Slurm for job state and build a report."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

SACCT_FIELDS = [
    "JobID", "JobName", "State", "ExitCode", "Elapsed", "Start", "End", "Submit",
    "Partition", "NodeList", "ReqCPUS", "ReqMem", "AllocTRES", "WorkDir", "User",
    "Timelimit", "MaxRSS", "TotalCPU", "CPUTime",
]

TERMINAL = {
    "COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL",
    "PREEMPTED", "BOOT_FAIL", "DEADLINE", "REVOKED", "SPECIAL_EXIT",
}

# Terminal state -> message-bank category.
CATEGORY = {
    "COMPLETED": "success",
    "FAILED": "failed",
    "TIMEOUT": "timeout",
    "OUT_OF_MEMORY": "oom",
    "CANCELLED": "cancelled",
    "NODE_FAIL": "node_fail",
    "BOOT_FAIL": "node_fail",
    "PREEMPTED": "cancelled",
    "REVOKED": "cancelled",
    "DEADLINE": "timeout",
}

# Human-facing label per state.
STATE_LABEL = {
    "COMPLETED": "completed successfully",
    "FAILED": "failed",
    "TIMEOUT": "hit its time limit",
    "OUT_OF_MEMORY": "ran out of memory",
    "CANCELLED": "was cancelled",
    "NODE_FAIL": "died from a node failure",
    "BOOT_FAIL": "failed to boot its node",
    "PREEMPTED": "was preempted",
    "REVOKED": "was revoked",
    "DEADLINE": "missed its deadline",
    "SPECIAL_EXIT": "ended with a special exit code",
}

_MEM_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5}


class SlurmError(RuntimeError):
    pass


def _run(cmd: list[str]) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SlurmError(f"{cmd[0]} failed: {exc}") from exc
    if p.returncode != 0:
        raise SlurmError(f"{' '.join(cmd)} exited {p.returncode}: {p.stderr.strip()}")
    return p.stdout


def parse_duration(text: str | None) -> float | None:
    """Parse Slurm durations: [DD-]HH:MM:SS, MM:SS.mmm, or UNLIMITED."""
    if not text:
        return None
    text = text.strip()
    if not text or text.upper() in {"UNLIMITED", "INVALID", "PARTITION_LIMIT", "UNKNOWN"}:
        return None
    days = 0
    if "-" in text:
        d, _, text = text.partition("-")
        try:
            days = int(d)
        except ValueError:
            return None
    parts = text.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    # TotalCPU uses MM:SS.mmm; Elapsed uses HH:MM:SS.
    if len(nums) == 3:
        h, m, s = nums
    elif len(nums) == 2:
        h, m, s = 0, nums[0], nums[1]
    elif len(nums) == 1:
        h, m, s = 0, 0, nums[0]
    else:
        return None
    return days * 86400 + h * 3600 + m * 60 + s


def parse_mem(text: str | None) -> int | None:
    """Parse Slurm memory strings like 9019184K, 900G, 200Mn, 4Gc."""
    if not text:
        return None
    m = re.match(r"^([0-9.]+)\s*([KMGTP])?", text.strip().upper())
    if not m:
        return None
    try:
        value = float(m.group(1))
    except ValueError:
        return None
    return int(value * _MEM_UNITS.get(m.group(2) or "", 1))


def human_mem(nbytes: int | None) -> str:
    if nbytes is None:
        return "n/a"
    step = float(nbytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if step < 1024 or unit == "TB":
            return f"{step:.1f} {unit}".replace(".0 ", " ")
        step /= 1024
    return f"{step:.1f} PB"


def human_duration(seconds: float | None) -> str:
    if seconds is None:
        return "n/a"
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


@dataclass
class Task:
    """One allocation row from sacct — a plain job, or one array task."""

    job_id: str
    name: str = ""
    state: str = ""
    state_detail: str = ""  # e.g. "CANCELLED by 2032"
    exit_code: str = ""
    elapsed: float | None = None
    start: str = ""
    end: str = ""
    submit: str = ""
    partition: str = ""
    nodelist: str = ""
    req_cpus: str = ""
    req_mem: int | None = None
    alloc_tres: str = ""
    workdir: str = ""
    user: str = ""
    timelimit: float | None = None
    max_rss: int | None = None
    total_cpu: float | None = None
    cpu_time: float | None = None

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL

    @property
    def cpu_efficiency(self) -> float | None:
        if self.total_cpu is None or not self.cpu_time:
            return None
        return 100.0 * self.total_cpu / self.cpu_time

    @property
    def mem_efficiency(self) -> float | None:
        if self.max_rss is None or not self.req_mem:
            return None
        return 100.0 * self.max_rss / self.req_mem

    @property
    def exit_status(self) -> int | None:
        """Exit code proper, ignoring the ':signal' half."""
        if not self.exit_code:
            return None
        try:
            return int(self.exit_code.split(":")[0])
        except ValueError:
            return None

    @property
    def signal(self) -> int | None:
        if ":" not in self.exit_code:
            return None
        try:
            sig = int(self.exit_code.split(":")[1])
        except ValueError:
            return None
        return sig or None


@dataclass
class Report:
    """Everything needed to render a notification for one submitted job."""

    job_id: str
    tasks: list[Task] = field(default_factory=list)
    stdout_path: str = ""
    stderr_path: str = ""
    command: str = ""

    @property
    def is_array(self) -> bool:
        return any("_" in t.job_id for t in self.tasks)

    @property
    def all_terminal(self) -> bool:
        return bool(self.tasks) and all(t.is_terminal for t in self.tasks)

    @property
    def lead(self) -> Task:
        """Representative task: the worst outcome, so failures surface first."""
        if not self.tasks:
            return Task(job_id=self.job_id)
        rank = {"COMPLETED": 0}
        return max(self.tasks, key=lambda t: rank.get(t.state, 1))

    @property
    def state_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for t in self.tasks:
            counts[t.state] = counts.get(t.state, 0) + 1
        return counts

    @property
    def category(self) -> str:
        states = set(self.state_counts)
        if not states:
            return "other"
        if len(states) > 1 and "COMPLETED" in states:
            return "mixed"
        return CATEGORY.get(self.lead.state, "other")

    @property
    def succeeded(self) -> bool:
        return set(self.state_counts) == {"COMPLETED"}


def _row_to_task(row: dict[str, str]) -> Task:
    state_detail = row.get("State", "")
    return Task(
        job_id=row.get("JobID", ""),
        name=row.get("JobName", ""),
        state=state_detail.split()[0] if state_detail else "",
        state_detail=state_detail,
        exit_code=row.get("ExitCode", ""),
        elapsed=parse_duration(row.get("Elapsed")),
        start=row.get("Start", ""),
        end=row.get("End", ""),
        submit=row.get("Submit", ""),
        partition=row.get("Partition", ""),
        nodelist=row.get("NodeList", ""),
        req_cpus=row.get("ReqCPUS", ""),
        req_mem=parse_mem(row.get("ReqMem")),
        alloc_tres=row.get("AllocTRES", ""),
        workdir=row.get("WorkDir", ""),
        user=row.get("User", ""),
        timelimit=parse_duration(row.get("Timelimit")),
        total_cpu=parse_duration(row.get("TotalCPU")),
        cpu_time=parse_duration(row.get("CPUTime")),
    )


def fetch(job_id: str) -> Report:
    """Build a Report for job_id, folding step rows into their parent task."""
    out = _run(["sacct", "-j", str(job_id), "-P", "-n", "-o", ",".join(SACCT_FIELDS)])
    tasks: dict[str, Task] = {}
    step_rss: dict[str, int] = {}

    for line in out.splitlines():
        if not line.strip():
            continue
        values = line.split("|")
        if len(values) < len(SACCT_FIELDS):
            continue
        row = dict(zip(SACCT_FIELDS, values))
        jid = row["JobID"]
        if "." in jid:
            # Step row: only useful for peak memory, which job rows lack.
            base = jid.split(".")[0]
            rss = parse_mem(row.get("MaxRSS"))
            if rss:
                step_rss[base] = max(step_rss.get(base, 0), rss)
            continue
        tasks[jid] = _row_to_task(row)

    for jid, task in tasks.items():
        if jid in step_rss:
            task.max_rss = step_rss[jid]

    report = Report(job_id=str(job_id), tasks=list(tasks.values()))
    _attach_paths(report)
    return report


def _attach_paths(report: Report) -> None:
    """Pull stdout/stderr/command from scontrol while the job is still cached.

    scontrol forgets jobs MinJobAge seconds after they end (300s here), so this
    only succeeds if we ask promptly; _guess_log falls back afterwards.
    """
    try:
        out = _run(["scontrol", "show", "job", report.job_id])
    except SlurmError:
        out = ""
    for key, attr in (("StdOut", "stdout_path"), ("StdErr", "stderr_path"), ("Command", "command")):
        m = re.search(rf"{key}=(\S+)", out)
        if m:
            setattr(report, attr, m.group(1))
    if not report.stdout_path:
        report.stdout_path = _guess_log(report)


def _guess_log(report: Report) -> str:
    """Best-effort search for slurm-<id>.out once scontrol has forgotten the job."""
    workdir = report.lead.workdir
    if not workdir:
        return ""
    base = report.job_id
    for name in (f"slurm-{base}.out", f"slurm-{base}_4294967294.out"):
        candidate = Path(workdir) / name
        if candidate.exists():
            return str(candidate)
    try:
        matches = sorted(Path(workdir).glob(f"*{base}*.out"))
    except OSError:
        return ""
    return str(matches[0]) if matches else ""


def tail_file(path: str, lines: int) -> str:
    """Return the last `lines` lines of a possibly-large log file."""
    if not path or lines <= 0:
        return ""
    try:
        size = Path(path).stat().st_size
        with open(path, "rb") as fh:
            # 8 KB per requested line is plenty for typical logs.
            window = min(size, max(8192, lines * 8192))
            fh.seek(size - window)
            chunk = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if window < size:
        chunk = chunk.partition("\n")[2]  # drop the partial first line
    return "\n".join(chunk.splitlines()[-lines:])


def job_exists(job_id: str) -> bool:
    """True if Slurm knows this job, queued or finished.

    squeue is checked first: accounting rows can lag a freshly submitted job by
    a few seconds, so sacct alone would reject a job ID you just got back.
    """
    for cmd in (
        ["squeue", "-h", "-j", str(job_id), "-o", "%i"],
        ["sacct", "-j", str(job_id), "-X", "-P", "-n", "-o", "JobID"],
    ):
        try:
            if _run(cmd).strip():
                return True
        except SlurmError:
            continue
    return False
