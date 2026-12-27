#!/usr/bin/env python3
"""
Try a review without posting anything.

    python review_pr.py --demo
        A made-up pull request with prepared answers. Needs no keys, no
        configuration and no network, and costs nothing.

    python review_pr.py --repo owner/name --pr 123 --dry-run
        Your pull request, without calling a model. Shows exactly what would
        be sent and roughly what it would cost.

    python review_pr.py --repo owner/name --pr 123
        A real review, printed here instead of posted. This one is billed.
        Add --model to compare models.
"""

import argparse
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

from src.ai_reviewer import AIReviewer
from src.code_search import SemanticIndex
from src.config import ConfigError, ai_settings, env, load_config, vendor_of, with_defaults
from src.diffs import estimate_tokens
from src.dry_run import DryRunProvider, silent_backend
from src.llm import LLMError, Usage, create_backend
from src.metrics import Metrics
from src.pipeline import ReviewPipeline, StopReviewing
from src.pricing import cost_usd
from src.providers import get_provider_for_repo
from src.state_manager import StateManager
from src.status_board import StatusBoard
from src.tickets import create_ticket_provider


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--demo", action="store_true", help="offline demonstration")
    parser.add_argument("--repo", help="slug from config.yaml")
    parser.add_argument("--pr", type=int, help="number of an open pull request")
    parser.add_argument("--dry-run", action="store_true", help="don't call a model, show what would be sent")
    parser.add_argument("--model", help="use this model instead of the one in config.yaml")
    args = parser.parse_args()

    logger.remove()
    logger.add(sys.stderr, level="INFO", format="{level: <7} {message}")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles

    if args.demo:
        return run_demo()
    if not (args.repo and args.pr):
        parser.print_help()
        return 2
    load_dotenv(".env")
    try:
        return run_real(args)
    except (ConfigError, LLMError, ValueError) as e:
        logger.error(str(e))
        return 2


def run_demo() -> int:
    from src.demo import PULL_REQUEST, SLUG, DemoProvider, demo_backend

    provider = DryRunProvider(DemoProvider())
    result = _review(with_defaults({}), demo_backend(), provider, PULL_REQUEST, {"slug": SLUG})
    # Also serves as a smoke test in CI: one finding posted, one held back
    return 0 if result and len(result.issues) == 1 and len(result.dropped) == 1 else 1


def run_real(args) -> int:
    config = load_config()
    config["polling"]["settle_minutes"] = 0  # asked for by hand, so now
    if args.model:
        config["ai"]["model"] = args.model
        config["ai"]["provider"] = vendor_of(args.model) or config["ai"]["provider"]
    settings = ai_settings(config)

    repo = next((r for r in config["repositories"] if r["slug"] == args.repo), None)
    if repo is None:
        raise ConfigError(f"'{args.repo}' is not in config.yaml")
    # Without a model there is no review to show, only what would be sent
    provider = DryRunProvider(
        get_provider_for_repo({}, config, repo), out=(lambda _: None) if args.dry_run else print
    )
    prs = provider.get_open_pull_requests(args.repo)
    if prs is None:
        raise ConfigError(f"Could not list pull requests. {provider.name} says: {provider.last_error}")
    pr = next((p for p in prs if p.id == args.pr), None)
    if pr is None:
        raise ConfigError(f"#{args.pr} is not an open pull request in {args.repo}")

    backend = silent_backend(settings.model) if args.dry_run else create_backend(settings)
    index = None
    if env("OPENAI_API_KEY") and config["indexing"]["enabled"] and not args.dry_run:
        import openai
        index = SemanticIndex(openai.OpenAI(api_key=env("OPENAI_API_KEY")))
    result = _review(config, backend, provider, pr, repo, create_ticket_provider(config), index)

    if args.dry_run and backend.conversations:
        conversation = backend.conversations[0]
        size = estimate_tokens(conversation.system + conversation.sent[0])
        first = cost_usd(settings.model, Usage(input=size), settings.prices)
        limit = config["budget"]["per_review_usd"]
        print(f"\n=== System prompt ===\n{conversation.system}")
        print(f"\n=== Request ===\n{conversation.sent[0]}")
        print(f"\nNothing was sent. This is about {size} tokens, ${first:.4f} with {settings.model}.")
        print("Lookups and the answer come on top" + (f", up to about ${limit:.2f} in total." if limit else "."))
    return 0 if result and result.status == "success" else 1


def _review(config, backend, provider, pr, repo, tickets=None, index=None):
    """The normal pipeline, with its records in a folder that is thrown away."""
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        pipeline = ReviewPipeline(
            config, AIReviewer(config, backend, index),
            StateManager(str(folder / "state.json")), Metrics(folder / "metrics"),
            StatusBoard(folder / "status.json"), tickets,
        )
        try:
            return pipeline.process(provider, pr, repo)
        except StopReviewing:
            return None


if __name__ == "__main__":
    sys.exit(main())
