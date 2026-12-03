import { useEffect, useMemo } from "react";

import type { Finding, Outcome, ReviewedPR } from "./api";
import { Inline } from "./Inline";
import {
  levelLabel,
  modelLabel,
  money,
  OUTCOMES,
  pct,
  SEVERITIES,
  severityLabel,
  SyncLine,
  useOutcomes,
} from "./useOutcomes";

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

// A finding's model, `provider:model:effort`, from its `level:provider:model:effort`.
const modelOf = (f: Finding) => (f.by ? f.by.slice(f.by.indexOf(":") + 1) : "");

interface ModelRow extends Tally {
  calls: number;
  usd: number | null;
}

// Cost and quality per model: what its calls cost across the PRs, and what
// happened to the findings it raised. Cost counts every call (re-checks too).
function byModel(prs: ReviewedPR[], findings: Finding[]): ModelRow[] {
  const quality = new Map(tally(findings, modelOf).map((t) => [t.key, t]));
  const cost = new Map<string, { calls: number; usd: number | null }>();
  for (const pr of prs) {
    for (const [key, u] of Object.entries(pr.usage ?? {})) {
      const row = cost.get(key) ?? { calls: 0, usd: 0 };
      row.calls += u.calls ?? 0;
      row.usd = row.usd === null || u.usd === null || u.usd === undefined ? null : row.usd + u.usd;
      cost.set(key, row);
    }
  }
  const keys = new Set([...quality.keys(), ...cost.keys()]);
  return [...keys]
    .map((key) => ({
      ...(quality.get(key) ?? { key, posted: 0, fixed: 0, dismissed: 0, open: 0 }),
      calls: cost.get(key)?.calls ?? 0,
      usd: cost.get(key)?.usd ?? null,
    }))
    .sort((a, b) => (b.key ? 1 : 0) - (a.key ? 1 : 0) || b.posted - a.posted);
}

export function Evaluation() {
  const { data, error, sync } = useOutcomes();
  const prs = useMemo(() => data?.prs ?? [], [data]);
  const findings = useMemo(() => prs.flatMap((p) => p.findings), [prs]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "r" && !event.metaKey && !event.ctrlKey && !(event.target instanceof HTMLInputElement))
        sync();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sync]);

  const reviews = prs.reduce((n, p) => n + p.reviews, 0);
  const all = tally(findings, () => "all")[0] ?? { key: "all", posted: 0, fixed: 0, dismissed: 0, open: 0 };
  // Money over the PRs whose every call has a price, and the fixes on those PRs only.
  const priced = prs.filter((p) => p.cost_usd !== null);
  const spent = priced.reduce((n, p) => n + (p.cost_usd ?? 0), 0);
  const fixedOnPriced = priced.reduce((n, p) => n + p.findings.filter((f) => f.outcome === "fixed").length, 0);
  const bySeverity = tally(findings, (f) => f.severity).sort(
    (a, b) => SEVERITIES.indexOf(a.key as never) - SEVERITIES.indexOf(b.key as never),
  );
  const byLevel = tally(findings, (f) => f.by ?? "").sort((a, b) => b.posted - a.posted);
  const models = byModel(prs, findings);
  const byFile = tally(findings, (f) => f.path ?? "")
    .filter((r) => r.key && r.dismissed > 0)
    .sort((a, b) => b.dismissed - a.dismissed || b.posted - a.posted)
    .slice(0, 8);

  return (
    <>
      <div className="subbar">
        <span className="context">
          last {data?.days ?? "…"} days · {prs.length} sessions · {reviews} model reviews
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
              {(reviews / prs.length).toFixed(1)}
              <small>reviews per session</small>
            </span>
            <span className="big">
              {priced.length ? money(spent) : "—"}
              <small>
                spent · {priced.length} of {prs.length} sessions priced
              </small>
            </span>
            <span className="big">
              {fixedOnPriced ? money(spent / fixedOnPriced) : "—"}
              <small>per fixed finding</small>
            </span>
          </div>
          {priced.length < prs.length && (
            <p className="meta note">
              Cost is recorded per review from the point a repository's reviews started recording it; sessions without it
              are left out of the money figures, never counted as free.
            </p>
          )}

          <section className="ledger">
            <h2>By model · cost and quality</h2>
            <div className="wrap">
              <table>
                <thead>
                  <tr>
                    <th />
                    <th className="num">calls</th>
                    <th className="num">cost</th>
                    <th className="num">findings</th>
                    <th className="bar">fixed · dismissed · open</th>
                    <th className="num">fixed</th>
                    <th className="num">per fixed</th>
                  </tr>
                </thead>
                <tbody>
                  {models.map((m) => (
                    <tr key={m.key || "unrecorded"}>
                      <td>{m.key ? modelLabel(m.key) : <span className="muted">not recorded</span>}</td>
                      <td className="num">{m.calls || "—"}</td>
                      <td className="num">{m.calls ? money(m.usd) : "—"}</td>
                      <td className="num">{m.posted}</td>
                      <td className="bar">{m.posted > 0 && <Strip row={m} />}</td>
                      <td className="num">{pct(m.fixed, m.posted)}</td>
                      <td className="num">{m.usd !== null && m.fixed ? money(m.usd / m.fixed) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <Ledger title="By severity" rows={bySeverity} label={(k) => <span className={`sev ${k}`}>{severityLabel(k)}</span>} />
          <Ledger title="By review level" rows={byLevel} label={(k) => <span>{levelLabel(k || null)}</span>} />
          {byFile.length > 0 && (
            <Ledger title="Most dismissed files" rows={byFile} label={(k) => <Inline text={`\`${k}\``} />} />
          )}
          <p className="meta legend">
            <i className="f" /> fixed by a later push <i className="d" /> dismissed by a person <i className="o" /> still open
          </p>
        </main>
      )}
    </>
  );
}

function Strip({ row }: { row: Tally }) {
  return (
    <div className="strip" aria-label={`${row.fixed} fixed, ${row.dismissed} dismissed, ${row.open} open`}>
      {OUTCOMES.map((o) => (
        <i key={o} className={o[0]} style={{ width: `${(100 * row[o]) / row.posted}%` }} />
      ))}
    </div>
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
                  <Strip row={r} />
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
