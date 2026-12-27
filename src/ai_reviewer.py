"""
The review itself: one conversation in which the model looks things up in
the repository until it is ready to answer.

Vendor details live in src/llm, and what happens to the result (comments,
approval, bookkeeping) in src/pipeline.
"""

from typing import Any, Dict, List, Optional

from loguru import logger

from src.code_search import SemanticIndex
from src.diffs import FileDiff, estimate_tokens, select_files
from src.findings import UnreadableAnswer, parse_answer, select_findings
from src.llm.base import LLMBackend, LLMError, Usage
from src.models import PRInfo, ReviewResult, Ticket
from src.prompts import ANSWER_NOW, ANSWER_SCHEMA, CHECK_FIRST, review_request, system_prompt
from src.repo_tools import RepoTools


class AIReviewer:
    def __init__(self, config: Dict[str, Any], backend: LLMBackend, index: Optional[SemanticIndex] = None):
        self.config = config
        self.backend = backend
        self.index = index

    def review(
        self,
        pr: PRInfo,
        files: List[FileDiff],
        repo_config: Dict[str, Any],
        provider,
        tickets: Optional[List[Ticket]] = None,
        scope_note: str = "",
    ) -> ReviewResult:
        """Never raises for a failed review: the result says what went wrong."""
        rules = self.config["review"]
        selection = select_files(files, rules["max_prompt_tokens"], rules["max_file_tokens"])
        result = ReviewResult(
            files_changed=len(selection.files),
            lines_changed=sum(f.added + f.removed for f in selection.files),
            left_out=selection.left_out,
            model=self.backend.model,
        )
        if not selection.files:
            return result

        tools = RepoTools(provider, repo_config["slug"], pr.source_commit, self.index, rules["ignore_files"])
        system = system_prompt(repo_config.get("custom_prompt") or rules["default_prompt"], tools.names)
        request = review_request(pr, selection.files, tickets or [], selection.left_out, scope_note)
        logger.info(
            f"Asking {self.backend.model} to review {len(selection.files)} files, "
            f"about {estimate_tokens(system + request)} tokens"
        )

        usage = Usage()
        try:
            answer = self._converse(system, request, tools, usage)
            raw = parse_answer(answer)
        except LLMError as e:
            result.status, result.error, result.error_kind = "failed", str(e), e.kind
        except UnreadableAnswer as e:
            result.status, result.error, result.error_kind = "failed", str(e), "transient"
        else:
            result.issues, result.dropped = select_findings(
                raw, selection.files, rules["min_confidence"], rules["min_severity"]
            )
            if result.issues and not tools.calls:
                logger.warning("The model reported problems without looking anything up")

        result.lookups = tools.calls
        result.input_tokens = usage.input
        result.cached_tokens = usage.cached
        result.cache_write_tokens = usage.cache_write
        result.output_tokens = usage.output
        result.reasoning_tokens = usage.reasoning
        result.cost_usd = round(usage.cost_usd, 6)
        logger.info(
            f"Review {result.status}: {len(result.issues)} findings kept, {len(result.dropped)} dropped, "
            f"{tools.calls} lookups, {usage.input} tokens in ({usage.cached} cached), "
            f"{usage.output} out, ${usage.cost_usd:.4f}"
        )
        return result

    def _converse(self, system: str, request: str, tools: RepoTools, usage: Usage) -> str:
        """Run the conversation to its final answer. Adds to `usage` as it goes."""
        conversation = self.backend.start(system, tools.definitions, ANSWER_SCHEMA)
        conversation.send(request)
        limit = self.config["budget"].get("per_review_usd")
        max_steps = max(2, self.config["ai"]["max_steps"])
        reminded = retried = False
        mode = "required"

        for step in range(1, max_steps + 1):
            if mode != "none" and step > 1 and (step == max_steps or (limit and usage.cost_usd >= limit * 0.8)):
                logger.info("Asking for the final answer: step or cost limit reached")
                conversation.send(ANSWER_NOW)
                mode = "none"

            turn = conversation.step(mode)
            usage.add(turn.usage)

            if turn.stop == "bad_schema":
                if retried:
                    raise LLMError("transient", "the model could not produce an answer in the right format")
                retried = True
                continue
            if turn.stop == "refused":
                raise LLMError("permanent", "the model declined to review this change")
            if turn.stop == "length":
                raise LLMError(
                    "permanent", "the answer was cut off. Raise ai.max_output_tokens in config.yaml."
                )
            if turn.stop == "tools":
                conversation.add_tool_results([tools.run(call) for call in turn.tool_calls])
                mode = "auto"
                continue

            # Some models can't be forced to look things up. If one reports
            # problems without having checked, ask it to check, once.
            if not tools.calls and not reminded and mode != "none" and step < max_steps:
                if _has_findings(turn.text):
                    reminded = True
                    conversation.send(CHECK_FIRST)
                    continue
            return turn.text
        raise LLMError("transient", f"no answer after {max_steps} steps")


def _has_findings(text: str) -> bool:
    try:
        return bool(parse_answer(text))
    except UnreadableAnswer:
        return False
