# happy-slurm-notify 🎉

Cheerful email / SMS / push notifications when your Slurm jobs finish — with a
real description of what ran and how it went: state, runtime, CPU and memory
efficiency, and the tail of the log when something breaks.

```
🎉✨🏁 protein_features (1167171) — Your job crossed the finish line!

Your job "protein_features" (1167171) on partition memory completed
successfully after 4h 7m 37s.

Job name           protein_features
State              COMPLETED
Elapsed            4h 7m 37s
Time limit         1d 0h 0m (17% used)
CPU efficiency     70.8%
Memory requested   900 GB
Peak memory used   8.6 GB (1.0% of request)
```

Pass `--note` at submit time and the notification tells you what the job *was* —
useful weeks later, or when three jobs finish at once:

```
📝 About this job: ESMFold on 4k STAND NTPase domains from the 2026-08 compilation.
➡️  Next steps: check the pLDDT table, then pick the top 200 for the cosine run.
```

Notes live in the state directory keyed by job ID, so the companion job that
sends the mail — possibly on another node, hours later — still has them. Array
tasks inherit the parent job's note.

Every notification picks a different happy message, so you're not reading the
same line every time. Failures get a warmer, more sympathetic set — plus the
last lines of your log, so you often don't need to SSH in at all.

**No dependencies.** Python 3.11+ standard library only.

## Setup

```bash
git clone https://github.com/kinseylong/happy-slurm-notify.git
cd happy-slurm-notify
./setup.sh
```

The script asks for your email, works out where notifications can be sent from,
writes your config, and offers to send a test message. Nothing is hard-coded —
your address lives only in your own config file.

Manual equivalent:

```bash
./bin/happy-slurm-notify init --email you@example.org
./bin/happy-slurm-notify doctor      # checks delivery actually works here
```

Optionally put it on your PATH:

```bash
echo 'export PATH="$PWD/bin:$PATH"' >> ~/.bashrc
```

## Usage

```bash
# Submit and get notified — the script name alone is enough
happy-slurm-notify my_job.sh
happy-slurm-notify -p memory --mem=200G my_job.sh
happy-slurm-notify sbatch my_job.sh          # explicit form, identical

# Say what the job is for — it appears in the notification
happy-slurm-notify --note "ESMFold on 4k STAND NTPase domains" my_job.sh
happy-slurm-notify --note "ESMFold on 4k domains" \
                   --next-steps "check pLDDT table, pick top 200 for the cosine run" \
                   -p gpu my_job.sh

# Watch a job you already submitted, including one running right now
happy-slurm-notify watch 1167425 --note "re-run of the failed chunk 7"
happy-slurm-notify watch 1167425 1167491

# Add or change a description for a job already being watched
happy-slurm-notify note 1167425 --note "what this is" --next-steps "what's next"

# What's being watched?
happy-slurm-notify list

# Preview without sending
happy-slurm-notify test
happy-slurm-notify test --state OUT_OF_MEMORY
happy-slurm-notify report 1167171            # render a real job
happy-slurm-notify report 1167171 --send     # ...and send it

# Ad-hoc message from inside a running job
happy-slurm-notify ping "checkpoint 3 of 7 done"

# Find out where notifier jobs are able to send mail
happy-slurm-notify probe --partition debug
```

## How the trigger works

Two backends, selected by `backend` in the config.

### `dependency` (default) — Slurm fires the notification

`watch` submits a tiny companion job with `--dependency=afterany:<jobid>`.
Slurm parks it in `PENDING (Dependency)` and releases it the moment your job
reaches any terminal state — completed, failed, timeout, OOM, or cancelled. The
companion queries `sacct`, renders the message, and sends it, in about a second.

**Nothing needs to stay running on the login node.** Log out, close your laptop,
lose your SSH session — the trigger lives in the scheduler.

Why not just trap the exit inside your job script? Because a trap never fires on
`scancel -9`, an OOM kill, or a node failure — precisely the silent deaths you
most want to hear about. `afterany` catches all of them.

Trade-offs: the pending companion shows up in your `squeue` output, and if you
pin it to a small partition it can queue behind other work.

**It also counts against your job limits.** Each watched job costs one extra
queued job for as long as the target runs, so with a per-user `MaxSubmitJobs` of
*N* you can have at most *N*/2 notified jobs in the queue at once; the companion
also takes a `MaxJobs` running slot for the second or so it takes to send. Check
yours with:

```bash
sacctmgr -nP show qos format=Name,MaxJobsPU,MaxSubmitJobsPU
sacctmgr -nP show assoc user=$USER format=Partition,QOS
```

If you bump into the cap, `sbatch` for the companion fails but **your job stays
submitted** — you get a warning and no notification, never a lost job. To avoid
the cost entirely, switch to `backend = "poll"` (no extra Slurm jobs at all), or
notify only the last job in a dependency chain. Array jobs are cheap either way:
one companion per array, not per task.

### `poll` — a background watcher on the submit host

A detached (`setsid`) process reads a watchlist and calls `sacct` every 30s,
notifying on terminal states and exiting after 5 minutes idle. It survives
logout but not a reboot of the host it runs on. Use it if your notifier
partition is busy, or to keep the queue clean.

```toml
backend = "poll"
```

Logs land in `~/.local/state/happy-slurm-notify/daemon.log`.

### Why not `strigger` or `--mail-user`?

`strigger` — Slurm's own callback mechanism — usually requires SlurmUser
privileges, so unprivileged users get `Access/permission denied`.

Slurm's built-in mail may well work on your cluster, and if a bare one-line
"job ended" message is all you want, use it and skip this tool:

```bash
#SBATCH --mail-user=you@example.org
#SBATCH --mail-type=END,FAIL
```

Note that `--mail-user` alone does nothing: `--mail-type` defaults to `NONE` and
must be set. That silent no-op is the usual reason people conclude Slurm mail is
disabled on their cluster. Check with `scontrol show config | grep MailProg`.

happy-slurm-notify exists for the content native mail can't give you: efficiency
stats, log tails on failure, array summaries, rotating templates, phone push.

## Channels

| Channel | Works from | Notes |
|---|---|---|
| `email` | hosts with a mail transport | Via local `sendmail`, falling back to SMTP on localhost. HTML + plain text. |
| `sms` | hosts with a mail transport | Free carrier email-to-SMS gateway, e.g. `5551234567@vtext.com`. Short text only. |
| `ntfy` | anywhere with HTTPS | Free push to your phone. Install the ntfy app, subscribe to a private topic. |
| `pushover` | anywhere with HTTPS | Paid app; needs a token and user key. |

On many clusters compute nodes have no mail transport and outbound SMTP is
firewalled, while HTTPS is open. If `happy-slurm-notify probe` finds nowhere that can
send mail, use `ntfy` or `pushover` — those also work from `ping` mid-job.

## Configuration

Lives at `~/.config/happy-slurm-notify/config.toml` (override with `--config` or
`$HAPPY_SLURM_NOTIFY_CONFIG`).

| Key | Default | Meaning |
|---|---|---|
| `backend` | `"dependency"` | `dependency` or `poll` |
| `notify_on` | `["all"]` | `["all"]`, `["fail"]`, or states like `["COMPLETED", "TIMEOUT"]` |
| `array` | `"summary"` | `summary` = one message per array; `each` = one per task |
| `log_tail_lines` | `25` | Lines of log to include |
| `log_tail_on_success` | `false` | Include the log even when the job succeeded |
| `dependency.partition` | `""` | Partition for notifier jobs; empty = cluster default |
| `dependency.nodelist` | `""` | Pin notifier jobs to a mail-capable node |
| `poll.interval` | `30` | Seconds between `sacct` checks |
| `poll.idle_exit` | `300` | Seconds of empty watchlist before the daemon quits |

## State

`~/.local/state/happy-slurm-notify/` holds the watchlist, notifier job logs, the
daemon log, a sent-ledger that prevents duplicate notifications, and the
message-rotation state.

## Notes and gotchas

- Job logs written to `/tmp` are **node-local** and won't be readable for the
  log-tail excerpt. Write job output to shared storage.
- `scontrol` forgets a job `MinJobAge` seconds after it ends (often 300), so
  stdout/stderr paths are captured promptly; afterwards the tool falls back to
  searching the working directory for `slurm-<jobid>.out`.
- Accounting rows lag a job's actual end by a few seconds, so the notifier waits
  for `sacct` to settle before rendering.
- Array jobs: `afterany` on the parent job ID fires once the whole array is
  done, which pairs with the default `array = "summary"`.

## License

MIT
