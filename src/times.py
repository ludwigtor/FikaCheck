"""
Times are saved with their time zone. The containers run on UTC, and without
it the control panel would take them for the reader's own time.
"""

from datetime import datetime
from typing import Optional


def now_text() -> str:
    return datetime.now().astimezone().isoformat()


def parse_time(text: Optional[str]) -> Optional[datetime]:
    """Earlier versions saved no time zone. Those times were this machine's own."""
    try:
        return datetime.fromisoformat(text).astimezone()
    except (TypeError, ValueError, OSError, OverflowError):
        return None
