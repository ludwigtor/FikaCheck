# Changelog

## 2.0.0

If your `config.yaml` says `gpt-5.1-codex-mini`, change it. OpenAI has shut that model down.

- Claude works as well as OpenAI
- Can run in GitHub Actions as a required check
- Only new commits are reviewed after the first time
- Fewer false alarms: findings need evidence, and suggestions are hidden by default
- Optional limit on reviews per hour
- The control panel shows what is wrong, lets you choose model and lists reviews
- One expired token no longer stops everything
- The control panel shows the right time when it runs in Docker
- `test_review.py` is now `review_pr.py`
- `reset_vector_stores.py` needs `--yes` to delete
