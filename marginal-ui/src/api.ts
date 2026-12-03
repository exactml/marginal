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

export const fetchProposals = (refresh = false) =>
  call<Proposals>(`/api/proposals${refresh ? "?refresh=1" : ""}`);

// The header marks a write as coming from this page; another site's page
// can't send it without a CORS preflight the server never allows.
const write = (url: string, body: object) =>
  call<{ ok: true }>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Marginal-UI": "1" },
    body: JSON.stringify(body),
  });

// "reject" a proposed claim (an edit to an accepted one puts its text back), or
// "remove" an accepted one; both go into the knowledge PR.
export const rejectClaim = (path: string, intent: "reject" | "remove") =>
  write("/api/claims/reject", { path, intent });
export const editClaim = (path: string, text: string) => write("/api/claims/edit", { path, text });
