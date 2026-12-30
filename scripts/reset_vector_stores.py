#!/usr/bin/env python3
"""
Delete the vector stores FikaCheck has created at OpenAI, and the files in
them. Deleting only the store would leave the files counting against the
account's storage.

    python scripts/reset_vector_stores.py          show what would be deleted
    python scripts/reset_vector_stores.py --yes    delete

Repositories are indexed again at the next poll, unless indexing.enabled is
false in config.yaml.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from src.config import env  # noqa: E402
from src.indexer import RepoIndexer, empty_store  # noqa: E402
from src.jsonio import atomic_write_json  # noqa: E402
from src.metrics import Metrics  # noqa: E402


def main(client=None, argv=None) -> int:
    parser = argparse.ArgumentParser(description="Delete FikaCheck's vector stores")
    parser.add_argument("--yes", action="store_true", help="delete, instead of only listing")
    args = parser.parse_args(argv)

    indexer = RepoIndexer(client, Metrics())
    stores = indexer.stores()
    if not stores:
        print("No vector stores are registered")
        return 0
    for slug, store_id in stores.items():
        print(f"{slug:40} {store_id}")
    if not args.yes:
        print("\nNothing deleted. Run again with --yes to delete these.")
        return 0

    if client is None:
        load_dotenv(".env")
        if not env("OPENAI_API_KEY"):
            print("OPENAI_API_KEY is not set")
            return 2
        import openai
        client = openai.OpenAI(api_key=env("OPENAI_API_KEY"))

    failed = 0
    for slug, store_id in list(stores.items()):
        try:
            files = empty_store(client, store_id)
            client.vector_stores.delete(store_id)
        except Exception as e:
            if getattr(e, "status_code", None) != 404:  # 404: already gone
                failed += 1
                print(f"Could not delete {store_id}: {e}")
                continue
            files = 0
        # Forgotten one at a time, so an error leaves the rest registered
        del stores[slug]
        atomic_write_json(indexer.registry, stores)
        indexer._manifest_path(slug).unlink(missing_ok=True)
        print(f"Deleted {store_id} and {files} files")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
