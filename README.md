<p align="center">
  <img src="img/logo.png" alt="FikaCheck" width="380">
</p>

# FikaCheck

AI code review that you host yourself. It reads your open pull requests on GitHub, GitLab or Bitbucket Cloud, looks up what it needs in the rest of the code, and comments on the lines that have problems. Works with OpenAI and Claude.

It asks the git host for new commits every few minutes instead of using webhooks, so it runs fine behind a firewall.

To see what a review looks like, without any keys:

```bash
pip install -r requirements.txt
python review_pr.py --demo
```

## Getting started

You need Docker, an API key from OpenAI or Anthropic, and a token for your git host.

```bash
git clone https://github.com/ludwigtor/FikaCheck.git
cd FikaCheck
cp .env.example .env                  # keys and tokens
cp config.example.yaml config.yaml    # settings
docker compose up -d
```

Open http://localhost:8080, add a repository and press Start. Pull requests that are already open are left alone until they get new commits.

`.env.example` lists the permissions each token needs, and `config.example.yaml` explains every setting. If something doesn't work, this tests the keys and connections:

```bash
docker compose run --rm reviewer python main.py --check
```

## As a required check on GitHub

FikaCheck can also run in GitHub Actions, with no server. Save your API key as a repository secret and add `.github/workflows/fikacheck.yml`:

```yaml
name: FikaCheck
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
permissions:
  contents: read
  pull-requests: write
concurrency:
  group: fikacheck-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  fikacheck:
    name: FikaCheck
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: ludwigtor/FikaCheck@main
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          # or openai-api-key, and optionally model, effort and fail-on
```

The check fails on critical findings, and when all or part of the pull request couldn't be reviewed. To block merging, add a branch ruleset that requires the status check `FikaCheck`. Give yourself bypass permission, for the day the AI service is down.

Every push is reviewed in full. Pull requests from forks don't get your key, so the check fails there. Settings can go in `.github/fikacheck.yml`, in the same format as `config.yaml`.

## Good to know

- Your diffs, and the files the model looks up, are sent to OpenAI or Anthropic. If `OPENAI_API_KEY` is set, the server version also uploads your code to an OpenAI vector store for search. Turn that off with `indexing.enabled: false`.
- `claude-opus-5-6` requires that Anthropic may keep data for 30 days.
- FikaCheck has no spending limit, so set one with OpenAI or Anthropic. On a public repository, anyone who opens a pull request spends your money. `polling.max_reviews_per_hour` slows it down.
- Set `PANEL_PASSWORD` if others can reach the control panel.
- `python review_pr.py --repo owner/name --pr 12 --dry-run` shows what would be sent for a pull request, without calling the model.
- It will miss things and it will be wrong sometimes. Keep reviewing.

## Development

```bash
pip install -r requirements-dev.txt
pytest
```

The tests need no keys and never leave your machine. The control panel is in `control_panel/frontend` (`npm ci`, `npm test`, `npm start`).

[MIT license](LICENSE)
