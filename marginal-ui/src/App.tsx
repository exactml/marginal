import { useCallback, useEffect, useRef, useState } from "react";

import { Knowledge } from "./Knowledge";
import { Quality } from "./Quality";
import { Reviews } from "./Reviews";
import { Cost } from "./Cost";

type Section = "reviews" | "knowledge" | "quality" | "cost";

const SECTIONS: { id: Section; label: string; key: string }[] = [
  { id: "reviews", label: "reviews", key: "r" },
  { id: "knowledge", label: "knowledge", key: "k" },
  { id: "quality", label: "quality", key: "q" },
  { id: "cost", label: "cost", key: "c" },
];

// The URL keeps the place: #reviews, #reviews/341, #knowledge, #accepted, #quality, #cost.
function parse(hash: string): { section: Section; pr: number | null } {
  const [head, arg] = hash.replace(/^#/, "").split("/");
  if (head === "knowledge" || head === "accepted") return { section: "knowledge", pr: null };
  if (head === "quality") return { section: "quality", pr: null };
  if (head === "cost") return { section: "cost", pr: null };
  return { section: "reviews", pr: arg && /^\d+$/.test(arg) ? Number(arg) : null };
}

export function App() {
  const [route, setRoute] = useState(() => parse(location.hash));
  const [help, setHelp] = useState(false);
  const pendingG = useRef(false);

  useEffect(() => {
    const onHash = () => setRoute(parse(location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const go = useCallback((section: Section, pr: number | null = null) => {
    const hash = section === "reviews" ? (pr ? `#reviews/${pr}` : "#reviews") : `#${section}`;
    history.replaceState(null, "", hash);
    setRoute({ section, pr });
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLInputElement) return;
      if (pendingG.current) {
        pendingG.current = false;
        const section = SECTIONS.find((s) => s.key === event.key);
        if (section) {
          event.preventDefault();
          event.stopImmediatePropagation();
          go(section.id);
        }
        return;
      }
      if (event.key === "g") {
        pendingG.current = true;
        setTimeout(() => (pendingG.current = false), 1000);
      } else if (event.key === "?") {
        setHelp((h) => !h);
      } else if (event.key === "Escape") {
        setHelp(false);
      }
    };
    // Capture: a section's own keys (k is "previous") mustn't see the key after g.
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, [go]);

  return (
    <div className="app">
      <header className="top">
        <span className="logo">
          marginal<b>.</b>
        </span>
        <nav className="tabs" aria-label="Sections">
          {SECTIONS.map((s) => (
            <button key={s.id} className={route.section === s.id ? "on" : ""} onClick={() => go(s.id)}>
              {s.label}
            </button>
          ))}
        </nav>
        <span className="sync">
          <button className="link" onClick={() => setHelp((h) => !h)} aria-label="Keyboard shortcuts">
            keys <kbd>?</kbd>
          </button>
        </span>
      </header>

      {help && <Help onClose={() => setHelp(false)} />}
      {route.section === "reviews" && <Reviews selected={route.pr} onSelect={(n) => go("reviews", n)} />}
      {route.section === "knowledge" && <Knowledge />}
      {route.section === "quality" && <Quality />}
      {route.section === "cost" && <Cost />}
    </div>
  );
}

function Help({ onClose }: { onClose: () => void }) {
  const groups: [string, [string, string][]][] = [
    ["sections", [["g r · g k · g q · g c", "reviews · knowledge · quality · cost"]]],
    [
      "knowledge",
      [
        ["1 / 2", "proposed / accepted"],
        ["j / k", "next / previous claim"],
        ["a", "keep: your checkmark in this browser, nothing is sent"],
        ["⇧A", "keep every unflagged proposal"],
        ["x x", "reject a proposal, or propose removing an accepted claim"],
        ["e", "edit its YAML, ⌘↵ to commit to the knowledge PR"],
        ["r", "refresh from GitHub"],
      ],
    ],
    [
      "reviews",
      [
        ["/", "find by PR number or title; ↵ on a number reads an older PR"],
        ["j / k", "next / previous PR"],
        ["o", "open it on GitHub"],
        ["r", "sync PRs updated since the last sync (also in quality and cost)"],
      ],
    ],
  ];
  return (
    <div className="help" role="dialog" aria-label="Keyboard shortcuts">
      {groups.map(([title, keys]) => (
        <section key={title}>
          <span className="k">{title}</span>
          {keys.map(([k, what]) => (
            <div key={k}>
              <kbd>{k}</kbd> <span>{what}</span>
            </div>
          ))}
        </section>
      ))}
      <p className="meta">Merging the knowledge PR accepts what's in it and applies removals and edits.</p>
      <button className="link" onClick={onClose}>
        close <kbd>esc</kbd>
      </button>
    </div>
  );
}
