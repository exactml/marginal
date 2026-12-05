# ADR 0015: Knowledge needs a stated reason

**Status:** Proposed · recorded 2026-12-04

## Context

Reviews report business rules and decisions next to their findings (ADR
0011), and a merged PR proposes them for the knowledge folder. The model
saw only code: the diff, its callers, and replies to marginal. So what it
reported was the code restated:

```
evidence:  max_reviews_per_pr: int = 20
claim:     "Each PR gets at most 20 model reviews by default."
```

A reviewer reading that file already knows this. On marginal's own repo, 27
claims were accepted in one knowledge PR; in the 21 PRs reviewed after it,
one of them was cited, and a review never needed it to catch anything. The
next knowledge PR held about 48 more, about 8 per merged PR, faster than
anyone reviews them.

What a team can't read off the code is **why**: a customer promise, a past
incident, a finance rule. That is written in the PR description, the issue
it closes, commit messages and replies, and the model was shown none of
the first three. A code comment is next to the code, so a reviewer reading
the file already has it.

## Decision

1. **A claim is what + why, and the why is quoted.** Each rule or decision
   a review reports carries `why_quote` and `why_from` (`pr_body`,
   `issue`, `commit`, `reply`; not code comments).
   It's kept only if `why_quote` is found in the source it names, with no
   model call, and the quote itself is stored as the reason: the model
   can't make one up or reword one.
2. **The quote must add something.** It needs at least 3 content words that
   neither the statement nor the evidence line has (code names split at `_`
   and case, common words ignored). "x has to exceed 20" for `if x > 20`
   adds one, so it's dropped.
3. **The model sees what people wrote.** With `proposals.enabled`, the
   review prompt gets the PR title and description, the issues it closes
   (`Closes #N`, at most 3), and its commit messages. Still one model call
   per level; up to 1 + 3 extra GitHub reads. The section is capped at 6000
   characters (about 1,500 tokens) and goes into every level's prompt, so
   each level's call costs that much more input; it's dropped first when a
   prompt is over `review.max_prompt_tokens`. `--local` uses local commit
   messages only.
4. **Nothing is the usual answer.** The prompt says most changes state no
   business reason and an empty list is correct. A PR proposes nothing then.
5. **The reason is kept.** A proposed claim's file holds it as `why`, and reviews see
   it next to the statement.
6. **The review is the only source.** A merged PR no longer proposes
   dependencies, installs, owners or releases from its manifests and
   CODEOWNERS, or decisions from replies that match words like
   "intentional": none carries a reason a person wrote, and git already
   records the first four. A dependency change with a reason is still
   proposed, by the review:

   ```
   evidence:  "httpx>=0.27",
   claim:     rule "httpx stays at 0.27 or newer"
   why_quote: "0.25 has a security bug in proxy auth"   (pr_body)
   ```

   A reply to a finding reaches the review prompt, so a decision stated in
   one is proposed with the reply as `why_from`. One posted after the last
   review, with no push after it, is seen by no review and isn't proposed.

Knowledge in a review posted before this has no `why`, so it's not proposed
at merge.

## Consequences

- Far fewer proposals, each with a reason the team can check at its source.
- Knowledge depends on people writing reasons down. A team that writes no
  PR descriptions gets no knowledge from PRs. Asking the people on the PR
  for the reason when a change looks like a business choice is next.
- The word count is a heuristic: a restatement in new words can pass.
- The quote check proves the reason was written down before the review, in
  the PR's own text. It doesn't prove a person wrote it: a description or
  commit message an agent drafted passes too, and its reason may be the
  agent's guess. Asking the people on the PR is what would confirm it.
