import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { askChat, getIngestionStatus, submitIngestion } from "./api/client";
import { MessageBubble } from "./components/MessageBubble";
import { QuestionComposer } from "./components/QuestionComposer";
import { ApiClientError, ChatResponse, IngestionStatusResponse } from "./types";

type ChatMessage = {
  id: string;
  role: "assistant" | "user";
  text: string;
  loading?: boolean;
  metadata?: {
    provider?: string;
    latencyMs?: number;
    sources?: ChatResponse["sources"];
  };
};

function newId(): string {
  return Math.random().toString(36).slice(2);
}

function detailsToText(details: unknown): string {
  if (details === undefined || details === null) {
    return "";
  }
  if (typeof details === "string") {
    return details;
  }

  try {
    return JSON.stringify(details);
  } catch {
    return String(details);
  }
}

function toDisplayErrorMessage(error: unknown): string {
  if (error instanceof ApiClientError) {
    const parts = [error.message];
    const details = detailsToText(error.details);

    if (details && !error.message.includes(details)) {
      parts.push(`details: ${details}`);
    }
    if (error.errorCode) {
      parts.push(`code: ${error.errorCode}`);
    }
    if (error.requestId) {
      parts.push(`request_id: ${error.requestId}`);
    }
    if (error.status > 0) {
      parts.push(`status: ${error.status}`);
    }

    return parts.join(" | ");
  }

  if (error instanceof Error && error.message.trim()) {
    return error.message;
  }

  return "Unknown error";
}

export default function App() {
  const [url, setUrl] = useState("");
  const [maxPages, setMaxPages] = useState(8);
  const [maxDepth, setMaxDepth] = useState(2);
  const [ingestion, setIngestion] = useState<IngestionStatusResponse | null>(null);
  const [isSubmittingIngestion, setIsSubmittingIngestion] = useState(false);

  const [question, setQuestion] = useState("");
  const [topK, setTopK] = useState(5);
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: newId(),
      role: "assistant",
      text: "Start by submitting a website URL. Once indexing is complete, ask questions grounded in that site.",
    },
  ]);
  const [isAsking, setIsAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const announcedStatusRef = useRef<string | null>(null);

  const ingestionReady = ingestion?.status === "completed";
  const ingestionProcessing = ingestion?.status === "queued" || ingestion?.status === "running";

  useEffect(() => {
    if (!ingestion?.ingestion_id) {
      return;
    }
    if (ingestion.status === "completed" || ingestion.status === "failed") {
      return;
    }

    const timer = window.setInterval(async () => {
      try {
        const status = await getIngestionStatus(ingestion.ingestion_id);
        setIngestion(status);
      } catch (err) {
        console.error("[Ingestion] Status refresh failed", {
          ingestionId: ingestion.ingestion_id,
          error: err,
        });
        setError(toDisplayErrorMessage(err));
      }
    }, 3000);

    return () => window.clearInterval(timer);
  }, [ingestion?.ingestion_id, ingestion?.status]);

  useEffect(() => {
    if (!ingestion) {
      return;
    }

    const statusKey = `${ingestion.ingestion_id}:${ingestion.status}`;
    if (announcedStatusRef.current === statusKey) {
      return;
    }
    announcedStatusRef.current = statusKey;

    let statusMessage = "";
    if (ingestion.status === "queued" || ingestion.status === "running") {
      statusMessage = "Indexing website...";
    } else if (ingestion.status === "completed") {
      statusMessage = "Ready to answer questions";
    } else if (ingestion.status === "failed") {
      statusMessage = ingestion.error_message
        ? `Indexing failed: ${ingestion.error_message}`
        : "Indexing failed.";
    }

    if (!statusMessage) {
      return;
    }

    setMessages((current) => [
      ...current,
      {
        id: newId(),
        role: "assistant",
        text: statusMessage,
      },
    ]);
  }, [ingestion]);

  const ingestionStage = useMemo(() => {
    if (!ingestion) {
      return "queued";
    }
    if (ingestion.status === "running") {
      return "processing";
    }
    return ingestion.status;
  }, [ingestion]);

  const ingestionStatusMessage = useMemo(() => {
    if (!ingestion) {
      return "Submit a website URL to start indexing.";
    }
    if (ingestion.status === "queued" || ingestion.status === "running") {
      return "Indexing website...";
    }
    if (ingestion.status === "completed") {
      return "Ready to answer questions";
    }
    return ingestion.error_message || "Indexing failed.";
  }, [ingestion]);

  const statusLabel = useMemo(() => {
    if (!ingestion) {
      return "queued -> processing -> completed";
    }
    const chunks = ingestion.total_chunks ? ` | chunks: ${ingestion.total_chunks}` : "";
    return `${ingestionStage}${chunks}`;
  }, [ingestion, ingestionStage]);

  async function handleSubmitIngestion(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setIsSubmittingIngestion(true);

    const ingestionPayload = {
      url,
      max_pages: maxPages,
      max_depth: maxDepth,
    };

    console.info("[Ingestion] Submit payload", ingestionPayload);

    try {
      const accepted = await submitIngestion(ingestionPayload, crypto.randomUUID());
      console.info("[Ingestion] Submission accepted", accepted);

      const status = await getIngestionStatus(accepted.ingestion_id);
      console.info("[Ingestion] Initial status", status);

      setIngestion(status);
      setMessages((current) => [
        ...current,
        {
          id: newId(),
          role: "assistant",
          text: `Ingestion accepted. Tracking job ${accepted.ingestion_id}.`,
        },
      ]);
    } catch (err) {
      console.error("[Ingestion] Submission failed", err);
      setError(toDisplayErrorMessage(err));
    } finally {
      setIsSubmittingIngestion(false);
    }
  }

  async function typeAnswer(answer: string, messageId: string) {
    const length = answer.length;
    const step = Math.max(1, Math.floor(length / 90));
    for (let cursor = 0; cursor <= length; cursor += step) {
      const segment = answer.slice(0, cursor);
      setMessages((current) =>
        current.map((item) => (item.id === messageId ? { ...item, text: segment } : item)),
      );
      await new Promise((resolve) => window.setTimeout(resolve, 12));
    }
    setMessages((current) =>
      current.map((item) => (item.id === messageId ? { ...item, text: answer, loading: false } : item)),
    );
  }

  async function handleAskQuestion() {
    if (!ingestion) {
      setError("Please ingest a website first");
      return;
    }
    if (!ingestionReady) {
      setError("Indexing website... Please wait until ingestion completes");
      return;
    }
    if (!question.trim()) {
      return;
    }

    setError(null);
    setIsAsking(true);
    const questionText = question.trim();
    setQuestion("");

    const userMessage: ChatMessage = { id: newId(), role: "user", text: questionText };
    const assistantMessage: ChatMessage = {
      id: newId(),
      role: "assistant",
      text: "",
      loading: true,
    };

    setMessages((current) => [...current, userMessage, assistantMessage]);

    try {
      const chatPayload = {
        ingestion_id: ingestion.ingestion_id,
        question: questionText,
        top_k: topK,
      };

      console.info("[Chat] Request payload", chatPayload);

      const response = await askChat(chatPayload, crypto.randomUUID());
      console.info("[Chat] Response", response);

      await typeAnswer(response.answer, assistantMessage.id);
      setMessages((current) =>
        current.map((item) =>
          item.id === assistantMessage.id
            ? {
                ...item,
                loading: false,
                metadata: {
                  provider: response.provider,
                  latencyMs: response.latency_ms,
                  sources: response.sources,
                },
              }
            : item,
        ),
      );
    } catch (err) {
      console.error("[Chat] Request failed", err);

      const message = toDisplayErrorMessage(err);

      const fallbackAnswer =
        err instanceof ApiClientError && err.status === 404
          ? "Please ingest a website first"
          : "Not enough information found";

      setMessages((current) =>
        current.map((item) =>
          item.id === assistantMessage.id
            ? {
                ...item,
                text: fallbackAnswer,
                loading: false,
              }
            : item,
        ),
      );
      setError(message);
    } finally {
      setIsAsking(false);
    }
  }

  return (
    <main className="min-h-screen bg-gradient-to-br from-[#ECF4FF] via-[#F7FAFF] to-[#FFF4E8] px-4 py-8 font-body text-ink-950 md:px-10">
      <div className="mx-auto max-w-6xl space-y-6">
        <header className="relative overflow-hidden rounded-3xl border border-white/60 bg-white/70 p-6 shadow-panel backdrop-blur md:p-8">
          <div className="pointer-events-none absolute -right-16 -top-20 h-52 w-52 rounded-full bg-tide-400/35 blur-2xl" />
          <div className="pointer-events-none absolute -bottom-20 left-10 h-52 w-52 rounded-full bg-amber-400/30 blur-2xl" />

          <p className="font-mono text-xs uppercase tracking-[0.2em] text-ink-800/75">RAG Control Deck</p>
          <h1 className="mt-3 font-display text-3xl font-semibold leading-tight md:text-4xl">
            AI Website Knowledge Chatbot
          </h1>
          <p className="mt-3 max-w-3xl text-sm text-ink-800/90 md:text-base">
            Crawl a website, convert pages into embeddings, index with FAISS, then answer questions with
            Groq and automatic Together fallback.
          </p>
        </header>

        <section className="grid gap-6 lg:grid-cols-5">
          <div className="space-y-6 lg:col-span-2">
            <section className="rounded-3xl border border-ink-900/10 bg-white/85 p-5 shadow-panel">
              <h2 className="font-display text-xl font-semibold">1) Index Website</h2>
              <p className="mt-1 text-sm text-ink-800/85">
                The crawler stays domain-bound and ingestion runs asynchronously.
              </p>

              <form className="mt-4 space-y-3" onSubmit={handleSubmitIngestion}>
                <label className="block text-sm font-medium text-ink-900">
                  Website URL
                  <input
                    required
                    type="url"
                    placeholder="https://example.com"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    className="mt-1 w-full rounded-xl border border-ink-900/15 bg-white px-3 py-2 text-sm outline-none transition focus:border-tide-500 focus:ring-2 focus:ring-tide-300/45"
                  />
                </label>

                <div className="grid grid-cols-2 gap-3">
                  <label className="block text-sm font-medium text-ink-900">
                    Max Pages
                    <input
                      type="number"
                      min={1}
                      max={100}
                      value={maxPages}
                      onChange={(e) => setMaxPages(Number(e.target.value))}
                      className="mt-1 w-full rounded-xl border border-ink-900/15 bg-white px-3 py-2 text-sm outline-none transition focus:border-tide-500 focus:ring-2 focus:ring-tide-300/45"
                    />
                  </label>

                  <label className="block text-sm font-medium text-ink-900">
                    Max Depth
                    <input
                      type="number"
                      min={0}
                      max={6}
                      value={maxDepth}
                      onChange={(e) => setMaxDepth(Number(e.target.value))}
                      className="mt-1 w-full rounded-xl border border-ink-900/15 bg-white px-3 py-2 text-sm outline-none transition focus:border-tide-500 focus:ring-2 focus:ring-tide-300/45"
                    />
                  </label>
                </div>

                <button
                  type="submit"
                  disabled={isSubmittingIngestion}
                  className="w-full rounded-xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-ink-800 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {isSubmittingIngestion ? "Submitting..." : "Start Ingestion"}
                </button>
              </form>
            </section>

            <section className="rounded-3xl border border-ink-900/10 bg-white/85 p-5 shadow-panel">
              <h2 className="font-display text-xl font-semibold">2) Ingestion Status</h2>
              <p className="mt-2 text-sm text-ink-900/90">{statusLabel}</p>
                <p className="mt-2 text-sm font-medium text-ink-900/80">{ingestionStatusMessage}</p>

                <div className="mt-3 flex items-center gap-2 text-xs uppercase tracking-[0.12em]">
                  <span
                    className={[
                      "rounded-full px-2.5 py-1 font-semibold",
                      ingestion ? "bg-ink-900 text-white" : "bg-ink-200 text-ink-700",
                    ].join(" ")}
                  >
                    queued
                  </span>
                  <span className="text-ink-700">{"->"}</span>
                  <span
                    className={[
                      "rounded-full px-2.5 py-1 font-semibold",
                      ingestion?.status === "running" || ingestion?.status === "completed"
                        ? "bg-ink-900 text-white"
                        : "bg-ink-200 text-ink-700",
                    ].join(" ")}
                  >
                    processing
                  </span>
                  <span className="text-ink-700">{"->"}</span>
                  <span
                    className={[
                      "rounded-full px-2.5 py-1 font-semibold",
                      ingestion?.status === "completed"
                        ? "bg-tide-500 text-white"
                        : "bg-ink-200 text-ink-700",
                    ].join(" ")}
                  >
                    completed
                  </span>
                </div>

              {ingestion ? (
                <dl className="mt-3 space-y-2 text-sm text-ink-900/85">
                  <div className="flex items-center justify-between gap-3">
                    <dt className="font-medium">Ingestion ID</dt>
                    <dd className="font-mono text-xs">{ingestion.ingestion_id}</dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="font-medium">Pages</dt>
                    <dd>{ingestion.total_pages}</dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="font-medium">Chunks</dt>
                    <dd>{ingestion.total_chunks}</dd>
                  </div>
                  {ingestion.error_message ? (
                    <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-red-700">
                      {ingestion.error_message}
                    </div>
                  ) : null}
                </dl>
              ) : null}
            </section>
          </div>

          <section className="rounded-3xl border border-ink-900/10 bg-white/85 p-5 shadow-panel lg:col-span-3">
            <div className="mb-4 flex items-center justify-between gap-3">
              <h2 className="font-display text-xl font-semibold">3) Ask Questions</h2>
              <span
                className={[
                  "rounded-full px-3 py-1 text-xs font-semibold uppercase tracking-[0.15em]",
                  ingestionReady
                    ? "animate-pulse-glow bg-tide-500/15 text-tide-500"
                    : "bg-amber-100 text-amber-500",
                ].join(" ")}
              >
                {ingestionReady ? "ready" : ingestionStage}
              </span>
            </div>

            {!ingestionReady ? (
              <p className="mb-3 text-sm font-medium text-amber-700">
                {ingestionProcessing ? "Indexing website..." : "Please ingest a website first"}
              </p>
            ) : null}

            <div className="max-h-[520px] space-y-3 overflow-y-auto rounded-2xl border border-ink-900/10 bg-gradient-to-b from-white/85 to-white/40 p-3">
              {messages.map((message) => (
                <MessageBubble
                  key={message.id}
                  role={message.role}
                  text={message.text}
                  loading={message.loading}
                  provider={message.metadata?.provider}
                  latencyMs={message.metadata?.latencyMs}
                  sources={message.metadata?.sources}
                />
              ))}
            </div>

            <div className="mt-4 space-y-3">
              <fieldset disabled={!ingestionReady} className={!ingestionReady ? "opacity-70" : ""}>
                <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
                  <label className="block text-sm font-medium text-ink-900 sm:max-w-[130px]">
                    Top-K
                    <input
                      type="number"
                      min={1}
                      max={15}
                      value={topK}
                      onChange={(e) => setTopK(Number(e.target.value))}
                      className="mt-1 w-full rounded-xl border border-ink-900/15 bg-white px-3 py-2 text-sm outline-none transition focus:border-tide-500 focus:ring-2 focus:ring-tide-300/45"
                    />
                  </label>

                  <div className="w-full">
                    <QuestionComposer
                      value={question}
                      onChange={setQuestion}
                      onSubmit={handleAskQuestion}
                      disabled={!ingestionReady}
                      isLoading={isAsking}
                    />
                  </div>
                </div>
              </fieldset>
            </div>
          </section>
        </section>

        {error ? (
          <section className="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            {error}
          </section>
        ) : null}
      </div>
    </main>
  );
}
