import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { type Claim, editClaim, fetchProposals, type Level, type Proposals, rejectClaim } from "./api";

const SHORT: Record<Level, string> = { critical: "crit", high: "high", medium: "med", low: "low" };

// "Kept" is this reviewer's own marker (merging the PR is what accepts), so it
// lives in the browser, per proposal head. Storage may be unavailable.
function loadKept(key: string): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(key) ?? "[]"));
  } catch {
    return new Set();
  }
}
function saveKept(key: string, kept: Set<string>) {
  try {
    localStorage.setItem(key, JSON.stringify([...kept]));
  } catch {
    /* not persisted; still works for this visit */
  }
}

export function App() {
  const [data, setData] = useState<Proposals | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [syncedAt, setSyncedAt] = useState<Date | null>(null);
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState(0);
  const [kept, setKept] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [help, setHelp] = useState(false);

  const load = useCallback(async (refresh = false) => {
    setBusy(true);
    try {
      const next = await fetchProposals(refresh);
      setData(next);
      setError(null);
      setSyncedAt(new Date());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const keptKey = data?.pull_request ? `marginal:kept:${data.repo}:${data.pull_request.head}` : "";
  useEffect(() => {
    if (keptKey) setKept(loadKept(keptKey));
  }, [keptKey]);

  const claims = data?.claims ?? [];
  const flagged = useMemo(() => claims.filter((c) => c.flags.length), [claims]);
  const plain = useMemo(() => claims.filter((c) => !c.flags.length), [claims]);
  const ordered = useMemo(() => [...flagged, ...plain], [flagged, plain]);
  const current: Claim | undefined = ordered[Math.min(selected, ordered.length - 1)];

  const move = useCallback(
    (step: number) => {
      setConfirming(false);
      setDraft(null);
      setSelected((i) => Math.max(0, Math.min(ordered.length - 1, i + step)));
    },
    [ordered.length],
  );

  const keep = useCallback(
    (paths: string[]) => {
      const next = new Set(kept);
      const allKept = paths.every((p) => next.has(p));
      paths.forEach((p) => (allKept ? next.delete(p) : next.add(p)));
      setKept(next);
      saveKept(keptKey, next);
      if (paths.length === 1 && !allKept) move(1);
    },
    [kept, keptKey, move],
  );

  const reject = useCallback(async () => {
    if (!current) return;
    if (!confirming) return setConfirming(true);
    setConfirming(false);
    setBusy(true);
    try {
      await rejectClaim(current.path);
      setStatus(`Rejected ${current.id}: deleted from ${data?.pull_request?.branch}.`);
      await load(true);
    } catch (e) {
      setStatus(`Couldn't reject ${current.id}: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }, [current, confirming, data, load]);

  const save = useCallback(async () => {
    if (!current || draft === null) return;
    setBusy(true);
    try {
      await editClaim(current.path, draft);
      setStatus(`Edited ${current.id}: committed to ${data?.pull_request?.branch}.`);
      setDraft(null);
      await load(true);
    } catch (e) {
      setStatus(`Couldn't save ${current.id}: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }, [current, draft, data, load]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLTextAreaElement) {
        if (event.key === "Escape") setDraft(null);
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) save();
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey || busy) return;
      const actions: Record<string, () => void> = {
        j: () => move(1),
        ArrowDown: () => move(1),
        k: () => move(-1),
        ArrowUp: () => move(-1),
        a: () => current && keep([current.path]),
        A: () => keep(plain.map((c) => c.path)),
        x: () => reject(),
        e: () => current && setDraft(current.text),
        r: () => load(true),
        "?": () => setHelp((h) => !h),
        Escape: () => (setConfirming(false), setHelp(false)),
      };
      const action = actions[event.key];
      if (action) {
        event.preventDefault();
        action();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, current, keep, load, move, plain, reject, save]);

  return (
    <div className="app">
      <header className="top">
        <span className="logo">
          marginal<b>.</b>
        </span>
        <nav className="tabs">
          <span className="on">proposals {claims.length || ""}</span>
        </nav>
        <span className="sync">
          {data?.repo}
          {syncedAt && <> · synced {syncedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</>}
          <button className="link" onClick={() => load(true)} disabled={busy}>
            {busy ? "syncing…" : "refresh"} <kbd>r</kbd>
          </button>
          <button className="link" onClick={() => setHelp((h) => !h)}>
            <kbd>?</kbd>
          </button>
        </span>
      </header>

      {help && <Help onClose={() => setHelp(false)} />}
      {error && <p className="banner">Couldn't read from GitHub: {error}</p>}
      {!data && !error && <p className="empty">Reading the knowledge proposal…</p>}
      {data && !data.pull_request && (
        <div className="empty">
          <p className="statement">No open knowledge proposal.</p>
          <p>
            marginal proposes rules and decisions from merged pull requests when{" "}
            <code>proposals.enabled</code> is on, and collects them in one pull request. {data.accepted} claims
            are accepted on <code>{data.default_branch}</code>.
          </p>
        </div>
      )}

      {data?.pull_request && (
        <div className="split">
          <section className="list" aria-label="Proposed claims">
            <div className="prline">
              <a href={data.pull_request.url} target="_blank" rel="noreferrer">
                #{data.pull_request.number}
              </a>{" "}
              · {claims.length} proposed · {data.accepted} accepted
            </div>
            {flagged.length > 0 && <div className="group">Needs a look · {flagged.length}</div>}
            {flagged.map((c, i) => (
              <Item key={c.path} claim={c} selected={current === c} kept={kept.has(c.path)} onSelect={() => setSelected(i)} />
            ))}
            {plain.length > 0 && (
              <div className="group">
                Unflagged · {plain.length}
                <button className="link right" onClick={() => keep(plain.map((c) => c.path))}>
                  keep all <kbd>⇧A</kbd>
                </button>
              </div>
            )}
            {plain.map((c, i) => (
              <Item
                key={c.path}
                claim={c}
                selected={current === c}
                kept={kept.has(c.path)}
                onSelect={() => setSelected(flagged.length + i)}
              />
            ))}
          </section>

          {current && (
            <Pane
              claim={current}
              position={`${ordered.indexOf(current) + 1} of ${ordered.length}`}
              repo={data.repo}
              branch={data.pull_request.branch}
              defaultBranch={data.default_branch}
              kept={kept.has(current.path)}
              confirming={confirming}
              draft={draft}
              busy={busy}
              onKeep={() => keep([current.path])}
              onReject={reject}
              onEdit={() => setDraft(current.text)}
              onDraft={setDraft}
              onSave={save}
            />
          )}
        </div>
      )}

      {status && (
        <footer className="status" role="status">
          {status}
          <button className="link" onClick={() => setStatus(null)}>
            dismiss
          </button>
        </footer>
      )}
    </div>
  );
}

function Item(props: { claim: Claim; selected: boolean; kept: boolean; onSelect: () => void }) {
  const { claim, selected, kept, onSelect } = props;
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (selected) ref.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  return (
    <button ref={ref} className={`item${selected ? " sel" : ""}${kept ? " kept" : ""}`} onClick={onSelect}>
      <span className={`dot ${claim.level ?? "none"}`} aria-hidden />
      <span className="body">
        <span className="t">{claim.statement}</span>
        <span className="meta">
          {claim.scope === "repo" ? "repo-wide" : claim.about}
          {claim.pr && <> · #{claim.pr}</>}
        </span>
      </span>
      <span className={`sev ${claim.level ?? ""}`}>{kept ? "kept" : claim.level ? SHORT[claim.level] : ""}</span>
    </button>
  );
}

function Pane(props: {
  claim: Claim;
  position: string;
  repo: string;
  branch: string;
  defaultBranch: string;
  kept: boolean;
  confirming: boolean;
  draft: string | null;
  busy: boolean;
  onKeep: () => void;
  onReject: () => void;
  onEdit: () => void;
  onDraft: (text: string | null) => void;
  onSave: () => void;
}) {
  const { claim, draft } = props;
  const github = `https://github.com/${props.repo}`;
  return (
    <article className="pane">
      <div className="meta">
        {claim.kind} · {claim.pr ? <>proposed from #{claim.pr}</> : "proposed"}
        {claim.author && <> by {claim.author}</>} · {props.position}
      </div>
      <h1 className="statement">{claim.statement}</h1>

      <div className="pane-grid">
        <div>
          {draft !== null ? (
            <div className="editor">
              <textarea
                autoFocus
                spellCheck={false}
                value={draft}
                onChange={(e) => props.onDraft(e.target.value)}
                aria-label="Claim YAML"
              />
              <div className="actions">
                <button className="act" onClick={props.onSave} disabled={props.busy}>
                  <kbd>⌘↵</kbd> commit edit
                </button>
                <button className="act" onClick={() => props.onDraft(null)}>
                  <kbd>esc</kbd> cancel
                </button>
              </div>
            </div>
          ) : (
            <>
              {claim.evidence ? (
                <>
                  <div className="meta label">
                    evidence ·{" "}
                    <a href={`${github}/blob/${props.defaultBranch}/${claim.evidence.file}#L${claim.evidence.line}`} target="_blank" rel="noreferrer">
                      {claim.evidence.file}
                    </a>{" "}
                    @ {props.defaultBranch}
                  </div>
                  <pre className="code">
                    {claim.evidence.lines.map((l) => (
                      <span key={l.n} className={`ln${l.n === claim.evidence!.line ? " hit" : ""}`}>
                        <span className="n">{l.n}</span>
                        <span className="src">{l.text || " "}</span>
                      </span>
                    ))}
                  </pre>
                </>
              ) : (
                <p className="meta">{claim.source ? `Source ${claim.source} couldn't be shown.` : "No source line cited."}</p>
              )}

              {claim.replaces && (
                <div className="replaces">
                  <div className="meta label">replaces {claim.replaces.id}</div>
                  <p className="old">{claim.replaces.statement}</p>
                </div>
              )}

              <p className="reach">
                {claim.scope === "repo" ? (
                  <>loaded into <b>every review</b></>
                ) : (
                  <>
                    loaded when a PR touches <b>{claim.about}</b>
                  </>
                )}{" "}
                ·{" "}
                <a href={`${github}/blob/${props.branch}/${claim.path}`} target="_blank" rel="noreferrer">
                  file on {props.branch}
                </a>
              </p>

              <div className="actions">
                <button className="act" onClick={props.onKeep} disabled={props.busy}>
                  <kbd>a</kbd> {props.kept ? "unkeep" : "keep"}
                </button>
                <button className={`act${props.confirming ? " danger" : ""}`} onClick={props.onReject} disabled={props.busy}>
                  <kbd>x</kbd> {props.confirming ? "press x again to delete it from the proposal" : "reject"}
                </button>
                <button className="act" onClick={props.onEdit} disabled={props.busy}>
                  <kbd>e</kbd> edit
                </button>
                <span className="act quiet">
                  <kbd>j</kbd>/<kbd>k</kbd> next / prev
                </span>
              </div>
            </>
          )}
        </div>

        <aside className="rail" aria-label="Why it was flagged">
          {claim.flags.length === 0 && <p>Nothing stands out. Merging the proposal accepts it.</p>}
          {claim.flags.map((f) => (
            <p key={f.id + f.note}>
              <span className={`k ${f.level}`}>{f.id.replace("_", " ")}</span>
              {f.note}
            </p>
          ))}
        </aside>
      </div>
    </article>
  );
}

function Help({ onClose }: { onClose: () => void }) {
  const keys: [string, string][] = [
    ["j / k", "next / previous claim"],
    ["a", "keep (your marker; merging the PR accepts)"],
    ["⇧A", "keep every unflagged claim"],
    ["x x", "reject: delete it from the proposal"],
    ["e", "edit its YAML, ⌘↵ to commit"],
    ["r", "refresh from GitHub"],
  ];
  return (
    <div className="help" role="dialog" aria-label="Keyboard shortcuts">
      {keys.map(([k, what]) => (
        <div key={k}>
          <kbd>{k}</kbd> <span>{what}</span>
        </div>
      ))}
      <button className="link" onClick={onClose}>
        close <kbd>esc</kbd>
      </button>
    </div>
  );
}
