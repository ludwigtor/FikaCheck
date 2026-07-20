#!/usr/bin/env python3
"""
Local test script — run a review on a specific PR without Docker.

Usage:
    python test_review.py --repo my-repo --pr 123
    python test_review.py --repo my-repo --pr 123 --model gpt-4o
    python test_review.py --repo my-repo --pr 123 --show-comments
    python test_review.py --repo my-repo --pr 123 --dry-run
    python test_review.py --list-repos

Nothing is posted to the PR — this prints the review to the console.
"""

import argparse
import json
import sys

import yaml
from dotenv import load_dotenv
from loguru import logger

load_dotenv()

logger.remove()
logger.add(sys.stderr, level="DEBUG", colorize=True)


def load_config(model_override: str = None) -> dict:
    with open("config.yaml") as f:
        cfg = yaml.safe_load(f)
    if model_override:
        cfg["ai"]["model"] = model_override
        logger.info(f"Model overridden to: {model_override}")
    return cfg


def find_repo_config(config: dict, slug: str) -> dict:
    for repo in config["repositories"]:
        if repo["slug"] == slug:
            return repo
    available = [r["slug"] for r in config["repositories"]]
    logger.error(f"Repo '{slug}' not found. Available: {available}")
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="Test AI review locally")
    parser.add_argument("--repo", help="Repository slug from config.yaml")
    parser.add_argument("--pr", type=int, help="PR ID to review")
    parser.add_argument("--model", help="Override the model from config.yaml")
    parser.add_argument(
        "--list-repos", action="store_true", help="List available repos and exit"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the prompt that would be sent, don't call the API",
    )
    parser.add_argument(
        "--show-comments",
        action="store_true",
        help="Show exactly how comments would look on the PR (no posting)",
    )
    args = parser.parse_args()

    config = load_config(args.model)

    if args.list_repos:
        print("\nAvailable repositories:")
        for repo in config["repositories"]:
            status = "✅ enabled" if repo.get("enabled") else "❌ disabled"
            print(f"  {repo['slug']:30s} {status}  ({repo.get('provider') or ''})")
        print()
        return

    if not args.repo or not args.pr:
        parser.print_help()
        sys.exit(1)

    from src.ai_reviewer import AIReviewer
    from src.providers import create_providers, get_provider_for_repo
    from src.tickets import create_ticket_provider, extract_ticket_keys

    repo_config = find_repo_config(config, args.repo)
    logger.info(f"Testing review for {args.repo} PR #{args.pr}")
    logger.info(f"Model: {config['ai']['model']}")

    providers = create_providers(config)
    git_provider = get_provider_for_repo(providers, config, repo_config)

    prs = git_provider.get_open_pull_requests(args.repo) or []
    pr_info = next((p for p in prs if p.id == args.pr), None)

    if not pr_info:
        logger.error(f"PR #{args.pr} not found in {args.repo} (is it open?)")
        sys.exit(1)

    pr_info.ticket_keys = sorted(set(pr_info.ticket_keys) | set(extract_ticket_keys(pr_info)))

    logger.info(f"PR: {pr_info.title}")
    logger.info(f"Author: {pr_info.author}")
    logger.info(f"Ticket keys: {pr_info.ticket_keys}")

    diff = git_provider.get_pull_request_diff(args.repo, args.pr)
    if not diff:
        logger.error("No diff returned — check git provider access")
        sys.exit(1)

    logger.info(f"Diff size: {len(diff)} chars")

    from main import filter_diff
    diff = filter_diff(diff, config["review"].get("ignore_files", []))

    tickets = []
    if pr_info.ticket_keys:
        try:
            ticket_provider = create_ticket_provider(config)
            if ticket_provider:
                for key in pr_info.ticket_keys:
                    ticket = ticket_provider.get_ticket(key)
                    if ticket:
                        tickets.append(ticket)
                        logger.info(f"Fetched ticket: {key}")
        except Exception as e:
            logger.warning(f"Ticket fetch failed (continuing without context): {e}")

    # --dry-run: print prompt only
    if args.dry_run:
        reviewer = AIReviewer(config)
        prompt = reviewer._build_prompt(pr_info, diff, repo_config, tickets)
        system = repo_config.get("custom_prompt") or config["review"]["default_prompt"]
        print("\n" + "=" * 60)
        print("SYSTEM PROMPT:")
        print("=" * 60)
        print(system)
        print("\n" + "=" * 60)
        print("USER PROMPT:")
        print("=" * 60)
        print(prompt)
        token_estimate = reviewer._estimate_tokens(prompt)
        print(f"\n~{token_estimate} estimated tokens")
        return

    # Run the actual review
    reviewer = AIReviewer(config)
    logger.info("Running AI review...")
    result = reviewer.review_code(
        pr_info=pr_info,
        diff=diff,
        repo_config=repo_config,
        tickets=tickets,
        git_provider=git_provider,  # enables repo-aware agentic mode
    )

    # --show-comments: render comments exactly as they would appear on the PR
    if args.show_comments:
        from main import format_inline_comment, format_summary_comment

        print("\n" + "=" * 60)
        print("SUMMARY COMMENT (posted on PR):")
        print("=" * 60)
        print(format_summary_comment(result, pr_info, repo_config))

        if result.issues:
            print("\n" + "=" * 60)
            print("INLINE COMMENTS (posted per file/line):")
            print("=" * 60)
            for i, issue in enumerate(result.issues, 1):
                if issue.line_number:
                    print(f"\n--- Comment {i}: {issue.file_path}:{issue.line_number} ---")
                    print(format_inline_comment(issue, pr_info))
        return

    # Default output
    print("\n" + "=" * 60)
    print("REVIEW RESULT")
    print("=" * 60)
    print(f"Summary   : {result.summary}")
    print(f"Issues    : {result.comment_count}")
    print(f"Approve   : {result.should_approve}")
    print(f"Tokens    : {result.tokens_used}")
    print(f"Files     : {result.files_changed}")
    print(f"Lines     : {result.lines_changed}")

    if result.issues:
        print("\nISSUES:")
        for i, issue in enumerate(result.issues, 1):
            print(f"\n  [{i}] {issue.severity.upper()} — {issue.category}")
            print(f"      Title : {issue.title}")
            print(f"      File  : {issue.file_path}:{issue.line_number}")
            print(f"      Desc  : {issue.description}")
            if issue.suggestion:
                print(f"      Fix   : {issue.suggestion}")

    print("\n" + "=" * 60)
    print("RAW JSON OUTPUT:")
    print("=" * 60)
    print(json.dumps(result.model_dump(), indent=2, default=str))


if __name__ == "__main__":
    main()
