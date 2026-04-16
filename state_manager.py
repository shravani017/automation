"""
State Manager for JAMS Watchdog (Unified)
Tracks notified setup+entry combos for deduplication and cooldown.

Persisted to JSON between runs.  Supports cooldown override:
re-alerts after N hours even for the same entry if still flagged.
"""

import json
import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


class StateManager:
    """Tracks notified setups with cooldown override support."""

    def __init__(self, state_file):
        self.state_file = Path(state_file)
        self.state = self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load(self):
        if self.state_file.exists():
            try:
                with open(self.state_file, 'r') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Error loading state file: {e}")
        return {"notified": {}}

    def _save(self):
        try:
            with open(self.state_file, 'w') as f:
                json.dump(self.state, f, indent=2, default=str)
        except Exception as e:
            logger.error(f"Error saving state file: {e}")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def should_notify(self, setup_key: str, cooldown_hours: float = 0):
        """Check whether a notification should be sent.

        Returns (should_send, reason):
          - True,  'new'       -  first time seeing this key
          - True,  'cooldown'  -  previously notified but cooldown expired
          - False, ''          -  still within cooldown, suppress
        """
        record = self.state.get("notified", {}).get(setup_key)
        if not record:
            return True, 'new'

        if cooldown_hours and cooldown_hours > 0:
            last_str = record.get('last_notified', '')
            if last_str:
                try:
                    last = datetime.fromisoformat(last_str)
                    hours_since = (datetime.now() - last).total_seconds() / 3600
                    if hours_since >= cooldown_hours:
                        return True, 'cooldown'
                except (ValueError, TypeError):
                    pass

        return False, ''

    def record_notification(self, setup_key: str):
        """Record that a notification was sent for this key."""
        self.state.setdefault("notified", {})[setup_key] = {
            'last_notified': datetime.now().isoformat(),
        }
        self._save()

    def cleanup_completed(self, active_keys: set):
        """Remove state entries for setups no longer active."""
        notified = self.state.get("notified", {})
        stale = [k for k in notified if k not in active_keys]
        for k in stale:
            del notified[k]
        if stale:
            self._save()
            logger.info(f"Cleaned up {len(stale)} completed setup(s) from state")
