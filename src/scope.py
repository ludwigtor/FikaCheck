"""Deciding how much of a pull request to review again after new commits."""

from dataclasses import dataclass
from typing import Iterable, List, Optional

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
    provider, slug: str, pr_files: List[FileDiff], baseline: Optional[str], head_sha: str,
    left_out: Iterable[str] = (),
) -> Scope:
    """
    pr_files is the whole pull request, ignored files already removed.
    baseline is the newest commit that has been reviewed, except for the files
    in left_out. Those come along again, with their full change.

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
        waiting = set(left_out)
        files = [f if f.path in waiting else touched[f.path] for f in pr_files if f.path in waiting | set(touched)]
        note = (
            "Earlier commits in this pull request have already been reviewed. "
            "Only the newest commits are shown below."
        )
        if any(f.path in waiting for f in files):
            note += " Files that an earlier review had to leave out are shown with their full change."
        return Scope(files, whole=False, label=since, note=note)

    # A merge brings in other people's work, which would show up as if it were
    # part of this change. Use the pull request's own diff for the files touched.
    return Scope(
        [f for f in pr_files if f.path in {*touched, *left_out}],
        whole=False,
        label=f"files changed since {baseline[:7]}",
        note=(
            "Parts of this pull request have already been reviewed. Only files that changed "
            "since then are shown below, each with its full change."
        ),
    )
