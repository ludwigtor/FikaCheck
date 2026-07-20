"""
Ticket provider base class.

A TicketProvider connects FikaCheck to an issue tracker (Jira, ...) so
reviews can check the code change against the ticket's stated
requirements. The integration is optional — without one configured,
reviews simply run without requirements context.
"""

import re
from abc import ABC, abstractmethod
from typing import List, Optional

from src.models import PRInfo, Ticket

# Matches Jira-style keys like PROJ-123 or APP-4567. Linear and many other
# trackers use the same convention.
TICKET_KEY_PATTERN = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")


def extract_ticket_keys(pr_info: PRInfo) -> List[str]:
    """Find ticket keys referenced in a PR's title, description, or branch name."""
    found = set()
    for text in (pr_info.title, pr_info.description or "", pr_info.source_branch):
        found.update(TICKET_KEY_PATTERN.findall(text))
    return sorted(found)


class TicketProvider(ABC):
    """Abstract base for issue tracker integrations."""

    #: Short identifier used in config.yaml (`tickets.provider: jira`)
    name: str = "base"

    @abstractmethod
    def test_connection(self) -> bool:
        """Verify credentials work. Returns True on success."""

    @abstractmethod
    def get_ticket(self, key: str) -> Optional[Ticket]:
        """Fetch a ticket by key, or None if not found."""
