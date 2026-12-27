"""The tools the model can use during a review, all read-only."""

import json
from typing import Any, Callable, Dict, List, Optional

from loguru import logger

from src.code_search import SemanticIndex, TextSearch
from src.llm.base import ToolCall, ToolResult

MAX_LINES = 500
MAX_CHARS = 24_000


def _tool(name: str, description: str, **parameters: Dict[str, str]) -> Dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": parameters,
            "required": list(parameters),
            "additionalProperties": False,
        },
    }


READ_FILE = _tool(
    "read_file",
    "Read a file as it is in this pull request, with line numbers. Long files come in parts.",
    path={"type": "string", "description": "Path from the repository root, e.g. src/app/users.py"},
    start_line={"type": "integer", "description": "First line to return. Use 1 for the beginning."},
)
LIST_DIRECTORY = _tool(
    "list_directory",
    "List the files and folders in a folder of the repository.",
    path={"type": "string", "description": "Path from the repository root, or an empty string for the root"},
)
SEARCH_TEXT = _tool(
    "search_text",
    "Find every line containing an exact piece of text, ignoring case, in the repository as it "
    "is in this pull request. Best for finding callers, definitions and uses of a name.",
    text={"type": "string", "description": "The text to look for, e.g. create_session("},
)
SEARCH_CODEBASE = _tool(
    "search_codebase",
    "Find code by meaning. Searches an index of the main branch, so recent changes may be missing. "
    "Best when you don't know what something is called.",
    query={"type": "string", "description": "What the code does, e.g. where user sessions are validated"},
)


def clean_repo_path(path: str) -> Optional[str]:
    """
    A path that stays inside the repository, or None.

    Paths come from the model, which reads text written by whoever opened
    the pull request. "../" in one could otherwise reach another repository
    through the git host's API.
    """
    parts = [p for p in path.strip().replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or any(ord(c) < 32 for c in path):
        return None
    return "/".join(parts)


class RepoTools:
    def __init__(
        self,
        provider,
        slug: str,
        ref: str,
        index: Optional[SemanticIndex] = None,
        ignore: Optional[List[str]] = None,
    ):
        self.provider, self.slug, self.ref = provider, slug, ref
        self.text_search = TextSearch(provider, slug, ref, ignore or [])
        self.index = index
        self.store_id = index.store_for(slug) if index else None
        self.calls = 0
        self._seen: Dict[str, int] = {}
        self._handlers: Dict[str, Callable[..., Any]] = {
            "read_file": self._read_file,
            "list_directory": self._list_directory,
            "search_text": self._search_text,
        }
        self.definitions = [SEARCH_TEXT, READ_FILE, LIST_DIRECTORY]
        if self.store_id:
            self._handlers["search_codebase"] = self._search_codebase
            self.definitions = [SEARCH_CODEBASE, *self.definitions]

    @property
    def names(self) -> List[str]:
        return [tool["name"] for tool in self.definitions]

    def run(self, call: ToolCall) -> ToolResult:
        self.calls += 1
        logger.info(f"Lookup {self.calls}: {call.name} {json.dumps(call.arguments)[:120]}")

        def error(message: str) -> ToolResult:
            return ToolResult(call.id, json.dumps({"error": message}), is_error=True)

        if call.invalid:
            return error(f"The arguments could not be read ({call.invalid}). Send them again.")
        handler = self._handlers.get(call.name)
        if handler is None:
            return error(f"There is no tool called {call.name}. Available: {', '.join(self.names)}")
        definition = next(tool for tool in self.definitions if tool["name"] == call.name)
        arguments = {}
        for name, spec in definition["parameters"]["properties"].items():
            value = call.arguments.get(name, 1 if spec["type"] == "integer" else None)
            expected = int if spec["type"] == "integer" else str
            if not isinstance(value, expected):
                return error(f"{name} is missing or not a {spec['type']}")
            arguments[name] = value

        # The conversation is resent on every step, so don't repeat content in it
        key = f"{call.name}:{json.dumps(arguments, sort_keys=True)}"
        if key in self._seen:
            return ToolResult(call.id, json.dumps({
                "note": f"Same lookup as number {self._seen[key]} in this review. See that result."
            }))
        try:
            result = handler(**arguments)
        except Exception as e:
            logger.warning(f"{call.name} failed: {e}")
            return error(f"{call.name} is not working right now")
        if "error" in result:
            return error(result["error"])
        self._seen[key] = self.calls
        return ToolResult(call.id, json.dumps(result, ensure_ascii=False))

    # ------------------------------------------------------------------

    def _read_file(self, path: str, start_line: int) -> Dict[str, Any]:
        clean = clean_repo_path(path)
        if not clean:
            return {"error": "Give a path inside the repository"}
        content = self.provider.get_file_content(self.slug, clean, self.ref)
        if content is None:
            return {"error": f"File not found: {clean}"}
        lines = content.splitlines()
        first = max(1, start_line)
        shown, size = [], 0
        for number, line in enumerate(lines[first - 1:first - 1 + MAX_LINES], first):
            text = f"{number:>5} {line[:1000]}"
            size += len(text) + 1
            if size > MAX_CHARS and shown:
                break
            shown.append(text)
        result = {"path": clean, "total_lines": len(lines), "content": "\n".join(shown)}
        following = first + len(shown)
        if following <= len(lines):
            result["continues_at_line"] = following
        return result

    def _list_directory(self, path: str) -> Dict[str, Any]:
        clean = clean_repo_path(path)
        if clean is None:
            return {"error": "Give a path inside the repository"}
        entries = self.provider.list_directory(self.slug, clean, self.ref)
        if entries is None:
            return {"error": f"Folder not found: {clean or '/'}"}
        return {
            "path": clean,
            "entries": [e["path"] + ("/" if e["type"] == "commit_directory" else "") for e in entries],
        }

    def _search_text(self, text: str) -> Dict[str, Any]:
        if len(text.strip()) < 2:
            return {"error": "Search for at least two characters"}
        result = self.text_search.search(text.strip())
        return result or {"error": "Text search is not available for this repository, use read_file"}

    def _search_codebase(self, query: str) -> Dict[str, Any]:
        if not query.strip():
            return {"error": "The query is empty"}
        return {"results": self.index.search(self.store_id, query)}
