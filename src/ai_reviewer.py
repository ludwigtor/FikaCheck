"""
AI Code Reviewer — Repo-Aware Agentic Mode
Handles AI-powered code review using the OpenAI Responses API.

The reviewer runs as an agent with tools:
  - search_codebase(query) — semantic search in the vector store (if indexed);
    we call the vector store search API ourselves, so it works with EVERY
    model — no dependency on per-model hosted-tool support
  - read_file(path)        — fetches a file from the repo via the git provider
  - list_directory(path)   — lists a directory in the repo

The model decides itself which files to read for deeper context,
without the whole codebase ever being sent.

There is deliberately a single code path: plain function tools on the
Responses API. Hosted tools (file_search) and the legacy Chat Completions
API are avoided because their support varies per model family and silently
breaks when new models appear.
"""

import json
import os
from typing import Any, Dict, List, Optional

from loguru import logger
from openai import OpenAI

from src.models import CodeIssue, PRInfo, ReviewResult, Ticket

# Semantic codebase search backed by the OpenAI vector store SEARCH API.
# Exposed as a normal function tool — we run the retrieval call ourselves,
# so every model gets vector search over the indexed codebase.
TOOL_SEARCH_CODEBASE = {
    "type": "function",
    "name": "search_codebase",
    "description": (
        "Semantic search across the entire repository codebase. "
        "Use it to find type definitions, functions, interfaces, or related "
        "code that is not visible in the diff. Returns the most relevant "
        "code snippets with their file paths."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to search for, e.g. 'definition of function add' or 'user authentication middleware'",
            }
        },
        "required": ["query"],
    },
}

# Fallback tools when no vector store is available
TOOLS_FALLBACK = [
    {
        "type": "function",
        "name": "read_file",
        "description": (
            "Read the full content of a file in the repository. "
            "Use this to understand context around code changed in the diff — "
            "e.g. type definitions, interfaces, related functions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path relative to repo root, e.g. 'src/utils/sortUtils.ts'",
                }
            },
            "required": ["path"],
        },
    },
    {
        "type": "function",
        "name": "list_directory",
        "description": "List the contents of a directory in the repository.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory path relative to repo root. Use '' for root.",
                }
            },
            "required": ["path"],
        },
    },
]


def _strip_diff_prefix(path: str) -> str:
    """Strip the a/ or b/ prefix from a git diff header path."""
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


class AIReviewer:
    """AI-powered code reviewer with ticket context and repo-aware file access."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.ai_config = config["ai"]
        self.model = self.ai_config["model"]

        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ValueError("OPENAI_API_KEY environment variable not set")

        self.client = OpenAI(api_key=api_key)

        # Set per review
        self._git_provider = None
        self._repo_slug = None
        self._source_commit = None
        self._vector_store_id = None

        logger.info(f"AI Reviewer initialised — model: {self.model} (Responses API, agentic)")

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def review_code(
        self,
        pr_info: PRInfo,
        diff: str,
        repo_config: Dict[str, Any],
        tickets: List[Ticket] = None,
        git_provider=None,
    ) -> ReviewResult:
        """
        Review code changes using AI with optional ticket context and repo file access.

        Pass `git_provider` to enable repo-aware agentic mode where the model
        can read files and list directories by itself.
        """
        try:
            files_changed, lines_changed = self._extract_diff_stats(diff)

            # Store for tool callbacks
            self._git_provider = git_provider
            self._repo_slug = repo_config.get("slug", "")
            self._source_commit = pr_info.source_commit

            # Load vector store ID for this repo if available
            self._vector_store_id = self._load_vector_store_id(self._repo_slug)
            if self._vector_store_id:
                logger.info(f"Using vector store: {self._vector_store_id}")
            else:
                logger.info("No vector store found — falling back to read_file only")

            prompt = self._build_prompt(pr_info, diff, repo_config, tickets)
            token_estimate = self._estimate_tokens(prompt)
            max_tokens = self.config["review"].get("max_prompt_tokens", 30000)

            if token_estimate > max_tokens:
                logger.warning(f"Prompt too large (~{token_estimate} tokens > {max_tokens})")
                return ReviewResult(
                    summary=f"⚠️ PR too large (~{token_estimate} tokens). Please split into smaller PRs.",
                    should_approve=False,
                    has_ticket_context=bool(tickets),
                    files_changed=files_changed,
                    lines_changed=lines_changed,
                )

            logger.info(f"Sending ~{token_estimate} tokens to {self.model}")

            system_prompt = repo_config.get("custom_prompt") or self.config["review"]["default_prompt"]

            ai_output, usage = self._run_agentic_loop(system_prompt, prompt)

            result = self._parse_json_response(ai_output, tickets, diff)
            result.tokens_used = usage["total"]
            result.input_tokens = usage["input"]
            result.output_tokens = usage["output"]
            result.reasoning_tokens = usage["reasoning"]
            result.files_changed = files_changed
            result.lines_changed = lines_changed

            logger.info(
                f"AI review completed: {result.comment_count} comments, "
                f"{usage['total']} tokens "
                f"(in={usage['input']}, out={usage['output']}, reasoning={usage['reasoning']})"
            )
            return result

        except Exception as e:
            logger.error(f"Error during AI review: {e}")
            return ReviewResult(
                summary=f"❌ AI review failed: {e}",
                should_approve=False,
                has_ticket_context=bool(tickets),
            )

    # ------------------------------------------------------------------
    # Vector store helpers
    # ------------------------------------------------------------------

    def _load_vector_store_id(self, repo_slug: str) -> Optional[str]:
        """Load the vector store ID for a repo from data/vector_stores.json."""
        from pathlib import Path
        path = Path("data/vector_stores.json")
        if not path.exists():
            return None
        try:
            with open(path) as f:
                registry = json.load(f)
            return registry.get(repo_slug)
        except Exception:
            return None

    def _build_tools(self) -> list:
        """
        Build the tools list for the agentic loop.

        Plain function tools only — identical for every model:
        search_codebase when the repo has a vector store, plus
        read_file/list_directory when a git provider is available.
        """
        tools = []
        if self._vector_store_id:
            tools.append(TOOL_SEARCH_CODEBASE)
        if self._git_provider:
            tools.extend(TOOLS_FALLBACK)
        return tools

    # ------------------------------------------------------------------
    # Agentic loop (Responses API)
    # ------------------------------------------------------------------

    def _run_agentic_loop(self, system_prompt: str, user_prompt: str) -> tuple:
        """
        Run the model in an agentic loop via Responses API.

        The model can call tools as many times as it wants before producing
        its final JSON review.

        Uses store=False so OpenAI does not retain any request/response data
        on their servers. As a consequence we cannot use previous_response_id
        to chain turns — instead we accumulate the full conversation locally
        and resend it each iteration (user prompt + every function_call /
        function_call_output exchanged so far).

        Returns (final_text_output, usage_dict) where usage_dict has keys
        "input", "output", "reasoning", "total" (accumulated across iterations).
        """
        # Full conversation, grows with each iteration
        input_messages: list = [{"role": "user", "content": user_prompt}]
        usage = {"input": 0, "output": 0, "reasoning": 0, "total": 0}
        max_iterations = 8  # Safety cap on tool calls

        tools = self._build_tools()

        for iteration in range(max_iterations):
            logger.debug(f"Agentic loop iteration {iteration + 1}")

            response = self.client.responses.create(
                model=self.model,
                instructions=system_prompt,
                input=input_messages,
                tools=tools,
                max_output_tokens=self.ai_config.get("max_tokens", 16000),
                store=False,
            )
            self._accumulate_usage(usage, response.usage)

            # Check if model wants to call tools
            tool_calls = [
                item for item in response.output
                if getattr(item, "type", "") == "function_call"
            ]

            if not tool_calls:
                # No tool calls — model is done, extract text
                output_text = response.output_text or ""

                # Fallback: manually extract from output list
                if not output_text:
                    for item in response.output:
                        if hasattr(item, "content"):
                            for block in (item.content or []):
                                if hasattr(block, "text") and block.text:
                                    output_text += block.text

                logger.debug(f"Agentic loop done after {iteration + 1} iterations, {usage['total']} tokens")
                return output_text, usage

            # Append the model's tool_call items and our tool results to the
            # running conversation. With store=False we must resend everything
            # next iteration because OpenAI is not retaining state for us.
            for call in tool_calls:
                input_messages.append({
                    "type": "function_call",
                    "call_id": call.call_id,
                    "name": call.name,
                    "arguments": call.arguments,
                })

            for call in tool_calls:
                result = self._handle_tool_call(call.name, json.loads(call.arguments))
                input_messages.append({
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": json.dumps(result),
                })
                logger.info(
                    f"Tool called: {call.name}({call.arguments[:80]}...)"
                    if len(call.arguments) > 80
                    else f"Tool called: {call.name}({call.arguments})"
                )

        logger.warning(f"Agentic loop hit max iterations ({max_iterations})")
        return "", usage

    def _handle_tool_call(self, name: str, args: Dict) -> Any:
        """Execute a tool call and return the result."""
        if name == "search_codebase":
            return self._search_codebase(args.get("query", ""))

        if not self._git_provider:
            return {"error": "No git provider available"}

        if name == "read_file":
            path = args.get("path", "")
            content = self._git_provider.get_file_content(
                self._repo_slug, path, self._source_commit
            )
            if content is None:
                return {"error": f"File not found: {path}"}
            if len(content) > 20000:
                logger.debug(f"Truncating {path} from {len(content)} to 20000 chars")
                content = content[:20000] + "\n... [truncated]"
            return {"path": path, "content": content}

        elif name == "list_directory":
            path = args.get("path", "")
            entries = self._git_provider.list_directory(
                self._repo_slug, path, self._source_commit
            )
            if entries is None:
                return {"error": f"Directory not found: {path}"}
            return {"path": path, "entries": entries}

        return {"error": f"Unknown tool: {name}"}

    # ------------------------------------------------------------------
    # Vector store search (powers the search_codebase tool)
    # ------------------------------------------------------------------

    def _search_codebase(self, query: str) -> Dict:
        """
        Run a semantic search against the repo's vector store via the
        vector store SEARCH API and return the top snippets.
        """
        if not self._vector_store_id:
            return {"error": "No vector store available for this repository"}
        try:
            page = self.client.vector_stores.search(
                vector_store_id=self._vector_store_id,
                query=query,
                max_num_results=6,
            )
            results = []
            for item in page.data:
                text = "".join(
                    getattr(part, "text", "") or "" for part in (item.content or [])
                )
                attributes = getattr(item, "attributes", None) or {}
                results.append({
                    # Real repo path is stored as a file attribute at index time
                    "path": attributes.get("path", getattr(item, "filename", "")),
                    "score": round(getattr(item, "score", 0.0) or 0.0, 3),
                    "content": text[:2000],
                })
            return {"query": query, "results": results}
        except Exception as e:
            logger.warning(f"Vector store search failed: {e}")
            return {"error": f"Search failed: {e}"}

    @staticmethod
    def _accumulate_usage(acc: dict, response_usage) -> None:
        """
        Add a single response's usage object into the running accumulator.

        Responses API names: input_tokens, output_tokens, total_tokens,
        and output_tokens_details.reasoning_tokens for reasoning models.
        Falls back gracefully for older / non-reasoning models.
        """
        if response_usage is None:
            return
        input_t = getattr(response_usage, "input_tokens", 0) or 0
        output_t = getattr(response_usage, "output_tokens", 0) or 0
        total_t = getattr(response_usage, "total_tokens", input_t + output_t) or 0
        reasoning_t = 0
        details = getattr(response_usage, "output_tokens_details", None)
        if details is not None:
            reasoning_t = getattr(details, "reasoning_tokens", 0) or 0
        acc["input"] += input_t
        acc["output"] += output_t
        acc["reasoning"] += reasoning_t
        acc["total"] += total_t

    # ------------------------------------------------------------------
    # Prompt building
    # ------------------------------------------------------------------

    def _build_prompt(
        self,
        pr_info: PRInfo,
        diff: str,
        repo_config: Dict[str, Any],
        tickets: Optional[List[Ticket]],
    ) -> str:
        parts = [
            "# CODE REVIEW REQUEST",
            "",
            f"## Pull Request: {pr_info.title}",
            f"Author: {pr_info.author}",
            f"Branch: {pr_info.source_branch} → {pr_info.destination_branch}",
        ]

        if pr_info.description:
            parts.append(f"\n## PR Description\n{pr_info.description}")

        if tickets:
            parts.append("\n## LINKED TICKET CONTEXT")
            parts.append("The following issue tracker tickets are linked to this PR:")
            parts.append("")
            for ticket in tickets:
                parts.append(ticket.to_context_string())
                parts.append("")
            parts.append("IMPORTANT: Verify that the code changes align with the requirements in the ticket(s).")
            parts.append("")
        else:
            parts.append("\n⚠️ NO TICKET LINKED — Reviewing without context of requirements.")
            parts.append("")

        parts.append("## CODE CHANGES (Git Diff)")
        parts.append("```diff")
        parts.append(diff)
        parts.append("```")
        parts.append("")

        if self._vector_store_id:
            parts.append("## REPO-AWARE MODE (Vector Search)")
            parts.append("You have search access to the full repository codebase via tools:")
            parts.append("- search_codebase(query) — semantic search across the entire indexed codebase;")
            parts.append("  returns the most relevant code snippets with file paths")
            parts.append("- read_file(path) — read the full content of a specific file")
            parts.append("- list_directory(path) — explore the directory structure")
            parts.append("Use search_codebase to find type definitions, functions, and related code")
            parts.append("not visible in the diff, then read_file for complete file content.")
            parts.append("Limit to 3-4 searches/reads — focus on what is most relevant to the diff.")
            parts.append("")
        elif self._git_provider:
            parts.append("## REPO-AWARE MODE")
            parts.append("You have access to the full repository via tools:")
            parts.append("- read_file(path) — read any file in the repo for context")
            parts.append("- list_directory(path) — explore the directory structure")
            parts.append("Use these tools when you need to understand types, interfaces, or related code")
            parts.append("that is not visible in the diff but is relevant to your review.")
            parts.append("Limit file reads to maximum 3-4 files — focus on what's most relevant.")
            parts.append("")

        parts.append("CRITICAL INSTRUCTIONS:")
        parts.append("- ONLY flag issues in lines marked with + or - in the diff")
        parts.append("- File paths and line numbers MUST exist in the diff")
        parts.append("- If no issues found in the actual changes, return empty issues array")
        parts.append("")
        parts.append("WHEN READING RELATED FILES FOR CONTEXT:")
        parts.append("- Pay attention to optional fields (e.g. `name?: string` in TypeScript, `Optional[str]` in Python)")
        parts.append("  that are accessed without null/undefined checks in the changed code")
        parts.append("- Even if a function has a fallback for known values, dynamic or user-supplied data")
        parts.append("  (e.g. parsed from JSON, loaded from a database or API) may omit those fields entirely")
        parts.append("- Accessing .property on a potentially undefined/null value is a bug regardless of fallbacks")
        parts.append("")
        parts.append("Please review the code changes and provide feedback as JSON.")

        return "\n".join(parts)

    # ------------------------------------------------------------------
    # Response parsing
    # ------------------------------------------------------------------

    def _parse_json_response(
        self,
        response: str,
        tickets: Optional[List[Ticket]],
        diff: str = "",
    ) -> ReviewResult:
        cleaned = response.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            cleaned = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse AI JSON response: {e}")
            logger.debug(f"Raw response was: {response}")
            return ReviewResult(
                summary="❌ Failed to parse AI response",
                should_approve=False,
                has_ticket_context=bool(tickets),
            )

        # Build set of files in diff for hallucination filtering.
        # Include both the a/ and b/ paths — on renames they differ and the
        # model refers to the new (b/) path.
        files_in_diff = set()
        for line in diff.split("\n"):
            if line.startswith("diff --git"):
                parts = line.split()
                for part in parts[2:4]:
                    files_in_diff.add(_strip_diff_prefix(part))

        if "issues" in data and isinstance(data["issues"], list):
            issues = []
            for issue_data in data["issues"]:
                try:
                    issue = CodeIssue(**issue_data)
                    if files_in_diff and issue.file_path not in files_in_diff:
                        logger.warning(f"Skipping hallucinated file: {issue.file_path}")
                        continue
                    issues.append(issue)
                except Exception as exc:
                    logger.warning(f"Skipping invalid issue: {exc}")

            has_critical = any(i.severity == "critical" for i in issues)
            should_approve = not has_critical and len(issues) < 5

            return ReviewResult(
                summary=f"Found {len(issues)} issue{'s' if len(issues) != 1 else ''}" if issues else "No issues found",
                issues=issues,
                should_approve=should_approve,
                has_ticket_context=bool(tickets),
                ticket_keys=[t.key for t in tickets] if tickets else [],
            )

        logger.error(f"AI response missing 'issues' array. Keys: {list(data.keys())}")
        return ReviewResult(
            summary="❌ AI returned invalid format",
            should_approve=False,
            has_ticket_context=bool(tickets),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _estimate_tokens(self, text: str) -> int:
        try:
            import tiktoken
            try:
                encoding = tiktoken.encoding_for_model(self.model)
            except KeyError:
                encoding = tiktoken.get_encoding("cl100k_base")
            return len(encoding.encode(text))
        except Exception:
            return len(text) // 4

    def _extract_diff_stats(self, diff: str) -> tuple:
        files = set()
        lines_added = lines_removed = 0
        for line in diff.split("\n"):
            if line.startswith("diff --git"):
                parts = line.split()
                if len(parts) >= 3:
                    files.add(_strip_diff_prefix(parts[2]))
            elif line.startswith("+") and not line.startswith("+++"):
                lines_added += 1
            elif line.startswith("-") and not line.startswith("---"):
                lines_removed += 1
        return len(files), lines_added + lines_removed
