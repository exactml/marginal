import { useEffect, useMemo, useRef, useState } from "react";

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

// One PR's reviews: every round marginal ran on it, and what happened to each
// finding.
export function Reviews(props: { selected: number | null; onSelect: (n: number) => void }) {
  const { data, error, sync } = useOutcomes();
  const [query, setQuery] = useState("");
  const [lookedUp, setLookedUp] = useState<ReviewedPR | null>(null);
  const [lookup, setLookup] = useState<string | null>(null);
  const search = useRef<HTMLInputElement>(null);

  const prs = useMemo(() => data?.prs ?? [], [data]);
  const shown = useMemo(() => {
    const q = query.trim().replace(/^#/, "").toLowerCase();
    if (!q) return prs;
    return prs.filter((p) => String(p.number).startsWith(q) || p.title.toLowerCase().includes(q));
  }, [prs, query]);
  const current =
    prs.find((p) => p.number === props.selected) ??
    (lookedUp && lookedUp.number === props.selected ? lookedUp : undefined) ??
    (props.selected === null ? shown[0] : undefined);

  // Each selected number is looked up once, whatever happened to the last one.
  const tried = useRef<number | null>(null);

  // A link or a search to a PR outside the window: ask the server, which reads
  // it from GitHub once (throttled) and caches it.
  const open = async (number: number) => {
    tried.current = number; // the route change below must not look it up again
    props.onSelect(number);
    if (prs.some((p) => p.number === number)) return;
    setLookup(`Looking up #${number} on GitHub…`);
    try {
      setLookedUp(await fetchSession(number));
      setLookup(null);
    } catch (e) {
      setLookedUp(null);
      setLookup((e as Error).message);
    }
  };

  useEffect(() => {
    if (props.selected === null || !data || current || tried.current === props.selected) return;
    tried.current = props.selected;
    open(props.selected);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.selected, data]);
  const select = (number: number) => {
    setLookup(null);
    props.onSelect(number);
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
        if (next) select(next.number);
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

  const onSearch = (event: React.FormEvent) => {
    event.preventDefault();
    const number = query.trim().replace(/^#/, "");
    if (/^\d+$/.test(number)) open(Number(number));
    else if (shown[0]) props.onSelect(shown[0].number);
  };

  return (
    <>
      <div className="subbar">
        <span className="context">
          last {data?.days ?? "…"} days · {prs.length} PRs reviewed
        </span>
        <SyncLine data={data} onSync={sync} />
      </div>
      {(error || data?.error) && <p className="banner">Couldn't read from GitHub: {error ?? data?.error}</p>}

      <div className="split">
        <section className="list" aria-label="Reviewed pull requests">
          <form className="search" onSubmit={onSearch} role="search">
            <input
              ref={search}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="PR number or title"
              aria-label="Find a reviewed PR by number or title"
              spellCheck={false}
            />
            <kbd>/</kbd>
          </form>
          {lookup && <p className="lookup">{lookup}</p>}
          {query && /^#?\d+$/.test(query.trim()) && !shown.some((p) => `#${p.number}` === `#${query.trim().replace(/^#/, "")}`) && (
            <p className="lookup meta">Not in the last {data?.days} days: press ↵ to read #{query.trim().replace(/^#/, "")} from GitHub.</p>
          )}
          {data && !shown.length && !query && (
            <p className="lookup meta">{data.syncing ? "Reading the PRs marginal reviewed…" : "No reviewed PRs in this window."}</p>
          )}
          {lookedUp && !prs.includes(lookedUp) && (
            <Row pr={lookedUp} selected={lookedUp === current} older onSelect={() => select(lookedUp.number)} />
          )}
          {shown.map((p) => (
            <Row key={p.number} pr={p} selected={p === current} onSelect={() => select(p.number)} />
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
          {pr.state} · {pr.reviews} round{pr.reviews === 1 ? "" : "s"} · {n} finding{n === 1 ? "" : "s"}
          {counts.open > 0 && <> · {counts.open} open</>}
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
  const findings = [...pr.findings].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const quiet = [...pr.runs].reverse().findIndex((r) => r.posted);
  return (
    <article className="pane">
      <div className="meta">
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
