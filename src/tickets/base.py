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
TICKET_KEY_PATTERN = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]+-[1-9]\d*)(?![A-Za-z0-9])")

# Names that look like ticket keys but never are
NOT_A_PROJECT = {
    "AES", "CVE", "CWE", "ECMA", "GPT", "HTTP", "IEC", "ISO", "MD", "RFC", "RSA", "SHA", "SSL",
    "TLS", "UTF", "UTC", "WCAG", "X",
}


def extract_ticket_keys(pr: PRInfo, project: Optional[str] = None) -> List[str]:
    """
    Ticket keys belonging to a PR: those the git host links to it, and those
    named in its title, description or branch.

    With `project` set (ticket_project in config.yaml), only keys from that
    project are picked up from text. Separate several with commas.
    """
    wanted = {p.strip().upper() for p in (project or "").split(",") if p.strip()}
    found = set(pr.ticket_keys)
    # Branches are often lower case. Only safe to read when the project is known.
    branch = pr.source_branch.upper() if wanted else pr.source_branch
    for text in (pr.title, pr.description or "", branch):
        for key in TICKET_KEY_PATTERN.findall(text):
            name = key.rsplit("-", 1)[0]
            if name in wanted if wanted else name not in NOT_A_PROJECT:
                found.add(key)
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
