"""
Utility Functions for JAMS Watchdog (Unified)
"""

import logging
from typing import List, Optional

logger = logging.getLogger(__name__)


def format_seconds_to_hhmm(seconds) -> str:
    """Convert seconds to HH:MM.

    Examples: 5400 -> '01:30', 300 -> '00:05'
    """
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "N/A"
    if total < 0:
        return "N/A"
    h, m = divmod(total // 60, 60)
    return f"{h:02d}:{m:02d}"


def calculate_average_runtime(history: List[int],
                              min_records: int = 3) -> Optional[float]:
    """Average runtime in seconds from a list of elapsed-second values.

    Returns None if fewer than *min_records* valid entries exist.
    """
    if not history or len(history) < min_records:
        return None
    valid = [s for s in history if s and s > 0]
    if len(valid) < min_records:
        return None
    return sum(valid) / len(valid)
