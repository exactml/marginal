import { useMemo, useState } from "react";

import type { ReviewedPR } from "./api";
import { baseOf, Caret, effortLabel, markFor, ModelName, splitModel } from "./Provider";
import { money, SyncLine, useOutcomes } from "./useOutcomes";

interface Usage {
  calls: number;
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  usd: number | null;
}

const empty = (): Usage => ({ calls: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, usd: 0 });

function add(into: Usage, u: Record<string, number | null | undefined>) {
  into.calls += u.calls ?? 0;
  into.input += u.input_tokens ?? 0;
  into.output += u.output_tokens ?? 0;
  into.cacheRead += u.cache_read_tokens ?? 0;
  into.cacheWrite += (u.cache_write_tokens ?? 0) + (u.cache_write_1h_tokens ?? 0);
  // A call with no price makes the total unknown, never quietly smaller.
  into.usd = into.usd === null || u.usd === null || u.usd === undefined ? null : into.usd + u.usd;
}

const tokens = (n: number) =>
  n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(n >= 1e4 ? 0 : 1)}k` : `${n}`;

// Every recorded round, by day and model. Rounds carry their own date and
// calls by model, so the chart needs no extra GitHub reads. A model is one row
// and one color whatever the effort; `byEffort` holds the rows it opens into.
function collect(prs: ReviewedPR[]) {
  const days = new Map<string, Map<string, Usage>>();
  const models = new Map<string, Usage>();
  // The same usage split by effort, for a model's own breakdown.
  const byEffort = new Map<string, Map<string, Usage>>();
  for (const pr of prs) {
    for (const run of pr.runs) {
      if (!run.date) continue;
      const day = days.get(run.date) ?? new Map<string, Usage>();
      for (const [full, u] of Object.entries(run.by_model ?? {})) {
        const key = baseOf(full);
        const d = day.get(key) ?? empty();
        add(d, u);
        day.set(key, d);
        const m = models.get(key) ?? empty();
        add(m, u);
        models.set(key, m);
        const effort = splitModel(full).effort;
        const split = byEffort.get(key) ?? new Map<string, Usage>();
        const e = split.get(effort) ?? empty();
        add(e, u);
        byEffort.set(key, split.set(effort, e));
      }
      days.set(run.date, day);
    }
  }
  return { days, models, byEffort };
}

// A color per model family, fixed, so a model keeps its color whatever else
// shows up. The five slots follow the validated categorical order (adjacent
// pairs distinguishable with color blindness, on both surfaces).
const FAMILIES: [RegExp, string][] = [
  [/opus/, "var(--series-1)"],
  [/haiku/, "var(--series-2)"],
  [/sonnet/, "var(--series-3)"],
  [/^openai:|gpt|o\d/, "var(--series-4)"],
];
const SLOTS = ["var(--series-1)", "var(--series-2)", "var(--series-3)", "var(--series-4)", "var(--series-5)"];
const familyColor = (key: string) => FAMILIES.find(([re]) => re.test(key))?.[1] ?? SLOTS[4];

// The first model of a family (by name) wears the family color; another model
// of the same family takes the next slot no one uses, so every model shown is
// told apart while the common one-per-family case never changes.
function assignColors(keys: string[]): Map<string, string> {
  const colors = new Map<string, string>();
  const taken = new Set<string>();
  const clashing: string[] = [];
  for (const k of keys) {
    const c = familyColor(k);
    if (taken.has(c)) clashing.push(k);
    else colors.set(k, c), taken.add(c);
  }
  for (const k of clashing) {
    const free = SLOTS.find((c) => !taken.has(c)) ?? "var(--ink-3)";
    colors.set(k, free);
    taken.add(free);
  }
  return colors;
}
// Chart geometry, in px: a slot per day, a bar inside it, a mark inside the bar.
const SLOT = 40;
const BAR = 24;
const MARK = 14;
const CHART_H = 170;
const BASE = 160;
const LABEL_H = 18; // the date row under the bars
// A model that used anything gets at least a sliver (3px after the 2px gap),
// so one costing thousands of times less than another still shows.
const MIN_SEGMENT = 5;

type Metric = "usd" | "calls" | "tokens";
const METRICS: { id: Metric; label: string }[] = [
  { id: "usd", label: "spend" },
  { id: "calls", label: "calls" },
  { id: "tokens", label: "tokens" },
];
const valueOf = (u: Usage | undefined, metric: Metric) =>
  !u ? 0 : metric === "usd" ? u.usd ?? 0 : metric === "calls" ? u.calls : u.input + u.cacheRead + u.cacheWrite + u.output;

export function Cost(props: { filter: string | null }) {
  const { data, error, sync } = useOutcomes();
  // Reviewed PRs of the chosen repo (all repos without a filter).
  const prs = useMemo(
    () => (data?.prs ?? []).filter((p) => p.reviewed && (!props.filter || p.repo === props.filter)),
    [data, props.filter],
  );
  const { days, models, byEffort } = useMemo(() => collect(prs), [prs]);
  const [hover, setHover] = useState<string | null>(null);
  const [metric, setMetric] = useState<Metric>("usd");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (k: string) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  const fmt = (n: number) => (metric === "usd" ? money(n) : metric === "calls" ? `${n} calls` : `${tokens(n)} tokens`);

  const keys = [...models.keys()].sort();
  const colors = assignColors(keys);
  const color = (key: string) => colors.get(key) ?? "var(--ink-3)";
  const total = empty();
  models.forEach((u) =>
    add(total, {
      calls: u.calls,
      input_tokens: u.input,
      output_tokens: u.output,
      cache_read_tokens: u.cacheRead,
      cache_write_tokens: u.cacheWrite,
      usd: u.usd,
    }),
  );
  const recorded = prs.filter((p) => p.runs.some((r) => r.date)).length;
  const priced = prs.filter((p) => p.cost_usd !== null);

  // A continuous run of days from the first recorded one, so gaps show as gaps.
  const dates = [...days.keys()].sort();
  const series: string[] = [];
  if (dates.length) {
    for (let d = new Date(`${dates[0]}T00:00:00Z`); d <= new Date(`${dates[dates.length - 1]}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + 1))
      series.push(d.toISOString().slice(0, 10));
  }
  const daySpend = (date: string) => [...(days.get(date)?.values() ?? [])].reduce((n, u) => n + (u.usd ?? 0), 0);
  const dayValue = (date: string) =>
    [...(days.get(date)?.values() ?? [])].reduce((n, u) => n + valueOf(u, metric), 0);
  const max = Math.max(metric === "usd" ? 0.0001 : 1, ...series.map(dayValue));

  return (
    <>
      <div className="subbar">
        <span className="context">
          last {data?.days ?? "…"} days · {recorded} of {prs.length} reviewed PRs with recorded usage
        </span>
        <SyncLine data={data} onSync={sync} />
      </div>
      {(error || data?.error) && <p className="banner">Couldn't read from GitHub: {error ?? data?.error}</p>}

      {data && !models.size && (
        <div className="empty">
          <p className="statement">{data.syncing ? "Reading usage…" : "No recorded usage in this window."}</p>
          <p>Each review records its calls, tokens and cost on the PR; PRs reviewed before that have none.</p>
        </div>
      )}

      {models.size > 0 && (
        <main className="ov viz-root">
          <div className="headline">
            <span className="big">
              {money(total.usd ?? priced.reduce((n, p) => n + (p.cost_usd ?? 0), 0))}
              <small>{total.usd === null ? "spent on priced calls" : "spent"}</small>
            </span>
            <span className="big">
              {total.calls}
              <small>model calls</small>
            </span>
            <span className="big">
              {tokens(total.input + total.cacheRead + total.cacheWrite)}
              <small>input tokens</small>
            </span>
            <span className="big">
              {tokens(total.output)}
              <small>output tokens</small>
            </span>
            <span className="big">
              {priced.length ? money(priced.reduce((n, p) => n + (p.cost_usd ?? 0), 0) / priced.length) : "—"}
              <small>per PR</small>
            </span>
          </div>

          <section className="ledger">
            <h2>{METRICS.find((m) => m.id === metric)!.label} per day, by model</h2>
            <div className="switch chart-switch" role="tablist" aria-label="Chart measure">
              {METRICS.map((m) => (
                <button key={m.id} role="tab" aria-selected={metric === m.id} className={metric === m.id ? "on" : ""} onClick={() => setMetric(m.id)}>
                  {m.label}
                </button>
              ))}
            </div>
            <div className="legend models" aria-hidden>
              {keys.map((k) => (
                <span key={k}>
                  <i style={{ background: color(k) }} /> <ModelName base={k} />
                </span>
              ))}
            </div>
            <div className="chart" onMouseLeave={() => setHover(null)}>
              <span className="ymax">{fmt(max)} a day at most</span>
              {/* Drawn at real pixel size (bars capped at 24px), never stretched, so a
                  model's mark sits undistorted in the middle of its segment. */}
              <div className="chart-scroll">
                <svg
                  width={Math.max(series.length * SLOT, SLOT)}
                  height={CHART_H + LABEL_H}
                  role="img"
                  aria-label={`${metric} per day over ${series.length} days, highest ${fmt(max)}; the table below has every model's totals.`}
                >
                  <line x1="0" x2={Math.max(series.length * SLOT, SLOT)} y1={BASE} y2={BASE} className="axis" />
                  {/* Each date centered under its own bar: every day in a short window,
                      else every 7th day and the last. */}
                  {series.map((date, i) =>
                    series.length <= 14 || i % 7 === 0 || i === series.length - 1 ? (
                      <text key={`l${date}`} x={i * SLOT + SLOT / 2} y={CHART_H + 12} textAnchor="middle" className="day">
                        {shortDate(date)}
                      </text>
                    ) : null,
                  )}
                  {series.map((date, i) => {
                    let y = BASE;
                    const heights = stack(days.get(date), keys, metric, (dayValue(date) / max) * (BASE - 8));
                    return (
                      <g key={date} onMouseEnter={() => setHover(date)}>
                        <rect x={i * SLOT} y="0" width={SLOT} height={CHART_H} className="hit" />
                        {keys.map((k) => {
                          const h = heights.get(k);
                          if (!h) return null;
                          y -= h;
                          const x = i * SLOT + (SLOT - BAR) / 2;
                          const [provider, ...model] = k.split(":");
                          const mark = markFor(provider, model.join(":"));
                          return (
                            <g key={k}>
                              {/* 2px surface gap between stacked segments */}
                              <rect x={x} y={y} width={BAR} height={h - 2} rx="3" fill={color(k)} />
                              {mark && h - 2 >= MARK + 6 && (
                                <path
                                  d={mark.path}
                                  fill="#fff"
                                  transform={`translate(${x + (BAR - MARK) / 2} ${y + (h - 2 - MARK) / 2}) scale(${MARK / 24})`}
                                  aria-hidden
                                />
                              )}
                            </g>
                          );
                        })}
                      </g>
                    );
                  })}
                </svg>
              </div>
              {hover && (
                <div className="tip" role="status">
                  <b>{hover}</b> · {money(daySpend(hover))}
                  {keys
                    .filter((k) => days.get(hover)?.get(k))
                    .map((k) => {
                      const u = days.get(hover)!.get(k)!;
                      return (
                        <div key={k}>
                          <i style={{ background: color(k) }} /> <ModelName base={k} mark={false} />: {money(u.usd)} · {u.calls} calls ·{" "}
                          {tokens(u.input + u.cacheRead + u.cacheWrite)} in · {tokens(u.output)} out
                        </div>
                      );
                    })}
                </div>
              )}
            </div>
          </section>

          <section className="ledger">
            <h2>By model</h2>
            <div className="wrap">
              <table>
                <thead>
                  <tr>
                    <th />
                    <th className="num">calls</th>
                    <th className="num">input</th>
                    <th className="num">cache read</th>
                    <th className="num">output</th>
                    <th className="num">cost</th>
                    <th className="bar">share of spend</th>
                  </tr>
                </thead>
                <tbody>
                  {keys.flatMap((k) => {
                    const u = models.get(k)!;
                    const share = total.usd && u.usd ? u.usd / total.usd : 0;
                    const split = [...(byEffort.get(k) ?? new Map<string, Usage>()).entries()].sort();
                    const expanded = open.has(k);
                    const rows = [
                      <tr key={k} className="expandable" onClick={() => toggle(k)}>
                        <td>
                          <Caret open={expanded} label={k} onToggle={() => toggle(k)} />
                          <i className="swatch" style={{ background: color(k) }} /> <ModelName base={k} />
                        </td>
                        <td className="num">{u.calls}</td>
                        <td className="num">{tokens(u.input + u.cacheWrite)}</td>
                        <td className="num">{tokens(u.cacheRead)}</td>
                        <td className="num">{tokens(u.output)}</td>
                        <td className="num">{u.usd === null ? "price unknown" : money(u.usd)}</td>
                        <td className="bar">
                          <Share part={share} color={color(k)} />
                        </td>
                      </tr>,
                    ];
                    if (expanded)
                      for (const [effort, e] of split) {
                        const eshare = total.usd && e.usd ? e.usd / total.usd : 0;
                        rows.push(
                          <tr key={`${k}:${effort}`} className="sub">
                            <td>{effortLabel(effort)} effort</td>
                            <td className="num">{e.calls}</td>
                            <td className="num">{tokens(e.input + e.cacheWrite)}</td>
                            <td className="num">{tokens(e.cacheRead)}</td>
                            <td className="num">{tokens(e.output)}</td>
                            <td className="num">{e.usd === null ? "price unknown" : money(e.usd)}</td>
                            <td className="bar">
                              <Share part={eshare} color={color(k)} faint />
                            </td>
                          </tr>,
                        );
                      }
                    return rows;
                  })}
                </tbody>
              </table>
            </div>
          </section>
          <p className="meta note">
            Every call counts: reviews, re-checks of earlier findings, and <code>marginal compact</code>. Cache reads are
            priced at their own rate. A model with no known price shows "price unknown" and is left out of the dollar
            totals, never counted as free.
          </p>
        </main>
      )}
    </>
  );
}

// A share as a bar with its percentage written into it: centered in the fill
// when the fill can hold it, else just past its end, in the page's text color.
function Share({ part, color, faint = false }: { part: number; color: string; faint?: boolean }) {
  const label = part <= 0 ? "0%" : part < 0.01 ? "<1%" : `${Math.round(100 * part)}%`;
  const inside = part >= 0.15;
  return (
    <div className="share">
      <i style={{ width: `${100 * part}%`, background: color, opacity: faint ? 0.55 : 1 }}>
        {inside && <span className="in">{label}</span>}
      </i>
      {!inside && (
        <span className="out" style={{ left: `calc(${100 * part}% + 6px)` }}>
          {label}
        </span>
      )}
    </div>
  );
}

// Each model's slice of one day's bar. The bar's total is the day's share of
// the busiest day, the same in spend, calls or tokens; a model that used
// anything gets at least MIN_SEGMENT, taken from the largest slice, so slivers
// never make one measure's bar taller than another's.
function stack(day: Map<string, Usage> | undefined, keys: string[], metric: Metric, total: number): Map<string, number> {
  const values = keys.map((k) => [k, valueOf(day?.get(k), metric)] as const).filter(([, v]) => v > 0);
  const sum = values.reduce((n, [, v]) => n + v, 0);
  const heights = new Map(values.map(([k, v]) => [k, Math.max(MIN_SEGMENT, (v / sum) * total)]));
  const extra = [...heights.values()].reduce((n, h) => n + h, 0) - total;
  if (extra > 0 && heights.size) {
    const [largest] = [...heights.entries()].sort((a, b) => b[1] - a[1])[0];
    heights.set(largest, Math.max(MIN_SEGMENT, heights.get(largest)! - extra));
  }
  return heights;
}

// "Dec 2" in the viewer's locale, for a date-only `YYYY-MM-DD`.
const shortDate = (date: string) =>
  new Date(`${date}T00:00:00`).toLocaleDateString([], { month: "short", day: "numeric" });
