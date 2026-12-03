import { useMemo, useState } from "react";

import type { Finding, Outcome, ReviewedPR } from "./api";
import { Inline } from "./Inline";
import { baseOf, effortLabel, ModelName, splitModel } from "./Provider";
import {
  LevelName,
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

// A finding's model, `provider:model`, whatever the level and effort.
const modelOf = (f: Finding) => (f.by ? baseOf(f.by.slice(f.by.indexOf(":") + 1)) : "");

interface ModelRow extends Tally {
  calls: number;
  usd: number | null;
  efforts: string[];
}

// Cost and quality per model: what its calls cost across the PRs, and what
// happened to the findings it raised. Cost counts every call (re-checks too).
// Per model (`provider:model`), or with `perEffort` per `provider:model:effort`,
// for the rows a model opens into.
function byModel(prs: ReviewedPR[], findings: Finding[], perEffort = false): ModelRow[] {
  const keyOf = (full: string) => (perEffort ? full : baseOf(full));
  const findingKey = (f: Finding) => (f.by ? keyOf(f.by.slice(f.by.indexOf(":") + 1)) : "");
  const quality = new Map(tally(findings, perEffort ? findingKey : modelOf).map((t) => [t.key, t]));
  const cost = new Map<string, { calls: number; usd: number | null; efforts: Set<string> }>();
  for (const pr of prs) {
    for (const [full, u] of Object.entries(pr.usage ?? {})) {
      const key = keyOf(full);
      const row = cost.get(key) ?? { calls: 0, usd: 0, efforts: new Set<string>() };
      row.efforts.add(splitModel(full).effort);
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
      efforts: [...(cost.get(key)?.efforts ?? [])].sort(),
    }))
    .sort((a, b) => (b.key ? 1 : 0) - (a.key ? 1 : 0) || b.posted - a.posted);
}

export function Quality() {
  const { data, error, sync } = useOutcomes();
  const prs = useMemo(() => data?.prs ?? [], [data]);
  const findings = useMemo(() => prs.flatMap((p) => p.findings), [prs]);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (k: string) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });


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
  const efforts = byModel(prs, findings, true).filter((r) => r.key);
  const byFile = tally(findings, (f) => f.path ?? "")
    .filter((r) => r.key && r.dismissed > 0)
    .sort((a, b) => b.dismissed - a.dismissed || b.posted - a.posted)
    .slice(0, 8);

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
              {(reviews / prs.length).toFixed(1)}
              <small>reviews per PR</small>
            </span>
            <span className="big">
              {priced.length ? money(spent) : "—"}
              <small>
                spent · {priced.length} of {prs.length} PRs priced
              </small>
            </span>
            <span className="big">
              {fixedOnPriced ? money(spent / fixedOnPriced) : "—"}
              <small>per fixed finding</small>
            </span>
          </div>
          {priced.length < prs.length && (
            <p className="meta note">
              Cost is recorded per review from the point a repository's reviews started recording it; PRs without it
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
                  {models.flatMap((m) => {
                    const expanded = open.has(m.key);
                    const row = (r: ModelRow, label: React.ReactNode, cls = "", onClick?: () => void) => (
                      <tr key={r.key || "unrecorded"} className={cls} onClick={onClick} aria-expanded={onClick ? expanded : undefined}>
                        <td>{label}</td>
                        <td className="num">{r.calls || "—"}</td>
                        <td className="num">{r.calls ? money(r.usd) : "—"}</td>
                        <td className="num">{r.posted}</td>
                        <td className="bar">{r.posted > 0 && <Strip row={r} />}</td>
                        <td className="num">{pct(r.fixed, r.posted)}</td>
                        <td className="num">{r.usd !== null && r.fixed ? money(r.usd / r.fixed) : "—"}</td>
                      </tr>
                    );
                    if (!m.key) return [row(m, <span className="muted">not recorded</span>)];
                    const rows = [
                      row(
                        m,
                        <>
                          <span className="caret">{expanded ? "▾" : "▸"}</span>
                          <ModelName base={m.key} efforts={m.efforts} />
                        </>,
                        "expandable",
                        () => toggle(m.key),
                      ),
                    ];
                    if (expanded)
                      for (const e of efforts.filter((r) => baseOf(r.key) === m.key))
                        rows.push(row(e, `${effortLabel(splitModel(e.key).effort)} effort`, "sub"));
                    return rows;
                  })}
                </tbody>
              </table>
            </div>
          </section>

          <Ledger title="By severity" rows={bySeverity} label={(k) => <span className={`sev ${k}`}>{severityLabel(k)}</span>} />
          <Ledger title="By review level" rows={byLevel} label={(k) => <LevelName by={k || null} />} />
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
