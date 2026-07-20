# FikaCheck ☕📋

<p align="center">
  <img src="img/logo.png" alt="FikaCheck" width="380">
</p>

**Self-hosted AI code reviewer for GitHub, GitLab, and Bitbucket.** Your pull requests get reviewed while you have fika.

FikaCheck polls your repositories for open pull requests, reviews the changes with an LLM that can read the rest of your codebase for context, and posts inline comments + a summary directly on the PR. It runs entirely on your own infrastructure — no webhooks, no inbound traffic, works behind corporate firewalls.

```
☕ FikaCheck Review

⚠️ 2 issues found - Please review

🔴 1 Critical
- Hardcoded API key in `src/config.ts`

🟡 1 Warnings
- Unhandled promise rejection in fetchUsers

---
Reviewed: 4 files, 182 lines changed
📊 Commit: `a1b2c3d`

🤖 Always verify with human review
```

## Why polling instead of webhooks?

Most review bots need a public endpoint for webhooks. FikaCheck instead polls the git host API on an interval (default: 5 minutes). That means:

- **Works behind firewalls** — no inbound traffic, no ngrok, no reverse proxy
- **No git host admin access needed** — a PAT with repo + PR permissions is enough
- **Trivial to self-host** — `docker compose up -d` on any box that has outbound internet

## Features

**Review engine**
- Reviews PRs on GitHub, GitLab, and Bitbucket Cloud (mix freely, per repo)
- Three-tier severity model: 🔴 Critical (block merge) / 🟡 Warning (request changes) / 🔵 Info (suggestion)
- Inline comments at file/line level plus a PR summary comment
- Per-repo prompts tuned to each tech stack — or auto-generated from a stack description
- Tracks state by commit SHA: new commits trigger a re-review, metadata changes don't
- Hallucination filter: comments referencing files not in the diff are dropped
- Signal over noise: the prompts explicitly forbid style/formatting/naming nits

**Codebase awareness**
- The model reviews agentically — it can `read_file` / `list_directory` in your repo during the review to understand types, interfaces, and related code beyond the diff
- Optional: each repo is indexed into an OpenAI vector store, giving the model semantic search across the full codebase via a `search_codebase` tool (re-indexed weekly, new repos indexed automatically)

**Issue tracker context (optional)**
- Connect Jira and FikaCheck detects ticket keys (`PROJ-123`) in PR titles, branches, and descriptions, fetches the ticket, and verifies the change matches the stated requirements
- No tracker configured? Reviews simply run without requirements context

**Operations**
- Web control panel: play/pause, add/edit repos, generate prompts, 30-day dashboard (PRs reviewed, issues found, hours saved)
- Starts paused — nothing is posted until you press Start
- Bootstrap mode: the first time a repo is seen — on install or when added later — its existing open PRs are marked as seen, so enabling FikaCheck never floods a backlog with comments
- Rate-limit aware (honors Retry-After), automatic state cleanup for closed PRs

**Privacy**
- Every OpenAI call uses `store=false` — request/response content is not retained
- Code is processed in-memory for the active request only; nothing else leaves your server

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
   GitHub/GitLab/Bitbucket   Jira (optional)     OpenAI API
     (PRs, diffs, files)     (ticket context)    (review + vector search)
```

Every poll cycle: fetch open PRs → skip already-reviewed SHAs → fetch diff → fetch linked tickets → agentic AI review → post inline + summary comments → record state and metrics.

## Quick start

**Prerequisites:** Docker + Docker Compose, an OpenAI API key, and a token for your git host:

- **GitHub** — fine-grained PAT with *Pull requests: Read & Write* and *Contents: Read* (or classic token with `repo` scope)
- **GitLab** — personal access token with the `api` scope
- **Bitbucket Cloud** — API token with `read:repository`, `read:pullrequest`, `write:pullrequest`

```bash
git clone https://github.com/<you>/fikacheck.git
cd fikacheck

# 1. Credentials
cp .env.example .env       # fill in OPENAI_API_KEY + your git host token(s)

# 2. Configuration
cp config.example.yaml config.yaml   # add your repos (or do it in the UI later)

# 3. Run
docker compose up -d
```

Open **http://localhost:8080**, add a repository, and press **▶ Start**.

Look for this in `docker compose logs -f reviewer`:

```
github connection successful. Authenticated as: you
All connections OK! Starting polling loop...
Reviewer starting in PAUSED mode - use the Control Panel to start.
```

## Configuration

All configuration lives in `config.yaml` (gitignored — see [config.example.yaml](config.example.yaml) for the full annotated reference). The reviewer reloads it every poll cycle, so control panel changes apply without restarts.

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

With this enabled, a PR titled `PROJ-123: Add rate limiting` gets reviewed *against the ticket*: the model receives the ticket summary, description, type, status and priority, and flags changes that don't match the stated scope. Delete the section to run without it.

### Custom prompts per repo

Each repo can have its own review prompt describing the tech stack and what to flag or ignore. The control panel can generate one: enter a tech stack like `Java, Spring Boot, PostgreSQL`, click **🪄 Generate Custom Prompt**, review, save. Generated prompts follow the three-tier severity structure with stack-specific examples per tier.

## Severity tiers

| Tier | Meaning | Examples |
|------|---------|----------|
| 🔴 Critical | Block merge — real production impact | Hardcoded secrets, SQL injection, auth bypass, `Action: "*"` IAM |
| 🟡 Warning | Request changes — real but non-blocking | Unhandled exceptions, N+1 queries, missing input validation |
| 🔵 Info | Suggest improvement | Magic numbers, duplicated logic, outdated dependencies |

The prompts explicitly tell the model **not** to flag style, formatting, naming conventions, or missing documentation.

## Codebase indexing (vector store)

Enabled repos are indexed into an OpenAI vector store from their `index_branch`, giving the model semantic search across the full codebase during reviews. Indexing runs automatically for new repos and refreshes every Monday at 02:00.

The search is exposed to the model as a plain `search_codebase` function tool backed by the vector store search API — FikaCheck runs the retrieval call itself, so it works identically with **every** model (hosted tools like `file_search` vary in support per model family and are deliberately not used). Search results carry real repo paths (stored as file attributes at index time), so the model can follow up with `read_file`.

```bash
# Manual indexing
docker exec fikacheck-reviewer python indexer.py --repo my-repo
docker exec fikacheck-reviewer python indexer.py            # all enabled repos
docker exec fikacheck-reviewer python indexer.py --list     # show vector store IDs

# Delete all vector stores and start over
docker exec fikacheck-reviewer python scripts/reset_vector_stores.py
```

## Testing a review locally

Run a review against a real PR without Docker and without posting anything:

```bash
pip install -r requirements.txt
python test_review.py --repo my-repo --pr 123                  # print findings
python test_review.py --repo my-repo --pr 123 --dry-run        # print the prompt only
python test_review.py --repo my-repo --pr 123 --show-comments  # render the comments
```

## Cost

With `gpt-5.1-codex-mini` and typical ~500-line PRs: roughly **$0.05–0.10 per PR**, so a team doing 100 PRs/month lands around **$5–10/month**. Vector store storage is free for the first 1 GB. Token usage per review is logged to `metrics/` if you want to track spend.

## Persistent data

| Path | Contents |
|------|----------|
| `config.yaml` | Repos, prompts, settings (control panel writes here) |
| `data/` | Review state (per commit SHA), pause state, vector store registry |
| `metrics/` | Daily review/indexing logs (JSONL) powering the dashboard |
| `logs/` | Application logs |

All host-mounted — they survive restarts, rebuilds, and reboots. Back up with `tar -czf backup.tar.gz config.yaml .env data/ metrics/`.

## FAQ

**Will it spam my open PRs when I first enable it?**
No. The first time FikaCheck sees a repo — on install or when you add one later — its currently open PRs are bootstrapped as "seen". Only new PRs and new commits get reviewed.

**What triggers a re-review?**
A new commit on the PR (tracked by SHA). Title/description/reviewer changes don't.

**Auto-approve doesn't work?**
Git hosts refuse self-approval — if the token belongs to the same account that opened the PR, the approve call is rejected (GitHub returns 422). Run FikaCheck with its own bot account for `auto_approve` to work.

**Can I run it without the control panel?**
Yes — the reviewer container is self-sufficient. But note it starts paused; either use the panel once or write `{"paused": false}` to `data/reviewer_state.json`.

**Is the control panel authenticated?**
Set `PANEL_PASSWORD` in `.env` and the panel requires a password (sent as a Bearer token on every API call). Left empty, auth is disabled — then keep it on a trusted network, or put it behind a reverse proxy with authentication.

**GitHub Enterprise / self-managed GitLab / Bitbucket Server?**
GitHub Enterprise works via `git.github.base_url`, self-managed GitLab via `git.gitlab.base_url`. Bitbucket Server/Data Center (self-hosted) has a different API than Bitbucket Cloud and isn't supported yet — contributions welcome.

## License

[MIT](LICENSE)
