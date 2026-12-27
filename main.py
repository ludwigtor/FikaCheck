#!/usr/bin/env python3
"""
FikaCheck: self-hosted AI code review for GitHub, GitLab and Bitbucket.

    python main.py              run the reviewer (what the container does)
    python main.py --check      test configuration and connections, then exit
    python main.py --once       poll one time, then exit
    python main.py --once --dry-run
                                show what the next poll would do: no model is
                                called, nothing is posted, nothing is saved

Polling-based by design: no webhooks, no inbound traffic, works behind
corporate firewalls.
"""

import argparse
import sys

from dotenv import load_dotenv
from loguru import logger

from src.app import App, setup_logging
from src.config import ConfigError


def main() -> int:
    parser = argparse.ArgumentParser(description="Self-hosted AI code review")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--check", action="store_true", help="test configuration and connections, then exit")
    parser.add_argument("--once", action="store_true", help="poll one time, then exit")
    parser.add_argument(
        "--dry-run", action="store_true", help="with --once: call no model, post nothing, save nothing"
    )
    args = parser.parse_args()
    if args.dry_run and not args.once:
        parser.error("--dry-run needs --once")

    load_dotenv(".env")
    logger.remove()
    logger.add(sys.stderr, level="INFO")  # until the config says otherwise
    try:
        app = App(args.config, dry_run=args.dry_run or args.check)
    except ConfigError as e:
        logger.error(str(e))
        return 2
    setup_logging(app.config, to_file=not (args.dry_run or args.check))

    if args.check:
        return 0 if app.check() else 1
    if args.once:
        app.poll()
        app.schedule.wait()
        return 0
    try:
        app.run()
    except KeyboardInterrupt:
        logger.info("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
