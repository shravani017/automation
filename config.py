"""
Configuration Module for JAMS Watchdog (Unified)
Combines Datalabs (batch discovery) + CLI (real-time validation).
"""

from pathlib import Path

# ============================================
# DATALABS DATABASE CONFIGURATION
# ============================================
DB_CONFIG = {
    'host': 'tdprd.td.teradata.com',
    'database': 'ADLTRD_JAMS',
    'username': '',
    'password': '',
    'logmech': 'LDAP',
}

CURRENT_JOBS_VIEW = 'ADLTRD_JAMS.curjobs_vw'
HISTORY_VIEW = 'ADLTRD_JAMS.History_vw'

# ============================================
# JAMS CLI CONFIGURATION
# ============================================
JAMS_SERVER = 'SUSHDC8556.td.teradata.com'
CLI_TIMEOUT_SECONDS = 300          # Max wait per PowerShell command
CLI_MAX_WORKERS = 5                # Parallel CLI calls

# ============================================
# TEAMS NOTIFICATION CONFIGURATION
# ============================================
TEAMS_WEBHOOK_URL = (
    "https://default9151cbaafc6b4f4889bb8c4a719821.38.environment.api.powerplatform.com:443/"
    "powerautomate/automations/direct/workflows/7e26705ec6e04ebdabadd991bdc3ead6/"
    "triggers/manual/paths/invoke?api-version=1&sp=%2Ftriggers%2Fmanual%2Frun&sv=1.0"
    "&sig=iNp1r2JGoSYujGLlj5RAFJv8U_8vC95Bvn8MsLJ9ryw"
)

NOTIFICATION_EMAILS = [
    "Shravani.Ghadge@teradata.com",
    "Sahil.Paranjape@Teradata.com",
]

TEAMS_NOTIFICATIONS_ENABLED = True

# ============================================
# ENVIRONMENT FILTERING (Datalabs layer)
# ============================================
ENVIRONMENT_FILTER = ['Trncnd - Prod', 'IDW - PROD', 'EntInt - Prod']
JOB_STATUS_FILTER = 'Running'

# ============================================
# LONG-RUNNING MONITORING
# ============================================
THRESHOLD_BUFFER_MINUTES = 45      # Alert when elapsed > avg + this
HISTORY_DAYS = 10
MIN_HISTORY_RECORDS = 3

# ============================================
# COOLDOWN / DEDUPLICATION
# ============================================
COOLDOWN_OVERRIDE_HOURS = 6        # Re-alert after N hours if still running

# ============================================
# UAT FAILED DETECTION
# ============================================
UAT_DETECTION_ENABLED = True
UAT_ENVIRONMENT = 'Trncnd - Uat'
PROD_WAITING_STATUS = 'Waiting for Resources'
UAT_FAILED_STATUS = 'Failed'

# ============================================
# CLI VALIDATION SETTINGS
# ============================================
# When True, candidate jobs discovered by Datalabs are revalidated
# via JAMS CLI before sending notifications.
CLI_VALIDATION_ENABLED = True

# States the CLI checks for real-time validation
CLI_STATES_TO_CHECK = ['Executing', 'Halted', 'Resource', 'Failed']

# ============================================
# FILE PATHS
# ============================================
BASE_DIR = Path(__file__).parent
STATE_FILE = BASE_DIR / "jams_watchdog_state.json"
LOG_FILE = BASE_DIR / "jams_watchdog.log"

# ============================================
# LOGGING
# ============================================
LOG_LEVEL = "INFO"
LOG_FORMAT = '%(asctime)s [%(levelname)s] %(message)s'
