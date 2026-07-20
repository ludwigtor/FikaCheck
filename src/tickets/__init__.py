"""
Ticket provider factory. Returns None when no issue tracker is configured —
reviews then run without requirements context.
"""

from typing import Any, Dict, Optional

from loguru import logger

from src.tickets.base import TicketProvider, extract_ticket_keys  # noqa: F401
from src.tickets.jira import JiraProvider

TICKET_PROVIDER_CLASSES = {
    "jira": JiraProvider,
}


def create_ticket_provider(config: Dict[str, Any]) -> Optional[TicketProvider]:
    tickets_config = config.get("tickets") or {}
    name = tickets_config.get("provider")

    if not name or name == "none":
        logger.info("No ticket provider configured — reviews will run without ticket context")
        return None

    cls = TICKET_PROVIDER_CLASSES.get(name)
    if not cls:
        raise ValueError(
            f"Unknown ticket provider '{name}' — supported: {sorted(TICKET_PROVIDER_CLASSES)}"
        )

    provider = cls(config)
    logger.info(f"Ticket provider ready: {name}")
    return provider
