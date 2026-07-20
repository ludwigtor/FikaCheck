"""
FikaCheck Control Panel - FastAPI Backend

Web interface for managing repositories and viewing metrics.
"""

import hmac
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from openai import OpenAI
from pydantic import BaseModel

from src.metrics import (
    MINUTES_SAVED_PER_PR,
    PRICE_EMBEDDING_PER_1M_USD,
    read_jsonl,
    review_cost_usd,
)
from src.runtime_state import is_paused, set_paused

# ============================================================================
# PANEL AUTHENTICATION
# ============================================================================
# Set PANEL_PASSWORD to require `Authorization: Bearer <password>` on every
# API call. Empty/unset = no auth (trusted-network mode).
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "")


def require_auth(request: Request):
    if not PANEL_PASSWORD:
        return
    if request.url.path == "/":
        return  # health probe stays open
    supplied = request.headers.get("authorization", "")
    if not hmac.compare_digest(supplied, f"Bearer {PANEL_PASSWORD}"):
        raise HTTPException(status_code=401, detail="Invalid or missing panel password")


# Initialize FastAPI (the auth dependency applies to every route)
app = FastAPI(title="FikaCheck Control Panel", dependencies=[Depends(require_auth)])

if PANEL_PASSWORD:
    logger.info("Panel authentication enabled")
else:
    logger.warning("Panel authentication disabled — set PANEL_PASSWORD to require a password")

# CORS for local development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allow all origins for simplicity
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize OpenAI (used for the prompt generator)
openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

# Paths
CONFIG_PATH = Path("config.yaml")
METRICS_PATH = Path("metrics")


def _read_indexing_events(date: str) -> List[dict]:
    """Read all indexing events for a given date."""
    return read_jsonl(METRICS_PATH / f"indexing_{date}.jsonl")


def _indexing_cost_usd_for_date(date: str) -> float:
    """Sum the estimated embedding cost across all indexing events on a date."""
    total_tokens = sum(
        (ev.get("estimated_tokens") or 0) for ev in _read_indexing_events(date)
    )
    return (total_tokens * PRICE_EMBEDDING_PER_1M_USD) / 1_000_000


# ============================================================================
# MODELS
# ============================================================================

class RepoConfig(BaseModel):
    """Repository configuration"""
    name: str
    slug: str
    provider: str = "github"
    ticket_project: Optional[str] = None
    enabled: bool = True
    auto_approve: bool = False
    index_branch: str = "main"
    custom_prompt: Optional[str] = None  # None = use review.default_prompt
    review_rules: List[str] = ["security", "bugs", "performance"]


class GeneratePromptRequest(BaseModel):
    """Request to generate custom prompt from tech stack"""
    tech_stack: str


class DashboardStats(BaseModel):
    """Dashboard statistics"""
    period: str
    prs_reviewed: int
    issues_found: int
    total_cost_usd: float
    hours_saved_estimate: float


class RepoStats(BaseModel):
    """Per-repository statistics"""
    slug: str
    name: str
    prs_reviewed: int
    issues_found: int
    cost_usd: float
    enabled: bool


# ============================================================================
# CONFIG MANAGEMENT
# ============================================================================

def load_config() -> dict:
    """Load config.yaml"""
    try:
        with open(CONFIG_PATH) as f:
            return yaml.safe_load(f)
    except Exception as e:
        logger.error(f"Failed to load config: {e}")
        raise HTTPException(status_code=500, detail="Failed to load config")


def save_config(config: dict):
    """Save config.yaml"""
    try:
        with open(CONFIG_PATH, "w") as f:
            yaml.dump(config, f, default_flow_style=False, sort_keys=False)
    except Exception as e:
        logger.error(f"Failed to save config: {e}")
        raise HTTPException(status_code=500, detail="Failed to save config")


# ============================================================================
# METRICS
# ============================================================================

def read_daily_reviews(date: str) -> List[dict]:
    """Read all reviews for a given date"""
    return read_jsonl(METRICS_PATH / f"reviews_{date}.jsonl")


def get_30day_stats() -> DashboardStats:
    """
    Get aggregate stats for the last 30 days.

    All numbers come from the review event logs (reviews_*.jsonl). Each entry
    is one completed review of a PR at a specific SHA, so re-reviews after
    new commits count as separate events — which matches what "PRs Reviewed"
    means to a human reading the dashboard.
    """
    total_reviews = 0
    total_comments = 0
    cost_usd = 0.0

    for i in range(30):
        date = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
        for review in read_daily_reviews(date):
            total_reviews += 1
            total_comments += review.get("comments", 0)
            cost_usd += review_cost_usd(review)
        cost_usd += _indexing_cost_usd_for_date(date)

    hours_saved = (total_reviews * MINUTES_SAVED_PER_PR) / 60

    return DashboardStats(
        period="last_30_days",
        prs_reviewed=total_reviews,
        issues_found=total_comments,
        total_cost_usd=round(cost_usd, 2),
        hours_saved_estimate=round(hours_saved, 1)
    )


def get_repo_stats() -> List[RepoStats]:
    """Get per-repo stats for last 30 days"""
    config = load_config()
    repo_stats = {}

    # Initialize stats for all repos
    for repo in config.get("repositories", []):
        repo_stats[repo["slug"]] = {
            "slug": repo["slug"],
            "name": repo["name"],
            "prs_reviewed": 0,
            "issues_found": 0,
            "cost_usd": 0.0,
            "enabled": repo.get("enabled", True)
        }

    # Aggregate from review logs
    for i in range(30):
        date = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
        reviews = read_daily_reviews(date)

        for review in reviews:
            repo_slug = review.get("repo")
            if repo_slug in repo_stats:
                repo_stats[repo_slug]["prs_reviewed"] += 1
                repo_stats[repo_slug]["issues_found"] += review.get("comments", 0)
                repo_stats[repo_slug]["cost_usd"] += review_cost_usd(review)

        # Distribute indexing cost per repo as well
        for ev in _read_indexing_events(date):
            repo_slug = ev.get("repo")
            if repo_slug in repo_stats:
                tokens = ev.get("estimated_tokens") or 0
                repo_stats[repo_slug]["cost_usd"] += (tokens * PRICE_EMBEDDING_PER_1M_USD) / 1_000_000

    # Round costs
    for stats in repo_stats.values():
        stats["cost_usd"] = round(stats["cost_usd"], 2)

    return [RepoStats(**stats) for stats in repo_stats.values()]


# ============================================================================
# AI PROMPT GENERATION
# ============================================================================

def generate_custom_prompt(tech_stack: str) -> str:
    """Generate stack-specific review prompt using OpenAI"""

    system_prompt = """You are a code review prompt expert. Generate thorough, three-tier code review prompts that find real production issues without flooding PRs with noise.

The generated prompt MUST instruct the model to output this exact JSON structure (one line, compact form):
{"issues":[{"severity":"critical|warning|info","category":"security|performance|code-quality|bug","title":"...","description":"...","file_path":"...","line_number":N,"code_snippet":"...","suggestion":"..."}]}

The generated prompt MUST use three concrete severity tiers, in this order:

CRITICAL — block merge. Real production-impact issues:
- Hardcoded secrets, tokens, API keys, credentials in any file
- SQL injection via string concatenation in raw queries (NOT named parameters or ORM methods)
- XSS, command injection, deserialization of untrusted input
- Authentication / authorization bypass
- Tokens, secrets, or PII logged via print/console/log statements

WARNING — request changes. Real but non-blocking issues:
- Unhandled exceptions, promise rejections, missing await
- Resources not closed (files, connections, subscriptions, intervals)
- Race conditions, missing locks where shared state is mutated
- N+1 queries, obvious memory leaks
- Missing input validation on external data
- Optional / nullable values accessed without null checks
- Errors silently swallowed without logging

INFO — suggest improvement. Lower-priority but still actionable:
- Magic numbers/strings that should be constants
- Duplicated logic that could be extracted
- Outdated dependencies with known issues

EXPLICITLY DO NOT FLAG:
- Code style, formatting, naming conventions, indentation
- Missing comments / documentation
- Subjective preferences
- Use of named SQL parameters or ORM methods (those are safe)

Structure of the generated prompt:
1. Opening: "You are a thorough code reviewer for [tech stack]."
2. JSON structure instruction (compact form above)
3. "FLAG (in order of priority):" then CRITICAL / WARNING / INFO sections, each with stack-specific concrete examples
4. "DO NOT FLAG:" section
5. "When a ticket is provided, verify the change matches the ticket's stated scope."
6. ANTI-SILENCE NUDGE — end with: "If genuinely no issues, return {\\"issues\\":[]} — but most non-trivial PRs have at least one warning or info."

IMPORTANT RULES:
- The headline must be "thorough", never "FLAG ONLY"
- Each tier needs at least 4 concrete, stack-specific examples (not generic advice)
- The anti-silence nudge at the end is REQUIRED — without it the model under-reports
- Security issues are always critical, type-quality issues are info at most
- Keep the whole prompt under 600 words"""

    user_prompt = f"""Generate a strict code review prompt for this tech stack:

{tech_stack}

Make it specific to this stack's common security vulnerabilities, runtime bugs, and performance issues.
Remember: security issues (exposed secrets, auth bypasses, injections) must always be critical severity."""

    # Configurable so the button keeps working if gpt-4o access is missing
    # or the model is retired. Not used for reviews themselves.
    model = (load_config().get("ai") or {}).get("prompt_generator_model", "gpt-4o")

    try:
        response = openai_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            temperature=0.3,
            max_tokens=1500
        )

        generated_prompt = response.choices[0].message.content.strip()
        logger.info(f"Generated prompt for stack: {tech_stack}")

        return generated_prompt

    except Exception as e:
        logger.error(f"Failed to generate prompt: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to generate prompt: {str(e)}")


# ============================================================================
# API ENDPOINTS
# ============================================================================

@app.get("/")
async def root():
    """Health check"""
    return {"status": "ok", "service": "FikaCheck Control Panel"}


@app.get("/api/dashboard")
async def get_dashboard() -> DashboardStats:
    """Get 30-day dashboard stats"""
    return get_30day_stats()


@app.get("/api/repos")
async def list_repos() -> List[dict]:
    """List all repositories with stats"""
    config = load_config()
    repo_stats = get_repo_stats()

    # Merge config with stats
    stats_map = {s.slug: s for s in repo_stats}

    repos = []
    for repo in config.get("repositories", []):
        stats = stats_map.get(repo["slug"])
        repos.append({
            **repo,
            "stats": {
                "prs_reviewed": stats.prs_reviewed if stats else 0,
                "issues_found": stats.issues_found if stats else 0,
                "cost_usd": stats.cost_usd if stats else 0.0
            }
        })

    return repos


@app.get("/api/repos/{slug:path}")
async def get_repo(slug: str) -> dict:
    """Get single repository config"""
    config = load_config()

    for repo in config.get("repositories", []):
        if repo["slug"] == slug:
            return repo

    raise HTTPException(status_code=404, detail="Repository not found")


@app.post("/api/repos")
async def add_repo(repo: RepoConfig) -> dict:
    """Add new repository"""
    config = load_config()

    # Check if slug already exists
    for existing_repo in config.get("repositories", []):
        if existing_repo["slug"] == repo.slug:
            raise HTTPException(status_code=400, detail="Repository slug already exists")

    # Add new repo
    config["repositories"].append(repo.model_dump())
    save_config(config)

    logger.info(f"Added repository: {repo.slug}")
    return {"status": "ok", "repo": repo.model_dump()}


@app.put("/api/repos/{slug:path}")
async def update_repo(slug: str, repo: RepoConfig) -> dict:
    """Update existing repository"""
    config = load_config()

    for i, existing_repo in enumerate(config.get("repositories", [])):
        if existing_repo["slug"] == slug:
            # Update repo (but keep original slug)
            updated = repo.model_dump()
            updated["slug"] = slug  # Don't allow slug changes
            config["repositories"][i] = updated
            save_config(config)

            logger.info(f"Updated repository: {slug}")
            return {"status": "ok", "repo": updated}

    raise HTTPException(status_code=404, detail="Repository not found")


@app.delete("/api/repos/{slug:path}")
async def delete_repo(slug: str) -> dict:
    """Delete repository"""
    config = load_config()

    original_count = len(config["repositories"])
    config["repositories"] = [r for r in config["repositories"] if r["slug"] != slug]

    if len(config["repositories"]) == original_count:
        raise HTTPException(status_code=404, detail="Repository not found")

    save_config(config)
    logger.info(f"Deleted repository: {slug}")

    return {"status": "ok", "deleted": slug}


@app.post("/api/generate-prompt")
async def generate_prompt(request: GeneratePromptRequest) -> dict:
    """Generate custom review prompt from tech stack"""
    custom_prompt = generate_custom_prompt(request.tech_stack)
    return {"custom_prompt": custom_prompt}


# ============================================================================
# REVIEWER CONTROL (Play / Pause)
# ============================================================================

@app.get("/api/reviewer/status")
async def reviewer_status() -> dict:
    paused = is_paused()
    return {"paused": paused, "status": "paused" if paused else "running"}


@app.post("/api/reviewer/start")
async def reviewer_start() -> dict:
    set_paused(False)
    logger.info("Reviewer started via Control Panel")
    return {"status": "running", "paused": False}


@app.post("/api/reviewer/pause")
async def reviewer_pause() -> dict:
    set_paused(True)
    logger.info("Reviewer paused via Control Panel")
    return {"status": "paused", "paused": True}


# ============================================================================
# MAIN
# ============================================================================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
