import { useEffect, useMemo } from "react";

import type { Finding, Outcome } from "./api";
import { levelLabel, OUTCOMES, pct, SEVERITIES, severityLabel, SyncLine, useOutcomes } from "./useOutcomes";

interface Tally {
  key: string;
  posted: number;
  fixed: number;
  dismissed: number;
  open: number;
}

function tally(findings: Finding[], keyOf: (f: Finding) => string): Tally[] {
  const rows = new Map<string, Tally>();
  for (const f of findings) {
    const key = keyOf(f);
    const row = rows.get(key) ?? { key, posted: 0, fixed: 0, dismissed: 0, open: 0 };
    row.posted += 1;
    row[f.outcome as Outcome] += 1;
    rows.set(key, row);
  }
  return [...rows.values()];
}

export function Outcomes() {
  const { data, error, sync } = useOutcomes();
  const prs = data?.prs ?? [];
  const findings = useMemo(() => prs.flatMap((p) => p.findings), [prs]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "r" && !event.metaKey && !event.ctrlKey && !(event.target instanceof HTMLTextAreaElement)) sync();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sync]);

  const reviews = prs.reduce((n, p) => n + p.reviews, 0);
  const all = tally(findings, () => "all")[0] ?? { key: "all", posted: 0, fixed: 0, dismissed: 0, open: 0 };
  const bySeverity = tally(findings, (f) => f.severity).sort(
    (a, b) => SEVERITIES.indexOf(a.key as never) - SEVERITIES.indexOf(b.key as never),
  );
  const byLevel = tally(findings, (f) => f.by ?? "").sort((a, b) => b.posted - a.posted);
  const byFile = tally(findings, (f) => f.path ?? "")
    .filter((r) => r.key && r.dismissed > 0)
    .sort((a, b) => b.dismissed - a.dismissed || b.posted - a.posted)
    .slice(0, 8);
  const lowShare = findings.filter((f) => f.severity === "low").length;

  return (
    <>
      <div className="subbar">
        <span className="context">
          last {data?.days ?? "…"} days · {prs.length} PRs reviewed · {reviews} model reviews
        </span>
        <SyncLine data={data} onSync={sync} />
      </div>
      {(error || data?.error) && <p className="banner">Couldn't read from GitHub: {error ?? data?.error}</p>}

      {data && !prs.length && (
        <div className="empty">
          <p className="statement">{data.syncing ? "Reading the PRs marginal reviewed…" : "No reviewed PRs in this window."}</p>
          <p>
            The first sync reads every PR updated in the last {data.days} days, a few at a time; later ones read only
            what changed.
          </p>
        </div>
      )}

      {prs.length > 0 && (
        <main className="ov">
          <div className="headline">
            <span className="big">
              {pct(all.fixed, all.posted)}
              <small>fixed · {all.fixed} of {all.posted}</small>
            </span>
            <span className="big pen">
              {pct(all.dismissed, all.posted)}
              <small>dismissed · {all.dismissed}</small>
            </span>
            <span className="big">
              {prs.length ? (reviews / prs.length).toFixed(1) : "—"}
              <small>reviews per PR</small>
            </span>
            <span className="big">
              {pct(lowShare, all.posted)}
              <small>of findings are low</small>
            </span>
          </div>

          <Ledger title="By severity" rows={bySeverity} label={(k) => <span className={`sev ${k}`}>{severityLabel(k)}</span>} />
          <Ledger title="By level and model" rows={byLevel} label={(k) => <span>{levelLabel(k || null)}</span>} />
          {byFile.length > 0 && (
            <Ledger
              title="Most dismissed files"
              rows={byFile}
              label={(k) => <span className="mono">{k}</span>}
            />
          )}
          <p className="meta legend">
            <i className="f" /> fixed by a later push <i className="d" /> dismissed by a person <i className="o" /> still open
          </p>
        </main>
      )}
    </>
  );
}

function Ledger(props: { title: string; rows: Tally[]; label: (key: string) => React.ReactNode }) {
  return (
    <section className="ledger">
      <h2>{props.title}</h2>
      <div className="wrap">
        <table>
          <thead>
            <tr>
              <th />
              <th className="num">posted</th>
              <th className="bar">fixed · dismissed · open</th>
              <th className="num">fixed</th>
              <th className="num">dismissed</th>
            </tr>
          </thead>
          <tbody>
            {props.rows.map((r) => (
              <tr key={r.key}>
                <td>{props.label(r.key)}</td>
                <td className="num">{r.posted}</td>
                <td className="bar">
                  <div className="strip" aria-label={`${r.fixed} fixed, ${r.dismissed} dismissed, ${r.open} open`}>
                    {OUTCOMES.map((o) => (
                      <i key={o} className={o[0]} style={{ width: `${(100 * r[o]) / r.posted}%` }} />
                    ))}
                  </div>
                </td>
                <td className="num">{pct(r.fixed, r.posted)}</td>
                <td className="num">{pct(r.dismissed, r.posted)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
