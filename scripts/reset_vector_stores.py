#!/usr/bin/env python3
"""
Delete all OpenAI vector stores registered in data/vector_stores.json
and clear the registry. Repos will be re-indexed automatically on the
next poll cycle (or run `python indexer.py`).

Also deletes the underlying file objects: removing (or deleting) a
vector store does NOT free the org's file storage quota — the files
live independently and keep counting against it.

Usage (from the repo root):
    python scripts/reset_vector_stores.py
"""

import json
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from openai import OpenAI  # noqa: E402

client = OpenAI()

registry_path = Path("data/vector_stores.json")
if registry_path.exists():
    registry = json.loads(registry_path.read_text())
    for slug, vs_id in registry.items():
        # Free the storage quota: delete every file object in the store
        deleted_files = 0
        try:
            while True:
                page = client.vector_stores.files.list(vector_store_id=vs_id, limit=100)
                if not page.data:
                    break
                for f in page.data:
                    client.vector_stores.files.delete(vector_store_id=vs_id, file_id=f.id)
                    try:
                        client.files.delete(f.id)
                    except Exception:
                        pass
                    deleted_files += 1
        except Exception as e:
            print(f"Could not clear files in {vs_id}: {e}")

        try:
            client.vector_stores.delete(vs_id)
            print(f"Deleted {vs_id} ({slug}) — {deleted_files} file objects freed")
        except Exception as e:
            print(f"Could not delete {vs_id}: {e}")
    registry_path.write_text("{}")
    print("Registry cleared")
else:
    print("No registry found")
