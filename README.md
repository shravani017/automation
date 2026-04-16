# JAMS Watchdog — Unified Solution

## Problem

Two independent monitoring approaches exist:

| Approach | Strength | Weakness |
|----------|----------|----------|
| **Datalabs** (batch) | Auto-discovers all jobs; no predefined list needed | 10-min refresh delay — stale data |
| **CLI** (real-time) | Live JAMS state; sub-second accuracy | Requires explicit job names up-front |

Both generate **separate** Teams cards, causing duplicate / conflicting alerts.

## Solution: Three-Phase Pipeline

```
Phase 1 — DISCOVER (Datalabs)
  │  Query Teradata views to find candidate jobs
  │  • Long-running: elapsed > avg + 45 min
  │  • UAT-blocked:  PROD waiting + UAT failed
  ▼
Phase 2 — VALIDATE (JAMS CLI)
  │  Pass candidate names to Get-JAMSEntry
  │  • Confirm real-time state (still running / still blocked)
  │  • Use CLI elapsed time (more accurate than Datalabs)
  │  • Drop candidates that completed since last Datalabs refresh
  ▼
Phase 3 — NOTIFY
     Apply deduplication & cooldown rules
     Send ONE consolidated Teams card
```

## File Structure

```
jams_watchdog_unified/
├── config.py          # All settings (DB, CLI, Teams, thresholds)
├── database.py        # Datalabs layer — discovery queries
├── cli.py             # JAMS CLI layer — real-time validation
├── state_manager.py   # Deduplication & cooldown persistence
├── notifications.py   # Consolidated Teams card builder
├── utils.py           # Shared helpers (time formatting, averages)
├── main.py            # Orchestrator — three-phase pipeline
└── requirements.txt
```

## Module Independence

Each layer can be updated independently:

- **database.py** — Change Teradata queries, add new views, adjust filters.
  No impact on CLI or notification logic.
- **cli.py** — Update PowerShell commands, add new states, change server.
  No impact on Datalabs queries or notifications.
- **notifications.py** — Redesign the Teams card format.
  No impact on discovery or validation.
- **config.py** — Toggle CLI validation on/off (`CLI_VALIDATION_ENABLED`),
  adjust thresholds, add environments.

## Key Design Decisions

### Deduplication
A composite key (`lr_{SetupName}_{JAMSEntry}` or `uat_{SetupName}_{Entry}`)
tracks each alert.  The state file persists between runs.  Within the
cooldown window (default 6 hours), duplicate alerts are suppressed.

### CLI Validation Fallback
If `CLI_VALIDATION_ENABLED = False` (e.g., running on Linux where
PowerShell/JAMS module isn't available), the pipeline gracefully
degrades to Datalabs-only mode — identical to the original batch
approach.

### Consolidated Card
Instead of two separate cards (long-running + UAT), one card is sent
with colour-coded sections.  This reduces notification noise and gives
recipients a single view of all issues.

### CLI Elapsed Override
When the CLI returns a fresh elapsed time, it replaces the Datalabs
value.  The threshold check is re-run against the real-time value,
so a job that *was* over threshold 10 minutes ago but has since
completed is correctly dropped.

## Usage

```bash
# One-shot run (e.g., from cron / Task Scheduler)
python main.py

# Continuous monitoring (wrap in a loop or scheduler)
# The script itself is single-pass; use cron for repeated execution.
```

## Configuration Quick Reference

| Setting | Default | Description |
|---------|---------|-------------|
| `THRESHOLD_BUFFER_MINUTES` | 45 | Alert when elapsed > avg + N min |
| `HISTORY_DAYS` | 10 | Days of history for average calculation |
| `MIN_HISTORY_RECORDS` | 3 | Minimum runs needed for a valid average |
| `COOLDOWN_OVERRIDE_HOURS` | 6 | Re-alert after N hours if still flagged |
| `CLI_VALIDATION_ENABLED` | True | Toggle real-time CLI validation |
| `CLI_TIMEOUT_SECONDS` | 300 | Max wait per PowerShell command |
| `CLI_MAX_WORKERS` | 5 | Parallel CLI queries |
