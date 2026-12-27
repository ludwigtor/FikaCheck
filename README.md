# FikaCheck ☕📋

<p align="center">
  <img src="img/logo.png" alt="FikaCheck" width="380">
</p>

[![CI](https://github.com/ludwigtor/FikaCheck/actions/workflows/ci.yml/badge.svg)](https://github.com/ludwigtor/FikaCheck/actions/workflows/ci.yml)

**Self-hosted AI code reviewer for GitHub, GitLab, and Bitbucket.** Your pull requests get reviewed while you have fika.

FikaCheck polls your repositories for open pull requests, reviews the changes with an OpenAI or Claude model that looks things up in the rest of your codebase, and posts inline comments + a summary directly on the PR. It runs entirely on your own infrastructure — no webhooks, no inbound traffic, works behind corporate firewalls.

```
☕ FikaCheck Review

⚠️ 1 issue found

🔴 Critical
- Customer name is pasted into the SQL query in shop/orders.py

---
Reviewed 2 files, 9 changed lines. Commit c0ffee1.

🤖 Written by AI. Always verify with a human review.
```

**See it work in a minute**, without keys, configuration or cost:

```bash
pip install -r requirements.txt
python review_pr.py --demo
```

## Why polling instead of webhooks?

Most review bots need a public endpoint for webhooks. FikaCheck instead polls the git host API on an interval (default: 5 minutes). That means:

- **Works behind firewalls** — no inbound traffic, no ngrok, no reverse proxy
- **No git host admin access needed** — a PAT with repo + PR permissions is enough
- **Trivial to self-host** — `docker compose up -d` on any box that has outbound internet

## Features

**Reviews**
- GitHub, GitLab and Bitbucket Cloud, mixed freely
- OpenAI or Claude, switched in the control panel
- Inline comments on the right line, plus a summary on the PR
- Per-repo prompts, written by you or generated from a tech stack description
- After the first review, only new commits are reviewed. A merge from the main branch doesn't bring other people's work into the review, and a rebase leads to a full one

**Few false alarms**
- The model has to look things up in your code before it may report anything
- Every finding needs evidence and a confidence. Weak ones, and ones about lines the PR doesn't touch, are dropped and logged
- Style, formatting and naming are off limits. Suggestions (🔵) are hidden unless you ask for them

**Codebase awareness**
- `read_file`, `list_directory` and exact text search, in the PR's own revision
- Optional semantic search through an OpenAI vector store

**Ticket context (optional)**
- Finds Jira keys like `PROJ-123` in the title, branch and description, and compares the change with the ticket

**Operations**
- Spending limits per month, day and review
- Control panel with start/pause, repositories, model choice, statistics, and a clear message when something is wrong
- Starts paused, and leaves PRs that were already open alone
- Temporary errors are retried. An expired token for one git host doesn't stop the others

## Architecture

```
┌─────────────────────────────── your server ───────────────────────────────┐
│                                                                            │
│  ┌─────────────────┐   ┌──────────────────────┐   ┌─────────────────────┐ │
│  │ fikacheck-      │   │ fikacheck-control-api │   │ fikacheck-control-  │ │
│  │ reviewer        │   │ (FastAPI)             │◄──│ web (React + nginx) │ │
│  │ (polling loop)  │   └──────────┬───────────┘   └─────────────────────┘ │
│  └────────┬────────┘              │                        :8080          │
│           │      shared config.yaml + data/ (bind mounts)                 │
│           └───────────────────────┘                                       │
└──────────┬───────────────────┬───────────────────┬────────────────────────┘
           ▼                   ▼                   ▼
   GitHub/GitLab/Bitbucket   Jira (optional)     OpenAI or Claude
     (PRs, diffs, files)     (ticket context)    (reviews)
```

Every poll: fetch open PRs → skip reviewed commits → check the budget → fetch the diff → review → filter the findings → post → record.

## Quick start

**Prerequisites:** Docker + Docker Compose, an API key from [OpenAI](https://platform.openai.com/api-keys) or [Anthropic](https://platform.claude.com/settings/keys), and a token for your git host:

- **GitHub** — fine-grained PAT with *Pull requests: Read & Write* and *Contents: Read* (or classic token with `repo` scope)
- **GitLab** — personal access token with the `api` scope
- **Bitbucket Cloud** — API token with `read:repository`, `read:pullrequest`, `write:pullrequest`

```bash
git clone https://github.com/ludwigtor/FikaCheck.git
cd FikaCheck

# 1. Credentials
cp .env.example .env       # fill in one AI key + your git host token(s)

# 2. Configuration
cp config.example.yaml config.yaml   # add your repos (or do it in the UI later)
                                     # using Claude? set ai.provider and ai.model

# 3. Run
docker compose up -d
```

Open **http://localhost:8080**, add a repository, and press **▶ Start**.

To test keys and connections:

```bash
docker compose run --rm reviewer python main.py --check
```

## Configuration

All configuration lives in `config.yaml` (gitignored — see [config.example.yaml](config.example.yaml) for the full annotated reference). The reviewer reloads it every poll cycle, so control panel changes apply without restarts.

### Model

```yaml
ai:
  provider: openai       # or anthropic
  model: gpt-6.2-sol     # or claude-opus-5-6
  effort: medium
```

| Model | Input / output, USD per million tokens |
|---|---|
| `gpt-6.2-sol` (default) | $2 / $10 |
| `gpt-6-luna` | $0.10 / $0.50 |
| `claude-opus-5-6` (default for Claude) | $4 / $20 |
| `claude-sonnet-5-6` | $2 / $10 |
| `claude-haiku-5-5` | $0.10 / $0.50, five times that for long prompts |

Prices as of December 2026. Other models from the two vendors work too. If FikaCheck doesn't know the price of one, set it under `ai.prices`. Until then it is counted as the most expensive one.

With Claude, *refusal fallback* is on: if the chosen model's safety filter declines a review, another Claude model may take over. Turn it off with `ai.refusal_fallback: false`.

### Budget

```yaml
budget:
  monthly_usd: 25
  per_review_usd: 1.0
```

When a limit is reached, reviews wait and the panel says so. Nothing is lost. The amounts are calculated from the token usage the vendor reports, so treat the vendor's invoice as the truth, and set a limit there as well.

### Repositories

```yaml
git:
  default_provider: github
  github:
    owner: your-username        # optional — or use owner/repo slugs
  gitlab:
    namespace: your-group       # optional — or use group/project slugs
  bitbucket:
    workspace: your-workspace

repositories:
- name: My Web App
  slug: your-username/webapp    # GitHub: owner/repo
  provider: github
  enabled: true
  auto_approve: false           # approve when no critical issues found
  index_branch: main            # branch indexed for codebase-aware search
  custom_prompt: |              # per-repo prompt (null = default_prompt)
    You are a thorough code reviewer for TypeScript, React, Node.js...

- name: Internal Tool
  slug: your-group/internal-tool  # GitLab: project path (subgroups work)
  provider: gitlab
  enabled: true

- name: Legacy Service
  slug: legacy-service          # Bitbucket: slug within the workspace
  provider: bitbucket
  enabled: true
```

You only need credentials for the providers you actually use — a GitHub-only setup never asks for Bitbucket tokens.

### Jira integration (optional)

```yaml
tickets:
  provider: jira
  jira:
    base_url: https://your-company.atlassian.net
    email: you@company.com      # + JIRA_API_TOKEN in .env
```

With this enabled, a PR titled `PROJ-123: Add rate limiting` gets reviewed *against the ticket*: the model receives the ticket summary, description, type, status and priority, and flags changes that don't match the stated scope. Set `provider: none` to run without it.

### Custom prompts per repo

Each repo can have its own review prompt describing the tech stack and what to flag or ignore. The control panel can generate one: enter a tech stack like `Java, Spring Boot, PostgreSQL`, click **🪄 Generate Custom Prompt**, review, save. The rules about evidence and what not to flag always apply on top.

## Severity tiers

| Tier | Meaning | Examples |
|------|---------|----------|
| 🔴 Critical | Block merge — real production impact | Hardcoded secrets, SQL injection, auth bypass, `Action: "*"` IAM |
| 🟡 Warning | Request changes — real but non-blocking | Unhandled exceptions, N+1 queries, missing input validation |
| 🔵 Info | Suggestion, hidden by default | Duplicated logic, outdated dependencies |

Set `review.min_severity: info` to see suggestions too, or `critical` for the bare minimum. `review.min_confidence` decides how sure the model has to be.

## Semantic code search (optional)

With `OPENAI_API_KEY` set, the source of enabled repositories is uploaded to an OpenAI vector store, so that the model can search by meaning. It works with Claude reviews too. It is refreshed daily, and only changed files are uploaded. Turn it off with `indexing.enabled: false`. Exact text search works either way.

```bash
docker exec fikacheck-reviewer python indexer.py --list          # show the vector stores
docker exec fikacheck-reviewer python indexer.py --repo my-repo  # refresh one now
docker exec fikacheck-reviewer python scripts/reset_vector_stores.py        # show what a reset deletes
docker exec fikacheck-reviewer python scripts/reset_vector_stores.py --yes  # delete
```

## Trying things out safely

| Command | Calls a model | Posts | Saves |
|---|---|---|---|
| `python review_pr.py --demo` | no | no | no |
| `python review_pr.py --repo me/app --pr 12 --dry-run` | no | no | no |
| `python main.py --once --dry-run` | no | no | no |
| `python main.py --check` | no | no | no |
| `python review_pr.py --repo me/app --pr 12` | **yes, billed** | no | no |

The dry run of a pull request prints exactly what would be sent, and roughly what it would cost.

## Cost

It depends on the size of your PRs, how much the model looks up, and the model. Do a dry run for the size of the first request, then one billed `review_pr.py`, which prints its actual cost. Every review's token usage and cost is logged in `metrics/`.

**Reviewing a public repository?** Anyone can open a pull request there, and each one costs you money. Set a budget.

## Privacy

- Diffs, and the files the model looks up, are sent to the vendor you choose. Nothing else leaves your server, apart from the semantic index if you use it
- Source code is kept in memory during a review and never written to disk
- OpenAI requests use `store=false`. OpenAI may still keep abuse monitoring logs for a limited time, depending on your agreement
- `claude-opus-5-6` requires 30-day data retention at Anthropic. With a zero data retention agreement, use `claude-opus-5-5`
- The semantic index is stored at OpenAI until you delete it

## Persistent data

| Path | Contents |
|------|----------|
| `config.yaml` | Repos, prompts, settings (control panel writes here) |
| `data/` | Review state, pause state, current problems, index registry |
| `metrics/` | Daily review/indexing logs (JSONL) powering the dashboard |
| `logs/` | Application logs |

All host-mounted — they survive restarts, rebuilds, and reboots. Back up with `tar -czf backup.tar.gz config.yaml .env data/ metrics/`.

## FAQ

**Will it spam my open PRs when I first enable it?**
No. The first time FikaCheck sees a repo — on install or when you add one later — its currently open PRs are bootstrapped as "seen". Only new PRs and new commits get reviewed.

**What triggers a re-review?**
A new commit on the PR. Changes to the title, description or reviewers don't. A review that failed is also tried again when you change model.

**Auto-approve doesn't work?**
Git hosts refuse self-approval — if the token belongs to the same account that opened the PR, the approve call is rejected (GitHub returns 422). Run FikaCheck with its own bot account for `auto_approve` to work.

Think twice before using it where outsiders can open PRs. The text of a pull request is input to the model, and could be written to talk it into a clean review.

**Can I run it without the control panel?**
Yes — the reviewer container is self-sufficient. But note it starts paused; either use the panel once or write `{"paused": false}` to `data/reviewer_state.json`.

**Is the control panel authenticated?**
Set `PANEL_PASSWORD` in `.env` and the panel requires a password (sent as a Bearer token on every API call). Left empty, auth is disabled — then keep it on a trusted network, or put it behind a reverse proxy with authentication.

**GitHub Enterprise / self-managed GitLab / Bitbucket Server?**
GitHub Enterprise works via `git.github.base_url`, self-managed GitLab via `git.gitlab.base_url`. Bitbucket Server/Data Center (self-hosted) has a different API than Bitbucket Cloud and isn't supported yet — contributions welcome.

## Development

```bash
pip install -r requirements-dev.txt
pytest
ruff check .

cd control_panel/frontend
npm ci && npm test
npm start     # the panel, against the API from docker compose
```

The tests need no keys and cost nothing. They run against a local fake of each service, ignore your `.env`, and refuse to use a real key or contact another machine. CI runs them on Python 3.11 to 3.13, builds the Docker images, and runs the demo in a container without network.

Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
