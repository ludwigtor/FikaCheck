"""
Loading, defaulting and checking config.yaml.

`load_config` returns a complete config: every section the code reads is
present, whatever the file left out. `check_config` explains what looks
wrong in plain words, so a typo or a retired model shows up at startup
instead of as a review that never arrives.
"""

import copy
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

DEFAULT_MODELS = {
    "openai": "gpt-6.2-sol",
    "anthropic": "claude-opus-5-6",
}
API_KEY_VARS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# Models that are gone or have an announced end date, from the vendors'
# deprecation pages. Only used to warn; an unlisted model is never blocked.
MODEL_END_DATES = {
    "gpt-5.1-codex-mini": date(2026, 7, 23),
    "gpt-4o": date(2027, 1, 14),
    "gpt-4o-mini": date(2027, 1, 14),
    "gpt-4.1": date(2027, 1, 14),
    "gpt-4.1-mini": date(2027, 1, 14),
    "gpt-5.1": date(2027, 4, 1),
    "gpt-5.3-codex": date(2027, 4, 1),
    "claude-opus-4-5-20251101": date(2027, 1, 22),
    "claude-sonnet-4-5-20250929": date(2026, 11, 30),
    "claude-opus-4-1-20250805": date(2026, 8, 5),
}

DEFAULTS: Dict[str, Any] = {
    "git": {"default_provider": "github", "github": {}, "gitlab": {}, "bitbucket": {}},
    "tickets": {"provider": "none", "jira": {}},
    "ai": {
        "provider": "openai",
        "model": None,
        "effort": "medium",
        "max_output_tokens": 32000,
        "max_steps": 12,
        "prompt_generator_model": None,
        "refusal_fallback": True,
        "prices": {},
    },
    "repositories": [],
    "polling": {"interval_seconds": 300, "skip_drafts": True, "settle_minutes": 0},
    "review": {
        "max_prompt_tokens": 60000,
        "max_file_tokens": 25000,
        "min_confidence": 0.8,
        "min_severity": "warning",
        "incremental": True,
        "default_prompt": None,
        "ignore_files": [
            "*.lock", "package-lock.json", "yarn.lock", "*.min.js", "*.min.css",
            "dist/*", "build/*", "node_modules/*", ".terraform/*", "terraform.tfstate*",
        ],
    },
    "budget": {
        "monthly_usd": None,
        "daily_usd": None,
        "per_review_usd": 1.0,
        "max_reviews_per_hour": None,
    },
    "indexing": {"enabled": True, "refresh_hours": 24},
    "state": {"file": "data/reviewed_prs.json"},
    "logging": {
        "level": "INFO",
        "file": "logs/reviewer.log",
        "format": "{time:YYYY-MM-DD HH:mm:ss} | {level} | {message}",
    },
}

# Sections whose keys are free-form or documented elsewhere.
_OPEN_SECTIONS = {"git", "tickets", "repositories"}
# Accepted for configs written by earlier versions.
_LEGACY_KEYS = {"ai": {"max_tokens"}}


class ConfigError(Exception):
    """config.yaml is missing or unusable. The message is meant for people."""


@dataclass(frozen=True)
class AISettings:
    provider: str
    model: str
    effort: str = "medium"
    max_output_tokens: int = 32000
    max_steps: int = 12
    prompt_generator_model: str = ""
    refusal_fallback: bool = True
    prices: Dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


def env(name: str) -> str:
    """Environment variable, with an empty value treated as unset."""
    return (os.getenv(name) or "").strip()


def vendor_of(model: str) -> Optional[str]:
    """Which vendor a model name belongs to, or None if the name doesn't tell."""
    name = (model or "").lower()
    if name.startswith("claude"):
        return "anthropic"
    if name.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    return None


def read_config_file(path="config.yaml") -> Dict[str, Any]:
    """The file as written, without defaults. Used by whoever writes it back."""
    path = Path(path)
    if path.is_dir():
        raise ConfigError(
            f"{path} is a folder. Docker creates one when the file is missing: remove the "
            "folder, then copy config.example.yaml to config.yaml."
        )
    if not path.exists():
        raise ConfigError(f"{path} not found. Copy config.example.yaml to config.yaml first.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path} is empty or not a set of `key: value` sections.")
    return data


def with_defaults(raw: Dict[str, Any]) -> Dict[str, Any]:
    config = copy.deepcopy(DEFAULTS)
    for section, value in raw.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(config.get(section), dict):
            config[section].update(value)
        else:
            config[section] = value
    # Earlier versions called this ai.max_tokens
    ai = raw.get("ai") or {}
    if "max_tokens" in ai and "max_output_tokens" not in ai:
        config["ai"]["max_output_tokens"] = ai["max_tokens"]
    return config


def load_config(path="config.yaml") -> Dict[str, Any]:
    config = with_defaults(read_config_file(path))
    errors = [text for level, text in check_config(config) if level == "error"]
    if errors:
        raise ConfigError("; ".join(errors))
    return config


def ai_settings(config: Dict[str, Any]) -> AISettings:
    ai = config["ai"]
    provider = ai.get("provider") or "openai"
    model = ai.get("model") or DEFAULT_MODELS.get(provider, "")
    # A generator model left over from the other vendor would fail on every click
    generator = ai.get("prompt_generator_model") or model
    if vendor_of(generator) not in (None, provider):
        generator = model
    return AISettings(
        provider=provider,
        model=model,
        effort=ai.get("effort") or "medium",
        max_output_tokens=int(ai.get("max_output_tokens") or 32000),
        max_steps=int(ai.get("max_steps") or 12),
        prompt_generator_model=generator,
        refusal_fallback=bool(ai.get("refusal_fallback", True)),
        prices=ai.get("prices") or {},
    )


def check_config(config: Dict[str, Any], today: Optional[date] = None) -> List[tuple]:
    """Returns (level, message) pairs, where level is "error" or "warning"."""
    problems: List[tuple] = []
    today = today or date.today()

    settings_ok = True
    provider = config["ai"].get("provider") or "openai"
    if provider not in DEFAULT_MODELS:
        problems.append(("error", f"ai.provider is '{provider}', use one of: {', '.join(DEFAULT_MODELS)}"))
        settings_ok = False

    if settings_ok:
        try:
            settings = ai_settings(config)
        except (TypeError, ValueError):
            problems.append(("error", "ai.max_output_tokens and ai.max_steps must be whole numbers"))
        else:
            if vendor_of(settings.model) not in (None, provider):
                problems.append((
                    "error",
                    f"ai.model is '{settings.model}' but ai.provider is '{provider}'. Change one of them.",
                ))
            if settings.effort not in EFFORT_LEVELS:
                problems.append(("error", f"ai.effort is '{settings.effort}', use one of: {', '.join(EFFORT_LEVELS)}"))
            for model in sorted({settings.model, settings.prompt_generator_model}):
                end = MODEL_END_DATES.get(model)
                if end and end <= today:
                    problems.append(("warning", f"{model} was shut down on {end}. Try {DEFAULT_MODELS[provider]}."))
                elif end and (end - today).days <= 90:
                    problems.append(("warning", f"{model} shuts down on {end}. Plan to move to {DEFAULT_MODELS[provider]}."))

    seen = set()
    if not isinstance(config["repositories"], list):
        problems.append(("error", "repositories must be a list"))
    else:
        for i, repo in enumerate(config["repositories"], 1):
            slug = repo.get("slug") if isinstance(repo, dict) else None
            if not slug:
                problems.append(("error", f"repository number {i} has no slug"))
            elif slug in seen:
                problems.append(("error", f"repository '{slug}' is listed twice"))
            seen.add(slug)

    for section, value in config.items():
        if section not in DEFAULTS:
            problems.append(("warning", f"unknown section '{section}' is ignored"))
        elif isinstance(value, dict) and section not in _OPEN_SECTIONS:
            known = set(DEFAULTS[section]) | _LEGACY_KEYS.get(section, set())
            for key in sorted(set(value) - known):
                problems.append(("warning", f"unknown setting '{section}.{key}' is ignored"))
    return problems
