"""
Reading and rendering unified diffs.

The parser counts the lines each hunk announces, so file content that looks
like a diff header (a patch file under review, for example) can't confuse it.
"""

import fnmatch
import os
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")

#: Written by a provider in place of a diff the git host refused to include
OMITTED_MARKER = "# diff omitted by git host"

_CODE = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".java", ".kt", ".kts",
    ".scala", ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".m",
    ".sh", ".ps1", ".sql", ".tf", ".ex", ".exs", ".erl", ".dart", ".lua", ".pl", ".r", ".groovy",
}
_DOCS = {".md", ".mdx", ".rst", ".txt", ".adoc"}


@dataclass
class Hunk:
    old_start: int
    new_start: int
    heading: str = ""
    lines: List[str] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str
    old_path: str
    hunks: List[Hunk] = field(default_factory=list)
    text: str = ""
    deleted: bool = False
    omitted: bool = False
    added: int = 0
    removed: int = 0

    def __post_init__(self):
        self._line_map: Optional[Dict[int, Optional[int]]] = None

    @property
    def line_map(self) -> Dict[int, Optional[int]]:
        """
        New line number -> old line number for every line visible on the new
        side. Added lines map to None.
        """
        if self._line_map is None:
            self._line_map = {}
            for hunk in self.hunks:
                old, new = hunk.old_start, hunk.new_start
                for line in hunk.lines:
                    if line.startswith("+"):
                        self._line_map[new] = None
                        new += 1
                    elif line.startswith("-"):
                        old += 1
                    elif not line.startswith("\\"):
                        self._line_map[new] = old
                        old, new = old + 1, new + 1
        return self._line_map


def parse_diff(text: str) -> List[FileDiff]:
    files: List[FileDiff] = []
    current: Optional[FileDiff] = None
    raw: List[str] = []
    hunk: Optional[Hunk] = None
    old_left = new_left = 0

    def finish():
        if current is not None:
            current.text = "\n".join(raw) + "\n"
            files.append(current)

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if hunk is not None and (old_left > 0 or new_left > 0):
            raw.append(line)
            hunk.lines.append(line)
            if line.startswith("+"):
                new_left -= 1
                current.added += 1
            elif line.startswith("-"):
                old_left -= 1
                current.removed += 1
            elif not line.startswith("\\"):
                old_left -= 1
                new_left -= 1
            continue

        if line.startswith("diff --git "):
            finish()
            old, new = _paths_from_header(line)
            current, raw, hunk = FileDiff(path=new, old_path=old), [line], None
            continue
        if current is None:
            continue

        raw.append(line)
        match = HUNK_HEADER.match(line)
        if match:
            old_left = int(match[2]) if match[2] is not None else 1
            new_left = int(match[4]) if match[4] is not None else 1
            hunk = Hunk(int(match[1]), int(match[3]), match[5].strip())
            current.hunks.append(hunk)
        elif line.startswith("\\") and hunk is not None:
            hunk.lines.append(line)
        elif line.startswith("--- ") and not current.hunks:
            path = _clean_path(line[4:])
            if path:
                current.old_path = path
        elif line.startswith("+++ ") and not current.hunks:
            path = _clean_path(line[4:])
            if path:
                current.path = path
            else:
                current.deleted, current.path = True, current.old_path
        elif line.startswith("rename from "):
            current.old_path = _unquote(line[len("rename from "):])
        elif line.startswith("rename to "):
            current.path = _unquote(line[len("rename to "):])
        elif line.startswith("deleted file mode"):
            current.deleted = True
        elif line == OMITTED_MARKER:
            current.omitted = True
    finish()
    return files


def _paths_from_header(line: str) -> Tuple[str, str]:
    """Paths from `diff --git a/x b/y`, including names with spaces."""
    rest = line[len("diff --git "):]
    if rest.startswith('"'):
        parts = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', rest)
        if len(parts) == 2:
            return _strip_prefix(_unquote(parts[0])), _strip_prefix(_unquote(parts[1]))
    # The name is usually the same on both sides: "a/NAME b/NAME"
    middle = len(rest) // 2
    if rest[middle:middle + 1] == " " and _strip_prefix(rest[:middle]) == _strip_prefix(rest[middle + 1:]):
        return _strip_prefix(rest[:middle]), _strip_prefix(rest[middle + 1:])
    old, _, new = rest.partition(" b/")
    return _strip_prefix(old), new or _strip_prefix(old)


def _clean_path(value: str) -> str:
    value = _unquote(value.split("\t")[0].strip())
    return "" if value == "/dev/null" else _strip_prefix(value)


def _strip_prefix(path: str) -> str:
    return path[2:] if path.startswith(("a/", "b/")) else path


def _unquote(path: str) -> str:
    """Undo git's quoting of names with special or non-ASCII characters."""
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path
    raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8) & 0xFF]), path[1:-1].encode("utf-8"))
    raw = re.sub(rb'\\(["\\])', rb"\1", raw)
    return raw.decode("utf-8", "replace")


def build_file_diff(old: str, new: str, body: str, omitted: bool = False) -> str:
    """A git-style diff for one file, for hosts that only return the hunks."""
    header = f"diff --git a/{old} b/{new}\n--- a/{old}\n+++ b/{new}\n"
    if omitted:
        return f"{header}{OMITTED_MARKER}\n"
    if body and not body.endswith("\n"):
        body += "\n"
    return header + body


def matches_ignore_pattern(path: str, patterns: Iterable[str]) -> bool:
    """
    Match a repo-relative path against the review.ignore_files patterns.

    - "dir/*"    matches the directory at the root or nested (web/dist/…)
    - "a/b.txt"  and other patterns with "/" glob-match the full path
    - "*.lock"   and other bare patterns glob-match the file name
    """
    name = os.path.basename(path)
    for pattern in patterns:
        if pattern.endswith("/*"):
            if f"/{pattern[:-1]}" in f"/{path}":
                return True
        elif "/" in pattern:
            if fnmatch.fnmatch(path, pattern):
                return True
        elif fnmatch.fnmatch(name, pattern):
            return True
    return False


def render(diff: FileDiff) -> str:
    """
    A diff the model can cite from: every line that exists after the change
    carries its line number, so nobody has to count from the hunk header.
    """
    title = f"### {diff.path}"
    if diff.deleted:
        title += " (deleted)"
    elif diff.old_path != diff.path:
        title += f" (renamed from {diff.old_path})"
    out = [title]
    if not diff.hunks:
        out.append("(no text changes shown: binary file, rename or mode change)")
    for hunk in diff.hunks:
        out.append(f"@@ {hunk.heading}".rstrip())
        new = hunk.new_start
        for line in hunk.lines:
            if line.startswith("\\"):
                continue
            if line.startswith("-"):
                out.append(f"      -{line[1:]}")
            else:
                sign = "+" if line.startswith("+") else " "
                out.append(f"{new:>5} {sign}{line[1:]}")
                new += 1
    return "\n".join(out) + "\n"


def estimate_tokens(text: str) -> int:
    """
    Rough token count, on the high side for code. Used to decide what fits;
    billing always uses the vendor's own numbers.
    """
    return len(text) // 3 + 1


def _priority(path: str) -> int:
    ext = os.path.splitext(path)[1].lower()
    if ext in _DOCS:
        return 3
    if ext not in _CODE:
        return 2
    segments = path.lower().split("/")
    is_test = any(s in ("test", "tests", "__tests__", "spec") for s in segments[:-1]) or re.search(
        r"(^test_|_test\.|\.test\.|\.spec\.)", segments[-1]
    )
    return 1 if is_test else 0


@dataclass
class Selection:
    files: List[FileDiff]
    left_out: List[Tuple[str, str]]  # (path, reason)


def select_files(files: List[FileDiff], max_tokens: int, max_file_tokens: int) -> Selection:
    """
    Choose what to review when everything doesn't fit: source code first,
    then tests, then configuration and data, then documentation. Every file
    that is left out is named, so nobody believes it was reviewed.
    """
    chosen, left_out, used = [], [], 0
    for diff in sorted(files, key=lambda f: _priority(f.path)):
        if diff.omitted:
            left_out.append((diff.path, "the git host did not return its diff"))
            continue
        size = estimate_tokens(render(diff))
        if size > max_file_tokens:
            left_out.append((diff.path, "the change to this file is too large"))
        elif used + size > max_tokens:
            left_out.append((diff.path, "the pull request is too large"))
        else:
            chosen.append(diff)
            used += size
    order = {id(f): i for i, f in enumerate(files)}
    chosen.sort(key=lambda f: order[id(f)])
    return Selection(chosen, left_out)
