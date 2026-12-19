#!/usr/bin/env bash
# Deploy the committed code to the VM and (re)install the update timer.
#
# Purpose: repeatable deployment without git credentials on the server: the tracked files of
# HEAD are streamed over SSH, `.env` is copied separately and is never committed or printed.
# Inputs: VM address; a clean checkout at the commit to deploy; ./.env (optional with --no-env).
# Outputs: /opt/tuulivahti on the VM with a virtual environment from requirements.lock (hashes
# required) and the installed (not yet started) `vahti-update` units.
# Data are not touched. To move an existing store use deploy/vm/migrate-data.sh.
# Explained in: docs/operations.md ("Virtual machine").
set -euo pipefail

HOST="${1:?usage: deploy.sh <vm-ip-or-host> [--no-env]}"
USER_NAME="${ADMIN_USER:-vahti}"
TARGET="$USER_NAME@$HOST"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "working tree has uncommitted changes; commit first so the VM runs a known version" >&2
  exit 1
fi

echo "deploying $(git rev-parse --short HEAD) to $TARGET"
git archive HEAD | ssh "$TARGET" 'tar -x -C /opt/tuulivahti'
if [[ "${2:-}" != "--no-env" ]]; then
  scp -q .env "$TARGET:/opt/tuulivahti/.env"
  ssh "$TARGET" 'chmod 600 /opt/tuulivahti/.env'
fi

ssh "$TARGET" bash -s <<'REMOTE'
set -euo pipefail
cd /opt/tuulivahti
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --quiet --require-hashes --no-deps -r requirements.lock
.venv/bin/pip install --quiet --no-deps -e .
.venv/bin/vahti init >/dev/null
sudo install -m 0644 deploy/vm/vahti-update.service deploy/vm/vahti-update.timer /etc/systemd/system/
sudo install -m 0644 deploy/vm/vahti-ecmwf-poll.service deploy/vm/vahti-ecmwf-poll.timer /etc/systemd/system/
sudo install -m 0644 deploy/vm/vahti-spike-v16-day.service deploy/vm/vahti-spike-v5a-amv.service deploy/vm/vahti-spike-v5c.service /etc/systemd/system/
sudo install -m 0644 deploy/vm/vahti-live.service deploy/vm/vahti-live.timer /etc/systemd/system/
sudo install -m 0644 deploy/vm/vahti-fci-crop.service deploy/vm/vahti-fci-crop.timer /etc/systemd/system/
sudo systemctl daemon-reload
# no timer is enabled here: migrate-data.sh starts the collector, and the live timer is started by
# hand after the replays (docs/operations.md, "Virtual machine")
systemctl list-unit-files 'vahti-*' --no-pager
REMOTE
