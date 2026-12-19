# Operations: keeping the store current

Two commands feed the store. Both are safe to repeat and safe to run at the same time (writes are serialised by a file lock).

| Command | What it does | How often |
|---|---|---|
| `vahti update` | Fetches new data for every series that is due and takes a snapshot of each overwritten forecast (Fingrid 245 and 166) | Every 5 minutes |
| `vahti backfill --from 2024-01-01` | Fetches history in whole-day chunks; resumes from per-series checkpoints; stops at 95 % of the daily request budget | Once, then on demand |

Options: `--key <series>` (repeatable) limits either command to some series; `update --force` ignores cadence; `backfill --to YYYY-MM-DD` stops before a day; `backfill --restart` forgets checkpoints (already stored rows are simply overwritten with identical data).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Everything that was due succeeded |
| 1 | At least one series failed (HTTP errors after 5 attempts, bad key, missing credentials); the others were still processed |
| 2 | Bad invocation or configuration (invalid catalogue entry, unknown series key, malformed date) |
| 3 | A request budget stopped a source; for backfill the checkpoint is saved, run again to resume |

Every run prints one line per series and a summary, and logs structured lines (UTC time, `key=value` fields) to stderr with credentials masked.

## Request budget

Fingrid allows 10 000 requests per 24 hours and one request every 2 seconds per key; the client stops at 95 %. Settings live in `config/ingest.yaml`.

- A series is fetched at most once per native resolution (minus 90 s tolerance) and at most every 5 minutes. With the 23 shipped Fingrid series this is about 2 000 requests a day, so a 5-minute schedule leaves most of the budget for backfills.
- A full M0 backfill (2024-01-01 to today, all non-snapshot series) is about 200 requests, roughly 7 minutes of wall-clock time.
- The counter is a JSON file in `data/state/`, shared by every process on the machine; a restart does not reset it.

Overwritten forecasts cannot be backfilled: Fingrid may have rewritten their history, which would leak the future. They accumulate only from the day `vahti update` starts, so start it early.

## Scheduling examples

Replace `/path/to/tuulivahti` with your checkout; the virtual environment is `.venv` (see AGENTS.md).

### cron (Linux, macOS)

```cron
*/5 * * * * cd /path/to/tuulivahti && .venv/bin/vahti update >> data/state/update.log 2>&1
```

### systemd timer (Linux)

`~/.config/systemd/user/vahti-update.service`:

```ini
[Unit]
Description=Tuulivahti update

[Service]
Type=oneshot
WorkingDirectory=/path/to/tuulivahti
ExecStart=/path/to/tuulivahti/.venv/bin/vahti update
```

`~/.config/systemd/user/vahti-update.timer`:

```ini
[Unit]
Description=Run Tuulivahti update every 5 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=5min
AccuracySec=10s

[Install]
WantedBy=timers.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now vahti-update.timer
loginctl enable-linger "$USER"   # keep it running when logged out
```

### launchd (macOS)

`~/Library/LaunchAgents/fi.tuulivahti.update.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>fi.tuulivahti.update</string>
  <key>ProgramArguments</key>
  <array><string>/path/to/tuulivahti/.venv/bin/vahti</string><string>update</string></array>
  <key>WorkingDirectory</key><string>/path/to/tuulivahti</string>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/path/to/tuulivahti/data/state/update.log</string>
  <key>StandardErrorPath</key><string>/path/to/tuulivahti/data/state/update.log</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/fi.tuulivahti.update.plist
launchctl bootout gui/$(id -u)/fi.tuulivahti.update      # stop it
```

A laptop that sleeps misses runs: snapshots of the rolling forecast cannot be recovered afterwards, so prefer an always-on machine. `vahti quality` (M0 task 6.1) lists every gap longer than 30 minutes in the snapshot cadence.

**Long jobs on the VM only** (not the laptop): anything expected to run more than about an hour — verification spikes (V5a, V16), `vahti backfill`, ECMWF catch-up, multi-day EUMETSAT pulls. A sleeping laptop stops the work; the VM stays up and systemd or `nohup` logs survive disconnects. After hand-over (`migrate-data.sh`), only the VM should collect; use `deploy/vm/pull-data.sh` for analysis copies. To resume a spike after copying a partial cache: `rsync -a cache/spike_v5a/ vahti@<ip>:/opt/tuulivahti/cache/spike_v5a/`, then `sudo systemctl start` the matching spike unit.

## Virtual machine (Azure)

An always-on machine matters because snapshots of the rolling forecast cannot be recovered once missed. The files are in `deploy/`:

| File | Role |
|---|---|
| `deploy/azure/provision.sh` | Creates NSG (SSH only from your IP, no other inbound port), VM and disk in an existing resource group. Dry run by default; `--apply` creates. Defaults: `Standard_B4als_v2` (4 vCPU, 8 GB), 128 GB Premium SSD, Ubuntu 24.04 LTS; override with `RG`, `VM`, `SIZE`, `DISK_GB`, `LOCATION`. |
| `deploy/vm/cloud-init.yaml` | First boot: Python, rsync, automatic security updates, `/opt/tuulivahti`. No secrets. |
| `deploy/vm/deploy.sh <ip>` | Streams the tracked files of `HEAD` to the VM (no git credentials on the server), copies `.env` (mode 600), installs `requirements.lock` with hashes required and the units, but does not start the timer. Refuses to run with uncommitted changes. |
| `deploy/vm/migrate-data.sh <ip>` | Hand-over: stops the laptop agent, copies `data/`, then enables and starts the VM timer. Never run two collectors against different copies of the store. |
| `deploy/vm/pull-data.sh <ip>` | Copies the VM's `data/` to the laptop for analysis (read-only on the VM; no `--delete`). Refuses to run while the laptop collector is loaded. |
| `deploy/vm/vahti-update.{service,timer}` | `vahti update` every 5 minutes as an unprivileged user; writable paths limited to `data/`, `cache/`, `reports/`. |
| `deploy/vm/vahti-fci-crop.{service,timer}` | `vahti fci fetch --prune` every 10 minutes (Data Tailor ~2 min per crop; **not** enabled by `deploy.sh`). Enable after M2 spike: `sudo systemctl enable --now vahti-fci-crop.timer`. Crops under `data/fci/crops/`, index `data/fci/index.parquet`. |
| `deploy/vm/vahti-ecmwf-poll.{service,timer}` | `vahti ecmwf poll` every 10 minutes: cropped ECMWF grid in `cache/ecmwf_grid/` plus cluster-point rows in the store. Runs can take up to an hour when catching up; partial runs resume on the next tick (`Persistent=true`). Enabled with the update timer after `migrate-data.sh`. |
| `deploy/vm/vahti-spike-v16-day.service` | **Manual only:** `spikes/v16_actual_lag.py 288 300` (~24 h on the VM). Start when needed: `sudo systemctl start vahti-spike-v16-day.service`; log in `reports/v16_actual_lag.log`. No timer — does not run unless you ask. |
| `deploy/vm/vahti-spike-v5a-amv.service` | **Manual only:** `spikes/v5a_amv_density.py` (seven days of AMV, ~12–24 h). Start: `sudo systemctl start vahti-spike-v5a-amv.service`; log in `reports/v5a_amv_density.log`; JSON in `spikes/output/v5a_amv_density.json`. Cache: `cache/spike_v5a/` (safe to rsync in progress). |
| `deploy/vm/vahti-live.{service,timer}` | `vahti nowcast` then `vahti blend` every 5 minutes (live horizon combination, task 1.4); memory capped at 2 GB; not enabled by `deploy.sh`. Start it only after the replays: `sudo -u vahti sh -c 'cd /opt/tuulivahti && .venv/bin/vahti nowcast --replay && .venv/bin/vahti blend --replay'`, then `sudo systemctl enable --now vahti-live.timer`. |

Order: `az login` → `deploy/azure/provision.sh --apply` → `deploy/vm/deploy.sh <ip>` → `deploy/vm/migrate-data.sh <ip>`. Afterwards the VM is the only collector; analysis happens locally on a copy made with `deploy/vm/pull-data.sh <ip>`. Logs: `journalctl -u vahti-update`.

**Analysis on a laptop copy** (after `bash deploy/vm/pull-data.sh <ip>`):

| Step | Command |
|---|---|
| Data quality | `vahti quality` → `reports/quality.md` |
| M0 showcase (FG-DA cost) | `vahti report --showcase fg-da` → `reports/showcase_fg_da.html`; then `python docs/images/src/make_figures.py showcase_monthly showcase_top_days` |
| M7 live combination MAE | `vahti blend --evaluate-live` (needs live rows with known `actual_mw`; replay stays in `--evaluate`) |
| Horizon replay evaluation | `vahti blend --evaluate` (replay rows only) |

Sizing: the collector is light. The VM in use is `Standard_B2als_v2` (2 vCPU, 4 GB) with a 64 GB disk; the Fingrid history is about 30 MB. The reference machine of `docs/architecture.md` (8 cores, 32 GB, about 500 GB) is for the satellite and weather stages (M2-M3); resize the VM and grow the disk then, the data stay. Backups: use Azure Backup for the VM or a daily copy of `data/` to separate storage; decide before M1.
