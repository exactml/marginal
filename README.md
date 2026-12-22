<h1 align="center" style="border-bottom: none">marginal</h1>
<h3 align="center" style="border-bottom: none">The Open Source Engineering Intelligence Agent for Pull Requests</h3>

<p align="center">
marginal reviews pull requests the way a senior engineer who knows your codebase would — not just the diff. It reads the code your change touches, checks it against the rules your team has written down, and posts only <b>findings it can back with evidence from your code</b>, running entirely on infrastructure you control.
</p>

<div align="center">

[![License](https://img.shields.io/github/license/exactml/marginal)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/exactml/marginal?style=social)](https://github.com/exactml/marginal)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](#contributing)

</div>

<p align="center">
   <a href="#quickstart"><strong>Quickstart</strong></a> ·
   <a href="#the-marginal-family"><strong>Packages</strong></a> ·
   <a href="#configuration"><strong>Configuration</strong></a> ·
   <a href="#contributing"><strong>Contributing</strong></a>
</p>

<br>

## Why marginal

Diff-only review tools comment on what changed without understanding what it touches. They miss the caller in another file that a signature change just broke, or the rule a new handler quietly violates. And most of them require sending your source code to someone else's inference service.

marginal is built around a different bet: **context beats volume**. One well-evidenced finding that traces a regression to its root cause is worth more than ten shallow comments — and a reviewer that runs on your own infrastructure, with your own model keys, is one you can actually trust with your whole codebase.

## How it works

```text
           pull request (GitHub Actions)
                        |
                        v
          +---------------------------+
          |     diff (lockfiles and   |
          |   ignore_paths left out,  |
          |    secrets redacted)      |
          +-------------+-------------+
                        |
     +-------------+----+--------+---------------+
     |             |             |               |
     v             v             v               v
 Code graph    Policies &    Accepted       Earlier replies
 (callers      anti-         knowledge      on marginal's
 outside the   policies      (repo/ and     own comments
 diff)                       paths/)
     |             |             |               |
     +-------------+----+--------+---------------+
                        |
                        v
             Your model (BYOK or local)
                        |
                        v
       evidence check · comment cap · dedup
                        |
                        v
        inline comments + summary on the PR
```

marginal builds one prompt from the diff and the context around it: the whole function around each change, the callers of the code it changes, the definitions its new lines call, and your policies and accepted knowledge, both read from the PR's base commit so a PR can't change what it's reviewed against. It asks your model for structured findings. Each finding has to show its work: the trigger that makes it go wrong, and the exact lines it rests on. marginal checks those lines against your code, with no second model call, and posts only the findings whose evidence holds. On later pushes it checks its earlier findings again and resolves the ones the new code fixed.

### How knowledge grows

```text
  merged PR
      |
      v
  marginal propose          the rules and decisions its review found, each with
      |                     a reason a person wrote down (proposals.enabled)
      v
  rolling knowledge PR      "marginal: knowledge to review" (permissions.write.push):
      |                     keep a file to accept it, edit it, or delete it to reject it
      v  merge
  .marginal/knowledge/
    repo/                   repo-wide: loaded on every review
    paths/                  mirrors your code: loaded when a PR touches that area
    rejected/               never loaded; keeps a rejected claim from coming back
      |
      v
  every later review reads it from its base commit
```

Each merged PR proposes what it decided; the team accepts it the way it accepts code, in a pull request. From then on, a PR that breaks an accepted rule or quietly reverses a decision gets a finding that names the PR it came from. See [Accepted knowledge](#accepted-knowledge).

## What it reviews for

- **Context over diff** — when a PR changes a function, marginal finds its callers outside the diff and shows them to the model, so a change that breaks one of them is flagged with that caller as evidence. It also shows the definitions the PR's new lines call, so a new call can be checked against what the function takes and returns. (The built-in caller index covers Python, plus TypeScript and JavaScript with `pip install "marginal-review[ts]"`; a [SCIP](https://github.com/sourcegraph/scip) index your workflow builds covers any language with an indexer, see `context.scip_index`.)
- **Your team's rules** — Markdown policies in `.marginal/policies/` are checked against every diff, and anti-policies list the deliberate tradeoffs marginal must never re-litigate.
- **Decisions your team already made** — rules and decisions accepted from earlier pull requests live in `.marginal/knowledge/`, and a PR that breaks one, or quietly reverses it, gets a finding that names where it came from. Merged PRs propose new ones for the team to review.
- **Dependencies a PR adds or bumps** (opt-in, `dependencies.check: true`) — each package added or bumped in `pyproject.toml`, a requirements file or `package.json` is checked against PyPI or npm, with no model call: one that doesn't exist (often a name a coding agent made up, which anyone can register later), a recent lookalike of a popular package (`reqeusts`), a package published days ago, and an npm security placeholder each get a finding. For a version bump, the model sees the upstream release notes between the two versions next to the lines that use the package, and flags a change that affects them.
- **Findings that show their work** — each posted finding quotes the lines it rests on and names its trigger, in a folded "Why marginal flagged this" block. A finding whose quote isn't in your code, or whose trigger names no real code, is dropped, not posted.
- **Quiet by design** — evidence-checked findings and a comment cap, no repeated findings across pushes, findings closed once a later push fixes them, and a maintainer's reply taken into account on the next review.
- **Team-friendly defaults** — drafts, bot PRs, and PRs labelled `skip-review` are skipped, and lockfiles and minified assets never reach the model.

## Review quality

Every major release is scored on a fixed set of real changes from public repos (merged PRs, and one pushed merge): changes that introduced a bug someone later fixed, and clean PRs with nothing to flag. **32 cases from 14 repos** (mlflow, Django, scikit-learn, celery, aiohttp, Starlette, click, pytest, setuptools, pip, Airflow, Zulip, hypothesis/bouncer, microsoft/Biodiversity): 26 bugs, 6 of them reversals of an earlier accepted rule or decision, and 6 clean PRs. Each answer key is checked against the upstream fix, and every finding outside a key is checked against the code and labeled as a real extra issue or as noise. [PR-Agent](https://github.com/qodo-ai/pr-agent) runs on the same cases, model and key, for comparison.

| Metric | What it measures | marginal · Claude Opus 5.5 | PR-Agent · Claude Opus 5.5 |
|---|---|--:|--:|
| Recall | known bugs the reviewer posted a finding for | 🟢 0.83 | 🟢 0.83 |
| Recall before rules | known bugs the model raised, posted or not | 🟢 0.83 | 🟢 0.83 |
| Precision | posted findings that are real: a known bug or a verified extra issue | 🟢 0.95 | 🟢 0.93 |
| Accuracy per PR | bug PRs with a hit, clean PRs with no findings | 🟢 0.91 | 🟢 0.88 |
| Severity accuracy | hits rated at or above the expected severity | 🟢 0.96 | ⚪ n/a |
| Evidence accuracy | hits whose verified quotes include the bug's own lines | 🟢 1.00 | ⚪ n/a |
| Valid extra findings | real issues found outside the known bug, checked against the code | 17 | 12 |
| Time | median seconds per review | 20.6 | 18.9 |
| Cost | model cost in USD of reviewing all 32 cases once | $2.28 | $1.91 |

🟢 0.80 or more, 🟡 0.50 or more, 🔴 below 0.50, ⚪ not measured (PR-Agent rates no severity and quotes no evidence). marginal v0.4.0, one run per case ([run 45413353927](https://github.com/exactml/marginal/actions/runs/45413353927), 2026-11-24), scored with the labeled answer keys of [#287](https://github.com/exactml/marginal/pull/287).

That run used the code before [#286](https://github.com/exactml/marginal/pull/286) and [#288](https://github.com/exactml/marginal/pull/288), which ship in v0.4.0. With them, the one case marginal missed and PR-Agent caught (a `urllib3` bump that broke the pinned `elasticsearch` client) was found in 3 of 3 local runs. The table counts it as missed.

marginal posts every bug its model raises that it can back with a verified quote: Recall equals Recall before rules. Before v0.3.0 it posted only findings whose self-rated confidence cleared a threshold, and its Recall was 0.41 at 0.6 (0.05 at the old 0.85 default) while the model had raised 0.82 of the known bugs ([#200](https://github.com/exactml/marginal/issues/200)).

Neither tool posted a finding on any clean PR. The cases are in [`cases.yml`](tests/integration/review_quality/cases.yml). Know a PR that belongs there? Propose it with the [Benchmark case](https://github.com/exactml/marginal/issues/new?template=benchmark_case.yml) form.

## Safe to run on your code

- **Your infrastructure, your keys** — marginal runs in your own GitHub Actions (or on your machine) and calls your model provider with your key, or a local model with none. There is no marginal service.
- **Secrets stay out of the prompt** — likely secrets (API keys, tokens, private keys, passwords inside URLs) are replaced with `[REDACTED]` in the diff and in every code snippet before the model sees them, and the summary tells you when that happened.
- **A PR can't rewrite its own rules** — config and policies always come from the PR's base branch, so a PR (or the agent that wrote it) can't switch its review off or add an anti-policy to silence a finding.
- **Least privilege** — marginal reads the PR and posts review comments, nothing more. It never pushes code, and `permissions` in the config limits what it may read and write. The one push it can make is opt-in: with `permissions.write.push`, `marginal propose` adds knowledge files to a `marginal/knowledge` branch for the team to review. The workflow job then needs `contents: write`, and the repository setting *Allow GitHub Actions to create and approve pull requests* (Settings → Actions → General) must be on, or the branch is pushed but its pull request isn't opened. Turn on `permissions.write.labels` and it also labels the PR `marginal:<severity>` (e.g. `marginal:critical`) for each severity it found (a finding about a bug that was already on the base branch is tagged 🟣 pre-existing and earns no label), and removes a `marginal:<severity>` label once a later review no longer finds that severity. GitHub creates a missing label on first use, which needs `issues: write` in the workflow's `permissions:` block, unless you create the `marginal:<severity>` labels in the repo first.

Working under SOC 2 or ISO 27001? [docs/compliance.md](docs/compliance.md) maps marginal to those controls and lists the evidence an auditor can collect.

## Quickstart

```bash
marginal init
```

```text
✓ Created .marginal/config.yaml
✓ Created .marginal/policies/
✓ Created .marginal/policies/README.md
✓ Created .github/workflows/marginal.yml

marginal is ready.

Next steps -- pick one provider:

  1. In .marginal/config.yaml, set the reviewer model:

       models:
         reviewer:
           provider: anthropic    # or: openai
           model: <model id>

  2. Add that provider's API key as a repository secret:

       gh secret set ANTHROPIC_API_KEY    # provider: anthropic
       gh secret set OPENAI_API_KEY       # provider: openai

The workflow already passes both secrets, so nothing else needs editing.
Open a pull request to get your first review.

Optional: `marginal init --factory` adds marginal's Claude Code skills, such as
`/marginal-pair` (review local changes before pushing). Each runs only when typed.
```

```yaml
# .github/workflows/marginal.yml
name: marginal

on:
  pull_request:
    # ready_for_review: a draft is skipped (review.skip_drafts), so review it
    # once it's marked ready rather than waiting for the next push.
    # closed: a merged PR posts its knowledge proposal (proposals.enabled).
    types: [opened, synchronize, reopened, ready_for_review, closed]

# One review per PR at a time: two runs started by quick successive pushes
# would each miss the other's review and post the same header twice.
concurrency:
  group: marginal-${{ github.event.pull_request.number }}
  cancel-in-progress: false

jobs:
  review:
    # A PR closed without merging has nothing to review or propose, and
    # marginal's own knowledge PR holds claims to triage, not code.
    if: >-
      (github.event.action != 'closed' || github.event.pull_request.merged)
      && !(github.head_ref == 'marginal/knowledge'
        && github.event.pull_request.head.repo.full_name == github.repository)
    runs-on: ubuntu-latest
    # Fail fast if a run stalls (~2m median) instead of waiting GitHub's 6h default.
    timeout-minutes: 10
    permissions:
      pull-requests: write
      # Resolving a review thread (marginal closes ones a later push fixed)
      # needs contents: write; marginal never pushes.
      contents: write
    steps:
      - uses: exactml/marginal-action@v1
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          # Only the key for the provider in .marginal/config.yaml is used;
          # the other secret can stay unset.
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          openai-api-key: ${{ secrets.OPENAI_API_KEY }}
```

Open a PR, and marginal builds context, reasons over the change, and posts inline comments plus a summary — all inside your own GitHub Actions run.

If a `workflow_run` event triggers marginal instead (another workflow, such as your tests, finished), the review prompt also gets that run's conclusion as context. The job then needs `actions: read` in its `permissions:` to read the run, and `pr-number:` passed to the action, since a `workflow_run` event has no `pull_request` to take it from (for a PR from a fork, `github.event.workflow_run.pull_requests` is empty too). A `workflow_run` job also gets your secrets and a write token even for a PR from a fork, so that PR's diff reaches your model with those permissions in place; keep the job's `permissions:` to what marginal needs.

### Pinning and upgrading

By default the action installs the latest marginal on every run. To change nothing until you decide to, pin a version:

```yaml
# keep me current (default)
- uses: exactml/marginal-action@v1

# nothing changes until we say so
- uses: exactml/marginal-action@v1
  with:
    marginal-version: "0.4.0"
```

A pinned run also installs the exact dependency versions that release was tested with, from the `constraints.txt` attached to its [GitHub release](https://github.com/exactml/marginal/releases). Releases made before that file existed install the pinned marginal with the newest dependencies, and the run prints a warning. The file is frozen on Linux with Python 3.11, the action's defaults; with another `python-version`, a pinned dependency may not install there, so keep the default when you pin.

| Event | `@v1`, no pin | `marginal-version: 0.4.0` |
|---|---|---|
| New feature release | Picked up on the next PR | Nothing changes |
| Security fix release | Picked up on the next PR | A security advisory (watch the repo for security alerts); bump when ready |
| Your planned upgrade | n/a | Read the Breaking Changes and Security sections of the releases in between, change one line |

[SECURITY.md](SECURITY.md#pinned-versions) has the full policy.

### Check your setup

`marginal doctor` checks everything a review needs, without calling a model or posting anything: that `.marginal/config.yaml` is valid, that `models.reviewer` is set and each configured provider's API key is in the environment, that `permissions` let `marginal review` read the PR, and that `GITHUB_TOKEN` is set. If `permissions.write.comments` is off it prints a note rather than a failure, since `--comment` is only needed to post. With `--repo`, it also makes one read-only GitHub call to confirm the token is accepted and the repository is reachable.

```bash
marginal doctor --repo owner/name
```

```text
✓ .marginal/config.yaml is valid
✗ models.reviewer: the 'anthropic' provider requires the ANTHROPIC_API_KEY environment variable to be set
    → export it in your shell, and add it as a repository secret for CI
✓ permissions allow `marginal review --comment`
- GitHub API: https://api.github.com
✓ GITHUB_TOKEN is set
✓ GitHub accepted GITHUB_TOKEN and owner/name is reachable

1 check(s) failed.
```

It exits 0 when every check passes and 1 when any fails, so it also works as a CI step.

On GitHub Enterprise Server, marginal calls the API in `GITHUB_API_URL` (`https://<host>/api/v3`) and `marginal ui` links to `GITHUB_SERVER_URL` (`https://<host>`). GitHub Actions sets both; export them yourself to run marginal elsewhere.

_marginal is under active, in-the-open development. Jump into [Issues](https://github.com/exactml/marginal/issues) to help build it._

## Commands

| Command | What it does |
|---|---|
| `marginal init` | Writes `.marginal/config.yaml`, a policies folder, and the GitHub Actions workflow. |
| `marginal init --factory` | Also writes marginal's Claude Code skills to `.claude/skills/` (beta, see [Factory mode](#factory-mode-beta)). |
| `marginal review --repo owner/name --pr 12` | Reviews a PR and prints the result. Posts nothing, so it's a safe local preview (drafts included). |
| `marginal review ... --comment` | Same review, posted to the PR as inline comments plus a summary. This is what the workflow runs. Add `--format json` for machine-readable output. |
| `marginal review --repo owner/name --base <sha> --head <sha>` | Reviews the diff between two commits instead of a PR, with the config as of `--base`. Prints only; `--comment` isn't allowed. |
| `marginal review --local origin/main` | Reviews your unpushed work (local commits and uncommitted changes) with git alone, against the config a PR from this branch would get. Prints only. |
| `marginal review ... --provider claude-code` | Runs the review on your Claude Code subscription instead of an API key, for this run only. |
| `marginal compact --repo owner/name --pr 12 --comment` | Re-checks marginal's open findings against the latest code and resolves the ones that are fixed. `review --comment` already does this on every later push. |
| `marginal stats --repo owner/name --days 30` | Sums up what happened to marginal's findings on the PRs it reviewed in the window: PRs and model reviews, findings by severity, how many were fixed (resolved by its re-check), dismissed (closed on a person's reply, or resolved by hand) or are still open, and what the reviews cost by model and effort. Outcomes are also broken down by the review level and model that found each finding, so you can see what a cheaper level costs in quality, and per accepted rule or decision, how many findings cited it, with their outcomes and PRs: a claim cited by fixed findings earns its place, one never cited may not. `--format json` adds a per-PR breakdown with each review round's date and cost; `--pr N` covers one PR. Read-only, no model call. |
| `marginal findings --repo owner/name --pr 12 --format json` | Lists marginal's findings still open on the PR, most serious first, with each comment's id, file, line, message, trigger and assumptions: the input a coding agent needs to fix or answer them. Read-only, no model call. |
| `marginal propose --repo owner/name --pr 12 --comment` | With `proposals.enabled: true`, on a merged PR, posts one comment with the knowledge it proposes: the business rules and decisions its review found, each with the reason a person wrote down in the PR description, a linked issue, a commit message or a reply to marginal. A dependency, owner or version change is proposed only when such a reason is given. These are candidates for the team to review, not knowledge yet. With `permissions.write.push: true`, it also adds each rule and decision as a file to one rolling knowledge PR (see [Accepted knowledge](#accepted-knowledge)). On an open PR it prints a preview. No model call. |
| `marginal ui --repo owner/name` | Opens a local web UI to triage the rolling knowledge PR before you merge it: proposed rules and decisions ranked by risk (one that tells the reviewer to stand down, security-sensitive code, repo-wide, replacing or contradicting an accepted claim, absolute wording, a source that's gone), each with its source lines and the reasons in a margin. A second view lists the accepted claims, flagged the same way, with how many findings cited each one in the synced window and on which PRs. Keep (your own checkmark in the browser), reject, remove or edit from the keyboard; changes commit to the knowledge PR with your `GITHUB_TOKEN`, never to the default branch, opening it if none is open. Three more sections cover the reviews themselves: **reviews** (each reviewed PR's findings, rounds and cost; find one by number or title, and an older PR outside the window is read from GitHub on request, at most 20 lookups a minute), **quality** (fixed, dismissed and open by severity, by review level, and by model with what each model cost per fixed finding, plus the most dismissed files), and **cost** (spend per day by model, calls and tokens). Models show their provider's mark, one row per model with the efforts it ran at. They read a local cache that a background sync fills from GitHub, four PRs at a time, and later syncs re-read only the PRs updated since or with open findings; `--days` sets the window (default 30). Repeat `--repo` to show several repositories: the reviews list groups PRs under a header per repo, a filter in the top bar narrows every section to one, and knowledge shows one repository's knowledge PR at a time. Search also finds PRs marginal didn't review, by number or title. Serves on `127.0.0.1` only. Needs `pip install "marginal-review[ui]"`. No model call. |
| `marginal doctor` | Checks config, credentials, and GitHub access without calling a model. |
| `marginal help [command]`, `marginal --version` | Usage, and the installed version. |

## The marginal family

| Package | What it is |
|---|---|
| [`marginal-review`](https://pypi.org/project/marginal-review/) | This repo, on PyPI. The `marginal` CLI: `init`, `review`, `compact`, `propose`, `doctor`. Install with `pip install marginal-review`. |
| [`marginal-action`](https://github.com/exactml/marginal-action) | The GitHub Action that installs `marginal-review`, runs `marginal review --comment` on each pull request, and `marginal propose --comment` once it merges. `marginal init` sets it up for you. |
| [`marginal-client`](https://github.com/exactml/marginal-client) | A small sample app set up with `marginal init`, where marginal's latest `master` reviews real pull requests before each release. Its PRs show what marginal's reviews look like. |

## Configuration

Everything lives in your repository, version-controlled alongside your code:

```text
.marginal/
├── config.yaml
├── policies/
│   ├── README.md
│   ├── security.md
│   ├── testing.md
│   ├── architecture.md
│   └── ...
└── ...
```

A review always uses the config and policies on the PR's **base branch**, so a pull request can't change the rules it's reviewed by. Edits to `.marginal/` apply once they merge.

```yaml
version: 1

review:
  enabled: true
  max_comments: 8
  max_prompt_tokens: 100000  # estimated; over this, extra context is left out, then the model is never called
  max_reviews_per_pr: 20     # after this many model reviews of a PR (posted or not): one notice, then no model call
  fail_on: null              # e.g. high: the verdict fails while such a finding is open (see Verdict)
  ignore_paths:    # never sent to the model; no "/" matches the file name anywhere
    - "*.lock"
    - package-lock.json
    - pnpm-lock.yaml
    - go.sum
    - "*.min.js"
    - "*.min.css"
    - "*_pb2.py"      # generated code: protobuf stubs, test snapshots
    - "*_pb2_grpc.py"
    - "*.pb.go"
    - "*.snap"
    - "__snapshots__/*"
    - "*/__snapshots__/*"
  later_push_min_severity: high  # after the first review, a new finding below this on code the push didn't change is posted but doesn't block; null: all block
  tone: concise                  # concise (default), detailed, formal, or friendly: wording of findings only
  skip_rereview_paths:  # after the first review, a push changing only these gets no model call; [] turns it off
    - "*.md"
    - "*.rst"           # by type, not "docs/*": code under docs/ (conf.py, examples) still gets reviewed
  # With --comment, these PRs get no review and no model call
  skip_drafts: true
  skip_bots: true           # dependabot, renovate, any GitHub App author
  skip_labels: [skip-review]
  levels: {}                # off: route files to a cheaper or deeper model (see Review levels)

context:
  code_graph: true   # show the model callers outside the diff and what new lines call (Python; TS/JS with the ts extra)
  scip_index: index.scip  # when this file exists, read callers from it for the files it covers (any language with a SCIP indexer; needs marginal-review[scip])
  # Write the commit it was built from next to it (git rev-parse HEAD > index.scip.commit): files changed since then come from source

proposals:
  enabled: false     # on: a merged PR posts the knowledge it proposes (see marginal propose)

dependencies:
  check: false       # on: check added and bumped packages against PyPI and npm (see Dependency checks)
  internal: []       # your private packages, e.g. ["acme-*"]: never "missing", flagged if the name is public

models:
  reviewer:
    provider: anthropic   # or: openai, ollama
    model: claude-opus-5-5
    # price: {input: 3.2, output: 16.0}  # USD per million tokens, overrides the list price

policies:        # rules the review checks the diff against
  - .marginal/policies/security.md
anti_policies:   # deliberate tradeoffs marginal must never flag
  - .marginal/anti-policies/accepted-tradeoffs.md
```

API keys are never stored in configuration — only in your CI secrets or environment. `marginal init` writes every option with its default, including a couple reserved for upcoming features (`cross_repository`, `ownership`) that have no effect yet. `review.tone` accepts `concise` (default), `detailed`, `formal`, or `friendly` (`strict` and `educational` are also accepted) and changes only how finding messages are worded, never what is flagged, its severity, or its evidence.

### Verdict

After `marginal review --comment`, marginal sums up what is still open on the PR: its unresolved finding threads, plus any finding this run put in the summary. A pre-existing finding is counted apart and never fails it, and so is a finding tagged 🔁 *on code reviewed before*: on a later push, one below `review.later_push_min_severity` (default `high`) whose evidence is all on code the push didn't change. It's still posted, so nothing a review finds is hidden, but it doesn't send a fix loop round again: re-reviews converge. With `review.fail_on` set, the verdict is `failure` while a finding the PR introduced, at or above that severity, is open, and `success` otherwise. Without it, the verdict is `neutral`.

- **Check run**: with `permissions.write.checks: true`, marginal posts a `marginal` check on the head commit, which branch protection can require. The workflow job needs `checks: write`, and GitHub only lets the Actions `GITHUB_TOKEN` (an app token) create one.
- **Step outputs**: in GitHub Actions, marginal writes `conclusion`, `open`, `critical`, `high`, `medium`, `low` and `pre_existing` to `$GITHUB_OUTPUT`.
- **JSON**: a `--comment --format json` run that reviews the PR carries the same `verdict` object.

Every `--comment` run publishes a verdict (unless `review.enabled` is off), so a required check never waits on a new commit: a push that skips the model call (same prompt, review limit) or a PR marginal skips (a draft, a bot author, a `skip_labels` label) is judged on the findings already open. With `fail_on` set, a push the model didn't review fails, and the check says why: too big (over `max_prompt_tokens`) or past `max_reviews_per_pr`, so padding a PR or pushing past the limit can't get it past the check. A PR skipped on purpose (a draft, a bot author, a `skip_labels` label, which only people with triage access can add) is marked **skipped** instead, which passes a required check, unless a finding an earlier review left open blocks it: a label skips the review, not what was already found. A re-run with the same prompt keeps the last review's result. If agents open your PRs from a bot account, set `review.skip_bots: false`, or they're never reviewed. Working it out reads the PR's threads once more, so marginal only does it when one of these uses it.

### Review levels

By default every changed file goes to `models.reviewer`. Review levels send docs and small test changes to a cheaper model and risky files to a closer look, by rules marginal works out from the diff and the code graph, with no extra model call:

```yaml
models:
  reviewer: {provider: anthropic, model: claude-opus-5-5}
  scout: {provider: anthropic, model: claude-haiku-5-5}

review:
  levels:
    deep:                          # checked first
      model: reviewer              # a role in models: marginal never picks a model for you
      effort: high
      rules:                       # ANY rule matches -> deep
        - paths: ["*/auth/*", "*/permissions/*"]
        - outside_callers: true    # changes a definition called outside the diff
    light:
      model: scout
      effort: low
      rules:                       # ANY rule matches -> light
        - paths: ["docs/*", "*.md", "*.rst"]   # docs, whatever the size
        - paths: ["tests/*", "*_test.*", "test_*.*"]
          max_changed_lines: 50                # small test changes
```

How a file resolves:

1. **deep** if any `deep` rule matches.
2. else **light** if any `light` rule matches.
3. else **standard**: `models.reviewer` at its default effort.

A level applies when **any** of its rules matches. Inside one rule, **every** condition must hold, so `- {paths: ["tests/*"], max_changed_lines: 10}` means "a test file *and* at most 10 changed lines".

| Condition | Holds when |
|---|---|
| `paths` | the file matches a pattern (same matching as `ignore_paths`) |
| `max_changed_lines` | the diff adds plus removes at most this many lines in the file. It's the change's size, not the file's: 3 changed lines in a 5,000-line file count as 3. A file with no diff (binary, or too big for GitHub to send) never holds |
| `outside_callers` | a definition the file changes is called outside the diff (from the code graph, so it needs `context.code_graph`) |

`max_changed_lines` measures how big a change is, not how far it reaches: six changed lines can be a constant every function reads. `outside_callers` only sees function and method calls, and only in Python, TypeScript and JavaScript (the last two need the `ts` extra) unless marginal reads a SCIP index, so a changed constant, import or decorator, or a change in a language the graph doesn't cover, is never caught by it. That's why the example scopes the small-change rule to tests: a small change to source code stays on `standard`.

With the config above:

| Changed file | Level | Why |
|---|---|---|
| `docs/guide.md`, 5,000 lines | light | `light.rules[0]`: docs |
| `tests/test_api.py`, 12 changed lines | light | `light.rules[1]`: a test file and at most 50 changed lines |
| `src/big.py` (5,000 lines), 6 changed lines | standard | no rule matched: small, but source code |
| `tests/test_api.py`, 51 changed lines | standard | no rule matched |
| `src/auth/README.md`, 2 lines | deep | `deep.rules[0]`: deep is checked first |
| `src/api.py`, 3 lines, called from `src/web.py` | deep | `deep.rules[1]`: callers outside the diff |

Each file is reviewed once, with one model call per level that has files, run at the same time. Files where one calls a definition the other changes share the higher level. One `max_comments` limit, one `max_prompt_tokens` budget (every level's prompt counts) and one verdict cover the whole PR. If a level's model fails (a typo in its name, a missing key), its files are reviewed by `models.reviewer` and the summary says so. `--provider` and `--model` turn levels off for that run.

The summary's "What marginal looked at" table names the model and effort that reviewed each group (Close look, Standard, Quick look), and every file it skipped and why, and `--format json` lists each file's level with the rule that decided it, and tokens and cost per level (`levels`). `effort` reaches Anthropic and OpenAI models (as OpenAI's `reasoning_effort`); a model that doesn't support a value fails the call, and Ollama and Claude Code ignore it. `marginal doctor` lists each level with its price, and notes a model marginal doesn't know (often a typo) or levels the wrong way round, such as a pricier model on `light` than on `standard`.

### Review cost

Each summary has one cost line: what its own push cost, and what marginal's reviews of the PR have cost so far:

```
💸 $0.09 for this push · $0.71 for the whole PR
```

The breakdown by model, effort and tokens is kept in hidden markers in the summary, for `marginal stats` and `marginal ui`.

Every model call counts: each level, and the re-check of earlier findings. A push that posts nothing still adds its calls to the newest summary's total, and so does `marginal compact --comment`'s re-check, which doesn't count as a review. Cache reads and writes are priced at their own rates, and a long prompt at its tier. Prices come from Pydantic's [genai-prices](https://github.com/pydantic/genai-prices) data, bundled with the package: a review makes no network call for them, and new prices arrive with a new genai-prices version. For a negotiated rate, a model newer than that data, or a model you host, set `models.<role>.price` (USD per million tokens; a cache price you leave out is charged at `input`). A model with no price shows as "price unknown", never as $0. The exception is a model Ollama serves: it runs on your own hardware, so it costs $0 unless you set its `price`. The tokens are kept with the dollars, in hidden markers in the summary, so the cost can be worked out again: one per review round (its number, its date without a time, whether it posted, and its calls by model) and one for the PR's total. `--format json` reports `cost_usd` per level and in total. `marginal stats` sums it across PRs by model and effort, and its `--format json` lists each PR's dates, model breakdown and review rounds, enough to graph cost per day or per round; `marginal stats --pr N` shows one PR's rounds. Each posted finding records, hidden, the level, provider, model and effort that found it, and `marginal stats` lists how many each one posted and how many were fixed or dismissed. It also divides the cost of the PRs whose every call has a price by the findings fixed on them, as the cost per fixed finding.

### Precise callers

marginal finds a changed function's callers with its built-in code graph (Python; TypeScript and JavaScript with the `ts` extra), which matches calls by name. A [SCIP](https://github.com/sourcegraph/scip) index resolves what names can't: import aliases, same-named methods on different classes, re-exports, and any language with an indexer. When `index.scip` exists, marginal reads callers from it for the files it covers and from the built-in graph for the rest.

With the GitHub Action, one input builds it, caches it per base commit, and never fails the job:

```yaml
      - uses: exactml/marginal-action@v1
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          index: python, typescript
```

See [marginal-action's Precise callers](https://github.com/exactml/marginal-action#precise-callers) for what it runs and how to resolve third-party types too (`index-setup`).

Anywhere else, build it in a step before the review: after the project's own install, so its imports resolve, and with failures allowed, so a broken indexer leaves the review on the built-in graph instead of turning CI red:

```yaml
- run: pnpm install
- run: |
    npx -y @sourcegraph/scip-typescript index
    git rev-parse HEAD > index.scip.commit
  continue-on-error: true
- run: marginal review --pr ${{ github.event.pull_request.number }} --comment
```

- TypeScript and JavaScript: `npx -y @sourcegraph/scip-typescript index` (`--infer-tsconfig` without a `tsconfig.json`).
- Python: `npx -y @sourcegraph/scip-python index . --project-name <name>`. It runs `pip list`, so `pip` must be on `PATH`. In a `src/` layout, install the project first (`pip install -e . --no-deps`) or list its source folders in `pyrightconfig.json` (`{"extraPaths": ["src"]}`), or its own imports don't resolve.
- Other languages: any SCIP indexer that writes `index.scip` at the repo root.

`index.scip.commit` records the commit the index was built from: files changed since then come from the built-in graph, and so does a Python file whose imports of the repo's own code the index couldn't resolve.

Which one a review used shows in the job log. A `warning:` about the index (it couldn't be read, or it's too far behind) means the built-in graph for every file; a `note:` counting files means the built-in graph for those files; no line about the index means it was read for every file it covers. Without an `index.scip`, the review uses the built-in graph and says nothing.

### Policies

A policy is plain Markdown: the rule, why it exists, and where it applies. List it under `policies` and every review checks the diff against it:

```markdown
<!-- .marginal/policies/money.md -->
# Money

- Every amount is a `decimal.Decimal`, never a `float`.
- Round only once, at the end, with `ROUND_HALF_UP` to 2 places.
- Discounts apply before tax.
```

A finding that breaks a policy says so, e.g. *"Changing rounding from ROUND_HALF_UP to ROUND_DOWN violates the money policy."* Anti-policies work the same way for things marginal must never flag, such as a tradeoff your team made on purpose.

### Dependency checks

Off by default, since it sends the names of added and bumped packages to PyPI, npm and GitHub. Turn it on in `.marginal/config.yaml`:

```yaml
dependencies:
  check: true
  internal: ["acme-*"]   # packages from your private index
```

It reads `pyproject.toml` (PEP 621 and Poetry tables), requirements files (`requirements*.txt`, `requirements/*.txt`, `*-requirements.txt`, `.in`) and `package.json`. With no model call, each added or bumped package gets:

| The package | Finding |
|---|---|
| Isn't on PyPI or npm, or was unpublished | 🟠 High, naming the popular package it may have meant (`reqeusts` → `requests`) |
| Is one typo from a top-5000 package, first published under a year ago | 🟠 High under 30 days old, else 🟡 Medium |
| Was first published under 30 days ago | 🟡 Medium |
| Is an npm security placeholder (npm removed a malicious package and kept the name) | 🟠 High |
| Matches `internal`, but its name is also on the public registry (dependency confusion) | 🟠 High |
| Matches `internal` and isn't public | nothing |

Every pin style is checked, since the checks need only the name. The version only decides which release notes a bump gets:

| Change | Release notes |
|---|---|
| New package, pinned or not (`pkg`, `pkg>=2`, `pkg==2.0`) | none (nothing to compare) |
| Version bump (`==2.31.0` → `==2.32.0`, `>=2.31` → `~=2.32`, `^18` → `^18 \|\| ^19`) | from the old version to the new one |
| Pin added or removed (`pkg` → `pkg==2.0`) | none (one side has no version) |
| Only an upper bound changed (`<3` → `<4`) | not a change |

For a bump, the model sees the GitHub release notes between the two versions and the lines in your code that import the package, and flags a change only when it affects them. Popular packages are never downloaded in full (npm ones still get a 5 KB check for a security placeholder), workspace, path, git and alias entries are skipped, and an unreachable registry is skipped with a warning. Not covered yet: lockfiles (indirect dependencies), Go modules, and release notes kept outside GitHub Releases.

### Accepted knowledge

`.marginal/knowledge/` holds the rules and decisions your team accepted from earlier pull requests, one small YAML file per claim, named by its id. Adding or removing one never conflicts with another.

```
.marginal/knowledge/
  repo/                 # repo-wide: loaded on every review
    d2e8a1.yaml
  paths/                # mirrors your code: loaded when a PR touches that area
    shop/
      c41d07.yaml
```

```yaml
# .marginal/knowledge/paths/shop/c41d07.yaml
repo: widgets                 # where it was decided
applies_to: [widgets]         # optional: repo names or globs; omitted, it applies here
kind: decision                # or: rule
statement: Discounts apply before tax, because invoices must match the POS.
about: shop/pricing.py        # or a folder: shop/ (not needed under repo/)
source: shop/pricing.py:42    # optional: where it's stated, for a person to check
pr: 142
author: some-login
```

A review loads the newest 5 repo-wide claims, then the newest claims about the files it changes (the same file, a file in the same folder, or a folder that holds one), 15 in all. A PR that breaks a rule or quietly reverses a decision gets a finding that names where it came from. Only the folders a changed file sits in are read.

**Filling it:** with `proposals.enabled` and `permissions.write.push: true`, each merged PR's rules and decisions are added as files to a `marginal/knowledge` branch, with one open PR from it, *marginal: knowledge to review*. Review it like any PR: keep a file to accept it, delete it to reject it, edit it, or move it to `repo/` to make it repo-wide. Merging accepts what's left; closing it rejects everything in it, and the next merged PR starts a fresh one. That fresh PR first records each rejected claim under `.marginal/knowledge/rejected/`, as marginal proposed it, so it isn't proposed again; delete a record there to let its claim come back. A review never loads `rejected/`. When a merged PR's rule or decision changes or reverses one the team accepted, its file says `supersedes: <id>`, and the knowledge PR deletes the old claim's file in the same PR: merging retires it, restoring the file keeps both. The `propose` job then needs `contents: write`. Don't give it a `concurrency:` group: GitHub keeps only one waiting run per group and cancels it for a newer one, so a merged PR would lose its proposal. Two merges within seconds of each other can race on the branch: one may print a warning or drop the other's file, and re-running that `propose` job adds it back. The repository (or organization) must also allow it under *Settings → Actions → General → Allow GitHub Actions to create and approve pull requests*. Until it does, the files wait on the branch and the PR is opened on the next merge. GitHub runs no workflows for a PR opened with the workflow's `GITHUB_TOKEN`, so if your default branch requires status checks, the knowledge PR gets none: close and reopen it to start them, or run `propose` with a GitHub App or personal token.

The folder is read from the PR's base commit, so a PR can't change what it's reviewed against. Without it, a review is unchanged. A full 15 adds about 1.3k prompt tokens; there's no extra model call.

### Local models (Ollama)

To keep every model call on your own machines, run the model with [Ollama](https://ollama.com) and point a role at it. No API key is needed:

```yaml
models:
  reviewer:
    provider: ollama
    model: qwen2.5-coder:14b
    base_url: http://localhost:11434/v1  # the default; set it for a remote Ollama host
```

`ollama` talks to Ollama's OpenAI-compatible API, so any server exposing `/v1/chat/completions` with JSON-schema structured output (vLLM, for example) works the same way. Install it with `pip install 'marginal-review[ollama]'`. Its reviews cost $0; for a server that bills per token, set `models.<role>.price`. The machine running marginal must reach that URL, so in GitHub Actions that usually means a self-hosted runner on the same network.

Ollama cuts a prompt longer than its context window without an error, and its OpenAI-compatible API ignores a per-request `num_ctx`, so a long PR would be reviewed only in part. Set the window on the server, for example `OLLAMA_CONTEXT_LENGTH=32768 ollama serve`, and set `review.max_prompt_tokens` no higher than it, so marginal says a prompt is too long instead of sending it ([#352](https://github.com/exactml/marginal/issues/352) tracks detecting the cut).

### Your Claude Code subscription (local runs)

On a machine where you've signed in to [Claude Code](https://claude.com/claude-code), `marginal review` can use your subscription instead of an API key:

```bash
marginal review --repo owner/name --pr 42 --provider claude-code
```

`--provider` (and `--model`) replace `models.reviewer` for that run only, so the committed config keeps CI on its API key. Each review runs `claude -p` isolated: no tools, none of your Claude Code settings, memory, MCP servers or skills, and no saved session. Variables that would bill an API key or cloud account (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, and every `CLAUDE_CODE_USE_*` such as Bedrock or Vertex) are not passed on, so the review counts against your plan's usage limits, not an API bill. It needs the `claude` CLI on `PATH`, signed in, so it isn't for CI runners.

## Factory mode (beta)

> **Beta.** Factory mode is new in 0.3.1. Its skills and their names may change between releases; the CI review above does not depend on it.

**The vision.** More and more code is written by coding agents. marginal aims to be the part of that "software factory" that stays the same whichever agent writes the code: the reviewer that checks every change against *your* team's rules, with evidence, at every stage. Today that stage is the pull request. Factory mode brings the same review to your coding session, before anything is pushed, and later skills will add more steps of the loop. marginal stays a reviewer: it never writes your code, and nothing in factory mode runs unless you ask for it.

**What it adds today: `/marginal-pair`.** A Claude Code skill that pairs your coding session with marginal as a separate, isolated reviewer:

1. It runs `marginal review --local` on your unpushed work (local commits and uncommitted changes), on your Claude Code subscription (`--provider claude-code`), with the same config, policies and anti-policies a PR would get.
2. The reviewer runs in its own `claude -p` process with no tools and none of your session's context, so it sees only what the PR's CI review will see and can't simply agree with the code's author.
3. Your session checks each finding against the code and your policies before acting on it: it fixes real ones (one commit each) and disputes false ones with evidence.
4. It repeats until marginal has nothing left, at most 3 rounds, shows you a table of every finding and what happened to it, and **asks before `git push`**.

```text
you:     /marginal:marginal-pair
claude:  round 1: 2 findings → fixed 1 (commit), disputed 1 (evidence)
         round 2: clean
         | round | finding | verdict |
         Push?
you:     yes
```

**Turn it on**, either once for yourself in every repo, as a Claude Code plugin:

```bash
pip install -U marginal-review           # the skill calls the marginal CLI (0.3.1 or later)
```
```text
/plugin install marginal --marketplace exactml/marginal
/marginal:marginal-pair
```

(Before Claude Code 2.1.275, add the marketplace first: `/plugin marketplace add exactml/marginal`, then `/plugin install marginal@marginal`.)

or for the whole team, committed to one repo: `marginal init --factory` writes every skill marginal ships to `.claude/skills/` (today `marginal-pair`, typed as `/marginal-pair`). Plain `marginal init` adds none. The plugin updates when marginal releases a new version (`claude plugin update marginal@marginal`); a committed copy stays as it is until you replace it.

**Nothing runs on its own.** Claude Code can normally start a skill by itself when your request matches the skill's description. Every factory-mode skill sets `disable-model-invocation: true` in its `SKILL.md`, which turns that off: the skill runs only when someone types its command. Saying "ok, push it" just pushes; it doesn't start three review rounds that cost time and subscription usage. There are no background reviews, hooks or daemons, and the skill never pushes or opens a PR without an explicit yes.

## Run it anywhere

The same core agent runs as:

- **GitHub Actions** — the primary integration, zero infrastructure to operate
- **CLI** — `marginal review` for local runs; `marginal review --local origin/main` reviews unpushed work (local commits and uncommitted changes) with git alone, against the config and policies a PR from that branch would get
- **Self-hosted runners** — for orgs that need everything on their own network

No step requires code to leave your infrastructure, and no step requires a marginal-hosted service.

## Contributing

marginal is being designed in the open, and there's no ship deadline forcing shortcuts — it's built to grow with contributors, not around a single team's timeline. Design discussion, issues, and PRs are welcome. A good place to start is an issue labelled [`good first issue`](https://github.com/exactml/marginal/labels/good%20first%20issue) or [`help wanted`](https://github.com/exactml/marginal/labels/help%20wanted).

## License

[MIT](LICENSE)
