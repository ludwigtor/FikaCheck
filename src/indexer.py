"""
Keeps an OpenAI vector store per repository up to date, for semantic search.

The repository is downloaded as one archive, and only files that changed
since last time are uploaded. A small manifest per repository remembers what
is in the store. If the branch hasn't moved, nothing is downloaded at all.
"""

import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger

from src.code_search import REGISTRY, read_archive
from src.jsonio import atomic_write_json
from src.metrics import Metrics

UPLOAD_THREADS = 4
RETRY_AFTER_FAILURE_SECONDS = 6 * 3600


class IndexingStopped(Exception):
    """The reviewer was paused while indexing."""


class RepoIndexer:
    def __init__(
        self,
        client,
        metrics: Metrics,
        registry: Path = REGISTRY,
        manifests: Path = Path("data/index"),
        ignore: Optional[List[str]] = None,
        should_stop: Callable[[], bool] = lambda: False,
    ):
        self.client = client
        self.metrics = metrics
        self.registry = Path(registry)
        self.manifests = Path(manifests)
        self.ignore = ignore or []
        self.should_stop = should_stop

    # -- bookkeeping -------------------------------------------------------

    def stores(self) -> Dict[str, str]:
        """Repository slug -> vector store id."""
        try:
            return json.loads(self.registry.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def _manifest_path(self, slug: str) -> Path:
        # The digest keeps "a/b" and "a-b" apart
        digest = hashlib.sha256(slug.encode()).hexdigest()[:8]
        return self.manifests / f"{re.sub(r'[^A-Za-z0-9._-]+', '-', slug)}-{digest}.json"

    def _read_manifest(self, slug: str, store_id: str) -> Optional[Dict[str, Any]]:
        try:
            manifest = json.loads(self._manifest_path(slug).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return manifest if manifest.get("store_id") == store_id else None

    # -- indexing ----------------------------------------------------------

    def index_repo(self, slug: str, branch: str, provider, force: bool = False) -> str:
        """
        Bring the index in line with the branch and return the store id.
        Raises if it can't; the next run continues where this one stopped.
        """
        head = provider.get_branch_head(slug, branch)
        if not head:
            raise RuntimeError(f"branch '{branch}' could not be read. Check index_branch.")

        stores = self.stores()
        store_id = stores.get(slug)
        manifest = self._read_manifest(slug, store_id) if store_id else None
        if manifest and manifest.get("head") == head and not force:
            if manifest.get("leftover"):
                self._remove_leftover(store_id, manifest)
                atomic_write_json(self._manifest_path(slug), manifest)
            logger.debug(f"Index of {slug} is up to date")
            return store_id

        archive = provider.download_archive(slug, head)
        if archive is None:
            raise RuntimeError("the repository could not be downloaded")
        contents = dict(read_archive(archive, self.ignore))
        if not contents:
            raise RuntimeError("found no source files to index")

        leftover = (manifest or {}).get("leftover") or []
        if not store_id:
            store_id = self.client.vector_stores.create(name=f"fikacheck-{slug.replace('/', '-')}").id
            # Saved at once. If this waited until the end, a crash halfway
            # would leave a store nobody knows about, and the next attempt
            # would create another.
            stores[slug] = store_id
            atomic_write_json(self.registry, stores)
        elif manifest is None or force:
            # Unknown contents would leave stale duplicates behind
            logger.info(f"Rebuilding the index of {slug} from scratch")
            empty_store(self.client, store_id)
            manifest = None

        manifest = manifest or {"store_id": store_id, "files": {}, "leftover": leftover}
        manifest["head"] = None  # until everything below is done
        self._update(slug, branch, store_id, manifest, contents)
        manifest["head"] = head
        atomic_write_json(self._manifest_path(slug), manifest)
        return store_id

    def _update(self, slug: str, branch: str, store_id: str, manifest: dict, contents: Dict[str, bytes]) -> None:
        indexed = manifest["files"]
        hashes = {path: hashlib.sha256(content).hexdigest() for path, content in contents.items()}
        gone = [path for path in indexed if path not in hashes]
        changed = [path for path, digest in hashes.items() if indexed.get(path, {}).get("hash") != digest]
        logger.info(f"Indexing {slug}: {len(changed)} files to upload, {len(gone)} to remove")

        characters, failed = 0, []
        save = lambda: atomic_write_json(self._manifest_path(slug), manifest)  # noqa: E731
        try:
            self._remove_leftover(store_id, manifest)
            for path in gone:
                self._replace(store_id, manifest, path, None)

            with ThreadPoolExecutor(UPLOAD_THREADS) as pool:
                for start in range(0, len(changed), 50):
                    if self.should_stop():
                        raise IndexingStopped("paused")
                    batch = changed[start:start + 50]
                    uploads = pool.map(lambda p: self._upload(slug, store_id, p, contents[p]), batch)
                    for path, (file_id, error) in zip(batch, uploads, strict=True):
                        if error:
                            failed.append(f"{path}: {error}")
                            continue
                        self._replace(store_id, manifest, path, {"hash": hashes[path], "file_id": file_id})
                        characters += len(contents[path])
                    save()
        finally:
            save()
            if characters:
                self.metrics.record_indexing(slug, branch, len(changed) - len(failed), characters)
        if failed:
            raise RuntimeError(f"{len(failed)} files could not be uploaded, first: {failed[0]}")

    def _upload(self, slug: str, store_id: str, path: str, content: bytes) -> Tuple[Optional[str], Optional[str]]:
        """Returns (file id, error)."""
        header = f"// FILE: {path}\n\n".encode()
        file_id = None
        try:
            # Always .txt: vector stores are picky about extensions. The real
            # path is an attribute, so search results lead back to the file.
            file_id = self.client.files.create(
                file=(f"{Path(path).stem or 'file'}.txt", header + content, "text/plain"),
                purpose="assistants",
            ).id
            self.client.vector_stores.files.create(
                vector_store_id=store_id, file_id=file_id, attributes={"path": path[:512], "repo": slug[:512]}
            )
            return file_id, None
        except Exception as e:
            if file_id:
                self._delete_file(file_id)
            return None, str(e)

    def _replace(self, store_id: str, manifest: dict, path: str, entry: Optional[dict]) -> None:
        """Swap what the index has for a path. A file that won't go away is noted for next time."""
        old = manifest["files"].pop(path, None)
        if entry:
            manifest["files"][path] = entry
        if old and not self._remove(store_id, old["file_id"]):
            manifest.setdefault("leftover", []).append(old["file_id"])

    def _remove_leftover(self, store_id: str, manifest: dict) -> None:
        manifest["leftover"] = [i for i in manifest.get("leftover") or [] if not self._remove(store_id, i)]

    def _remove(self, store_id: str, file_id: str) -> bool:
        """Whether the file is gone, from the search and from the account's storage."""
        detached = _gone(lambda: self.client.vector_stores.files.delete(vector_store_id=store_id, file_id=file_id))
        return self._delete_file(file_id) and detached

    def _delete_file(self, file_id: str) -> bool:
        return _gone(lambda: self.client.files.delete(file_id))


def _gone(delete: Callable[[], Any]) -> bool:
    try:
        delete()
        return True
    except Exception as e:
        logger.debug(f"Could not remove an old file from the index: {e}")
        return getattr(e, "status_code", None) == 404  # already gone


def empty_store(client, store_id: str) -> int:
    """
    Delete every file in a store, and the uploaded files behind them: those
    keep counting against the account's storage otherwise.
    """
    deleted = 0
    while True:
        page = client.vector_stores.files.list(vector_store_id=store_id, limit=100)
        if not page.data:
            return deleted
        for item in page.data:
            client.vector_stores.files.delete(vector_store_id=store_id, file_id=item.id)
            try:
                client.files.delete(item.id)
            except Exception as e:
                logger.debug(f"Could not delete file {item.id}: {e}")
            deleted += 1


class IndexSchedule:
    """Decides when repositories are due, and indexes them one at a time in the background."""

    def __init__(self, index: Callable[[Dict[str, Any]], None], clock: Callable[[], float] = time.time):
        self.index = index
        self.clock = clock
        self.next_run: Dict[str, float] = {}
        self._worker: Optional[threading.Thread] = None

    def tick(self, repos: List[Dict[str, Any]], refresh_hours: float) -> bool:
        """Called on every poll, so nothing happens while the reviewer is paused."""
        if self._worker and self._worker.is_alive():
            return False
        now = self.clock()
        due = [r for r in repos if now >= self.next_run.get(r["slug"], 0)]
        if not due:
            return False
        self._worker = threading.Thread(
            target=self._run, args=(due, refresh_hours), daemon=True, name="indexer"
        )
        self._worker.start()
        return True

    def _run(self, repos: List[Dict[str, Any]], refresh_hours: float) -> None:
        for repo in repos:
            slug = repo["slug"]
            try:
                self.index(repo)
                self.next_run[slug] = self.clock() + refresh_hours * 3600
            except IndexingStopped:
                logger.info(f"Indexing of {slug} stopped, continues when the reviewer is started")
                return
            except Exception as e:
                # Not at every poll: repeated uploads fill the storage quota
                self.next_run[slug] = self.clock() + RETRY_AFTER_FAILURE_SECONDS
                logger.warning(f"Could not index {slug}: {e}. Reviews work without the index.")

    def wait(self, timeout: Optional[float] = None) -> None:
        if self._worker:
            self._worker.join(timeout)
