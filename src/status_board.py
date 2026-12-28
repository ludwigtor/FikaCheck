"""
Current problems, written by the reviewer and shown in the control panel.

A problem stays up until whatever raised it works again. This is how a
retired model or an expired token becomes visible without reading logs.
"""

import json
from pathlib import Path
from typing import Any, Dict, Iterable

from loguru import logger

from src.jsonio import atomic_write_json
from src.times import now_text

STATUS_FILE = Path("data/status.json")


class StatusBoard:
    def __init__(self, path=STATUS_FILE, read_only: bool = False):
        self.path = Path(path)
        self.read_only = read_only
        self.problems: Dict[str, Dict[str, str]] = {}
        self.last_poll_at = None

    def report(self, key: str, message: str) -> None:
        current = self.problems.get(key)
        if current and current["message"] == message:
            return
        logger.error(message)
        self.problems[key] = {"message": message, "since": now_text()}
        self._save()

    def clear(self, key: str) -> None:
        if self.problems.pop(key, None):
            logger.info(f"Working again: {key}")
            self._save()

    def keep_only(self, prefix: str, keys: Iterable[str]) -> None:
        """Clear the problems starting with prefix, except these."""
        keep = set(keys)
        for key in [k for k in self.problems if k.startswith(prefix) and k not in keep]:
            self.clear(key)

    def polled(self) -> None:
        self.last_poll_at = now_text()
        self._save()

    def _save(self) -> None:
        if self.read_only:
            return
        try:
            atomic_write_json(self.path, {
                "last_poll_at": self.last_poll_at,
                "problems": [{"key": k, **v} for k, v in self.problems.items()],
            })
        except OSError as e:
            logger.warning(f"Could not write {self.path}: {e}")


def read_status(path=STATUS_FILE) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return {"last_poll_at": data.get("last_poll_at"), "problems": data.get("problems") or []}
    except (OSError, ValueError, AttributeError):
        return {"last_poll_at": None, "problems": []}
