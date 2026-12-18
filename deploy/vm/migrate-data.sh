#!/usr/bin/env bash
# Move the local store (data/) to the VM without losing or duplicating snapshots.
#
# Purpose: hand the collector over from the laptop to the VM. Order matters: two collectors
# writing different copies would fork the store, so the laptop agent is stopped first.
# Inputs: VM address (already deployed with deploy.sh, timer still stopped or just started).
# Outputs: the VM's data/ equals the laptop's at hand-over; the laptop agent stays stopped.
# Explained in: docs/operations.md ("Virtual machine").
set -euo pipefail

HOST="${1:?usage: migrate-data.sh <vm-ip-or-host>}"
USER_NAME="${ADMIN_USER:-vahti}"
TARGET="$USER_NAME@$HOST"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
AGENT="fi.tuulivahti.update"

echo "1/4 stop the laptop collector and the VM timer"
launchctl bootout "gui/$(id -u)/$AGENT" 2>/dev/null || true
# remove the plist too: a LaunchAgent in ~/Library/LaunchAgents would come back at the next login
mkdir -p "$ROOT/data/state/retired"
mv -f "$HOME/Library/LaunchAgents/$AGENT.plist" "$ROOT/data/state/retired/" 2>/dev/null || true
ssh "$TARGET" 'sudo systemctl stop vahti-update.timer vahti-update.service || true'

echo "2/4 copy data/ (raw series, state, checkpoints, rate-limit counter)"
rsync -a --delete "$ROOT/data/" "$TARGET:/opt/tuulivahti/data/"

echo "3/4 enable and start the VM timers (the only collector from now on)"
ssh "$TARGET" 'sudo systemctl enable --now vahti-update.timer vahti-ecmwf-poll.timer && sudo systemctl start vahti-update.service vahti-ecmwf-poll.service'

echo "4/4 check"
ssh "$TARGET" 'cd /opt/tuulivahti && .venv/bin/vahti quality | tail -1'
echo "done. The laptop agent stays stopped; start it again only to roll back."
