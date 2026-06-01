import type { SourceSnippet } from "../types";

type MessageBubbleProps = {
  role: "assistant" | "user";
  text: string;
  loading?: boolean;
  provider?: string;
  latencyMs?: number;
  sources?: SourceSnippet[];
};

export function MessageBubble({
  role,
  text,
  loading = false,
  provider,
  latencyMs,
  sources,
}: MessageBubbleProps) {
  const isAssistant = role === "assistant";
  return (
    <article
      className={[
        "animate-rise-in rounded-2xl border p-4 shadow-panel",
        isAssistant
          ? "mr-10 border-tide-300/45 bg-white/90"
          : "ml-10 border-amber-400/45 bg-amber-50/90",
      ].join(" ")}
    >
      <div className="mb-2 flex items-center justify-between gap-3 text-xs font-medium uppercase tracking-[0.14em] text-ink-800/70">
        <span>{isAssistant ? "Assistant" : "You"}</span>
        {isAssistant && provider ? <span className="font-mono">{provider}</span> : null}
      </div>

      <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink-900">{text}</p>
      {loading ? <p className="mt-2 text-xs text-tide-500">Thinking...</p> : null}

      {isAssistant && latencyMs !== undefined ? (
        <p className="mt-3 text-xs text-ink-800/70">Latency: {latencyMs} ms</p>
      ) : null}

      {isAssistant && sources && sources.length > 0 ? (
        <div className="mt-3 space-y-2">
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-ink-800/75">Sources</p>
          {sources.map((source) => (
            <div key={source.chunk_id} className="rounded-xl border border-ink-800/10 bg-white/80 p-3">
              <a
                href={source.source_url}
                target="_blank"
                rel="noreferrer"
                className="text-xs font-semibold text-tide-500 hover:underline"
              >
                {source.source_url}
              </a>
              <p className="mt-1 text-xs text-ink-900/80">{source.excerpt}</p>
              <p className="mt-1 font-mono text-[11px] text-ink-900/60">
                relevance={source.score.toFixed(4)}
              </p>
            </div>
          ))}
        </div>
      ) : null}
    </article>
  );
}
