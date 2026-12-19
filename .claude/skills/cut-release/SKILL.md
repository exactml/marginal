---
name: cut-release
description: >-
  Cut a marginal release: build CHANGELOG.md's new version section from the
  `changelog.d/` fragments with towncrier, bump `pyproject.toml`, record the
  review-quality scores (major releases only), tag it, and draft GitHub release
  notes with a contributor-thanks section pulled from PRs merged since the
  last tag. Publishing (which triggers the PyPI trusted-publish workflow)
  only happens on explicit confirmation, never automatically. Use when the
  user says "cut a release", "release vX.Y.Z", "ship a new version", or asks
  to prepare/draft release notes for the next marginal version.
allowed-tools: Bash, Read, Edit
---

# cut-release — bump, tag, and draft release notes, confirmed before publishing

Creating a GitHub Release with `published` state fires `.github/workflows/publish.yml`,
which publishes to PyPI immediately via trusted publishing. That step is
irreversible (PyPI does not allow re-uploading a version), so everything up
to release creation should be reversible and reviewable, and the actual
publish must be an explicit, confirmed action -- never a default.

## Step 1 — Decide the version number

Unreleased entries live as fragments in `changelog.d/` (`<issue>.<type>.md`),
not in `CHANGELOG.md`. Preview them and read the current `version` in
`pyproject.toml`:

```bash
towncrier build --draft --version next
```

- If there's any `changelog.d/*.breaking.md` fragment (the preview's
  `### Breaking Changes` has entries), this is a breaking release. Pre-1.0,
  that means bumping the *minor* (`0.1.x` -> `0.2.0`), not the patch -- the
  project doesn't yet promise patch-level compatibility guarantees, but a
  breaking change is still worth signaling above a patch bump.
- Otherwise, bump the patch (`0.1.3` -> `0.1.4`), even when there's a
  `changelog.d/*.security.md` fragment: a security fix never forces a bump on
  its own, so pinned teams can take it as a patch.
- If `changelog.d/` has no fragments at all, there's nothing to release --
  say so and stop.

**Confirm the version number and date with the user before proceeding** --
this is a real, externally-visible decision, not a mechanical default to
apply silently.

## Step 1b — Refresh the popular package lists

Dependency checks flag a new package whose name is one typo from a popular
one, using the lists in `marginal/context/popular/`. Refresh them so each
release compares against current download counts:

```bash
python scripts/refresh_popular_packages.py
git diff --stat marginal/context/popular/
```

Commit any change with the release in Step 4.

## Step 1c — Check model prices

Review cost uses Pydantic's `genai-prices` data, which marginal never
downloads at review time. A release's `constraints.txt` freezes the newest
genai-prices, so its prices are the ones a pinned run uses. Check that it
prices the models the README and the benchmark name:

```bash
pip install -U genai-prices
python -c "from marginal.config.schema import ModelSpec as M; from marginal.providers.pricing import price_for as p; [print(m, p(M(provider=v, model=m))) for v, m in [('anthropic', 'claude-opus-5-5'), ('anthropic', 'claude-haiku-5-5'), ('openai', 'gpt-5.5')]]"
```

A `None` means genai-prices doesn't list that model yet: say so in the
release notes, since its reviews show "price unknown" until a team sets
`models.<role>.price`.

## Step 2 — Build CHANGELOG.md

```bash
towncrier build --version <new> --date <YYYY-MM-DD> --yes
```

This inserts a `## marginal v<new>, <YYYY-MM-DD>` section (all six category
headers, empty ones included) directly under the
`<!-- towncrier release notes start -->` marker at the top of
`CHANGELOG.md`, then `git rm`s the consumed fragments and stages
`CHANGELOG.md`. Read the new section back before moving on: it should sit
above the previous release with one blank line between them.

## Step 3 — Bump `pyproject.toml` and the Claude Code plugin

Update `[project].version` to the new version (no `v` prefix, e.g. `0.1.4`),
and set `"version"` in `.claude-plugin/plugin.json` to the same value: the
plugin only reaches users' `claude plugin update` when that version changes,
and a unit test fails if the two differ. Then check the manifests:

```bash
claude plugin validate . --strict
```

## Step 4 — Commit, branch, and open the release PR

Follow the naming pattern used by every prior release
(`release/v0.1.0` .. `release/v0.1.3`):

```bash
git checkout -b release/v<new>
git add CHANGELOG.md changelog.d pyproject.toml .claude-plugin/plugin.json marginal/context/popular
git commit -m "docs: Cut v<new> release notes

Builds CHANGELOG.md's v<new> section from the changelog.d fragments and
bumps pyproject.toml and the Claude Code plugin to <new>."
git push -u origin release/v<new>
gh pr create --title "docs: Cut v<new> release notes" --label skip-review --body "..."
```

`skip-review` keeps marginal from reviewing the release PR: it holds only
release notes and version bumps that were reviewed in their own PRs.

For a major release (`X.0.0`), don't merge yet: Step 5 adds its
review-quality scores to the same PR. For a minor or patch release, skip
Step 5.

## Step 5 — Record review quality in the release PR

Major releases only: the benchmark calls the model once per case and per
attempt, so it costs money, and `review-quality.yml` refuses any ref but
`release/vX.0.0`. A minor or patch release keeps the last major release's
`baseline.json` and README table unchanged. Start it on the release branch:

```bash
case "<new>" in
  *.0.0)
    LAST=$(gh run list --workflow review-quality.yml --event workflow_dispatch \
      --limit 1 --json databaseId --jq '.[0].databaseId // 0')
    gh workflow run review-quality.yml -f ref=release/v<new> ;;
  *) echo "Minor/patch release: no benchmark" ;;
esac
```

Then wait for that run: the one named after this release's branch, newer than
`LAST` (run ids only go up; GitHub can take a few seconds to list it, and
another run may have been started by hand). Give up after five minutes:

```bash
for _ in $(seq 60); do
  RUN_ID=$(gh run list --workflow review-quality.yml --event workflow_dispatch \
    --json databaseId,displayTitle --jq "[.[] | select(.displayTitle == \"Review quality (release/v<new>)\" and .databaseId > $LAST)][0].databaseId // empty")
  [ -n "$RUN_ID" ] && break
  sleep 5
done
gh run watch "$RUN_ID"
```

- **A failed run** means the benchmark crashed, not that scores dropped
  (a drop never fails the job). Fix it and start it again, then use that
  run's id.
- **Read the run summary** (`gh run view "$RUN_ID" --web`): it compares
  each metric with the last release's `baseline.json`. **Tell the user about
  every metric marked as a drop** before going on. It's a soft gate: the user
  decides whether to ship anyway.

Then download the scores and commit them into the release PR:

```bash
OUT=$(mktemp -d)
gh run download "$RUN_ID" -n review-quality -D "$OUT"
cp "$OUT/score.json" tests/integration/review_quality/baseline.json
```

Update the **Review quality** table in `README.md` from `baseline.json`:
one column per attempt (`attempts.<tool>/<provider>/<model>.overall`), the
median of each metric, and the line under the table naming `v<new>`. Don't round numbers into something
`baseline.json` doesn't say.

```bash
git add tests/integration/review_quality/baseline.json README.md
git commit -m "docs: Record v<new> review-quality scores"
git push
```


Wait for CI to pass, then **squash-merge** -- this repo is squash-only (all
repos in the `exactml` org are, as of 2026-09-12), even though the four
existing releases predate that policy and used a regular merge commit. Don't
follow the older merge-commit precedent for new releases.

## Step 6 — Gather the contributor-thanks list

Find the previous tag and list every PR merged into `master` since it:

```bash
PREV_TAG=$(gh release list --limit 1 --json tagName --jq '.[0].tagName')
PREV_DATE=$(gh api repos/{owner}/{repo}/commits/$PREV_TAG --jq '.commit.committer.date')
gh pr list --repo {owner}/{repo} --state merged --search "merged:>=$PREV_DATE" \
  --json number,title,author,mergedAt --jq '.[] | "\(.number) \(.author.login)"'
```

Collect the unique set of `author.login` values, excluding bots
(`*[bot]`) and excluding the release PR itself. If the only author in the
set is the repo's own maintainer account (no external contributor), **omit
the thanks section entirely** rather than thanking the maintainer for their
own work -- a thanks section only earns its place once there's an actual
external contributor to name.

## Step 7 — Draft the release notes and tag

```bash
gh release create v<new> \
  --title "marginal v<new>" \
  --target master \
  --draft \
  --notes "..."
```

Always create it as `--draft` first -- this stages the tag and notes
without firing the `published` event (so PyPI publish does not trigger),
and gives the user a chance to review the notes on GitHub before deciding to
publish.

Structure the notes body as:

1. **One-sentence headline** stating the practical upshot of this release --
   not marketing copy, just what a user can now do that they couldn't
   before (e.g. "Findings are now structured and land as inline PR comments
   instead of one flat summary."). Skip it if nothing in the release is
   user-visible (e.g. a pure tooling/docs release). Lead it with one emoji
   loosely fitting the release's theme (🎉 for a first release, 🤖 for a
   model/LLM-facing change, 🐛 for a fixes-only release, etc.) -- light
   touch only, this is the one emoji in the whole note.
2. **Per-category bullets** condensed from the CHANGELOG entries for this
   version (not a copy of the whole CHANGELOG, just this release's section
   -- one line per entry, not the full multi-sentence writeup), still
   carrying the `ISSUE`/`PR` links.
3. **Contributor thanks**, from Step 6, if non-empty:
   - A first-time external contributor: `### New Contributors` with
     `- @username made their first contribution in [PR-N](...)` per person.
   - A returning external contributor (has an earlier merged PR in this
     repo): `### Contributors` with a plain `Thanks to @user1, @user2 for
     contributing to this release!` line naming everyone in the set.
4. A closing `📖 Full details: [CHANGELOG.md](...)` link for anyone who
   wants the complete writeup -- the only other emoji in the note. Section
   headers and bullets themselves stay plain; two light touches (headline +
   closing link) reads as considered, a decorated emoji on every header or
   bullet reads as noise.

## Step 8 — Confirm before publishing

**Never run `gh release edit v<new> --draft=false` (or otherwise publish the
draft) without the user explicitly confirming first.** State plainly that
doing so triggers an immediate, irreversible PyPI publish, and wait for a
clear go-ahead before flipping it live.

## Step 9 — Check constraints.txt, and file advisories for security fixes

Publishing runs `publish.yml`: its `constraints` job tests the release
against frozen dependency versions and attaches `constraints.txt` to the
release, and only then does the PyPI job run. Confirm both:

```bash
# This release's run, not the last release's: match the tagged commit.
git fetch -q --tags
SHA=$(git rev-parse "v<new>^{commit}")
RUN_ID=$(gh run list --workflow publish.yml --event release --commit "$SHA" \
  --limit 1 --json databaseId --jq '.[0].databaseId')
gh run watch "$RUN_ID"
gh release view v<new> --json assets --jq '.assets[].name'   # lists constraints.txt
```

An empty `RUN_ID` means GitHub hasn't queued the run yet: wait a few seconds
and list again.

If the `constraints` job failed, nothing reached PyPI: tell the user. A
rerun (`gh run rerun "$RUN_ID"`) checks out the same tag, so it only helps a
flaky failure. For a real one, fix it on `master`, then delete the release and
its tag (`gh release delete v<new> --cleanup-tag`) and cut the same version
again from Step 7: PyPI never received it, so the version number is still
free.

If this release's **Security** section has entries, each fix also needs a
GitHub Security Advisory against the `marginal-review` package on PyPI, with
the affected range (`< <new>`) and `<new>` as the patched version, so teams
watching for security alerts (and repos listing `marginal-review` in a
manifest, through Dependabot) are told. Draft it with the
user (`https://github.com/exactml/marginal/security/advisories/new`); they
publish it.
