# ADR 0014: Route each changed file to a review level (model + effort)

**Status:** Proposed · recorded 2026-12-01

## Context

Every review sends every changed file to `models.reviewer` at one effort. A
12-line docs fix and a change to an auth check with callers across the repo
cost the same and get the same depth. With agents opening many PRs a day,
the cheap end is most of the bill: on the v0.4.0 benchmark a review on
Claude Opus 5.5 costs about $0.07, and thinking is about 35% of that.

Other review tools either let the user pick a depth by hand for the whole
change, or pick it automatically with an extra router model call, using
models the vendor chooses. marginal's rule is that the review's cost stays
predictable: no extra model call to decide how to review.

## Decision

Three fixed **levels**, each a model role from `models`, an effort, and a
list of **rules**:

```yaml
models:
  reviewer: {provider: anthropic, model: claude-opus-5-5}
  light_reviewer: {provider: anthropic, model: claude-haiku-5-5}

review:
  levels:
    deep:
      model: reviewer
      effort: high
      rules:
        - paths: ["*/auth/*", "*/permissions/*", "*/crypto/*"]
        - outside_callers: true
    light:
      model: light_reviewer
      effort: low
      rules:
        - paths: ["docs/*", "*.md", "*.rst"]
        - paths: ["tests/*", "*_test.*", "test_*.*"]
          max_changed_lines: 50
```

`standard` is always `models.reviewer` at the provider's default effort, so
it needs no entry. Without `review.levels`, every file is `standard`: the
review is exactly what it is today.

**Always opt-in, and the team names every model.** marginal never picks a
model for a level and ships no default levels or rules. Each level's `model`
is required and must name a role in `models`, and each level needs at least
one rule. New models ship often, and which one reviews a team's code is the
team's choice. The release benchmark publishes each model's scores to inform
that choice, but it never changes anyone's config.

Each reviewed file (after `ignore_paths`) gets one level, with **no model
call**:

1. **deep** if any `deep` rule matches.
2. else **light** if any `light` rule matches.
3. else **standard**.

**Rules in a list are OR; conditions inside one rule are AND.** That gives
both without a logical-operator language to parse or misread. The one case
that seems to need `not` ("light, except under `auth/`") is the fixed order:
`deep` is checked first. Each condition is computed the same way for every
language, from the diff or the code graph, never by searching file text:

| Condition | Holds when |
|---|---|
| `paths` | the file matches a pattern, matched like `ignore_paths` |
| `max_changed_lines` | the diff's added plus removed lines in the file are at most this. The change's size, not the file's. A file with no diff (binary, too big for GitHub) never holds |
| `outside_callers` | a definition the file changes is called outside the diff (code graph) |

`max_changed_lines` measures a change's size, not its reach: six lines can
change a constant every function reads, and `outside_callers` sees only
calls, in Python only for now. So the recommended config scopes the
small-change rule to tests, and a small change to source code stays
`standard`.

The route records the rule that decided it, such as
`review.levels.light.rules[1]: paths tests/*, *_test.*, test_*.* and at most 50 changed lines`, and the review's
`--format json` lists it per file.

Then:

- **Linked files share a group.** If a changed file calls a definition
  changed in another file, both go to the higher of their two levels, so a
  signature change and its caller are never split across two models.
- **One call per level that has files**, at most three, run concurrently.
  Each file is reviewed once. Never a second pass over the same files.
  Dependency notes go with the highest level present, since a bump's
  callers can be anywhere.
- **Checks run on the whole PR.** The evidence check, the verdict and one
  `max_comments` limit (most severe first) apply to the merged findings, so
  three groups never post more comments than a review does today, and a
  quote in another group's file still counts.
- **One `max_prompt_tokens` for the whole review**: every level's prompt
  counts toward it, so routing never sends more than an unrouted review
  could. Over it, no call is made, as today.
- **One prompt hash for the whole review**, over every group's prompt. A
  push that leaves every prompt unchanged gets no call, as today; any change
  re-runs every group. (A push that only changes docs is already skipped by
  `review.skip_rereview_paths`.)
- **`max_reviews_per_pr` counts pushes, not calls.** A push with three
  calls is one review.
- **The summary says what ran**, in a collapsed list: each level's model,
  effort and files (a fallback shows as `standard (for light)`). A ⚠️ line
  for a level whose model failed stays outside it, so it's always seen.
- **`--provider` / `--model` turn routing off** for that run: every file
  goes to the override model, as today.
- **Re-checking earlier findings is unchanged**: one call to
  `models.reviewer` at low effort.

### A model name that doesn't work

A level whose call fails (an unknown model name, a missing API key, the
provider down) doesn't fail the review and doesn't drop its files: they are
reviewed by `models.reviewer` instead, and the summary says so, naming the
level and the error. Those files were never reviewed by the failed call, so
this is still one review per file. If `models.reviewer` itself fails, the
review fails as it does today.

### `marginal doctor` guides the choice

`doctor` already builds every configured model's provider without calling
it. It adds, still with no model call:

- **Each level, priced:** its provider, model, effort and list price, so the
  team sees what each level costs.
- **No levels set:** a note that every file goes to `models.reviewer`, and
  that a `light` level on a cheaper model cuts the cost of small non-code
  changes.
- **A model name marginal doesn't know:** an Anthropic or OpenAI model that
  genai-prices has no price for is flagged, since it's most often a typo.
  A model newer than that data also shows up here; the review still runs,
  and its cost shows once `models.<role>.price` is set.
- **Levels the wrong way round:** `light` on a model that costs more than
  `models.reviewer` (say Fable for `light`, Opus for `standard`), `deep` on
  one that costs less (Haiku for `deep`), or `light` at a higher effort than
  `deep`. Each is a warning with the fix, not a failure: a team can have a
  reason.
- **Effort a provider ignores:** only the Anthropic provider sends
  `effort` today (OpenAI, Ollama and Claude Code don't), so a level that
  sets one on another provider is noted.

### Cost, broken down by model and effort

With levels, one total would hide what each level costs. So `--format json`
reports usage **per level**: level, provider, model, effort, files, tokens
and cost. The PR's summary footer and `marginal stats` (#164) break the
cost down the same way, by provider, model and effort, never as one number.
Prices come from Pydantic's genai-prices data, or `models.<role>.price`.

## Per-review cost

| PR | Today (Opus 5.5) | Routed |
|---|---|---|
| Docs, or a small test change | ~$0.07 | ~$0.002 (all `light` on Haiku 5.5) |
| Mixed: docs + one core file | ~$0.07 | ~$0.07: `light` adds ~$0.001, `standard` sees fewer files |
| Auth change with outside callers | ~$0.07 | more, `high` effort thinks longer. This is where depth is worth paying for |

These estimates scale the measured Opus 5.5 cost by list prices. The fixed
part of the prompt (instructions, policies, accepted knowledge) is sent once
per call: on Haiku 5.5 a fraction of a cent, on Opus 5.5 about $0.01–0.02
per extra call.

## Trade-offs

| Option | Pros | Cons |
|---|---|---|
| **Per file, rule-based, fixed levels** (chosen) | No extra call. A risky file doesn't make the whole PR expensive. The team picks the models, local ones included. | Up to three calls per push. A cross-file bug the graph doesn't link can be split across models. |
| Per PR, rule-based | One call. Simplest. | One auth file makes a docs-heavy PR `deep`, and one docs file can't make it cheaper. |
| A router model picks the level | Can read intent the rules can't. | An extra call on every push, and a wrong cheap pick is invisible. |
| Cascade: cheap model first, strong model checks | Catches the cheap model's misses. | Two passes over the same files, roughly double the cost. |
| User-named levels | Flexible. | Names and rules nobody shares across repos, and more config to validate. Three fixed names cover the rules. |
| A logical-operator language (`and` / `or` / `not`, nested) | Any rule can be written. | Rules become hard to read in review, and the order deep-then-light already covers `not`. `any:` / `all:` groups can be added later without breaking this format. |
| Any change under N lines is `light` | The most savings. | Size isn't reach: a 6-line change to a constant or an import in a big file goes to the cheap model, and `outside_callers` can't see it. Kept as a condition, but the recommended config only uses it with test paths. A tree-sitter graph (own PR) makes `outside_callers` language-agnostic and can add a condition for changes outside any function. |
| Light only when no definition changed | A small logic change stays `standard`. | Needs a parser per language: the code graph reads Python only, so it would hardcode Python and leave every other language out. A comments-only check on tree-sitter can come later as one more condition. |
| marginal ships default models per level, updated each release | Teams get savings with no config. Upgrades come benchmarked. | marginal would choose which vendor reads a team's code and what it costs, and a marginal upgrade would quietly change both. |
| Follow the provider's "latest" alias | No upgrade work. | Quality and cost change overnight with no release and no benchmark. |
| A separate comment limit for `deep` | More findings on risky code. | More noise, and one more setting. |
| A prompt hash per level | A push that changes only `light` files re-runs only `light`. | Each level's earlier findings must be carried into the new summary and verdict by hand. Docs-only pushes are already skipped. |
| Fail the review when a level's model fails | Loud. | One typo in a cheap level blocks every PR. |

## What this means

- **Always opt-in.** Nothing changes for a repo that doesn't add
  `review.levels`. The release benchmark adds an attempt with `light` on a
  cheaper model and publishes recall and cost per case kind, so a team can
  see what a level costs it in quality before turning it on.
- `marginal stats` breaks finding outcomes (posted, fixed, dismissed) down by
  level and model, so a team can see what a cheaper level costs in quality
  on its own PRs.
- A `light` model on a local server (Ollama on the team's own machine) works
  through the existing `base_url`. A protected server needs a token, which
  is a separate provider change.
- The routing rules see paths, line counts and the code graph, which are
  already on the runner. No new data leaves it, but one review can now reach
  two providers, and `docs/compliance.md` says so.
