// The shapes `marginal ui`'s Python API returns (marginal/ui/proposals.py).

export type Level = "critical" | "high" | "medium" | "low";

export interface Flag {
  id: string;
  level: Level;
  note: string;
}

export interface Evidence {
  file: string;
  line: number;
  lines: { n: number; text: string }[];
}

export interface Claim {
  path: string;
  text: string;
  id: string;
  repo: string;
  kind: "rule" | "decision";
  statement: string;
  about: string;
  source: string | null;
  pr: number | null;
  author: string | null;
  supersedes: string | null;
  scope: "repo" | "path";
  level: Level | null;
  flags: Flag[];
  evidence: Evidence | null;
  replaces: { id: string; statement: string; about: string } | null;
  // A proposed claim: new, or an edit to an accepted one.
  change?: "new" | "edit";
  // An accepted claim: what the open proposal does to it.
  pending?: "removal" | "edit" | null;
}

export interface Proposals {
  repo: string;
  server_url: string;
  default_branch: string;
  pull_request: { number: number; title: string; url: string; branch: string; head: string } | null;
  claims: Claim[];
  accepted: Claim[];
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error ?? `${response.status} ${response.statusText}`);
  return body as T;
}

const q = (repo: string) => `repo=${encodeURIComponent(repo)}`;

export const fetchRepos = () => call<{ repos: string[] }>("/api/repos");

export const fetchProposals = (repo: string, refresh = false) =>
  call<Proposals>(`/api/proposals?${q(repo)}${refresh ? "&refresh=1" : ""}`);

// The header marks a write as coming from this page; another site's page
// can't send it without a CORS preflight the server never allows.
const write = (url: string, body: object) =>
  call<{ ok?: true; started?: boolean }>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Marginal-UI": "1" },
    body: JSON.stringify(body),
  });

// "reject" a proposed claim (an edit to an accepted one puts its text back), or
// "remove" an accepted one; both go into the knowledge PR.
export const rejectClaim = (repo: string, path: string, intent: "reject" | "remove") =>
  write("/api/claims/reject", { repo, path, intent });
export const editClaim = (repo: string, path: string, text: string) =>
  write("/api/claims/edit", { repo, path, text });

// Outcomes: each PR marginal reviewed, from `marginal ui`'s synced cache
// (marginal/ui/outcomes.py).

export type Outcome = "fixed" | "dismissed" | "open";

export interface Finding {
  id: number;
  severity: Level | "pre_existing";
  outcome: Outcome;
  // `level:provider:model:effort`, or null before marginal recorded it.
  by: string | null;
  // The id of the accepted claim it rests on; absent on records synced before.
  cites?: string | null;
  path: string | null;
  line: number | null;
  url: string | null;
  created_at: string | null;
  message: string;
}

export interface Round {
  review: number | null;
  date: string | null;
  posted: boolean | null;
  kind: string;
  cost_usd: number | null;
  by_model: Record<string, Record<string, number | null>>;
}

export interface ReviewedPR {
  repo: string;
  // False for a PR marginal didn't review: kept so search can find it.
  reviewed: boolean;
  number: number;
  title: string;
  url: string;
  author: string | null;
  state: "open" | "closed" | "merged";
  created_at: string;
  updated_at: string;
  merged_at: string | null;
  reviews: number;
  runs: Round[];
  // By `provider:model:effort`; empty when the reviews predate cost records.
  usage: Record<string, { calls?: number; usd?: number | null }>;
  // Null when unrecorded or a call has no price.
  cost_usd: number | null;
  findings: Finding[];
}

export interface Outcomes {
  repos: string[];
  days: number;
  synced_at: string | null;
  syncing: { done: number; total: number | null } | null;
  error: string | null;
  prs: ReviewedPR[];
}

export const fetchOutcomes = () => call<Outcomes>("/api/outcomes");
export const syncOutcomes = () => write("/api/outcomes/sync", {});

// One PR by number: from the cache, or read from GitHub (throttled) when it's
// outside the synced window.
export const fetchSession = (repo: string, number: number) =>
  call<ReviewedPR>(`/api/sessions/${number}?${q(repo)}`);
