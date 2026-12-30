"""
Git provider factory.

Providers are created the first time a repository needs them, so you don't
need Bitbucket credentials to run a GitHub-only setup (and vice versa).
"""

from typing import Any, Dict

from loguru import logger

from src.providers.base import GitProvider
from src.providers.bitbucket import BitbucketProvider
from src.providers.github import GitHubProvider
from src.providers.gitlab import GitLabProvider

PROVIDER_CLASSES = {
    "github": GitHubProvider,
    "gitlab": GitLabProvider,
    "bitbucket": BitbucketProvider,
}

DEFAULT_PROVIDER = "github"


def get_default_provider_name(config: Dict[str, Any]) -> str:
    return (config.get("git") or {}).get("default_provider", DEFAULT_PROVIDER)


def provider_name_for_repo(config: Dict[str, Any], repo_config: Dict[str, Any]) -> str:
    return repo_config.get("provider") or get_default_provider_name(config)


def get_provider_for_repo(
    providers: Dict[str, GitProvider],
    config: Dict[str, Any],
    repo_config: Dict[str, Any],
) -> GitProvider:
    """Raises ValueError if the provider is unknown or lacks credentials."""
    name = provider_name_for_repo(config, repo_config)
    if name not in providers:
        cls = PROVIDER_CLASSES.get(name)
        if not cls:
            raise ValueError(f"Unknown git provider '{name}', use one of: {', '.join(PROVIDER_CLASSES)}")
        providers[name] = cls(config)
        logger.info(f"Git provider ready: {name}")
    return providers[name]
