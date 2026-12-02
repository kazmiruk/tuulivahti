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
