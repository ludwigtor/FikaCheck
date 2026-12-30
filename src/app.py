"""
The reviewer: polls the git hosts and hands pull requests to the pipeline.
"""

import os
import sys
import time
from typing import Any, Dict, List, Optional

from loguru import logger

from src.ai_reviewer import AIReviewer
from src.code_search import SemanticIndex
from src.config import AISettings, ConfigError, ai_settings, check_config, env, load_config
from src.dry_run import DryRunProvider, silent_backend
from src.indexer import IndexSchedule, RepoIndexer
from src.llm import LLMBackend, LLMError, create_backend
from src.metrics import Metrics
from src.models import ReviewResult
from src.pipeline import ReviewPipeline, StopReviewing, review_key
from src.providers import get_provider_for_repo
from src.runtime_state import is_paused
from src.state_manager import StateManager
from src.status_board import StatusBoard
from src.tickets import create_ticket_provider


def setup_logging(config: Dict[str, Any], to_file: bool = True) -> None:
    log = config["logging"]
    level = env("LOG_LEVEL") or log["level"]
    logger.remove()
    logger.add(sys.stderr, level=level)
    if to_file:
        os.makedirs(os.path.dirname(log["file"]) or ".", exist_ok=True)
        logger.add(log["file"], format=log["format"], level=level, rotation="10 MB", retention=10, encoding="utf-8")


class App:
    def __init__(
        self,
        config_path: str = "config.yaml",
        dry_run: bool = False,
        backend: Optional[LLMBackend] = None,
        providers: Optional[Dict[str, Any]] = None,
        openai_client=None,
    ):
        self.config_path = config_path
        self.dry_run = dry_run
        self.config = load_config(config_path)
        self.providers: Dict[str, Any] = providers if providers is not None else {}
        self.state = StateManager(self.config["state"]["file"], read_only=dry_run)
        self.metrics = Metrics(read_only=dry_run)
        self.board = StatusBoard(read_only=dry_run)
        self._fixed_backend = backend
        self._settings: Optional[AISettings] = None
        self._backend: Optional[LLMBackend] = None
        self._tickets_config: Any = None
        self._tickets = None
        self._openai = openai_client
        if self._openai is None and env("OPENAI_API_KEY") and not dry_run:
            import openai
            self._openai = openai.OpenAI(api_key=env("OPENAI_API_KEY"))
        self.schedule = IndexSchedule(self._index)
        self.pipeline: Optional[ReviewPipeline] = None

    # -- configuration, reloaded at every poll -------------------------------

    def reload_config(self) -> None:
        """Pick up edits from the control panel. A broken file keeps the last good one."""
        try:
            self.config = load_config(self.config_path)
            self.board.clear("config")
        except (ConfigError, OSError) as e:
            self.board.report("config", f"config.yaml has a problem, using the last working version. {e}")

    def _current_backend(self) -> LLMBackend:
        if self._fixed_backend:
            return self._fixed_backend
        settings = ai_settings(self.config)
        if settings != self._settings:
            if self.dry_run:
                self._backend = silent_backend(settings.model)
            else:
                self._backend = create_backend(settings)
            self._settings = settings
            logger.info(f"Reviewing with {settings.label}, effort {settings.effort}")
        return self._backend

    def _current_tickets(self):
        if self.config["tickets"] != self._tickets_config:
            self._tickets_config = self.config["tickets"]
            try:
                self._tickets = create_ticket_provider(self.config)
                self.board.clear("tickets")
            except ValueError as e:
                self._tickets = None
                self.board.report("tickets", f"Reviews run without ticket context. {e}")
        return self._tickets

    def _refresh_pipeline(self) -> ReviewPipeline:
        backend = self._current_backend()
        index = SemanticIndex(self._openai) if self._openai and self.config["indexing"]["enabled"] else None
        if self.pipeline is None:
            reviewer = AIReviewer(self.config, backend, index)
            self.pipeline = ReviewPipeline(self.config, reviewer, self.state, self.metrics, self.board)
        reviewer = self.pipeline.reviewer
        self.pipeline.config = reviewer.config = self.config
        reviewer.backend, reviewer.index = backend, index
        self.pipeline.ticket_provider = self._current_tickets()
        return self.pipeline

    def provider_for(self, repo: Dict[str, Any]):
        provider = get_provider_for_repo(self.providers, self.config, repo)
        return DryRunProvider(provider, out=lambda _: None) if self.dry_run else provider

    def enabled_repos(self) -> List[Dict[str, Any]]:
        return [r for r in self.config["repositories"] if r.get("enabled")]

    # -- one round -----------------------------------------------------------

    def poll(self) -> List[ReviewResult]:
        self.reload_config()
        repos = self.enabled_repos()
        if not repos:
            logger.warning("No repositories are enabled. Add one in the control panel.")
            self.board.polled()
            return []
        try:
            pipeline = self._refresh_pipeline()
        except LLMError as e:
            self.board.report("ai", f"Reviews are not working. {e}")
            self.board.polled()
            return []

        if self._openai and self.config["indexing"]["enabled"] and not self.dry_run:
            self.schedule.tick(repos, float(self.config["indexing"]["refresh_hours"]))

        results: List[ReviewResult] = []
        open_prs = 0
        try:
            for repo in repos:
                try:
                    count, reviewed = self._poll_repo(pipeline, repo)
                    open_prs += count
                    results += reviewed
                except StopReviewing:
                    raise
                except Exception as e:
                    logger.opt(exception=True).error(f"Error in {repo['slug']}: {e}")
        except StopReviewing as e:
            logger.warning(f"No more reviews this round: {e}")
        logger.info(f"Polled {len(repos)} repositories, {open_prs} open PRs, {len(results)} reviews")
        self.board.polled()
        return results

    def _poll_repo(self, pipeline: ReviewPipeline, repo: Dict[str, Any]):
        slug = repo["slug"]
        # One host being down or a token expiring must not stop the others
        problem = f"repo:{slug}"
        try:
            provider = self.provider_for(repo)
        except ValueError as e:
            self.board.report(problem, f"{slug} is not reviewed. {e}")
            return 0, []
        prs = provider.get_open_pull_requests(slug)
        if prs is None:
            self.board.report(problem, f"{slug} is not reviewed. {provider.name} says: {provider.last_error}")
            return 0, []
        self.board.clear(problem)

        # Before the draft filter: existing drafts count as seen too
        if not self.state.knows_repo(slug):
            if self.dry_run:
                logger.info(f"{slug} is new: its {len(prs)} open PRs would be noted, not reviewed")
            else:
                self.state.mark_all_seen(slug, prs)
            return len(prs), []

        # With drafts: they are still open and must keep their history
        self.state.forget_closed(slug, [pr.id for pr in prs])
        self.board.keep_only(review_key(slug, ""), [review_key(slug, pr.id) for pr in prs])
        if self.config["polling"]["skip_drafts"]:
            prs = [pr for pr in prs if pr.state != "DRAFT"]

        results = []
        for pr in prs:
            try:
                result = pipeline.process(provider, pr, repo)
            except StopReviewing:
                raise
            except Exception as e:
                logger.opt(exception=True).error(f"Error in PR #{pr.id} in {slug}: {e}")
                continue
            if result:
                results.append(result)
                if self.dry_run:
                    logger.info(
                        f"Dry run: PR #{pr.id} in {slug} would be reviewed, "
                        f"{result.files_changed} files and {result.lines_changed} changed lines"
                    )
        return len(prs), results

    def _index(self, repo: Dict[str, Any]) -> None:
        indexer = RepoIndexer(
            self._openai, self.metrics, ignore=self.config["review"]["ignore_files"], should_stop=is_paused
        )
        provider = get_provider_for_repo(self.providers, self.config, repo)
        indexer.index_repo(repo["slug"], repo.get("index_branch") or "main", provider)

    # -- running ---------------------------------------------------------------

    def check(self) -> bool:
        """Try everything reviews depend on, short of a paid request."""
        ok = True
        for level, message in check_config(self.config):
            logger.log(level.upper(), f"config.yaml: {message}")
        try:
            settings = ai_settings(self.config)
            if not self._fixed_backend:
                create_backend(settings)
            logger.info(f"Model: {settings.label}, effort {settings.effort}")
        except LLMError as e:
            logger.error(str(e))
            ok = False
        semantic = bool(self._openai or env("OPENAI_API_KEY")) and self.config["indexing"]["enabled"]
        logger.info(f"Semantic code search: {'on' if semantic else 'off (needs OPENAI_API_KEY)'}")
        tested = {}
        for repo in self.enabled_repos():
            try:
                provider = get_provider_for_repo(self.providers, self.config, repo)
            except ValueError as e:
                logger.error(f"{repo['slug']}: {e}")
                ok = False
                continue
            if provider.name not in tested:
                tested[provider.name] = provider.test_connection()
            ok = ok and tested[provider.name]
        tickets = self._current_tickets()
        if tickets and not tickets.test_connection():
            logger.warning("Reviews run without ticket context until the connection works")
        return ok

    def run(self) -> None:
        self.check()
        if is_paused():
            logger.info("Paused. Press Start in the control panel to begin reviewing.")
        while True:
            if is_paused():
                time.sleep(5)
                continue
            self.poll()
            self._sleep(int(self.config["polling"]["interval_seconds"]))

    @staticmethod
    def _sleep(seconds: int) -> None:
        """Sleep in short steps, so that pausing and resuming takes effect."""
        until = time.monotonic() + seconds
        while time.monotonic() < until and not is_paused():
            time.sleep(min(5, max(0.1, until - time.monotonic())))
