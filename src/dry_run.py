"""Stand-ins that let the real program run without leaving a trace."""

from typing import List

from src.llm.scripted import ScriptedBackend


class DryRunProvider:
    """Reads through the real git provider, prints what would be posted."""

    def __init__(self, provider, out=print):
        self._provider = provider
        self._out = out
        self.comments: List[str] = []

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def post_comment(self, repo_slug, pr_id, comment, **_):
        self._show(f"comment on {repo_slug} #{pr_id}", comment)
        return True

    def post_inline_comment(self, repo_slug, pr_id, file_path, line_number, comment, **_):
        self._show(f"comment on {repo_slug} #{pr_id}, {file_path}:{line_number}", comment)
        return True

    def approve_pull_request(self, repo_slug, pr_id):
        self._show(f"approval of {repo_slug} #{pr_id}", "")
        return True

    def _show(self, what: str, body: str) -> None:
        self.comments.append(body)
        self._out(f"\n--- would post: {what} ---\n{body}")


def silent_backend(model: str) -> ScriptedBackend:
    """Answers "no findings" without contacting a model."""
    return ScriptedBackend(model=model)
