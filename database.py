"""
Datalabs Database Module for JAMS Watchdog (Unified)
Handles Teradata queries to discover candidate jobs.

This module is the DISCOVERY layer  -  it finds jobs that *might* need
attention based on Datalabs data (refreshed every ~10 min).  The CLI
module then validates them in real time.

Three discovery queries:
  1. Running setups with elapsed time (excludes setups containing failed jobs)
  2. Bulk history for computing setup-level averages
  3. UAT-failed setups blocking PROD
"""

import logging
import re
from datetime import datetime

import teradatasql

import config as cfg

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def _to_naive_datetime(val):
    """Convert a datetime value to a naive (no timezone) datetime."""
    if val is None:
        return None
    if hasattr(val, 'replace') and hasattr(val, 'year'):
        return val.replace(tzinfo=None)
    s = str(val).strip()
    s = re.sub(r'[+-]\d{2}:\d{2}$', '', s)
    s = re.sub(r'[+-]\d{4}$', '', s)
    return datetime.fromisoformat(s.strip())


def _env_placeholders(env_list):
    """Return SQL IN-clause placeholders and flat param list."""
    return ','.join(['?' for _ in env_list]), list(env_list)


# ------------------------------------------------------------------
# Main class
# ------------------------------------------------------------------
class JAMSDatabase:
    """Datalabs (Teradata) access layer for JAMS monitoring."""

    def __init__(self, db_config):
        self.config = db_config
        self.connection = None

    def connect(self):
        """Establish Teradata connection."""
        try:
            conn_params = {
                'host': self.config['host'],
                'user': self.config['username'],
                'password': self.config['password'],
                'logmech': self.config.get('logmech', 'TD2'),
            }
            logger.info(f"Connecting to Teradata: {self.config['host']} "
                        f"as {self.config['username']}")
            self.connection = teradatasql.connect(**conn_params)
            logger.info("Teradata connection established")
            return True
        except Exception as e:
            logger.error(f"Teradata connection failed: {e}")
            return False

    def disconnect(self):
        """Close database connection."""
        if self.connection:
            try:
                self.connection.close()
            except Exception:
                pass
            logger.info("Database connection closed")

    # ------------------------------------------------------------------
    # Query 1  -  Currently running setups (candidates for long-running)
    # ------------------------------------------------------------------
    def get_running_setups(self):
        """Get currently running setups grouped at setup level.

        Filters:
          - Only setups with at least one Running job
          - Exclude setups with ANY Failed job
          - Only incomplete jobs (CompletionTime IS NULL)
        """
        curjobs = cfg.CURRENT_JOBS_VIEW
        env_list = cfg.ENVIRONMENT_FILTER
        status = cfg.JOB_STATUS_FILTER
        env_ph, env_p = _env_placeholders(env_list)

        query = f"""
        SELECT
            Setup_Name,
            MIN(JAMSEntry)       AS JAMSEntry,
            MIN(StartTime)       AS SetupStartTime,
            COUNT(*)             AS TotalJobs,
            CURRENT_TIMESTAMP    AS DbNow
        FROM {curjobs}
        WHERE Environment IN ({env_ph})
          AND CompletionTime IS NULL
          AND StartTime IS NOT NULL
          AND Setup_Name IS NOT NULL
          AND Setup_Name <> ''
          AND Setup_Name IN (
              SELECT DISTINCT Setup_Name FROM {curjobs}
              WHERE JobStatus = ? AND Environment IN ({env_ph})
                AND CompletionTime IS NULL
          )
          AND Setup_Name NOT IN (
              SELECT DISTINCT Setup_Name FROM {curjobs}
              WHERE JobStatus = 'Failed' AND Environment IN ({env_ph})
          )
        GROUP BY Setup_Name
        ORDER BY SetupStartTime
        """
        params = env_p + [status] + env_p + env_p

        try:
            cur = self.connection.cursor()
            cur.execute(query, tuple(params))
            results = []
            for row in cur.fetchall():
                elapsed = 0
                if row[2] and row[4]:
                    try:
                        st = _to_naive_datetime(row[2])
                        dn = _to_naive_datetime(row[4])
                        if st and dn:
                            elapsed = max(0, int((dn - st).total_seconds()))
                    except Exception as e:
                        logger.debug(f"Elapsed calc failed for {row[0]}: {e}")
                        continue
                results.append({
                    'SetupName':      row[0],
                    'JAMSEntry':      row[1],
                    'StartTime':      row[2],
                    'ElapsedSeconds': elapsed,
                    'JobCount':       row[3],
                })
            cur.close()
            logger.info(f"Datalabs: {len(results)} running setup(s) discovered")
            return results
        except Exception as e:
            logger.error(f"Error fetching running setups: {e}")
            return []

    # ------------------------------------------------------------------
    # Query 2  -  Bulk history for setup-level averages
    # ------------------------------------------------------------------
    def get_bulk_setup_history(self, setup_names, days=10):
        """Get historical setup completion times in one bulk query."""
        if not setup_names:
            return {}

        history_view = cfg.HISTORY_VIEW
        ph = ','.join(['?' for _ in setup_names])

        query = f"""
        SELECT
            Setup_Name,
            MIN(StartTime)       AS RunStart,
            MAX(CompletionTime)  AS RunEnd
        FROM {history_view}
        WHERE Setup_Name IN ({ph})
          AND StartTime >= CURRENT_DATE - INTERVAL '{days}' DAY
          AND CompletionTime IS NOT NULL
        GROUP BY Setup_Name, CAST(StartTime AS DATE)
        ORDER BY Setup_Name, RunStart DESC
        """

        try:
            cur = self.connection.cursor()
            cur.execute(query, tuple(setup_names))
            results = {}
            for row in cur.fetchall():
                elapsed = 0
                if row[1] and row[2]:
                    try:
                        st = _to_naive_datetime(row[1])
                        en = _to_naive_datetime(row[2])
                        if st and en:
                            elapsed = max(0, int((en - st).total_seconds()))
                    except Exception:
                        continue
                if elapsed > 0:
                    results.setdefault(row[0], []).append(elapsed)
            cur.close()
            logger.info(f"History: data for {len(results)}/{len(setup_names)} setup(s)")
            return results
        except Exception as e:
            logger.error(f"Bulk history query failed: {e}")
            return {}

    # ------------------------------------------------------------------
    # Query 3  -  UAT-failed setups blocking PROD
    # ------------------------------------------------------------------
    def get_uat_failed_setups(self):
        """Find PROD setups waiting for resources where same setup failed in UAT."""
        curjobs = cfg.CURRENT_JOBS_VIEW
        env_list = cfg.ENVIRONMENT_FILTER
        uat_env = cfg.UAT_ENVIRONMENT
        prod_status = cfg.PROD_WAITING_STATUS
        uat_status = cfg.UAT_FAILED_STATUS
        env_ph, env_p = _env_placeholders(env_list)

        query = f"""
        SELECT
            prod.Setup_Name,
            MIN(prod.JAMSEntry)  AS Prod_JAMSEntry,
            MIN(prod.JobStatus)  AS Prod_Status,
            MIN(prod.StartTime)  AS Prod_StartTime
        FROM {curjobs} prod
        INNER JOIN {curjobs} uat
            ON prod.Setup_Name = uat.Setup_Name
        WHERE prod.Environment IN ({env_ph})
          AND prod.JobStatus = ?
          AND uat.Environment = ?
          AND uat.JobStatus = ?
        GROUP BY prod.Setup_Name
        """
        params = env_p + [prod_status, uat_env, uat_status]

        try:
            cur = self.connection.cursor()
            cur.execute(query, tuple(params))
            results = []
            for row in cur.fetchall():
                results.append({
                    'SetupName':     row[0],
                    'ProdJAMSEntry': row[1],
                    'ProdStatus':    row[2],
                    'ProdStartTime': row[3],
                })
            cur.close()
            logger.info(f"Datalabs: {len(results)} UAT-blocked setup(s) discovered")
            return results
        except Exception as e:
            logger.error(f"Error fetching UAT failed setups: {e}")
            return []

    # ------------------------------------------------------------------
    # Utility  -  running job count
    # ------------------------------------------------------------------
    def get_running_job_count(self):
        """Total count of truly running jobs (for logging)."""
        curjobs = cfg.CURRENT_JOBS_VIEW
        env_list = cfg.ENVIRONMENT_FILTER
        status = cfg.JOB_STATUS_FILTER
        env_ph, env_p = _env_placeholders(env_list)

        query = f"""
        SELECT COUNT(*) FROM {curjobs}
        WHERE JobStatus = ? AND Environment IN ({env_ph})
          AND CompletionTime IS NULL
        """
        params = [status] + env_p

        try:
            cur = self.connection.cursor()
            cur.execute(query, tuple(params))
            count = cur.fetchone()[0]
            cur.close()
            return count
        except Exception as e:
            logger.error(f"Error fetching running job count: {e}")
            return 0
