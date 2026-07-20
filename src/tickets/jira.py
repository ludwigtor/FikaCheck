"""
Jira Cloud ticket provider (REST API v3).
"""

import os
from typing import Any, Dict, Optional

import requests
from loguru import logger

from src.models import Ticket
from src.tickets.base import TicketProvider

DEFAULT_FIELDS = ["summary", "description", "issuetype", "status", "priority", "assignee"]


class JiraProvider(TicketProvider):
    """Ticket provider for Jira Cloud."""

    name = "jira"

    def __init__(self, config: Dict[str, Any]):
        jira_config = (config.get("tickets") or {}).get("jira") or {}

        base_url = jira_config.get("base_url", "")
        if not base_url:
            raise ValueError("tickets.jira.base_url not set in config.yaml")
        self.base_url = base_url.rstrip("/")

        self.email = os.getenv("JIRA_EMAIL", jira_config.get("email", ""))
        api_token = os.getenv("JIRA_API_TOKEN")
        if not api_token:
            raise ValueError("JIRA_API_TOKEN environment variable not set")

        # Jira uses HTTP Basic Auth with email:token
        self.auth = (self.email, api_token)
        self.fields_to_fetch = jira_config.get("fields", DEFAULT_FIELDS)

        logger.info(f"Jira ticket provider initialized for {self.base_url}")

    def get_ticket(self, key: str) -> Optional[Ticket]:
        try:
            url = f"{self.base_url}/rest/api/3/issue/{key}"
            params = {"fields": ",".join(self.fields_to_fetch)}

            response = requests.get(url, auth=self.auth, params=params, timeout=10)
            response.raise_for_status()
            fields = response.json().get("fields", {})

            issuetype = fields.get("issuetype") or {}
            status = fields.get("status") or {}
            priority = fields.get("priority") or {}
            assignee = fields.get("assignee") or {}

            # Description can be rich text (ADF dict) or plain string
            description = fields.get("description", "")
            if isinstance(description, dict):
                description = self._extract_text_from_adf(description)

            ticket = Ticket(
                key=key,
                summary=fields.get("summary", ""),
                description=description,
                issue_type=issuetype.get("name") if isinstance(issuetype, dict) else None,
                status=status.get("name") if isinstance(status, dict) else None,
                priority=priority.get("name") if isinstance(priority, dict) else None,
                assignee=assignee.get("displayName") if isinstance(assignee, dict) else None,
            )

            logger.info(f"Fetched Jira ticket: {key} - {ticket.summary}")
            return ticket

        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                logger.warning(f"Jira issue not found: {key}")
            else:
                logger.error(f"HTTP error fetching Jira issue {key}: {e}")
            return None

        except Exception as e:
            logger.error(f"Error fetching Jira issue {key}: {repr(e)}")
            return None

    @staticmethod
    def _extract_text_from_adf(doc: dict) -> str:
        """Extract plain text from Atlassian Document Format (Jira rich text)."""
        if not isinstance(doc, dict):
            return str(doc)

        texts = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "text":
                    texts.append(node.get("text", ""))
                for child in node.get("content", []) or []:
                    walk(child)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(doc)
        return " ".join(texts).strip()

    def test_connection(self) -> bool:
        try:
            url = f"{self.base_url}/rest/api/3/myself"
            response = requests.get(url, auth=self.auth, timeout=5)
            response.raise_for_status()

            user_data = response.json()
            logger.info(f"Jira connection successful. Authenticated as: {user_data.get('displayName')}")
            return True

        except Exception as e:
            logger.error(f"Jira connection test failed: {e}")
            return False
