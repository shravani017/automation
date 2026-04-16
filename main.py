"""
JAMS Watchdog  -  Unified Orchestrator
====================================

Combines the Datalabs (batch/discovery) and CLI (real-time/validation)
approaches into a single workflow:

  Phase 1  -  DISCOVER (Datalabs)
      Query Teradata views (curjobs_vw, History_vw) to find:
        a) Long-running setups:  elapsed > historical avg + 45 min
        b) UAT-blocked setups:   PROD waiting + same setup Failed in UAT

  Phase 2  -  VALIDATE (JAMS CLI)
      Pass discovered candidates to the JAMS CLI to confirm real-time
      state.  Discard any candidate that the CLI reports as already
      completed or no longer in a problematic state.

      Clock alignment:
        Datalabs elapsed = CURRENT_TIMESTAMP - StartTime  (Teradata clock)
        CLI ElapsedTime  = computed by JAMS server        (JAMS clock)
        CLI fallback     = datetime.now() - StartTime     (LOCAL clock)

        To avoid skew between three different clocks:
          1st choice: CLI's native ElapsedTime (JAMS server  -  most reliable)
          2nd choice: Datalabs elapsed (Teradata server  -  still server-side)
          Never use the local-clock fallback for threshold comparisons.

  Phase 3  -  NOTIFY
      Apply deduplication / cooldown rules, then send a single
      consolidated Microsoft Teams card covering all validated alerts.

Usage:
    python main.py
"""

import logging
import sys

import config as cfg
from database import JAMSDatabase
from cli import JAMSCli
from state_manager import StateManager
from notifications import send_consolidated_summary
from utils import format_seconds_to_hhmm, calculate_average_runtime


def setup_logging():
    """Configure logging to file + console.

    Uses UTF-8 for the log file and sys.stdout with errors='replace'
    for the console so non-ASCII characters never crash on Windows.
    """
    file_handler = logging.FileHandler(cfg.LOG_FILE, encoding='utf-8')
    file_handler.setFormatter(logging.Formatter(cfg.LOG_FORMAT))

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(logging.Formatter(cfg.LOG_FORMAT))

    logging.basicConfig(
        level=getattr(logging, cfg.LOG_LEVEL, logging.INFO),
        format=cfg.LOG_FORMAT,
        handlers=[file_handler, console_handler],
    )
    return logging.getLogger(__name__)


# ==================================================================
# Phase 1  -  DISCOVER via Datalabs
# ==================================================================
def discover_long_running(db, logger):
    """Use Datalabs to find candidate long-running setups.

    Elapsed time here is computed on the Teradata server
    (CURRENT_TIMESTAMP - StartTime), so it uses the DB clock,
    not the local machine clock.

    Returns list of dicts:
        setup_name, jams_entry, elapsed_seconds, avg_seconds
    """
    buffer_seconds = cfg.THRESHOLD_BUFFER_MINUTES * 60
    running_setups = db.get_running_setups()

    if not running_setups:
        logger.info("Phase 1: No running setups in Datalabs")
        return []

    logger.info(f"Phase 1: {len(running_setups)} running setup(s) from Datalabs")

    setup_names = [s['SetupName'] for s in running_setups]
    all_history = db.get_bulk_setup_history(setup_names, cfg.HISTORY_DAYS)

    averages = {}
    for name in setup_names:
        hist = all_history.get(name, [])
        avg = calculate_average_runtime(hist, cfg.MIN_HISTORY_RECORDS)
        if avg:
            averages[name] = avg

    logger.info(f"Phase 1: {len(averages)} setup(s) with sufficient history")

    candidates = []
    for setup in running_setups:
        name = setup['SetupName']
        elapsed = setup['ElapsedSeconds']
        avg = averages.get(name)
        if not avg:
            continue
        if elapsed > avg + buffer_seconds:
            candidates.append({
                'setup_name':      name,
                'jams_entry':      setup['JAMSEntry'],
                'elapsed_seconds': elapsed,
                'avg_seconds':     avg,
            })

    logger.info(f"Phase 1: {len(candidates)} long-running candidate(s)")
    return candidates


def discover_uat_blocked(db, logger):
    """Use Datalabs to find PROD setups blocked by UAT failures.

    Returns list of dicts:
        setup_name, prod_entry, prod_status
    """
    if not cfg.UAT_DETECTION_ENABLED:
        return []

    setups = db.get_uat_failed_setups()
    logger.info(f"Phase 1: {len(setups)} UAT-blocked candidate(s)")

    return [
        {
            'setup_name':  s['SetupName'],
            'prod_entry':  s['ProdJAMSEntry'],
            'prod_status': s['ProdStatus'],
        }
        for s in setups
    ]


# ==================================================================
# Phase 2  -  VALIDATE via JAMS CLI
# ==================================================================
def validate_candidates(lr_candidates, uat_candidates, logger):
    """Validate Datalabs candidates against real-time CLI data.

    Clock-skew handling:
      The CLI module's ElapsedTime field comes straight from the JAMS
      server, so it's the most accurate source.  If the CLI returns a
      valid ElapsedTime, we use it for the threshold re-check.

      If the CLI's ElapsedTime is unavailable (e.g. job in Resource
      state with no start), we keep the Datalabs elapsed value.  That
      value was computed on the Teradata server (CURRENT_TIMESTAMP),
      so it's still server-side  -  NOT local machine time.

      The CLI module has a calculate_elapsed_from_start() fallback
      that uses datetime.now() (local clock).  We intentionally do
      NOT use that for threshold decisions here.  It's only used for
      display purposes in the Teams card if no better source exists.

    Returns:
        validated_lr   -  long-running with CLI data merged
        validated_uat  -  UAT blocked confirmed still active
    """
    if not cfg.CLI_VALIDATION_ENABLED:
        logger.info("Phase 2: CLI validation disabled - "
                    "passing all candidates through")
        return lr_candidates, uat_candidates

    all_names = set()
    for c in lr_candidates:
        all_names.add(c['setup_name'])
    for c in uat_candidates:
        all_names.add(c['setup_name'])

    if not all_names:
        return [], []

    cli = JAMSCli()
    cli_lookup = cli.validate_setups(list(all_names))

    # --- Validate long-running ---
    validated_lr = []
    for c in lr_candidates:
        name = c['setup_name']
        cli_data = cli_lookup.get(name)

        if cli_data is None:
            logger.info(f"Phase 2: Dropped {name} - not found in CLI "
                        f"(likely completed)")
            continue

        cli_state = cli_data['CurrentState']
        cli_elapsed = cli_data.get('ElapsedSeconds')
        cli_source = cli_data.get('ElapsedSource', 'unknown')

        # Only use CLI elapsed for threshold math if it came from the
        # JAMS server clock (native ElapsedTime field).
        # If it came from local clock (datetime.now() fallback),
        # keep the Datalabs elapsed (Teradata CURRENT_TIMESTAMP)
        # which is also server-side and more trustworthy.
        if cli_elapsed is not None and cli_source == 'jams_server':
            avg = c['avg_seconds']
            buffer = cfg.THRESHOLD_BUFFER_MINUTES * 60
            if cli_elapsed <= avg + buffer:
                logger.info(
                    f"Phase 2: Dropped {name}  -  CLI elapsed "
                    f"{format_seconds_to_hhmm(cli_elapsed)} "
                    f"within threshold (JAMS clock)")
                continue
            # Replace Datalabs elapsed with more accurate CLI elapsed
            c['elapsed_seconds'] = cli_elapsed
        else:
            logger.debug(
                f"Phase 2: {name}  -  CLI ElapsedTime from "
                f"{cli_source}, keeping Datalabs elapsed "
                f"({format_seconds_to_hhmm(c['elapsed_seconds'])})")

        c['cli_state'] = cli_state
        validated_lr.append(c)
        logger.info(f"Phase 2: Confirmed {name} - CLI state={cli_state}")

    # --- Validate UAT-blocked ---
    validated_uat = []
    for c in uat_candidates:
        name = c['setup_name']
        cli_data = cli_lookup.get(name)

        if cli_data is None:
            logger.info(f"Phase 2: Dropped UAT candidate {name} - "
                        f"not found in CLI")
            continue

        cli_state = cli_data['CurrentState']
        if cli_state in ('Failed', 'Halted', 'Resource'):
            validated_uat.append(c)
            logger.info(f"Phase 2: Confirmed UAT-blocked {name} - "
                        f"CLI state={cli_state}")
        else:
            logger.info(f"Phase 2: Dropped UAT candidate {name} - "
                        f"CLI state={cli_state} (no longer blocked)")

    logger.info(f"Phase 2: Validated {len(validated_lr)} long-running, "
                f"{len(validated_uat)} UAT-blocked")
    return validated_lr, validated_uat


# ==================================================================
# Phase 3  -  DEDUPLICATE + NOTIFY
# ==================================================================
def build_and_send_alerts(validated_lr, validated_uat, state, logger):
    """Apply deduplication, build alert payloads, send consolidated card.

    Returns (lr_keys, uat_keys)  -  sets of active state keys.
    """
    cooldown = cfg.COOLDOWN_OVERRIDE_HOURS
    lr_keys = set()
    uat_keys = set()

    pending_lr = []
    pending_uat = []

    # --- Long-running alerts ---
    for c in validated_lr:
        key = f"lr_{c['setup_name']}_{c['jams_entry']}"
        lr_keys.add(key)

        should_send, reason = state.should_notify(key, cooldown)
        if not should_send:
            logger.debug(f"Suppressed: {c['setup_name']} "
                         f"(entry {c['jams_entry']})")
            continue

        label = "RE-ALERT" if reason == 'cooldown' else "NEW"
        elapsed_str = format_seconds_to_hhmm(c['elapsed_seconds'])
        avg_str = format_seconds_to_hhmm(c['avg_seconds'])

        logger.warning(f"Long-running [{label}]: {c['setup_name']} - "
                       f"{elapsed_str} vs avg {avg_str} "
                       f"(entry {c['jams_entry']})")

        pending_lr.append({
            'setup_name':   c['setup_name'],
            'elapsed_time': elapsed_str,
            'avg_time':     avg_str,
            'jams_entry':   c['jams_entry'],
            'cli_state':    c.get('cli_state', ''),
            'setup_key':    key,
            'reason':       reason,
        })

    # --- UAT-blocked alerts ---
    for c in validated_uat:
        key = f"uat_{c['setup_name']}_{c['prod_entry']}"
        uat_keys.add(key)

        should_send, reason = state.should_notify(key, cooldown)
        if not should_send:
            logger.debug(f"Suppressed UAT: {c['setup_name']}")
            continue

        logger.warning(f"UAT-blocked: {c['setup_name']} - "
                       f"PROD={c['prod_status']}")

        pending_uat.append({
            'setup_name':  c['setup_name'],
            'prod_entry':  c['prod_entry'],
            'prod_status': c['prod_status'],
            'setup_key':   key,
        })

    # --- Send consolidated card ---
    total_pending = len(pending_lr) + len(pending_uat)
    if total_pending > 0 and cfg.TEAMS_NOTIFICATIONS_ENABLED:
        sent = send_consolidated_summary(
            long_running_alerts=pending_lr,
            uat_alerts=pending_uat,
            webhook_url=cfg.TEAMS_WEBHOOK_URL,
            recipient_emails=cfg.NOTIFICATION_EMAILS,
        )
        if sent:
            for a in pending_lr:
                state.record_notification(a['setup_key'])
            for a in pending_uat:
                state.record_notification(a['setup_key'])
            logger.info(f"Phase 3: Sent consolidated card - "
                        f"{len(pending_lr)} long-running, "
                        f"{len(pending_uat)} UAT-blocked")
        else:
            logger.error("Phase 3: Failed to send consolidated Teams card")
    elif total_pending > 0:
        logger.info("Phase 3: Teams disabled - skipping send")
    else:
        logger.info("Phase 3: No new alerts to send "
                    "(all suppressed or empty)")

    return lr_keys, uat_keys


# ==================================================================
# Orchestrator
# ==================================================================
def monitor_all():
    """Main entry point  -  three-phase pipeline."""
    logger = setup_logging()
    envs = ', '.join(cfg.ENVIRONMENT_FILTER)

    logger.info("=" * 65)
    logger.info("JAMS Watchdog (Unified) - Starting monitoring cycle")
    logger.info(f"  Environments:     {envs}")
    logger.info(f"  Threshold:        avg + {cfg.THRESHOLD_BUFFER_MINUTES} min")
    logger.info(f"  History window:   {cfg.HISTORY_DAYS} days")
    logger.info(f"  Cooldown:         {cfg.COOLDOWN_OVERRIDE_HOURS} hours")
    logger.info(f"  CLI validation:   {'ON' if cfg.CLI_VALIDATION_ENABLED else 'OFF'}")
    logger.info("=" * 65)

    state = StateManager(cfg.STATE_FILE)
    db = JAMSDatabase(cfg.DB_CONFIG)

    if not db.connect():
        logger.error("Failed to connect to Datalabs. Exiting.")
        return 1

    try:
        total_running = db.get_running_job_count()
        logger.info(f"Total running jobs (Datalabs): {total_running}")

        # Phase 1  -  Discover
        lr_candidates = discover_long_running(db, logger)
        uat_candidates = discover_uat_blocked(db, logger)

        if not lr_candidates and not uat_candidates:
            logger.info("No candidates found - nothing to validate or notify")
            state.cleanup_completed(set())
            return 0

        # Phase 2  -  Validate
        validated_lr, validated_uat = validate_candidates(
            lr_candidates, uat_candidates, logger
        )

        # Phase 3  -  Deduplicate + Notify
        lr_keys, uat_keys = build_and_send_alerts(
            validated_lr, validated_uat, state, logger
        )

        # Cleanup stale state
        all_active = lr_keys | uat_keys
        state.cleanup_completed(all_active)

        logger.info("=" * 65)
        logger.info("Monitoring cycle complete")
        logger.info("=" * 65)
        return 0

    except Exception as e:
        logger.error(f"Error in monitoring cycle: {e}", exc_info=True)
        return 1
    finally:
        db.disconnect()


if __name__ == "__main__":
    try:
        exit_code = monitor_all()
        sys.exit(exit_code)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
    except Exception as e:
        logging.getLogger(__name__).critical(f"Fatal: {e}", exc_info=True)
        sys.exit(1)
