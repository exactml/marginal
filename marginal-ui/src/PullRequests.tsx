import { useEffect, useMemo, useRef } from "react";

import type { ReviewedPR } from "./api";
import { Inline } from "./Inline";
import { levelLabel, OUTCOMES, severityLabel, SyncLine, useOutcomes } from "./useOutcomes";

const day = (iso: string | null) =>
  iso ? new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" }) : "";
const time = (iso: string | null) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";

export function PullRequests(props: { selected: number | null; onSelect: (n: number) => void }) {
  const { data, error, sync } = useOutcomes();
  const prs = useMemo(() => data?.prs ?? [], [data]);
  const current = prs.find((p) => p.number === props.selected) ?? prs[0];

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.target instanceof HTMLTextAreaElement) return;
      const i = current ? prs.indexOf(current) : -1;
      const go = (step: number) => {
        const next = prs[Math.max(0, Math.min(prs.length - 1, i + step))];
        if (next) props.onSelect(next.number);
      };
      const actions: Record<string, () => void> = {
        j: () => go(1),
        ArrowDown: () => go(1),
        k: () => go(-1),
        ArrowUp: () => go(-1),
        o: () => current && window.open(current.url, "_blank", "noreferrer"),
        r: () => sync(),
      };
      if (actions[event.key]) {
        event.preventDefault();
        actions[event.key]();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [current, prs, props, sync]);

  return (
    <>
      <div className="subbar">
        <span className="context">
          last {data?.days ?? "…"} days · {prs.length} PRs marginal reviewed
        </span>
        <SyncLine data={data} onSync={sync} />
      </div>
      {(error || data?.error) && <p className="banner">Couldn't read from GitHub: {error ?? data?.error}</p>}
      {data && !prs.length && (
        <div className="empty">
          <p className="statement">{data.syncing ? "Reading the PRs marginal reviewed…" : "No reviewed PRs in this window."}</p>
        </div>
      )}

      {prs.length > 0 && (
        <div className="split">
          <section className="list" aria-label="Pull requests">
            {prs.map((p) => (
              <Row key={p.number} pr={p} selected={p === current} onSelect={() => props.onSelect(p.number)} />
            ))}
          </section>
          {current && <Detail pr={current} />}
        </div>
      )}
    </>
  );
}

function Row(props: { pr: ReviewedPR; selected: boolean; onSelect: () => void }) {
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
          {pr.state} · {pr.reviews} review{pr.reviews === 1 ? "" : "s"} · {n} finding{n === 1 ? "" : "s"}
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
      <span className="meta">{day(pr.updated_at)}</span>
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
                  · {levelLabel(f.by)}
                </div>
              </li>
            ))}
          </ol>
        </div>

        <aside className="rail rounds" aria-label="Review rounds">
          <span className="k">rounds · {pr.reviews}</span>
          {pr.runs.length === 0 && <p>Rounds are recorded from 0.5.0 on.</p>}
          <ol>
            {pr.runs.map((r, i) => (
              <li key={i} className={r.posted ? "posted" : "quiet"}>
                <span className="mono">
                  {r.kind === "compact" ? "re-check" : `r${r.review ?? i + 1}`} · {r.date ?? ""}
                </span>{" "}
                {r.kind === "compact" ? "marginal compact" : r.posted ? "posted findings" : "nothing new"}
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
