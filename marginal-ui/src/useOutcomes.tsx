import { useCallback, useEffect, useState } from "react";

import { fetchOutcomes, type Level, type Outcome, type Outcomes, syncOutcomes } from "./api";

// The synced outcomes, polled while a sync runs (the first one fills the cache
// in the background, a few PRs at a time).
export function useOutcomes() {
  const [data, setData] = useState<Outcomes | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await fetchOutcomes());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Poll on a timer for as long as a sync runs: a failed poll leaves `data` as
  // it was, and polling only on change would then stop.
  const syncing = !!data?.syncing;
  useEffect(() => {
    if (!syncing) return;
    const timer = setInterval(load, 1200);
    return () => clearInterval(timer);
  }, [syncing, load]);

  const sync = useCallback(async () => {
    try {
      await syncOutcomes();
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }, [load]);

  return { data, error, sync };
}

export const SEVERITIES: (Level | "pre_existing")[] = ["critical", "high", "medium", "low", "pre_existing"];
export const OUTCOMES: Outcome[] = ["fixed", "dismissed", "open"];

export const pct = (part: number, whole: number) => (whole ? `${Math.round((100 * part) / whole)}%` : "—");

export function severityLabel(severity: string) {
  return severity === "pre_existing" ? "pre-existing" : severity;
}

// `light:anthropic:claude-haiku-5-5:low` → "light · anthropic / claude-haiku-5-5, low effort".
// The model name may itself hold colons (`qwen3:8b`), so it's everything in between.
export function levelLabel(by: string | null) {
  if (!by) return "not recorded";
  const parts = by.split(":");
  const [level, provider] = parts;
  const effort = parts[parts.length - 1];
  const model = parts.slice(2, -1).join(":");
  return `${level} · ${provider} / ${model}${effort && effort !== "-" ? `, ${effort} effort` : ""}`;
}

export const money = (usd: number | null | undefined) =>
  usd === null || usd === undefined ? "—" : usd >= 0.1 ? `$${usd.toFixed(2)}` : `$${usd.toFixed(4)}`;

// `anthropic:claude-opus-5-5:-` → "anthropic / claude-opus-5-5"; the model may hold colons.
export function modelLabel(key: string) {
  const [provider, ...rest] = key.split(":");
  const effort = rest.pop();
  return `${provider} / ${rest.join(":")}${effort && effort !== "-" ? `, ${effort} effort` : ""}`;
}

export function SyncLine(props: { data: Outcomes | null; onSync: () => void }) {
  const { data } = props;
  if (!data) return <span className="sync">reading…</span>;
  const s = data.syncing;
  return (
    <span className="sync">
      {s ? (
        <>syncing {s.total === null ? "…" : `${s.done} of ${s.total} PRs`}</>
      ) : data.synced_at ? (
        <>synced {new Date(data.synced_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</>
      ) : (
        <>not synced yet</>
      )}
      <button className="link" onClick={props.onSync} disabled={!!s}>
        sync <kbd>r</kbd>
      </button>
    </span>
  );
}
