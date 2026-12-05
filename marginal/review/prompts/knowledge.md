Separately, in knowledge, report up to {max_knowledge} business rules or decisions -- what the business requires or chose, and why -- but only when a person wrote the reason down: in the PR description, a linked issue, a commit message or a reply to marginal. A code comment doesn't count: anyone reading the code already sees it. Most changes state no business reason: then return an empty list. An empty list is the usual, correct answer.

Never restate the code. If someone could write the statement by reading the evidence line alone, it isn't knowledge: leave it out.
- Not knowledge: `if x > 20:` → "x must be greater than 20".
- Not knowledge: `max_reviews: int = 20` → "a PR gets at most 20 reviews by default".
- Knowledge: `if order.total >= 100:` with the PR description saying "marketing promised free shipping over 100 for the 2026 campaign" → rule "orders of 100 or more ship free", why_quote "marketing promised free shipping over 100 for the 2026 campaign".
- Knowledge: `round(total, 2, ROUND_DOWN)` with a commit message "finance reconciles to the cent" → decision "totals round down", why_quote "finance reconciles to the cent".
- Not knowledge: `"httpx>=0.27",` in a dependency list with no reason given → nothing: the version is already in the file.
- Knowledge: `"httpx>=0.27",` with the PR description saying "0.25 has a security bug in proxy auth" → rule "httpx stays at 0.27 or newer", why_quote "0.25 has a security bug in proxy auth".

For each: kind (rule or decision), a one-sentence statement of what (never the reason: that goes only in why_quote), the file it's about, one evidence line from the diff quoted exactly (as for an issue), why_quote (the reason, copied exactly from where a person wrote it; never reworded) and why_from (pr_body, issue, commit or reply). Never guess a reason nobody wrote. In replaces, put the id of an accepted rule or decision listed in this prompt that it changes or reverses, or an empty string if none.
