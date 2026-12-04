import { siAnthropic, siClaude, siOllama } from "simple-icons";

// Brand marks from simple-icons (CC0). OpenAI asked for its mark to be removed
// from that set, so it gets a lettered badge, like any provider without one.
const MARKS: Record<string, { path: string; title: string }> = {
  anthropic: siAnthropic,
  ollama: siOllama,
};
const NAMES: Record<string, string> = {
  anthropic: "Anthropic",
  openai: "OpenAI",
  ollama: "Ollama",
  "claude-code": "Claude Code",
};

export function providerName(provider: string) {
  return NAMES[provider] ?? provider;
}

// The mark a model shows: Claude models wear Claude's, others their provider's.
export function markFor(provider: string, model = ""): { path: string; title: string } | undefined {
  if (model.startsWith("claude") || provider === "claude-code") return siClaude;
  return MARKS[provider];
}

export function ProviderIcon({ provider, model = "", size = 13 }: { provider: string; model?: string; size?: number }) {
  const mark = markFor(provider, model);
  const title = mark?.title ?? providerName(provider);
  if (!mark) {
    return (
      <span className="pmark letter" style={{ width: size, height: size, fontSize: size * 0.62 }} title={title} aria-label={title}>
        {title[0]}
      </span>
    );
  }
  return (
    <svg className="pmark" width={size} height={size} viewBox="0 0 24 24" role="img" aria-label={title}>
      <title>{title}</title>
      <path d={mark.path} fill="currentColor" />
    </svg>
  );
}

// `provider:model:effort` (the model may hold colons, as Ollama's `qwen3:8b` does).
export function splitModel(key: string) {
  const [provider, ...rest] = key.split(":");
  const effort = rest.length > 1 ? rest.pop()! : "-";
  return { provider, model: rest.join(":"), effort };
}

// One model, whatever the effort: `provider:model`.
export const baseOf = (key: string) => {
  const { provider, model } = splitModel(key);
  return `${provider}:${model}`;
};

export const effortLabel = (effort: string) => (effort === "-" ? "default" : effort);

// The model's name with its provider's mark, and the efforts it ran at.
export function ModelName({ base, efforts, mark = true }: { base: string; efforts?: string[]; mark?: boolean }) {
  const [provider, ...model] = base.split(":");
  return (
    <span className="model">
      {mark && <ProviderIcon provider={provider} model={model.join(":")} />}
      <span>{model.join(":")}</span>
      {efforts && efforts.length > 0 && (
        <span className="efforts">{efforts.map(effortLabel).join(" · ")} effort</span>
      )}
    </span>
  );
}

// The toggle that opens a model's row into its efforts: a real button, so Tab
// reaches it and Enter or Space opens it, and it says whether it's open. It
// stops the click so the row's own click doesn't toggle it back.
export function Caret({ open, label, onToggle }: { open: boolean; label: string; onToggle: () => void }) {
  return (
    <button
      type="button"
      className="caret"
      aria-expanded={open}
      aria-label={`${open ? "Hide" : "Show"} ${label.split(":").slice(1).join(":")} by effort`}
      onClick={(event) => {
        event.stopPropagation();
        onToggle();
      }}
    >
      {open ? "▾" : "▸"}
    </button>
  );
}
