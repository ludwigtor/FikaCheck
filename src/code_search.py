"""
Two ways to search a repository during a review.

SemanticIndex  asks the OpenAI vector store built by the indexer. Finds code
               by meaning. Needs an OpenAI key, whichever model does the review.
TextSearch     looks for exact text in the files as they are in the pull
               request. Needs nothing but the git host.
"""

import io
import json
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from loguru import logger

from src.diffs import matches_ignore_pattern

REGISTRY = Path("data/vector_stores.json")

INDEXABLE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".java", ".kt",
    ".kts", ".scala", ".go", ".rs", ".cpp", ".cc", ".hpp", ".c", ".h", ".cs", ".rb", ".php",
    ".swift", ".dart", ".ex", ".exs", ".tf", ".yaml", ".yml", ".json", ".toml", ".sql", ".sh",
    ".ps1", ".md", ".properties", ".xml", ".gradle", ".groovy", ".html", ".css", ".scss",
}
SKIP_DIRS = {
    "node_modules", ".terraform", "dist", "build", ".next", "__pycache__", ".git", "coverage",
    ".cache", "vendor", "target", "bin", "obj", ".venv", "venv",
}
MAX_FILE_BYTES = 200_000
MAX_TOTAL_BYTES = 200_000_000


def is_searchable(path: str, ignore: Iterable[str] = ()) -> bool:
    """
    Whether a file belongs in the index and in text search.

    Compares whole folder names: a substring match would drop files like
    src/cabinet.py ("bin").
    """
    return (
        Path(path).suffix.lower() in INDEXABLE_EXTENSIONS
        and not any(part in SKIP_DIRS for part in path.split("/")[:-1])
        and not matches_ignore_pattern(path, ignore)
    )


def read_archive(data: bytes, ignore: Iterable[str] = ()) -> Iterator[Tuple[str, bytes]]:
    """
    (path, content) for every searchable file in a repository ZIP.

    Files are read in memory and never written to disk, so names and links
    in the archive can't reach outside it.
    """
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            # Git hosts wrap everything in one top folder
            path = info.filename.partition("/")[2]
            is_link = (info.external_attr >> 16) & 0o170000 == 0o120000
            if info.is_dir() or is_link or not path or not is_searchable(path, ignore):
                continue
            if info.file_size > MAX_FILE_BYTES:
                continue
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                logger.warning("Repository is very large, only part of it is searched")
                return
            content = archive.read(info)
            if b"\0" not in content[:1024]:
                yield path, content


class SemanticIndex:
    """Reads the vector stores that src.indexer writes."""

    def __init__(self, client, registry: Path = REGISTRY):
        self.client = client
        self.registry = Path(registry)

    def store_for(self, slug: str) -> Optional[str]:
        try:
            return json.loads(self.registry.read_text(encoding="utf-8")).get(slug)
        except (OSError, ValueError):
            return None

    def search(self, store_id: str, query: str) -> List[Dict[str, Any]]:
        page = self.client.vector_stores.search(
            vector_store_id=store_id, query=query, max_num_results=6
        )
        return [
            {
                "path": (hit.attributes or {}).get("path") or hit.filename,
                "content": "".join(getattr(part, "text", "") or "" for part in hit.content)[:2000],
            }
            for hit in page.data
        ]


class TextSearch:
    """Exact text search in one revision, downloaded the first time it's needed."""

    MAX_HITS = 40

    def __init__(self, provider, slug: str, ref: str, ignore: Iterable[str] = ()):
        self.provider, self.slug, self.ref = provider, slug, ref
        self.ignore = list(ignore)
        self._files: Optional[Dict[str, List[str]]] = None

    def _load(self) -> Dict[str, List[str]]:
        if self._files is None:
            data = self.provider.download_archive(self.slug, self.ref)
            self._files = {} if data is None else {
                path: content.decode("utf-8", "replace").splitlines()
                for path, content in read_archive(data, self.ignore)
            }
        return self._files

    def search(self, text: str) -> Optional[Dict[str, Any]]:
        """Matching lines, or None if the repository could not be downloaded."""
        files = self._load()
        if not files:
            return None
        needle = text.lower()
        hits, total = [], 0
        for path, lines in files.items():
            for number, line in enumerate(lines, 1):
                if needle in line.lower():
                    total += 1
                    if len(hits) < self.MAX_HITS:
                        hits.append(f"{path}:{number}: {line.strip()[:200]}")
        return {"matches": hits, "total_matches": total, "files_searched": len(files)}
