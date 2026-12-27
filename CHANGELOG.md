# Changelog

## 2.0.0

**Upgrading:** your `config.yaml`, history and statistics keep working. If it names
`gpt-5.1-codex-mini`, the default in 1.0, change `ai.model`: OpenAI shut that model
down in July 2026. Run `docker compose up -d --build` afterwards.

### Added
- Claude as an alternative to OpenAI
- Reviews of only the new commits
- Spending limits per month, day and review, and a limit on reviews per hour
- Exact text search in the PR's own revision
- `review_pr.py --demo`, `main.py --check`, and dry runs that leave no trace
- Control panel: current problems, model choice, budget, all-time statistics,
  findings by severity and category, and a list of reviews with links
- Tests and CI

### Changed
- Default model is `gpt-6.2-sol`
- Findings need evidence and a high confidence, and have to be about changed code
- Suggestions (info) are hidden unless `review.min_severity` is `info`
- PRs that are too large are reviewed in part, and the summary says what was left out
- Indexing uploads only changed files, and stops when the reviewer is paused
- `test_review.py` is now `review_pr.py`
- `scripts/reset_vector_stores.py` only lists what it would delete, unless given `--yes`

### Fixed
- A failed model call was easy to miss. It is now shown in the panel, and tried again
- An expired token for one git host stopped the whole reviewer
- A diff that could not be fetched was treated as an empty one
- File paths from the model could point outside the repository
