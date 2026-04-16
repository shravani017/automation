"""
JAMS CLI Module for JAMS Watchdog (Unified)
Real-time validation of candidate jobs via PowerShell / Get-JAMSEntry.

This module is the VALIDATION layer.  It receives candidate setup/job
names from the Datalabs discovery layer, then queries the JAMS server
directly to obtain real-time state, elapsed time, and start time.

Key design choices:
  - Each CLI state is queried separately (Failed, Halted, Resource,
    Executing) because Get-JAMSEntry requires a -State filter.
  - Queries run in parallel via ThreadPoolExecutor.
  - Matching between Datalabs Setup_Name and CLI JobName uses
    multiple strategies (exact, contains, path-stripped) because
    JAMS entries are individual jobs, not setups.
"""

import csv
import io
import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Dict, List, Optional

import config as cfg

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# PowerShell execution
# ------------------------------------------------------------------
def _run_powershell(cmd: str, timeout: int = None) -> List[dict]:
    """Execute a PowerShell command and return parsed CSV rows."""
    timeout = timeout or cfg.CLI_TIMEOUT_SECONDS
    try:
        result = subprocess.run(
            ["powershell", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if result.returncode == 0 and result.stdout.strip():
            reader = csv.DictReader(io.StringIO(result.stdout))
            return list(reader)
        if result.stderr:
            logger.debug("PowerShell stderr: %s", result.stderr[:300])
    except subprocess.TimeoutExpired:
        logger.error("PowerShell command timed out (%ds)", timeout)
    except FileNotFoundError:
        logger.error("PowerShell not found - CLI validation requires "
                     "Windows + JAMS PS module")
    except Exception as e:
        logger.error("PowerShell error: %s", e)
    return []


# ------------------------------------------------------------------
# Elapsed-time parsing (from CLI output)
# ------------------------------------------------------------------
def parse_elapsed_time_to_seconds(time_str: str) -> Optional[int]:
    """Parse JAMS ElapsedTime string (d.HH:MM:SS or HH:MM:SS) to seconds."""
    if not time_str or not time_str.strip():
        return None
    try:
        time_str = time_str.strip()
        days = 0
        if '.' in time_str:
            parts = time_str.split('.', 1)
            days = int(parts[0])
            time_str = parts[1]
        h, m, s = time_str.split(':')
        return days * 86400 + int(h) * 3600 + int(m) * 60 + int(float(s))
    except Exception:
        return None


def calculate_elapsed_from_start(start_time_str: str) -> Optional[int]:
    """Fall back: compute elapsed seconds from StartTime to now."""
    if not start_time_str or start_time_str.strip() in ('', '1/1/0001 12:00:00 AM'):
        return None
    try:
        from dateutil import parser as dateparser
        start = dateparser.parse(start_time_str.strip())
        if start is None:
            return None
        return max(0, int((datetime.now() - start).total_seconds()))
    except Exception:
        return None


def _strip_path(name: str) -> str:
    """Extract base name from a JAMS path like '\\Folder\\SubFolder\\JobName'.

    JAMS job names often include folder paths.  Datalabs Setup_Name
    is typically just the base name.
    """
    if not name:
        return ''
    # Handle both forward and backslash paths
    base = name.replace('/', '\\').rsplit('\\', 1)[-1]
    return base.strip()


# ------------------------------------------------------------------
# Single-state query
# ------------------------------------------------------------------
def _query_state(server: str, state: str) -> List[dict]:
    """Query JAMS CLI for all entries in a given state.

    Selects Setup in addition to JobName because JAMS entries may
    carry the parent setup name under 'Setup'.  If that property
    doesn't exist on this JAMS version it will come back empty
    and we fall through to JobName-based matching.

    Returns a list of dicts with keys:
        JAMSEntry, JobName, Setup, CurrentState, StartTime,
        ElapsedSeconds, ElapsedSource
    """
    cmd = (
        f'Get-JAMSEntry -Server {server} -State {state} '
        f'| Select-Object JAMSEntry, JobName, Setup, CurrentState, '
        f'StartTime, ElapsedTime '
        f'| ConvertTo-Csv -NoTypeInformation'
    )
    rows = _run_powershell(cmd)
    results = []
    for row in rows:
        if not isinstance(row, dict):
            continue

        job_name = (row.get('JobName') or '').strip()
        # 'Setup' is the JAMS property for parent setup name.
        # May be empty if the property doesn't exist or entry has no setup.
        setup = (row.get('Setup') or '').strip()

        # Prefer JAMS server's native ElapsedTime (no clock-skew risk).
        # Fall back to local-clock calculation only for display purposes.
        elapsed_sec = parse_elapsed_time_to_seconds(row.get('ElapsedTime', ''))
        elapsed_source = 'jams_server'

        if elapsed_sec is None:
            elapsed_sec = calculate_elapsed_from_start(row.get('StartTime', ''))
            elapsed_source = 'local_clock'

        results.append({
            'JAMSEntry':      (row.get('JAMSEntry') or '').strip(),
            'JobName':        job_name,
            'JobNameBase':    _strip_path(job_name),
            'Setup':          setup,
            'SetupBase':      _strip_path(setup),
            'CurrentState':   state,
            'StartTime':      (row.get('StartTime') or '').strip(),
            'ElapsedSeconds': elapsed_sec,
            'ElapsedSource':  elapsed_source,
        })
    return results


# ------------------------------------------------------------------
# Public API
# ------------------------------------------------------------------
class JAMSCli:
    """Real-time JAMS access via PowerShell CLI."""

    def __init__(self, server: str = None, max_workers: int = None):
        self.server = server or cfg.JAMS_SERVER
        self.max_workers = max_workers or cfg.CLI_MAX_WORKERS

    # ----------------------------------------------------------
    # Fetch real-time status for ALL entries (bulk, parallel)
    # ----------------------------------------------------------
    def fetch_all_states(self, states: List[str] = None) -> List[dict]:
        """Query JAMS for entries across multiple states in parallel.

        Returns a flat list of entry dicts across all requested states.
        """
        states = states or cfg.CLI_STATES_TO_CHECK

        logger.info("CLI: Querying states %s on %s", states, self.server)
        all_entries = []

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = {
                pool.submit(_query_state, self.server, state): state
                for state in states
            }
            for future in as_completed(futures):
                state = futures[future]
                try:
                    entries = future.result()
                    logger.info("CLI: %s -> %d entries", state, len(entries))
                    all_entries.extend(entries)
                except Exception as e:
                    logger.error("CLI: %s query failed: %s", state, e)

        logger.info("CLI: Total %d entries fetched", len(all_entries))
        return all_entries

    # ----------------------------------------------------------
    # Validate a specific set of setup names
    # ----------------------------------------------------------
    def validate_setups(self, setup_names: List[str]) -> Dict[str, dict]:
        """Fetch real-time CLI data and return a lookup keyed by SetupName.

        Matching strategy (tries in order for each CLI entry):
          1. Exact match: CLI Setup property == Datalabs Setup_Name
          2. Exact match: CLI JobName == Datalabs Setup_Name
          3. Path-stripped: CLI JobName base == Datalabs Setup_Name
             (handles '\\Folder\\JobName' vs 'JobName')
          4. Contains: Datalabs Setup_Name appears inside CLI JobName
             (handles 'scMySetup' matching 'scMySetup_Step1')

        For each matching setup the returned dict contains the
        *worst-case* entry (highest priority state:
        Failed > Halted > Resource > Executing).

        Returns:
            { "SetupNameA": { "CurrentState": ..., ... }, ... }
        """
        if not setup_names:
            return {}

        # Build lookup: lowercase name -> canonical name
        lookup = {n.strip().lower(): n for n in setup_names}
        all_entries = self.fetch_all_states()

        # Priority: lower number = more severe
        state_priority = {
            'Failed': 0,
            'Halted': 1,
            'Resource': 2,
            'Executing': 3,
        }

        matched: Dict[str, dict] = {}

        for entry in all_entries:
            canonical = None

            # Strategy 1: exact match on Setup property
            setup_lower = entry['Setup'].lower()
            setup_base_lower = entry['SetupBase'].lower()
            if setup_lower and setup_lower in lookup:
                canonical = lookup[setup_lower]
            elif setup_base_lower and setup_base_lower in lookup:
                canonical = lookup[setup_base_lower]

            # Strategy 2: exact match on JobName
            if canonical is None:
                job_lower = entry['JobName'].lower()
                job_base_lower = entry['JobNameBase'].lower()
                if job_lower in lookup:
                    canonical = lookup[job_lower]
                elif job_base_lower in lookup:
                    canonical = lookup[job_base_lower]

            # Strategy 3: contains  -  Datalabs name inside CLI JobName
            if canonical is None:
                job_lower = entry['JobName'].lower()
                job_base_lower = entry['JobNameBase'].lower()
                for lk_name, lk_canonical in lookup.items():
                    if lk_name and (lk_name in job_lower
                                    or lk_name in job_base_lower):
                        canonical = lk_canonical
                        break

            if canonical is None:
                continue

            # Keep the most severe state per setup
            existing = matched.get(canonical)
            if existing is None:
                matched[canonical] = entry
            else:
                cur_pri = state_priority.get(entry['CurrentState'], 99)
                old_pri = state_priority.get(existing['CurrentState'], 99)
                if cur_pri < old_pri:
                    matched[canonical] = entry

        logger.info("CLI: Validated %d/%d setups", len(matched), len(setup_names))

        # Log unmatched with diagnostic sample of CLI names
        for name in setup_names:
            if name not in matched:
                # Show a sample of CLI entry names for debugging
                sample_jobs = sorted(set(
                    e['JobNameBase'] or e['JobName']
                    for e in all_entries
                ))[:15]
                sample_setups = sorted(set(
                    e['Setup'] for e in all_entries if e['Setup']
                ))[:10]

                logger.warning(
                    "CLI: No match for '%s'. "
                    "Sample CLI JobNames: %s. "
                    "Sample CLI Setups: %s",
                    name,
                    sample_jobs if sample_jobs else '(none)',
                    sample_setups if sample_setups else '(empty/unavailable)',
                )

        return matched

    # ----------------------------------------------------------
    # Fetch history for a single job (used for CLI-only avg calc)
    # ----------------------------------------------------------
    def fetch_history(self, job_name: str, days: int = 1,
                      limit: int = 10) -> List[dict]:
        """Fetch JAMS history for a specific job name."""
        cmd = (
            f'Get-JAMSHistory -Server {self.server} -Name "{job_name}" '
            f'-StartDate (Get-Date).AddDays(-{days}) -EndDate (Get-Date) '
            f'| Select-Object Entry, Name, StartTime, CompletionTime, '
            f'ElapsedTime, FinalStatus -First {limit} '
            f'| ConvertTo-Csv -NoTypeInformation'
        )
        rows = _run_powershell(cmd)
        results = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            elapsed = parse_elapsed_time_to_seconds(
                row.get('ElapsedTime', ''))
            results.append({
                'Entry':          row.get('Entry', ''),
                'Name':           (row.get('Name') or '').strip(),
                'StartTime':      row.get('StartTime', ''),
                'CompletionTime': row.get('CompletionTime', ''),
                'ElapsedSeconds': elapsed,
                'FinalStatus':    row.get('FinalStatus', ''),
            })
        return results
