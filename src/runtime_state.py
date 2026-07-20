"""
Shared runtime state (play/pause) between the reviewer and the control panel.

Both containers mount the same ./data directory, so a small JSON file is
the coordination mechanism. Default is paused: a fresh install should
never start posting comments before someone presses Start.
"""

import json
from datetime import datetime
from pathlib import Path

from src.jsonio import atomic_write_json

REVIEWER_STATE_FILE = Path("data/reviewer_state.json")


def is_paused() -> bool:
    """Read pause state. Default: paused if file missing or unreadable."""
    try:
        if REVIEWER_STATE_FILE.exists():
            with open(REVIEWER_STATE_FILE) as f:
                return json.load(f).get("paused", True)
    except Exception:
        pass
    return True


def set_paused(paused: bool) -> None:
    atomic_write_json(
        REVIEWER_STATE_FILE,
        {"paused": paused, "updated_at": datetime.now().isoformat()},
    )
