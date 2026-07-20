"""
Git provider factory.

Providers are created lazily — only the providers actually referenced by
enabled repositories are instantiated, so you don't need Bitbucket
credentials to run a GitHub-only setup (and vice versa).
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


def create_providers(config: Dict[str, Any]) -> Dict[str, GitProvider]:
    """
    Instantiate one provider per provider type referenced by enabled repos.

    Returns a dict {provider_name: GitProvider}. Raises if a referenced
    provider is unknown or its credentials are missing.
    """
    needed = {
        provider_name_for_repo(config, repo)
        for repo in config.get("repositories", [])
        if repo.get("enabled")
    }

    providers: Dict[str, GitProvider] = {}
    for name in sorted(needed):
        cls = PROVIDER_CLASSES.get(name)
        if not cls:
            raise ValueError(
                f"Unknown git provider '{name}' — supported: {sorted(PROVIDER_CLASSES)}"
            )
        providers[name] = cls(config)
        logger.info(f"Git provider ready: {name}")

    return providers


def get_provider_for_repo(
    providers: Dict[str, GitProvider],
    config: Dict[str, Any],
    repo_config: Dict[str, Any],
) -> GitProvider:
    name = provider_name_for_repo(config, repo_config)
    if name not in providers:
        # Repo was enabled after startup (e.g. via control panel) — create on demand
        cls = PROVIDER_CLASSES.get(name)
        if not cls:
            raise ValueError(f"Unknown git provider '{name}'")
        providers[name] = cls(config)
        logger.info(f"Git provider ready: {name}")
    return providers[name]
