#!/usr/bin/env python3
"""
Vector Store Indexer — Repo-Aware Code Search
==============================================
Indexes each enabled repository's index branch into an OpenAI Vector Store,
via the repo's configured git provider (GitHub or Bitbucket).
Runs weekly from the main loop; can also be run manually.

Usage:
    python indexer.py                        # index all enabled repos
    python indexer.py --repo my-repo         # index a specific repo
    python indexer.py --repo my-repo --branch main
    python indexer.py --list                 # show current vector store IDs

The vector store ID per repo is saved to data/vector_stores.json so the
AI reviewer can look it up at review time.
"""

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
from dotenv import load_dotenv
from loguru import logger
from openai import OpenAI

load_dotenv()

logger.remove()
logger.add(sys.stderr, level="INFO", colorize=True)
logger.add("logs/indexer.log", level="DEBUG", rotation="10 MB")

# File extensions we want to index (code files only)
INDEXABLE_EXTENSIONS = {
    ".ts", ".tsx", ".js", ".jsx", ".py", ".java", ".kt",
    ".go", ".rs", ".cpp", ".c", ".h", ".cs", ".rb", ".php",
    ".tf", ".yaml", ".yml", ".json", ".sql", ".sh", ".md",
    ".properties", ".xml", ".gradle",
}

# Paths to skip entirely
SKIP_PATHS = {
    "node_modules", ".terraform", "dist", "build", ".next",
    "__pycache__", ".git", "coverage", ".cache", "vendor",
    "target", "bin", "obj",
}

# Max file size to index (bytes) — skip very large generated files
MAX_FILE_SIZE = 200_000  # 200KB


def should_skip_path(path: str) -> bool:
    """True if any whole path segment is in SKIP_PATHS.

    Segment-based on purpose: substring matching would skip legitimate
    files like src/cabinet.py ("bin") or src/distance.py ("dist").
    """
    return any(segment in SKIP_PATHS for segment in path.split("/"))

# Upload in batches to stay under git host rate limits
MAX_FILES_PER_BATCH = 20


def load_config() -> dict:
    with open("config.yaml") as f:
        return yaml.safe_load(f)


def load_vector_store_registry() -> Dict[str, str]:
    """Load the repo_slug → vector_store_id mapping."""
    path = Path("data/vector_stores.json")
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return {}


def save_vector_store_registry(registry: Dict[str, str]):
    """Save the repo_slug → vector_store_id mapping."""
    from src.jsonio import atomic_write_json
    atomic_write_json("data/vector_stores.json", registry)
    logger.info("Saved vector store registry to data/vector_stores.json")


class RepoIndexer:
    def __init__(self, config: dict):
        self.config = config
        self.client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def index_repo(self, repo_slug: str, branch: str, provider) -> Optional[str]:
        """
        Index a repository branch into an OpenAI Vector Store.

        `provider` is the GitProvider for this repo (GitHub/Bitbucket).
        Returns the vector_store_id, or None on failure.
        """
        logger.info(f"Starting indexing: {repo_slug} @ {branch} via {provider.name}")

        # Step 1: Walk the file tree
        files = self._list_all_files(provider, repo_slug, branch)
        if not files:
            logger.error(f"No files found in {repo_slug} @ {branch}")
            return None

        logger.info(f"Found {len(files)} indexable files in {repo_slug}")

        # Step 2: Create or reuse vector store
        registry = load_vector_store_registry()
        vs_id = registry.get(repo_slug)

        if vs_id:
            logger.info(f"Reusing existing vector store: {vs_id}")
            # Delete old files so we get a fresh index
            self._clear_vector_store(vs_id)
        else:
            vs_id = self._create_vector_store(repo_slug)
            if not vs_id:
                return None
            # Save the id IMMEDIATELY. If saving waited until indexing
            # finished, any failure partway (rate limit, restart) would
            # orphan this store, and the next attempt would create yet
            # another one and re-upload everything — repeated attempts
            # then fill the org's file storage quota until every upload
            # fails permanently.
            registry[repo_slug] = vs_id
            save_vector_store_registry(registry)

        # Step 3: Upload files in batches
        total_uploaded = 0
        failed = 0
        total_chars = 0

        for i in range(0, len(files), MAX_FILES_PER_BATCH):
            batch = files[i:i + MAX_FILES_PER_BATCH]
            uploaded, errors, batch_chars = self._upload_batch(
                provider, repo_slug, branch, batch, vs_id
            )
            total_uploaded += uploaded
            failed += errors
            total_chars += batch_chars
            logger.info(
                f"Batch {i // MAX_FILES_PER_BATCH + 1}: "
                f"{uploaded} uploaded, {errors} failed "
                f"({total_uploaded}/{len(files)} total)"
            )
            # Pause between batches to play nicely with git host rate limits
            # (shared budget with the polling loop).
            time.sleep(10)

        # Step 4: Wait for indexing to complete
        self._wait_for_indexing(vs_id)

        # Step 5: Save registry
        registry[repo_slug] = vs_id
        save_vector_store_registry(registry)

        # Step 6: Log embedding cost data for dashboard
        self._log_indexing_event(repo_slug, branch, total_uploaded, total_chars)

        logger.info(
            f"✅ Indexed {repo_slug}: {total_uploaded} files, "
            f"{failed} skipped | vector_store_id: {vs_id}"
        )
        return vs_id

    def _log_indexing_event(self, repo_slug: str, branch: str, files: int, total_chars: int):
        """Append an entry to metrics/indexing_YYYY-MM-DD.jsonl for cost tracking."""
        try:
            metrics_dir = Path("metrics")
            metrics_dir.mkdir(exist_ok=True)
            today = datetime.now().strftime("%Y-%m-%d")
            log_file = metrics_dir / f"indexing_{today}.jsonl"
            # ~4 chars per token is the standard ballpark estimate
            estimated_tokens = total_chars // 4
            entry = {
                "timestamp": datetime.now().isoformat(),
                "repo": repo_slug,
                "branch": branch,
                "files": files,
                "chars": total_chars,
                "estimated_tokens": estimated_tokens,
            }
            with open(log_file, "a") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as e:
            logger.warning(f"Failed to log indexing event: {e}")

    # ------------------------------------------------------------------
    # File discovery via git provider
    # ------------------------------------------------------------------

    def _list_all_files(self, provider, repo_slug: str, branch: str) -> List[Dict]:
        """
        Recursively list all indexable files in the repo at the given branch.
        Returns list of dicts with 'path' and 'size'.
        """
        indexable = []
        queue = [""]  # start from root

        while queue:
            dir_path = queue.pop()
            entries = provider.list_directory(repo_slug, dir_path, branch)
            if entries is None:
                continue

            for entry in entries:
                path = entry["path"]
                entry_type = entry["type"]

                if should_skip_path(path):
                    continue

                if entry_type == "commit_directory":
                    queue.append(path)
                elif entry_type == "commit_file":
                    # Check extension
                    ext = Path(path).suffix.lower()
                    if ext not in INDEXABLE_EXTENSIONS:
                        continue
                    size = entry.get("size", 0) or 0
                    if size > MAX_FILE_SIZE:
                        logger.debug(f"Skipping large file: {path} ({size} bytes)")
                        continue
                    indexable.append({"path": path, "size": size})

        return indexable

    # ------------------------------------------------------------------
    # OpenAI Vector Store operations
    # ------------------------------------------------------------------

    def _create_vector_store(self, repo_slug: str) -> Optional[str]:
        """Create a new OpenAI Vector Store for the repo."""
        try:
            vs = self.client.vector_stores.create(
                name=f"fikacheck-{repo_slug.replace('/', '-')}",
            )
            logger.info(f"Created vector store: {vs.id} for {repo_slug}")
            return vs.id
        except Exception as e:
            logger.error(f"Failed to create vector store: {e}")
            return None

    def _clear_vector_store(self, vs_id: str):
        """
        Delete all files from a vector store for a fresh re-index.

        Must paginate: the list endpoint returns 20 items by default, and
        clearing only the first page leaves stale duplicates behind on
        every re-index while the orphaned file objects keep counting
        against the org's storage quota until uploads start failing.
        """
        try:
            deleted = 0
            while True:
                page = self.client.vector_stores.files.list(
                    vector_store_id=vs_id, limit=100
                )
                if not page.data:
                    break
                for f in page.data:
                    self.client.vector_stores.files.delete(
                        vector_store_id=vs_id,
                        file_id=f.id,
                    )
                    # Also delete the underlying file object — removing it
                    # from the store alone does NOT free storage quota
                    try:
                        self.client.files.delete(f.id)
                    except Exception:
                        pass
                    deleted += 1
            if deleted:
                logger.info(f"Cleared {deleted} files from vector store {vs_id}")
        except Exception as e:
            logger.warning(f"Error clearing vector store: {e}")

    def _upload_batch(
        self,
        provider,
        repo_slug: str,
        branch: str,
        files: List[Dict],
        vs_id: str,
    ) -> Tuple[int, int, int]:
        """
        Fetch and upload a batch of files to the vector store.
        Returns (uploaded_count, error_count, total_chars_uploaded).
        total_chars is used downstream for embedding cost estimation
        (~4 chars per token is a fine ballpark for code).
        """
        uploaded = 0
        errors = 0
        total_chars = 0
        uploaded_files = []  # (file_id, repo_path)

        for file_info in files:
            path = file_info["path"]
            content = provider.get_file_content(repo_slug, path, branch)

            if not content or not content.strip():
                errors += 1
                continue

            # Prepend path as a comment so the model knows where the code lives
            header = f"// FILE: {path}\n// REPO: {repo_slug} @ {branch}\n\n"
            full_content = header + content
            total_chars += len(full_content)

            try:
                # Upload as a file object
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    suffix=Path(path).suffix or ".txt",
                    delete=False,
                    encoding="utf-8",
                ) as tmp:
                    tmp.write(full_content)
                    tmp_path = tmp.name

                # Upload all files as .txt — OpenAI vector store is picky
                # about extensions but always accepts plain text files.
                # The file header contains the real path so the model knows
                # what it's reading.
                upload_name = Path(path).stem + ".txt"

                with open(tmp_path, "rb") as f:
                    file_obj = self.client.files.create(
                        file=(upload_name, f, "text/plain"),
                        purpose="assistants",
                    )
                uploaded_files.append((file_obj.id, path))
                os.unlink(tmp_path)
                uploaded += 1
                logger.debug(f"Uploaded: {path}")

            except Exception as e:
                logger.warning(f"Failed to upload {path}: {e}")
                errors += 1
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

        # Attach each file with its repo path as an attribute — search
        # results then carry the real path (the upload name is just
        # "<stem>.txt"), so the model can follow up with read_file(path).
        for file_id, path in uploaded_files:
            try:
                self.client.vector_stores.files.create(
                    vector_store_id=vs_id,
                    file_id=file_id,
                    attributes={"path": path, "repo": repo_slug},
                )
            except Exception as e:
                logger.error(f"Failed to attach {path} to vector store: {e}")
                errors += 1
                uploaded -= 1

        return uploaded, errors, total_chars

    def _wait_for_indexing(self, vs_id: str, timeout: int = 300):
        """Wait for vector store indexing to complete."""
        logger.info(f"Waiting for vector store {vs_id} to finish indexing...")
        start = time.time()

        while time.time() - start < timeout:
            try:
                vs = self.client.vector_stores.retrieve(vs_id)
                status = vs.file_counts

                if status.in_progress == 0:
                    logger.info(
                        f"Indexing complete: {status.completed} completed, "
                        f"{status.failed} failed"
                    )
                    if status.failed:
                        self._log_failed_files(vs_id)
                    return
                logger.debug(f"Still indexing: {status.in_progress} in progress...")
                time.sleep(5)
            except Exception as e:
                logger.warning(f"Error checking indexing status: {e}")
                time.sleep(5)

        logger.warning(f"Indexing timed out after {timeout}s")

    def _log_failed_files(self, vs_id: str, max_shown: int = 5):
        """Surface WHY files failed to index — otherwise the errors are invisible."""
        try:
            page = self.client.vector_stores.files.list(
                vector_store_id=vs_id, filter="failed", limit=max_shown
            )
            for f in page.data:
                err = getattr(f, "last_error", None)
                message = getattr(err, "message", err)
                logger.warning(f"Vector store file {f.id} failed to index: {message}")
        except Exception as e:
            logger.debug(f"Could not list failed files: {e}")


# ------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Index repos into OpenAI Vector Store")
    parser.add_argument("--repo", help="Index a specific repo slug")
    parser.add_argument("--branch", help="Branch to index (default: repo's index_branch)")
    parser.add_argument("--list", action="store_true", help="List current vector store IDs")
    args = parser.parse_args()

    config = load_config()

    if args.list:
        registry = load_vector_store_registry()
        if not registry:
            print("No vector stores indexed yet.")
            return
        print("\nCurrent vector stores:")
        for slug, vs_id in registry.items():
            print(f"  {slug:30s} → {vs_id}")
        print()
        return

    from src.providers import create_providers, get_provider_for_repo

    providers = create_providers(config)
    indexer = RepoIndexer(config)

    if args.repo:
        # Index a specific repo
        repo_config = next(
            (r for r in config["repositories"] if r["slug"] == args.repo), None
        )
        if not repo_config:
            logger.error(f"Repo '{args.repo}' not found in config.yaml")
            sys.exit(1)

        branch = args.branch or repo_config.get("index_branch", "main")
        provider = get_provider_for_repo(providers, config, repo_config)
        vs_id = indexer.index_repo(args.repo, branch, provider)
        if vs_id:
            print(f"\n✅ {args.repo} indexed → {vs_id}")
        else:
            print(f"\n❌ Failed to index {args.repo}")
            sys.exit(1)
    else:
        # Index all enabled repos
        repos = [r for r in config["repositories"] if r.get("enabled")]
        logger.info(f"Indexing {len(repos)} enabled repos...")

        results = {}
        for repo in repos:
            slug = repo["slug"]
            branch = repo.get("index_branch", "main")
            provider = get_provider_for_repo(providers, config, repo)
            vs_id = indexer.index_repo(slug, branch, provider)
            results[slug] = vs_id

        print("\n" + "=" * 50)
        print("INDEXING SUMMARY")
        print("=" * 50)
        for slug, vs_id in results.items():
            status = f"✅ {vs_id}" if vs_id else "❌ FAILED"
            print(f"  {slug:30s} {status}")
        print()


if __name__ == "__main__":
    main()
