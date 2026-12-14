#!/usr/bin/env bash
# Copy the VM's store to this machine for local analysis (read-only on the VM).
#
# Purpose: the VM is the only collector; the laptop analyses a copy. No `--delete`: a pull must
# never remove local files, and the VM only ever adds or rewrites whole partitions (atomic renames).
# Inputs: VM address; the laptop collector must be stopped (see migrate-data.sh) or the store
# forks, so the script refuses to run while the local LaunchAgent is loaded.
# Outputs: local data/ refreshed from the VM; the VM is not changed.
# Explained in: docs/operations.md ("Virtual machine").
set -euo pipefail

HOST="${1:?usage: pull-data.sh <vm-ip-or-host>}"
USER_NAME="${ADMIN_USER:-vahti}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
AGENT="fi.tuulivahti.update"

if launchctl list | grep -q "$AGENT"; then
  echo "the laptop collector ($AGENT) is loaded; stop it first to avoid two writers" >&2
  exit 1
fi

rsync -a "$USER_NAME@$HOST:/opt/tuulivahti/data/" "$ROOT/data/"
echo "pulled $(du -sh "$ROOT/data" | cut -f1) from $HOST"
