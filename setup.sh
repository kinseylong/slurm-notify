#!/usr/bin/env bash
# Interactive first-time setup for happy-slurm-notify.
# Asks where to send notifications, works out where they can be sent from,
# writes the config file, and offers to send a test message.
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
sn="${here}/bin/happy-slurm-notify"
config="${HAPPY_SLURM_NOTIFY_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/happy-slurm-notify/config.toml}"

say()  { printf '%s\n' "$*"; }
ask()  { local prompt="$1" default="${2:-}" reply
         if [ -n "$default" ]; then read -rp "$prompt [$default]: " reply || true
                                  printf '%s' "${reply:-$default}"
         else read -rp "$prompt: " reply || true; printf '%s' "$reply"; fi; }
yes_no() { local reply; read -rp "$1 [y/N]: " reply || true
           [[ "${reply:-n}" =~ ^[Yy] ]]; }

say "🎀 happy-slurm-notify setup"
say

# --- prerequisites --------------------------------------------------------
python3 - <<'PY' || { echo "❌ Python 3.11+ is required (for tomllib)."; exit 1; }
import sys
sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY

command -v sbatch >/dev/null || { say "❌ sbatch not found — is Slurm on your PATH?"; exit 1; }
say "✅ Python 3.11+ and Slurm found"

if [ -f "$config" ]; then
  say "⚠️  A config already exists at $config"
  yes_no "Overwrite it?" || { say "Nothing changed. Bye! 👋"; exit 0; }
  force="--force"
else
  force=""
fi

# --- where to send --------------------------------------------------------
say
email="$(ask '📧 Email address for notifications')"
[ -n "$email" ] || { say "❌ An email address is required."; exit 1; }

# --- where to send from ---------------------------------------------------
say
say "Notifications are sent by a companion Slurm job. For email, that job must"
say "land on a node with a working mail transport — often only the login node."
say

partition=""
nodelist=""
if [ -x /usr/sbin/sendmail ] || [ -x /usr/lib/sendmail ]; then
  say "✅ This host can send mail."
  if yes_no "Pin notifier jobs to a specific partition/node so they can send mail?"; then
    partition="$(ask '   Partition for notifier jobs (blank = cluster default)' '')"
    nodelist="$(ask '   Node for notifier jobs (blank = any in that partition)' '')"
  fi
else
  say "⚠️  This host has no mail transport."
  say "   Run '$sn probe --partition <name>' to find one that does, or use a"
  say "   push channel (ntfy/pushover), which works over HTTPS from anywhere."
  partition="$(ask '   Partition for notifier jobs (blank = cluster default)' '')"
  nodelist="$(ask '   Node for notifier jobs (blank = any in that partition)' '')"
fi

# --- write it out ---------------------------------------------------------
say
# shellcheck disable=SC2086
"$sn" init --email "$email" \
  ${partition:+--partition "$partition"} \
  ${nodelist:+--nodelist "$nodelist"} \
  $force

say
say "🩺 Checking that delivery works here…"
say
"$sn" doctor || true

say
if yes_no "Send yourself a test notification now?"; then
  "$sn" test --send && say "📬 Sent — check your inbox."
fi

say
say "🎉 Setup complete. Try it out:"
say "     $sn my_job.sh          # submit and get notified"
say "     $sn watch <jobid>      # attach to a job already running"
say
say "Add it to your PATH to drop the full path:"
say "     echo 'export PATH=\"${here}/bin:\$PATH\"' >> ~/.bashrc"
