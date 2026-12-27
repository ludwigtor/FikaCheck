"""Deciding how much of a pull request to review again after new commits."""

from dataclasses import dataclass
from typing import List, Optional

from src.diffs import FileDiff, parse_diff


@dataclass
class Scope:
    files: List[FileDiff]
    #: False if earlier reviews cover the rest of the pull request
    whole: bool = True
    #: For the summary comment, e.g. "changes since a1b2c3d"
    label: str = ""
    #: For the model
    note: str = ""


def decide_scope(
    provider, slug: str, pr_files: List[FileDiff], baseline: Optional[str], head_sha: str
) -> Scope:
    """
    pr_files is the whole pull request, ignored files already removed.
    baseline is the newest commit that has been reviewed.

    Only what is new is reviewed when that can be told apart safely. When in
    doubt, the whole pull request is reviewed again.
    """
    everything = Scope(pr_files)
    if not baseline or baseline == head_sha:
        return everything
    changes = provider.get_changes_since(slug, baseline, head_sha)
    if changes.kind == "unknown":
        return everything

    since = f"changes since {baseline[:7]}"
    touched = {f.path: f for f in parse_diff(changes.diff)}
    if changes.kind == "linear":
        in_pr = {f.path for f in pr_files}
        return Scope(
            [f for path, f in touched.items() if path in in_pr],
            whole=False,
            label=since,
            note=(
                "Earlier commits in this pull request have already been reviewed. "
                "Only the newest commits are shown below."
            ),
        )

    # A merge brings in other people's work, which would show up as if it were
    # part of this change. Use the pull request's own diff for the files touched.
    return Scope(
        [f for f in pr_files if f.path in touched],
        whole=False,
        label=f"files changed since {baseline[:7]}",
        note=(
            "Parts of this pull request have already been reviewed. Only files that changed "
            "since then are shown below, each with its full change."
        ),
    )
