# ADR 0016: Build the SCIP index in the action

**Status:** Proposed · recorded 2026-12-14

## Context

marginal finds callers outside the diff with a code graph. A SCIP index
resolves what name matching can't: import aliases, same-named methods on
different classes, re-exports, calls through a module. The graph e2e on
marginal-client showed the gap. With an index, every caller case resolved;
without one, the built-in graphs missed aliases, `money.total()` and any name
defined twice in the repo.

marginal reads an index but never builds one (ADR 0003). Until now, the team
built it in its own workflow, which takes five things to get right:

- the indexer and its flags, for each language;
- `clean: false` on the action, or its checkout deletes the index;
- `index.scip.commit`, or marginal has to guess which files changed since
  the index was built (#389);
- caching, or every push pays the indexing time;
- one index per language, though `context.scip_index` takes one path (#408).

Few teams will do all five, so most reviews run on name matching.

## Decision

1. **marginal-action builds the index when asked.** A new input,
   `index: python, typescript`, off by default.
2. **After the action's own checkout.** Nothing an earlier step leaves in
   the workspace is needed, so `clean` stays at its default.
3. **At the repo root, with pinned indexers.** `@sourcegraph/scip-python`
   and `@sourcegraph/scip-typescript` write one file per language. The files
   are concatenated into one `index.scip`. Concatenated SCIP indexes read as
   one, because their documents are appended. Building at the root keeps one
   project root for all of them.
4. **The commit file always comes with it.** `git rev-parse HEAD` goes into
   `index.scip.commit`, so marginal reads the files changed since the index
   was built from source, and never has to guess.
5. **Cached per base commit.** `actions/cache` keyed on the OS, the
   languages and the PR's base commit. Later pushes to a PR reuse the index
   while its base stays put. A fallback restore of an older one is used if
   building fails.
6. **No dependency install by default.** Callers between the repo's own
   files resolve from its source. Installing (`npm ci`, `pip install -e .`)
   runs the PR's own install scripts in the job that holds the API keys.
   `index-setup` runs a command first, for teams who want third-party types
   resolved.
7. **The index never fails the review.** An indexer that fails prints a
   warning, and its language gets the built-in graph.

marginal itself still never runs an indexer. The action, which already runs
in the team's CI with the team's permissions, does.

## Trade-offs

- **Indexing time on a cache miss:** about 10–15 seconds per language on a
  small repo, more on a large one, and up to about 1 GB of memory for a big
  TypeScript project.
- **Caches are per PR.** A cache saved in a PR run is scoped to that PR, so
  each PR builds once per base commit. A team that also runs the action on
  pushes to its main branch would share one index across PRs; that's not
  set up here.
- **Root-only builds.** A monorepo whose packages each have their own
  `tsconfig.json` and no root one gets `--infer-tsconfig` at the root, which
  may resolve less than indexing each package. #408 (several index paths)
  would allow one index per package.
- **Python and TypeScript only.** Other languages still build their own
  index and pass `clean: false`.

## What this means

- A team gets precise callers by adding one line to its workflow.
- marginal's own workflow can use it, so every marginal PR runs the SCIP
  path on real code.
- The guess for indexes without a commit file (#409) matters only for
  indexes teams build themselves.
