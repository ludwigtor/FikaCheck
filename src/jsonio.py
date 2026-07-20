"""
Atomic JSON file writing shared across modules.

Writes go to a temp file in the same directory followed by os.replace,
so concurrent readers (the reviewer and the control panel share data/
via bind mounts) never observe a torn or truncated file.

Deliberately NOT used for config.yaml: that file is bind-mounted into
the containers as a single file, and replacing its inode breaks the
mount (EBUSY) — config.yaml is truncate-written in place instead, and
its readers fall back to their cached copy on parse errors.
"""

import json
import os
import tempfile
from pathlib import Path


def atomic_write_json(path, data, indent: int = 2) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=indent)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
