import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  type Claim,
  editClaim,
  fetchOutcomes,
  fetchProposals,
  type Level,
  type Outcome,
  type Outcomes,
  type Proposals,
  rejectClaim,
} from "./api";
import { Inline } from "./Inline";
import { repoName } from "./Reviews";

type View = "proposals" | "accepted";
// A finding that cited an accepted claim, from the synced reviews.
type Citation = { pr: number; outcome: Outcome; url: string | null };

const SHORT: Record<Level, string> = { critical: "crit", high: "high", medium: "med", low: "low" };

// "Kept" is this reviewer's own checkmark: nothing is sent anywhere, and merging
// the knowledge PR is what accepts. It lives in the browser, per proposal head.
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

export function Knowledge(props: { repo: string; repos: string[]; onRepo: (repo: string) => void }) {
  const [data, setData] = useState<Proposals | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [syncedAt, setSyncedAt] = useState<Date | null>(null);
  const [busy, setBusy] = useState(false);
  const [view, setView] = useState<View>(() => (location.hash === "#accepted" ? "accepted" : "proposals"));
  const [selected, setSelected] = useState(0);
  const [kept, setKept] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [outcomes, setOutcomes] = useState<Outcomes | null>(null);

  const load = useCallback(async (refresh = false) => {
    setBusy(true);
    try {
      setData(await fetchProposals(props.repo, refresh));
      setError(null);
      setSyncedAt(new Date());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [props.repo]);

  useEffect(() => {
    load();
  }, [load]);

  // Citations come from the reviews' synced cache; without it, none are shown.
  useEffect(() => {
    fetchOutcomes().then(setOutcomes, () => setOutcomes(null));
  }, []);
  const citations = useMemo(() => {
    const byClaim = new Map<string, Citation[]>();
    for (const p of outcomes?.prs ?? []) {
      if (p.repo !== props.repo) continue;
      for (const f of p.findings) {
        if (f.cites) byClaim.set(f.cites, [...(byClaim.get(f.cites) ?? []), { pr: p.number, outcome: f.outcome, url: f.url }]);
      }
    }
    return byClaim;
  }, [outcomes, props.repo]);

  const pr = data?.pull_request ?? null;
  // Per PR, not per commit: each reject or edit moves the head.
  const keptKey = pr && data ? `marginal:kept:${data.repo}:${pr.number}` : "";
  useEffect(() => {
    if (keptKey) setKept(loadKept(keptKey));
  }, [keptKey]);

  const claims = (view === "proposals" ? data?.claims : data?.accepted) ?? [];
  const flagged = useMemo(() => claims.filter((c) => c.flags.length), [claims]);
  const plain = useMemo(() => claims.filter((c) => !c.flags.length), [claims]);
  const ordered = useMemo(() => [...flagged, ...plain], [flagged, plain]);
  const current: Claim | undefined = ordered[Math.min(selected, ordered.length - 1)];

  const show = useCallback((next: View) => {
    setView(next);
    history.replaceState(null, "", next === "accepted" ? "#accepted" : "#knowledge");
    setSelected(0);
    setConfirming(false);
    setDraft(null);
  }, []);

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
      if (view !== "proposals" || !paths.length) return;
      const next = new Set(kept);
      const allKept = paths.every((p) => next.has(p));
      paths.forEach((p) => (allKept ? next.delete(p) : next.add(p)));
      setKept(next);
      saveKept(keptKey, next);
      if (paths.length === 1 && !allKept) move(1);
    },
    [view, kept, keptKey, move],
  );

  const where = pr ? `#${pr.number}` : "a new knowledge PR";

  // An accepted claim with an edit pending in the knowledge PR is edited from
  // that edit, so committing doesn't silently drop it.
  const draftFor = useCallback(
    (claim: Claim) =>
      (claim.pending === "edit" && data?.claims.find((c) => c.path === claim.path)?.text) || claim.text,
    [data],
  );

  const reject = useCallback(async () => {
    if (!current || current.pending === "removal") return;
    if (!confirming) return setConfirming(true);
    setConfirming(false);
    setBusy(true);
    try {
      await rejectClaim(props.repo, current.path, view === "proposals" ? "reject" : "remove");
      setStatus(
        view === "proposals"
          ? current.change === "edit"
            ? `Rejected the edit to ${current.id}: ${where} keeps the accepted text.`
            : `Rejected ${current.id}: deleted from ${where}.`
          : `Removal of ${current.id} added to ${where}; merging it removes the claim.`,
      );
      await load(true);
    } catch (e) {
      setStatus(`Couldn't ${view === "proposals" ? "reject" : "remove"} ${current.id}: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }, [current, confirming, view, where, load]);

  const save = useCallback(async () => {
    if (!current || draft === null) return;
    setBusy(true);
    try {
      await editClaim(props.repo, current.path, draft);
      setStatus(`Edit to ${current.id} committed to ${where}.`);
      setDraft(null);
      await load(true);
    } catch (e) {
      setStatus(`Couldn't save ${current.id}: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }, [current, draft, where, load]);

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
        "1": () => show("proposals"),
        "2": () => show("accepted"),
        a: () => current && keep([current.path]),
        A: () => keep(plain.map((c) => c.path)),
        x: () => reject(),
        e: () => current && setDraft(draftFor(current)),
        r: () => load(true),
        Escape: () => setConfirming(false),
      };
      const action = actions[event.key];
      if (action) {
        event.preventDefault();
        action();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, current, draftFor, keep, load, move, plain, reject, save, show]);

  const keptCount = (data?.claims ?? []).filter((c) => kept.has(c.path)).length;

  return (
    <>

      <div className="subbar">
        <div className="switch" role="tablist" aria-label="Knowledge">
          <button role="tab" aria-selected={view === "proposals"} className={view === "proposals" ? "on" : ""} onClick={() => show("proposals")}>
            proposed <span className="n">{data?.claims.length ?? ""}</span> <kbd>1</kbd>
          </button>
          <button role="tab" aria-selected={view === "accepted"} className={view === "accepted" ? "on" : ""} onClick={() => show("accepted")}>
            accepted <span className="n">{data?.accepted.length ?? ""}</span> <kbd>2</kbd>
          </button>
        </div>
        {data && (
          <span className="context">
            {view === "proposals" && pr ? (
              <>
                <a href={pr.url} target="_blank" rel="noreferrer">
                  #{pr.number}
                </a>{" "}
                · {keptCount} of {data.claims.length} kept · merging it accepts what's left
              </>
            ) : view === "accepted" ? (
              <>
                on {data.default_branch} · loaded into reviews
                {pr && (
                  <>
                    {" "}
                    · changes go to{" "}
                    <a href={pr.url} target="_blank" rel="noreferrer">
                      #{pr.number}
                    </a>
                  </>
                )}
              </>
            ) : null}
          </span>
        )}
        {props.repos.length > 1 && (
          <label className="repo-filter">
            <span className="meta">knowledge of</span>
            <select value={props.repo} onChange={(e) => props.onRepo(e.target.value)} aria-label="Repository">
              {props.repos.map((r) => (
                <option key={r} value={r}>
                  {repoName(r)}
                </option>
              ))}
            </select>
          </label>
        )}
        <span className="sync">
          {syncedAt && <>read {syncedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</>}
          <button className="link" onClick={() => load(true)} disabled={busy}>
            {busy ? "reading…" : "refresh"} <kbd>r</kbd>
          </button>
        </span>
      </div>

      {error && <p className="banner">Couldn't read from GitHub: {error}</p>}
      {!data && !error && <p className="empty">Reading the knowledge proposal…</p>}

      {data && view === "proposals" && !pr && (
        <div className="empty">
          <p className="statement">No open knowledge proposal.</p>
          <p>
            marginal proposes rules and decisions from merged pull requests when <code>proposals.enabled</code> is on,
            and collects them in one pull request. {data.accepted.length} claims are accepted on{" "}
            <code>{data.default_branch}</code>: press <kbd>2</kbd> to review them.
          </p>
        </div>
      )}
      {data && view === "accepted" && !data.accepted.length && (
        <div className="empty">
          <p className="statement">No accepted claims yet.</p>
          <p>
            Merging the knowledge PR accepts what's in it; accepted claims live in <code>.marginal/knowledge/</code> on{" "}
            <code>{data.default_branch}</code>.
          </p>
        </div>
      )}

      {data && ordered.length > 0 && (view === "accepted" || pr) && (
        <div className="split">
          <section className="list" aria-label={view === "proposals" ? "Proposed claims" : "Accepted claims"}>
            {flagged.length > 0 && <div className="group">Needs a look · {flagged.length}</div>}
            {flagged.map((c, i) => (
              <Item
                key={c.path}
                claim={c}
                selected={current === c}
                kept={view === "proposals" && kept.has(c.path)}
                cited={view === "accepted" ? citations.get(c.id)?.length ?? 0 : null}
                onSelect={() => setSelected(i)}
              />
            ))}
            {plain.length > 0 && (
              <div className="group">
                Unflagged · {plain.length}
                {view === "proposals" && (
                  <button className="link right" onClick={() => keep(plain.map((c) => c.path))}>
                    keep all <kbd>⇧A</kbd>
                  </button>
                )}
              </div>
            )}
            {plain.map((c, i) => (
              <Item
                key={c.path}
                claim={c}
                selected={current === c}
                kept={view === "proposals" && kept.has(c.path)}
                cited={view === "accepted" ? citations.get(c.id)?.length ?? 0 : null}
                onSelect={() => setSelected(flagged.length + i)}
              />
            ))}
          </section>

          {current && (
            <Pane
              view={view}
              claim={current}
              position={`${ordered.indexOf(current) + 1} of ${ordered.length}`}
              repo={data.repo}
              serverUrl={data.server_url}
              prNumber={pr?.number ?? null}
              defaultBranch={data.default_branch}
              kept={kept.has(current.path)}
              confirming={confirming}
              draft={draft}
              busy={busy}
              onKeep={() => keep([current.path])}
              onReject={reject}
              onEdit={() => setDraft(draftFor(current))}
              onDraft={setDraft}
              onSave={save}
              citations={view === "accepted" ? citations.get(current.id) ?? [] : null}
              days={outcomes?.days ?? null}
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
    </>
  );
}

function Item(props: { claim: Claim; selected: boolean; kept: boolean; cited: number | null; onSelect: () => void }) {
  const { claim, selected, kept, cited, onSelect } = props;
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (selected) ref.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  const mark = kept
    ? "kept"
    : claim.pending === "removal"
      ? "removing"
      : claim.level
        ? SHORT[claim.level]
        : "";
  return (
    <button
      ref={ref}
      className={`item${selected ? " sel" : ""}${kept ? " kept" : ""}${claim.pending === "removal" ? " gone" : ""}`}
      onClick={onSelect}
    >
      <span className={`dot ${claim.level ?? "none"}`} aria-hidden />
      <span className="body">
        <span className="t">
          <Inline text={claim.statement} />
        </span>
        <span className="meta">
          {claim.scope === "repo" ? "repo-wide" : claim.about}
          {claim.pr && <> · #{claim.pr}</>}
          {claim.change === "edit" && <> · edits an accepted claim</>}
          {claim.pending === "edit" && <> · edit pending</>}
          {cited ? <> · cited {cited}×</> : null}
        </span>
      </span>
      <span className={`sev ${claim.level ?? ""}`}>{mark}</span>
    </button>
  );
}

function Pane(props: {
  view: View;
  claim: Claim;
  position: string;
  repo: string;
  serverUrl: string;
  prNumber: number | null;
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
  citations: Citation[] | null;
  days: number | null;
}) {
  const { claim, draft, view, citations } = props;
  const github = `${props.serverUrl}/${props.repo}`;
  const into = props.prNumber ? `#${props.prNumber}` : "a new knowledge PR";
  const fileRef = view === "proposals" ? "marginal/knowledge" : props.defaultBranch;
  return (
    <article className="pane">
      <div className="meta">
        {view === "accepted" ? "accepted " : ""}
        {claim.kind} · {claim.pr ? <>from #{claim.pr}</> : "no source PR"}
        {claim.author && <> by {claim.author}</>} · {props.position}
      </div>
      <h1 className={`statement${claim.pending === "removal" ? " gone" : ""}`}>
        <Inline text={claim.statement} />
      </h1>
      {citations && props.days !== null && (
        <p className="meta">
          {citations.length ? (
            <>
              Cited by {citations.length} finding{citations.length === 1 ? "" : "s"}:{" "}
              {citations.map((c, i) => (
                <span key={i}>
                  {i > 0 && ", "}
                  <a href={c.url ?? `${github}/pull/${c.pr}`} target="_blank" rel="noreferrer">
                    #{c.pr}
                  </a>{" "}
                  {c.outcome}
                </span>
              ))}
            </>
          ) : (
            <>No finding cited it in the last {props.days} days of reviews.</>
          )}
        </p>
      )}
      {claim.pending && (
        <p className="pending">
          {claim.pending === "removal" ? "Removal" : "An edit"} pending in {into}: merging it{" "}
          {claim.pending === "removal" ? "removes this claim" : "replaces this text"}.
        </p>
      )}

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
              <p className="meta">Commits to {into}{view === "accepted" ? ", never straight to " + props.defaultBranch : ""}.</p>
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
                    <a
                      href={`${github}/blob/${props.defaultBranch}/${claim.evidence.file}#L${claim.evidence.line}`}
                      target="_blank"
                      rel="noreferrer"
                    >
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
                  <p className="old">
                    <Inline text={claim.replaces.statement} />
                  </p>
                </div>
              )}

              <p className="reach">
                {claim.scope === "repo" ? (
                  <>
                    loaded into <b>every review</b>
                  </>
                ) : (
                  <>
                    loaded when a PR touches <b>{claim.about}</b>
                  </>
                )}{" "}
                ·{" "}
                <a href={`${github}/blob/${fileRef}/${claim.path}`} target="_blank" rel="noreferrer">
                  file on {fileRef}
                </a>
              </p>

              <div className="actions">
                {view === "proposals" && (
                  <button className="act" onClick={props.onKeep} disabled={props.busy}>
                    <kbd>a</kbd> {props.kept ? "unkeep" : "keep"}
                  </button>
                )}
                {claim.pending !== "removal" && (
                  <button className={`act${props.confirming ? " danger" : ""}`} onClick={props.onReject} disabled={props.busy}>
                    <kbd>x</kbd>{" "}
                    {props.confirming
                      ? view === "proposals"
                        ? claim.change === "edit"
                          ? "press x again to drop this edit and keep the accepted text"
                          : "press x again to delete it from the proposal"
                        : `press x again to propose removing it in ${into}`
                      : view === "proposals"
                        ? "reject"
                        : "remove"}
                  </button>
                )}
                <button className="act" onClick={props.onEdit} disabled={props.busy}>
                  <kbd>e</kbd> edit
                </button>
                <span className="act quiet">
                  <kbd>j</kbd>/<kbd>k</kbd> next / prev
                </span>
              </div>
              {view === "proposals" ? (
                <p className="hint">
                  Keep is your own checkmark in this browser: nothing is sent. Merging {into} accepts every claim left in it.
                </p>
              ) : (
                <p className="hint">
                  Remove and edit don't touch {props.defaultBranch}: they go into {into}, and merging it applies them.
                </p>
              )}
            </>
          )}
        </div>

        <aside className="rail" aria-label="Why it was flagged">
          {claim.flags.length === 0 && (
            <p>{view === "proposals" ? "Nothing stands out. Merging the proposal accepts it." : "Nothing stands out."}</p>
          )}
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
