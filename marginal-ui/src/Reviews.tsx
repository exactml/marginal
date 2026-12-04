import { Fragment, useEffect, useMemo, useRef, useState } from "react";

import { fetchSession, type ReviewedPR } from "./api";
import { Inline } from "./Inline";
import { LevelName, money, OUTCOMES, severityLabel, SyncLine, useOutcomes } from "./useOutcomes";

const day = (iso: string | null) =>
  iso ? new Date(iso).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }) : "";
// Month and day only, in any locale ("Dec 3", "3 Dec", "3. Dez."). A full
// timestamp converts to local time; a date-only value (a round's) is that day.
const shortDay = (value: string) =>
  new Date(value.length === 10 ? `${value}T00:00:00` : value).toLocaleDateString([], {
    month: "short",
    day: "numeric",
  });
const time = (iso: string | null) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";

export interface Selection {
  repo: string;
  number: number;
}
const keyOf = (pr: { repo: string; number: number }) => `${pr.repo}#${pr.number}`;
// A repo by its name alone, or owner/name when two served repos share a name.
let served: string[] = [];
export const setServedRepos = (repos: string[]) => {
  served = repos;
};
const nameOf = (repo: string) => repo.split("/").pop() ?? repo;
export const repoName = (repo: string) =>
  served.filter((r) => nameOf(r) === nameOf(repo)).length > 1 ? repo : nameOf(repo);

// One PR's reviews: every round marginal ran on it, and what happened to each
// finding. The list shows reviewed PRs; search also finds ones marginal didn't
// review, by number or title.
export function Reviews(props: {
  filter: string | null;
  repos: string[];
  selected: Selection | null;
  onSelect: (s: Selection) => void;
}) {
  const { data, error, sync } = useOutcomes();
  const [query, setQuery] = useState("");
  const [lookedUp, setLookedUp] = useState<ReviewedPR | null>(null);
  const [lookup, setLookup] = useState<string | null>(null);
  const search = useRef<HTMLInputElement>(null);

  const inRepo = useMemo(
    () => (data?.prs ?? []).filter((p) => !props.filter || p.repo === props.filter),
    [data, props.filter],
  );
  const reviewed = useMemo(() => inRepo.filter((p) => p.reviewed), [inRepo]);
  const q = query.trim().replace(/^#/, "").toLowerCase();
  // With several repos shown, rows are grouped by repo (in the order they were
  // served, newest first within each), so j/k follow what's on screen.
  const grouped = !props.filter && props.repos.length > 1;
  const shown = useMemo(() => {
    const matches = q
      ? inRepo.filter((p) => String(p.number).startsWith(q) || (p.title ?? "").toLowerCase().includes(q))
      : reviewed;
    return grouped ? props.repos.flatMap((r) => matches.filter((p) => p.repo === r)) : matches;
  }, [inRepo, reviewed, q, grouped, props.repos]);
  // A selection outside the filtered repo falls back to that repo's first PR.
  const sel = props.selected && (!props.filter || props.selected.repo === props.filter) ? props.selected : null;
  const current =
    (sel && inRepo.find((p) => p.repo === sel.repo && p.number === sel.number)) ||
    (sel && lookedUp && keyOf(lookedUp) === keyOf(sel) ? lookedUp : undefined) ||
    (sel === null ? shown[0] : undefined);

  // Each selection is looked up once, whatever happened to the last one.
  const tried = useRef<string | null>(null);

  // A PR outside the window: ask the server, which reads it from GitHub once
  // (throttled) and caches it.
  const open = async (target: Selection) => {
    tried.current = keyOf(target); // the route change below must not look it up again
    props.onSelect(target);
    if (inRepo.some((p) => keyOf(p) === keyOf(target))) return;
    setLookup(`Looking up ${repoName(target.repo)} #${target.number} on GitHub…`);
    try {
      setLookedUp(await fetchSession(target.repo, target.number));
      setLookup(null);
    } catch (e) {
      setLookedUp(null);
      setLookup((e as Error).message);
    }
  };

  useEffect(() => {
    if (!sel || !data || current || tried.current === keyOf(sel)) return;
    open(sel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sel?.repo, sel?.number, data]);
  const select = (pr: ReviewedPR) => {
    setLookup(null);
    props.onSelect({ repo: pr.repo, number: pr.number });
  };

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.target instanceof HTMLInputElement) {
        if (event.key === "Escape") (event.target as HTMLInputElement).blur();
        return;
      }
      const i = current ? shown.indexOf(current) : -1;
      const go = (step: number) => {
        const next = shown[Math.max(0, Math.min(shown.length - 1, i + step))];
        if (next) select(next);
      };
      const actions: Record<string, () => void> = {
        j: () => go(1),
        ArrowDown: () => go(1),
        k: () => go(-1),
        ArrowUp: () => go(-1),
        o: () => current && window.open(current.url, "_blank", "noreferrer"),
        "/": () => search.current?.focus(),
      };
      if (actions[event.key]) {
        event.preventDefault();
        actions[event.key]();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [current, shown, props, sync]);

  // Which repo a typed number means: the filter, or the only repo. With several
  // and no filter, a number already in the window is found by search; an older
  // one needs the filter to say where to look.
  const lookupRepo = props.filter ?? (props.repos.length === 1 ? props.repos[0] : null);
  const number = /^\d+$/.test(q) ? Number(q) : null;
  const found = number !== null && shown.some((p) => p.number === number);

  const onSearch = (event: React.FormEvent) => {
    event.preventDefault();
    const exact = number !== null ? shown.find((p) => p.number === number) : undefined;
    if (exact) select(exact); // `34` opens #34, not #341 listed above it
    else if (number !== null && lookupRepo) open({ repo: lookupRepo, number });
    else if (shown[0]) select(shown[0]);
  };

  return (
    <>
      <div className="subbar">
        <span className="context">
          last {data?.days ?? "…"} days · {reviewed.length} PRs reviewed
          {props.filter ? ` in ${repoName(props.filter)}` : props.repos.length > 1 ? ` across ${props.repos.length} repos` : ""}
        </span>
        <SyncLine data={data} onSync={sync} />
      </div>
      {(error || data?.error) && <p className="banner">Couldn't read from GitHub: {error ?? data?.error}</p>}

      <div className="split reviews-split">
        <section className="list" aria-label="Reviewed pull requests">
          <form className="search" onSubmit={onSearch} role="search">
            <input
              ref={search}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="PR number or title"
              aria-label="Find a PR by number or title"
              spellCheck={false}
            />
            <kbd>/</kbd>
          </form>
          {lookup && <p className="lookup">{lookup}</p>}
          {number !== null && !found && (
            <p className="lookup meta">
              {lookupRepo
                ? `Not in the last ${data?.days} days: press ↵ to read ${repoName(lookupRepo)} #${number} from GitHub.`
                : `Not in the last ${data?.days} days: choose a repo above to look up #${number}.`}
            </p>
          )}
          {data && !shown.length && !q && (
            <p className="lookup meta">{data.syncing ? "Reading the PRs marginal reviewed…" : "No reviewed PRs in this window."}</p>
          )}
          {lookedUp && (!props.filter || lookedUp.repo === props.filter) && !inRepo.some((p) => keyOf(p) === keyOf(lookedUp)) && (
            <Row pr={lookedUp} selected={lookedUp === current} older onSelect={() => select(lookedUp)} />
          )}
          {shown.map((p, i) => (
            <Fragment key={keyOf(p)}>
              {grouped && p.repo !== shown[i - 1]?.repo && (
                <div className="group repo-group" title={p.repo}>
                  <span className="repo-group-name">{p.repo}</span>
                  <span>· {shown.filter((x) => x.repo === p.repo).length}</span>
                </div>
              )}
              <Row pr={p} selected={p === current} onSelect={() => select(p)} />
            </Fragment>
          ))}
        </section>
        {current ? <Detail pr={current} /> : <div className="pane" />}
      </div>
    </>
  );
}

function Row(props: { pr: ReviewedPR; selected: boolean; older?: boolean; onSelect: () => void }) {
  const { pr, selected } = props;
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (selected) ref.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  const counts = Object.fromEntries(OUTCOMES.map((o) => [o, pr.findings.filter((f) => f.outcome === o).length]));
  const n = pr.findings.length;
  return (
    <button ref={ref} className={`item pr${selected ? " sel" : ""}`} onClick={props.onSelect}>
      <span className="num pr-n">#{pr.number}</span>
      <span className="body">
        <span className="t">{pr.title}</span>
        <span className="meta">
          {props.older ? "older · " : ""}
          {pr.reviewed ? (
            <>
              {pr.state} · {pr.reviews} round{pr.reviews === 1 ? "" : "s"} · {n} finding{n === 1 ? "" : "s"}
              {counts.open > 0 && <> · {counts.open} open</>}
            </>
          ) : (
            <>{pr.state} · not reviewed</>
          )}
        </span>
        {n > 0 && (
          <span className="strip thin" aria-hidden>
            {OUTCOMES.map((o) => (
              <i key={o} className={o[0]} style={{ width: `${(100 * counts[o]) / n}%` }} />
            ))}
          </span>
        )}
      </span>
      <span className="meta right-col">
        {pr.updated_at ? shortDay(pr.updated_at) : ""}
        {pr.cost_usd !== null && <span className="cost">{money(pr.cost_usd)}</span>}
      </span>
    </button>
  );
}

function Detail({ pr }: { pr: ReviewedPR }) {
  if (!pr.reviewed)
    return (
      <article className="pane">
        <div className="meta">
          <span className="repo-chip">{pr.repo}</span>
          <a href={pr.url} target="_blank" rel="noreferrer">
            #{pr.number}
          </a>{" "}
          · {pr.state}
          {pr.author && <> · by {pr.author}</>} · opened {day(pr.created_at)}
        </div>
        <h1 className="statement">{pr.title}</h1>
        <p className="hint">marginal didn't review this pull request: there are no rounds or findings to show.</p>
      </article>
    );
  const findings = [...pr.findings].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const quiet = [...pr.runs].reverse().findIndex((r) => r.posted);
  return (
    <article className="pane">
      <div className="meta">
        <span className="repo-chip">{pr.repo}</span>
        <a href={pr.url} target="_blank" rel="noreferrer">
          #{pr.number}
        </a>{" "}
        · {pr.state}
        {pr.author && <> · by {pr.author}</>} · opened {day(pr.created_at)}
        {pr.merged_at && <> · merged {day(pr.merged_at)}</>}
        {pr.cost_usd !== null && <> · {money(pr.cost_usd)} over {pr.reviews} rounds</>}
      </div>
      <h1 className="statement">{pr.title}</h1>

      <div className="pane-grid">
        <div>
          <h2 className="label meta">findings · {findings.length}</h2>
          {findings.length === 0 && <p className="meta">marginal posted no inline findings on this PR.</p>}
          <ol className="findings">
            {findings.map((f) => (
              <li key={f.id} className={`finding ${f.outcome}`}>
                <div className="fhead">
                  <span className={`sev ${f.severity}`}>{severityLabel(f.severity)}</span>
                  <span className={`outcome ${f.outcome}`}>{f.outcome}</span>
                  <span className="meta">
                    {day(f.created_at)} {time(f.created_at)}
                  </span>
                </div>
                <p className="fmsg">
                  <Inline text={f.message.split("\n\n")[0]} />
                </p>
                <div className="meta">
                  {f.url ? (
                    <a href={f.url} target="_blank" rel="noreferrer">
                      {f.path}
                      {f.line ? `:${f.line}` : ""}
                    </a>
                  ) : (
                    f.path
                  )}{" "}
                  · <LevelName by={f.by} />
                </div>
              </li>
            ))}
          </ol>
        </div>

        <aside className="rail rounds" aria-label="Review rounds">
          <span className="k">rounds · {pr.reviews}</span>
          {pr.runs.length === 0 && <p>No review rounds recorded for this PR.</p>}
          {/* One line per round: number, date, what it did, cost. */}
          <ol className="round-lines">
            {pr.runs.map((r, i) => (
              <li key={i} className={r.posted ? "posted" : "quiet"}>
                <span className="rn">{r.kind === "compact" ? "re" : `r${r.review ?? i + 1}`}</span>
                <span className="rd">{r.date ? shortDay(r.date) : ""}</span>
                <span className="rw">{r.kind === "compact" ? "re-check" : r.posted ? "posted" : "nothing new"}</span>
                <span className="rc">{r.cost_usd !== null ? money(r.cost_usd) : ""}</span>
              </li>
            ))}
          </ol>
          {quiet > 0 && (
            <p>
              The last {quiet} round{quiet === 1 ? "" : "s"} posted nothing new: the review converged.
            </p>
          )}
        </aside>
      </div>
    </article>
  );
}
