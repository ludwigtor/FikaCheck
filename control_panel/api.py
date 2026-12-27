"""
FikaCheck Control Panel - FastAPI Backend

Web interface for managing repositories and viewing metrics.
"""

import hmac
from typing import Any, Dict, List, Literal, Optional

import yaml
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from src import budget
from src.config import (
    API_KEY_VARS,
    DEFAULT_MODELS,
    AISettings,
    ConfigError,
    ai_settings,
    check_config,
    env,
    read_config_file,
    with_defaults,
)
from src.llm import LLMError, create_backend
from src.metrics import Metrics, is_completed, review_cost_usd, summarize
from src.pricing import find_price
from src.prompts import GENERATOR_PROMPT
from src.runtime_state import is_paused, set_paused
from src.status_board import read_status

load_dotenv(".env")

CONFIG_PATH = "config.yaml"
#: Offered in the panel. Any other model can be set in config.yaml.
MODEL_CHOICES = {
    "openai": ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "gpt-6.3-astra"],
    "anthropic": ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2"],
}

# Set PANEL_PASSWORD to require `Authorization: Bearer <password>` on every
# API call. Empty/unset = no auth (trusted-network mode).


def require_auth(request: Request):
    password = env("PANEL_PASSWORD")
    if not password or request.url.path == "/":  # health probe stays open
        return
    # As bytes: compare_digest refuses str with characters outside ASCII.
    # Browsers send those as latin-1, most other clients as UTF-8.
    supplied = request.headers.get("authorization", "").encode("latin-1")
    expected = [f"Bearer {password}".encode()]
    try:
        expected.append(f"Bearer {password}".encode("latin-1"))
    except UnicodeEncodeError:
        pass
    if not any([hmac.compare_digest(supplied, e) for e in expected]):
        raise HTTPException(status_code=401, detail="Invalid or missing panel password")


app = FastAPI(title="FikaCheck Control Panel", dependencies=[Depends(require_auth)])
metrics = Metrics()

if not env("PANEL_PASSWORD"):
    logger.warning("Panel authentication disabled, set PANEL_PASSWORD to require a password")


# ============================================================================
# MODELS
# ============================================================================

class RepoConfig(BaseModel):
    name: str = Field(min_length=1)
    slug: str
    provider: Literal["github", "gitlab", "bitbucket"] = "github"
    ticket_project: Optional[str] = None
    enabled: bool = True
    auto_approve: bool = False
    index_branch: str = "main"
    custom_prompt: Optional[str] = None  # None = use review.default_prompt

    @field_validator("slug")
    @classmethod
    def clean_slug(cls, value: str) -> str:
        value = value.strip().strip("/")
        parts = value.split("/")
        if not value or any(not p or p in (".", "..") for p in parts) or any(c in value for c in " ?#%\\:"):
            raise ValueError("Use the repository's path, like owner/repo, not a link")
        return value


class GeneratePromptRequest(BaseModel):
    tech_stack: str = Field(min_length=1, max_length=2000)


class AIChoice(BaseModel):
    provider: Literal["openai", "anthropic"]
    model: str = Field(min_length=1, max_length=100)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"


# ============================================================================
# CONFIG MANAGEMENT
# ============================================================================

def load_raw_config() -> dict:
    """The file as written. This is what gets saved back, without defaults."""
    try:
        config = read_config_file(CONFIG_PATH)
    except (ConfigError, OSError) as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if not isinstance(config.get("repositories"), list):
        config["repositories"] = []
    return config


def save_config(config: dict) -> None:
    errors = [text for level, text in check_config(with_defaults(config)) if level == "error"]
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))
    try:
        # Prepared first, so an error here can't leave a half-written file.
        # Written in place: replacing a bind-mounted file breaks the mount.
        text = yaml.safe_dump(config, default_flow_style=False, sort_keys=False, allow_unicode=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(text)
    except (OSError, yaml.YAMLError) as e:
        logger.error(f"Failed to save config: {e}")
        raise HTTPException(status_code=500, detail="Failed to save config") from e


def find_repo(config: dict, slug: str) -> int:
    for i, repo in enumerate(config["repositories"]):
        if repo.get("slug") == slug:
            return i
    raise HTTPException(status_code=404, detail="Repository not found")


# ============================================================================
# DASHBOARD
# ============================================================================

@app.get("/")
def root():
    """Health check"""
    return {"status": "ok", "service": "FikaCheck Control Panel"}


@app.get("/api/dashboard")
def get_dashboard(days: int = 30) -> dict:
    """Totals for the last `days` days, or for all time with days=0."""
    return {"days": days, **summarize(metrics.reviews(days if days > 0 else None))}


@app.get("/api/repos")
def list_repos(days: int = 30) -> List[dict]:
    """All repositories with their numbers"""
    by_repo: Dict[str, List[dict]] = {}
    for entry in metrics.reviews(days if days > 0 else None):
        by_repo.setdefault(entry.get("repo"), []).append(entry)
    return [
        {**repo, "stats": summarize(by_repo.get(repo.get("slug"), []))}
        for repo in load_raw_config()["repositories"]
    ]


@app.get("/api/reviews")
def list_reviews(repo: Optional[str] = None, days: int = 30, limit: int = 100) -> List[dict]:
    """Individual reviews, newest first"""
    providers = {r.get("slug"): r.get("provider") for r in load_raw_config()["repositories"]}
    entries = [
        e for e in metrics.reviews(days if days > 0 else None) if repo is None or e.get("repo") == repo
    ]
    return [
        {
            "repo": e.get("repo"),
            "pr_id": e.get("pr_id"),
            "title": e.get("title") or "",
            "commit": (e.get("commit") or "")[:7],
            "timestamp": e.get("timestamp"),
            "ok": is_completed(e),
            "comments": e.get("comments") or 0,
            "findings": e.get("findings") or {},
            "model": e.get("model") or "",
            "cost_usd": round(review_cost_usd(e), 4),
            "url": pull_request_url(providers.get(e.get("repo")), e.get("repo"), e.get("pr_id")),
        }
        for e in reversed(entries[-max(1, min(limit, 500)):])
    ]


def pull_request_url(provider: Optional[str], slug: Optional[str], pr_id: Optional[int]) -> Optional[str]:
    """A link to the PR, or None if the address can't be worked out."""
    if not slug or not pr_id:
        return None
    git = with_defaults(load_raw_config())["git"]
    provider = provider or git.get("default_provider")
    settings = git.get(provider or "") or {}
    base = (settings.get("base_url") or "").rstrip("/")
    if provider == "github":
        owner = env("GITHUB_OWNER") or settings.get("owner")
        site = base.removesuffix("/api/v3") if base and "api.github.com" not in base else "https://github.com"
        path = "pull"
    elif provider == "gitlab":
        owner = env("GITLAB_NAMESPACE") or settings.get("namespace")
        site, path = base or "https://gitlab.com", "-/merge_requests"
    elif provider == "bitbucket":
        owner = env("BITBUCKET_WORKSPACE") or settings.get("workspace")
        site, path = "https://bitbucket.org", "pull-requests"
    else:
        return None
    if "/" not in slug:
        if not owner:
            return None
        slug = f"{owner}/{slug}"
    return f"{site}/{slug}/{path}/{pr_id}"


# ============================================================================
# REPOSITORIES
# ============================================================================

@app.post("/api/repos")
def add_repo(repo: RepoConfig) -> dict:
    """Add new repository"""
    config = load_raw_config()
    if any(existing.get("slug") == repo.slug for existing in config["repositories"]):
        raise HTTPException(status_code=400, detail="Repository slug already exists")
    config["repositories"].append(repo.model_dump())
    save_config(config)
    logger.info(f"Added repository: {repo.slug}")
    return {"status": "ok", "repo": repo.model_dump()}


@app.put("/api/repos/{slug:path}")
def update_repo(slug: str, repo: RepoConfig) -> dict:
    """
    Update a repository. Only the fields that were sent change, so settings
    the panel doesn't know about survive. The slug can't be changed.
    """
    config = load_raw_config()
    i = find_repo(config, slug)
    updated = {**config["repositories"][i], **repo.model_dump(exclude_unset=True), "slug": slug}
    config["repositories"][i] = updated
    save_config(config)
    logger.info(f"Updated repository: {slug}")
    return {"status": "ok", "repo": updated}


@app.delete("/api/repos/{slug:path}")
def delete_repo(slug: str) -> dict:
    """Remove a repository from the configuration"""
    config = load_raw_config()
    del config["repositories"][find_repo(config, slug)]
    save_config(config)
    logger.info(f"Deleted repository: {slug}")
    return {"status": "ok", "deleted": slug}


# ============================================================================
# AI MODEL
# ============================================================================

def _current_ai() -> AISettings:
    return ai_settings(with_defaults(load_raw_config()))


def _describe(model: str, overrides: Dict[str, Any]) -> dict:
    price = find_price(model, overrides)
    return {
        "model": model,
        "input_usd": price.input if price else None,
        "output_usd": price.output if price else None,
    }


@app.get("/api/ai")
def get_ai() -> dict:
    """The model in use and the ones to choose from. Keys are never returned."""
    settings = _current_ai()
    choices = {vendor: list(models) for vendor, models in MODEL_CHOICES.items()}
    if settings.model not in choices[settings.provider]:
        choices[settings.provider].insert(0, settings.model)
    return {
        "provider": settings.provider,
        "model": settings.model,
        "effort": settings.effort,
        "providers": [
            {
                "provider": vendor,
                "default_model": DEFAULT_MODELS[vendor],
                "has_key": bool(env(API_KEY_VARS[vendor])),
                "key_variable": API_KEY_VARS[vendor],
                "models": [_describe(m, settings.prices) for m in models],
            }
            for vendor, models in choices.items()
        ],
    }


@app.put("/api/ai")
def set_ai(choice: AIChoice) -> dict:
    """Switch model. The reviewer picks it up at its next poll."""
    key = API_KEY_VARS[choice.provider]
    if not env(key):
        raise HTTPException(status_code=400, detail=f"Set {key} in .env and restart first")
    config = load_raw_config()
    config["ai"] = {**(config.get("ai") or {}), **choice.model_dump()}
    save_config(config)
    logger.info(f"Model changed to {choice.provider}/{choice.model}")
    return get_ai()


@app.post("/api/generate-prompt")
def generate_prompt(request: GeneratePromptRequest) -> dict:
    """Write review instructions for a tech stack, with the configured vendor"""
    settings = _current_ai()
    try:
        backend = create_backend(
            AISettings(settings.provider, settings.prompt_generator_model, "low", 8000, prices=settings.prices)
        )
        turn = backend.complete(GENERATOR_PROMPT, f"Tech stack: {request.tech_stack}")
    except LLMError as e:
        logger.error(f"Failed to generate prompt: {e}")
        raise HTTPException(status_code=502, detail=str(e)) from e
    if turn.stop != "done" or not turn.text.strip():
        raise HTTPException(status_code=502, detail="The model gave no usable answer, try again")
    return {"custom_prompt": turn.text.strip()}


# ============================================================================
# REVIEWER CONTROL
# ============================================================================

@app.get("/api/reviewer/status")
def reviewer_status() -> dict:
    """Whether it runs, what is wrong, and what has been spent"""
    paused = is_paused()
    return {
        "paused": paused,
        "status": "paused" if paused else "running",
        **read_status(),
        "budget": budget.overview(with_defaults(load_raw_config()), metrics),
    }


@app.post("/api/reviewer/start")
def reviewer_start() -> dict:
    set_paused(False)
    logger.info("Reviewer started via Control Panel")
    return {"status": "running", "paused": False}


@app.post("/api/reviewer/pause")
def reviewer_pause() -> dict:
    set_paused(True)
    logger.info("Reviewer paused via Control Panel")
    return {"status": "paused", "paused": True}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
