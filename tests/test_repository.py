"""Guards the public repository itself."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
KEY_LIKE = re.compile(
    r"sk-(?:proj|ant|svcacct)-[\w-]{20,}|gh[pousr]_\w{30,}|github_pat_\w{30,}|glpat-[\w-]{20,}"
    r"|ATATT[\w-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY"
)


def published():
    """What git tracks or would add. Everything ignored is left out."""
    run = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True, text=True,
    )
    if run.returncode != 0:
        pytest.skip("not a git checkout")
    return [ROOT / name for name in run.stdout.splitlines() if (ROOT / name).is_file()]


def test_private_files_are_never_published():
    names = [p.relative_to(ROOT).as_posix() for p in published()]
    private = [
        n for n in names
        if Path(n).name in (".env", "config.yaml") or n.endswith(".local.md")
        or n.split("/")[0] in ("data", "logs", "metrics")
    ]
    assert private == []


def test_no_file_contains_something_that_looks_like_a_key():
    found = [
        p.name for p in published()
        if p.suffix not in (".png", ".ico") and KEY_LIKE.search(p.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert found == []


def test_every_setting_in_the_example_config_is_used():
    import yaml

    from src.config import DEFAULTS

    example = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    for section, settings in example.items():
        assert section in DEFAULTS
        if section not in ("git", "tickets", "repositories"):
            assert set(settings) <= set(DEFAULTS[section])


def test_both_images_pin_the_same_versions():
    def pins(name):
        lines = (ROOT / name).read_text().splitlines()
        return dict(line.split("==") for line in lines if "==" in line)

    reviewer, panel = pins("requirements.txt"), pins("control_panel/requirements.txt")
    assert {n: v for n, v in reviewer.items() if n in panel} == {n: v for n, v in panel.items() if n in reviewer}
