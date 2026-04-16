"""
Notifications Module for JAMS Watchdog (Unified)
Sends a SINGLE consolidated Microsoft Teams card containing:
  - Long-running setups
  - UAT-blocked setups
  - Any other alert categories (Halted, Failed detected via CLI)

Each section is colour-coded by severity.
"""

import json
import logging
from datetime import datetime

import requests

logger = logging.getLogger(__name__)


def _post_to_teams(webhook_url: str, message: dict) -> bool:
    """Post a MessageCard to Teams.  Returns True on success."""
    try:
        resp = requests.post(
            webhook_url,
            json=message,
            headers={'Content-Type': 'application/json'},
            timeout=15,
        )
        if resp.status_code in (200, 202):
            return True
        logger.error(f"Teams HTTP {resp.status_code}: {resp.text[:200]}")
        return False
    except requests.exceptions.Timeout:
        logger.error("Teams notification timed out")
        return False
    except Exception as e:
        logger.error(f"Teams notification error: {e}")
        return False


# ------------------------------------------------------------------
# Consolidated card
# ------------------------------------------------------------------
def send_consolidated_summary(long_running_alerts: list,
                              uat_alerts: list,
                              webhook_url: str,
                              recipient_emails: list) -> bool:
    """Send a single Teams card covering all alert categories.

    Parameters:
        long_running_alerts: list of dicts with keys:
            setup_name, elapsed_time, avg_time, jams_entry,
            cli_state (optional), reason
        uat_alerts: list of dicts with keys:
            setup_name, prod_entry, prod_status
        webhook_url: Teams webhook URL
        recipient_emails: list of email addresses to mention

    Returns True if the card was posted successfully.
    """
    total = len(long_running_alerts) + len(uat_alerts)
    if total == 0:
        return False

    num_r = len(recipient_emails) if recipient_emails else 0
    recipient_text = (f"{num_r} recipient(s) notified"
                      if num_r else "Monitoring team notified")

    sections = []

    # --- Long-running section ---
    if long_running_alerts:
        sections.append({
            "activityTitle": f"Long-Running Setups ({len(long_running_alerts)})",
            "activitySubtitle": "Validated via real-time CLI",
            "facts": [],
        })
        for a in long_running_alerts:
            tag = " [RE-ALERT]" if a.get('reason') == 'cooldown' else ""
            cli_state = a.get('cli_state', '')
            state_note = f" (CLI: {cli_state})" if cli_state else ""
            section = {
                "activityTitle": f"{a['setup_name']}{tag}{state_note}",
                "facts": [
                    {"name": "Entry ID",     "value": str(a['jams_entry'])},
                    {"name": "Elapsed Time", "value": a['elapsed_time']},
                    {"name": "Average Time", "value": a.get('avg_time') or 'N/A'},
                    {"name": "Status",       "value": "EXCEEDED THRESHOLD"},
                ],
            }
            sections.append(section)

    # --- UAT-blocked section ---
    if uat_alerts:
        sections.append({
            "activityTitle": f"UAT-Blocked Setups ({len(uat_alerts)})",
            "activitySubtitle": "PROD waiting  -  same setup FAILED in UAT",
            "facts": [],
        })
        for a in uat_alerts:
            section = {
                "activityTitle": a['setup_name'],
                "facts": [
                    {"name": "PROD Status", "value": a.get('prod_status', 'Waiting')},
                    {"name": "UAT Status",  "value": "Failed"},
                    {"name": "Issue",       "value": "PROD blocked by UAT failure"},
                ],
            }
            sections.append(section)

    # --- Footer ---
    sections.append({
        "activityTitle": "Detection Info",
        "facts": [
            {"name": "Detected At",        "value": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            {"name": "Long-Running",        "value": str(len(long_running_alerts))},
            {"name": "UAT-Blocked",         "value": str(len(uat_alerts))},
            {"name": "Validation Method",   "value": "Datalabs + CLI real-time"},
        ],
    })

    # Theme: orange for mixed, red if only UAT
    if long_running_alerts and uat_alerts:
        color = "FFA500"
    elif uat_alerts:
        color = "DC143C"
    else:
        color = "FFA500"

    message = {
        "@type": "MessageCard",
        "@context": "https://schema.org/extensions",
        "summary": f"JAMS Watchdog: {total} alert(s)",
        "themeColor": color,
        "title": f"[JAMS WATCHDOG] {total} Setup(s) Require Attention",
        "text": recipient_text,
        "sections": sections,
        "potentialAction": [
            {
                "@type": "HttpPOST",
                "name": "Dismiss All",
                "target": webhook_url,
                "headers": [{"name": "Content-Type", "value": "application/json"}],
                "body": json.dumps({
                    "action": "dismiss_all",
                    "long_running": [a['setup_name'] for a in long_running_alerts],
                    "uat_blocked":  [a['setup_name'] for a in uat_alerts],
                    "dismissed_at": datetime.now().isoformat(),
                }),
            },
            {
                "@type": "HttpPOST",
                "name": "Remind in 1 Hour",
                "target": webhook_url,
                "headers": [{"name": "Content-Type", "value": "application/json"}],
                "body": json.dumps({
                    "action": "snooze_all",
                    "snooze_until": "1h",
                }),
            },
        ],
    }

    success = _post_to_teams(webhook_url, message)
    if success:
        logger.info(f"Consolidated Teams card sent - "
                    f"{len(long_running_alerts)} long-running, "
                    f"{len(uat_alerts)} UAT-blocked")
    return success
