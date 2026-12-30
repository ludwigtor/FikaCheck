#!/usr/bin/env python3
"""
Build or refresh the code index by hand. The reviewer does this on its own;
use this to see progress or to start over.

    python indexer.py                      every enabled repository
    python indexer.py --repo owner/name    one repository
    python indexer.py --repo owner/name --force
                                           rebuild from scratch
    python indexer.py --list               show the vector stores
"""

import argparse
import sys

from dotenv import load_dotenv
from loguru import logger

from src.config import ConfigError, env, load_config
from src.indexer import RepoIndexer
from src.metrics import Metrics
from src.providers import get_provider_for_repo


def main() -> int:
    parser = argparse.ArgumentParser(description="Index repositories for semantic code search")
    parser.add_argument("--repo", help="slug from config.yaml")
    parser.add_argument("--branch", help="default: the repository's index_branch")
    parser.add_argument("--force", action="store_true", help="rebuild from scratch")
    parser.add_argument("--list", action="store_true", help="show the vector stores")
    args = parser.parse_args()

    load_dotenv(".env")
    try:
        config = load_config()
    except ConfigError as e:
        logger.error(str(e))
        return 2
    if not env("OPENAI_API_KEY"):
        logger.error("OPENAI_API_KEY is not set. The index is stored at OpenAI, whichever model does the reviews.")
        return 2

    import openai

    indexer = RepoIndexer(
        openai.OpenAI(api_key=env("OPENAI_API_KEY")), Metrics(), ignore=config["review"]["ignore_files"]
    )
    if args.list:
        for slug, store_id in indexer.stores().items():
            print(f"{slug:40} {store_id}")
        return 0

    repos = [r for r in config["repositories"] if (r["slug"] == args.repo if args.repo else r.get("enabled"))]
    if not repos:
        logger.error(f"'{args.repo}' is not in config.yaml" if args.repo else "No repositories are enabled")
        return 2

    failed = 0
    providers = {}
    for repo in repos:
        try:
            provider = get_provider_for_repo(providers, config, repo)
            branch = args.branch or repo.get("index_branch") or "main"
            store_id = indexer.index_repo(repo["slug"], branch, provider, force=args.force)
            print(f"✅ {repo['slug']} is up to date ({store_id})")
        except Exception as e:
            failed += 1
            print(f"❌ {repo['slug']}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
