# AI Website Knowledge Chatbot

> Turn any website into a grounded, citeable knowledge base. Give it a URL — it crawls the site, extracts and indexes the real content locally, and answers natural-language questions **only** from what the pages actually say, with citations back to the source.

This is a full-stack **Retrieval-Augmented Generation (RAG)** system built around a hybrid retrieval pipeline (dense vectors + lexical BM25 + cross-encoder reranking) and the operational machinery you would expect from a real service: background ingestion, LLM provider failover behind a circuit breaker, rate limiting, idempotency, SSRF protection, caching, structured logging, and Prometheus metrics.

The codebase is deliberately written to be *read*. It uses a clean, ports-and-adapters architecture so that the retrieval logic, the LLM, the vector store, and the cache are all swappable behind interfaces. If you are here to learn how a modern RAG system is actually wired together — not just to run one — this README is written for you.

**Stack:** FastAPI · React + Vite + TypeScript · FAISS · BM25 · BGE embeddings & reranker (sentence-transformers) · Groq + Together AI · SQLite · Redis (optional) · Playwright · Docker

---

## Table of Contents


- [1. Why this project exists (engineering motivation)](#1-why-this-project-exists-engineering-motivation)
- [2. System architecture](#2-system-architecture)
- [3. Repository tour (guided code walkthrough)](#3-repository-tour-guided-code-walkthrough)
- [4. End-to-end request lifecycle](#4-end-to-end-request-lifecycle)
- [5. Retrieval pipeline deep dive](#5-retrieval-pipeline-deep-dive)
- [6. Why hybrid retrieval?](#6-why-hybrid-retrieval)
- [7. Key engineering decisions (ADRs)](#7-key-engineering-decisions-adrs)
- [8. Failure modes and recovery](#8-failure-modes-and-recovery)
- [9. Security deep dive](#9-security-deep-dive)
- [10. Performance characteristics](#10-performance-characteristics)
- [11. Production readiness analysis](#11-production-readiness-analysis)
- [12. From side project to enterprise (scale-up roadmap)](#12-from-side-project-to-enterprise-scale-up-roadmap)
- [13. API reference](#13-api-reference)
- [14. Configuration](#14-configuration)
- [15. Installation and quick start](#15-installation-and-quick-start)
- [16. Contributing and extension points](#16-contributing-and-extension-points)
- [17. Testing](#17-testing)
- [18. Glossary (learn the concepts)](#18-glossary-learn-the-concepts)
- [Author](#author)

---

## 1. Why this project exists (engineering motivation)

### The problem with naive website chatbots

The naive way to build "chat with my website" is to take a large language model (LLM) and either (a) paste the whole site into the prompt, or (b) just ask the model what it already "knows." Both fail in instructive ways:

- **Context windows are finite and expensive.** A real website is hundreds of thousands of tokens. You cannot stuff it all into every prompt — and even if you could, you would pay for those tokens on every single question, and the model's attention degrades when buried in irrelevant text ("lost in the middle").
- **LLMs hallucinate.** An LLM is a next-token predictor trained to produce *plausible* text, not *true* text. Ask it about a specific company's refund policy and, with no grounding, it will confidently invent one that sounds right. For a knowledge assistant, a confident wrong answer is worse than no answer.
- **The model's training data is stale and generic.** It has never seen your specific pricing page, your changelog, or last week's blog post. Parametric memory (what's baked into the weights) cannot answer questions about content the model was never trained on.

### Why Retrieval-Augmented Generation (RAG)

RAG fixes this by separating **knowledge** from **reasoning**:

1. **Retrieve** — find the handful of passages from the website that are actually relevant to the question.
2. **Augment** — put *only* those passages into the prompt as grounding context.
3. **Generate** — instruct the model to answer **using only that context**, and to say "I don't know" when the context doesn't contain the answer.

The LLM stops being the source of truth and becomes a *reader and summarizer* of retrieved evidence. This is the single most important idea in the project, and everything else exists to serve it.

### Why hallucinations happen, and how grounding suppresses them

Hallucination is not a bug you can patch out of an LLM — it is intrinsic to how the model works. The model always outputs *something*, and absent constraints it fills gaps with statistically likely fabrication. RAG suppresses hallucination two ways:

- **It supplies the answer in-context**, so the model can copy facts rather than invent them. The [system prompt](backend/app/application/services/prompts.py) forces verbatim quoting of figures, names, prices, and dates.
- **It provides an explicit escape hatch.** If retrieval returns nothing relevant, the service never calls the model at all — it returns a guarded *"the provided website content does not contain information to answer this question"* (see [`chat_service.py`](backend/app/application/services/chat_service.py)). A wrong answer is a system failure; an honest "not found" is correct behavior.

### Why retrieval quality is the whole ballgame

Here is the uncomfortable truth of RAG: **generation can only be as good as retrieval.** If the right passage never makes it into the prompt, no amount of prompt engineering or model upgrading will produce the right answer — the facts simply aren't there. Garbage in, confident garbage out.

That is why most of the engineering in this repo is in the *retrieval* path, not the generation path. The model call is one HTTP request; getting the *correct three paragraphs* in front of it is the hard part.

### Why content must be crawled → cleaned → chunked → embedded → retrieved → reranked → grounded

Each stage exists because of a specific failure of skipping it:

| Stage | Why it is non-optional |
| --- | --- |
| **Crawl** | The knowledge lives on the live website. We have to fetch it — including JavaScript-rendered single-page apps that return an empty `<div id="root">` to a plain HTTP GET. |
| **Clean** | Raw HTML is 90% navigation, footers, cookie banners, and ads. Indexing that noise pollutes retrieval — you'd match the cookie banner instead of the answer. |
| **Chunk** | A whole page is too big to retrieve precisely and too big to fit many of into a prompt. We split into self-contained, overlapping passages so retrieval can pinpoint the relevant slice. |
| **Embed** | To search by *meaning* ("what does it cost?" → "pricing"), we convert text to vectors where semantic similarity is geometric proximity. |
| **Retrieve** | Pull the top candidate chunks for a query using both semantic (vector) and lexical (BM25) signals. |
| **Rerank** | First-pass retrieval is fast but approximate. A cross-encoder re-reads each candidate *with* the query and produces a far more accurate relevance score, then we keep only the best. |
| **Ground** | Assemble the survivors into a numbered context block and instruct the model to answer only from it, citing `[n]`. |

This README walks through every one of those stages in [§5](#5-retrieval-pipeline-deep-dive), with inputs, outputs, and "what breaks if you remove it."

---

## 2. System architecture

### Layered, ports-and-adapters design

The backend is organized so that **business logic never depends on a concrete tool.** Application services depend on *interfaces* (ports); the concrete implementations (*adapters*) live in the infrastructure layer and are injected at startup. Swapping FAISS for a managed vector database, or Groq for another provider, is an infrastructure change — not a rewrite of the chat logic.

```
┌───────────────────────────────────────────────────────────────┐
│                     FRONTEND (React + Vite)                   │
│        URL form    │    status polling    │   chat + sources  │
└───────────────────────────────────────────────────────────────┘
                         │ HTTP, prefix /api/v1
                         ▼
┌───────────────────────────────────────────────────────────────┐
│                        API LAYER (FastAPI)                    │
│   routers: ingestion · chat · health   +   middleware stack   │
│   (errors · idempotency · rate limit · auth · body size · ...)│
└───────────────────────────────────────────────────────────────┘
                         │ dependency-injection container
                         ▼
┌───────────────────────────────────────────────────────────────┐
│                      APPLICATION LAYER                        │
│   IngestionService · ChatService · TaskManager · Chunker      │
│   depends ONLY on Ports (interfaces/)                         │
└───────────────────────────────────────────────────────────────┘
                         │ interfaces only (no concrete imports)
                         ▼
┌───────────────────────────────────────────────────────────────┐
│                     INFRASTRUCTURE LAYER                      │
│  Scraper │ Embedder │ Reranker │ HybridStore (FAISS + BM25)   │
│  FailoverLLMRouter (Groq→Together) │ Redis cache │ SQLite repo│
└───────────────────────────────────────────────────────────────┘

         ┌────────────────────────────────────────────┐
         │  CORE (cross-cutting): config · security/  │
         │  SSRF · middleware · rate limiter · circuit│
         │  breaker · idempotency · errors · logging  │
         └────────────────────────────────────────────┘
```

| Layer | Directory | Responsibility | Depends on |
| --- | --- | --- | --- |
| **API** | [`app/api`](backend/app/api) | FastAPI routers, the DI container, HTTP entrypoints | application |
| **Application** | [`app/application`](backend/app/application) | Use-case services + the abstract **ports** they depend on | domain, core, ports |
| **Domain** | [`app/domain`](backend/app/domain) | Entities and Pydantic schemas. **Zero external dependencies.** | nothing |
| **Infrastructure** | [`app/infrastructure`](backend/app/infrastructure) | Concrete adapters that *implement* the ports | domain, core |
| **Core** | [`app/core`](backend/app/core) | Config, middleware, security, errors, rate limiter, circuit breaker, logging | nothing app-specific |

The arrows point **inward**: infrastructure depends on the domain, never the reverse. This is the Dependency Inversion Principle applied at the package level — the same idea as Clean Architecture / Hexagonal Architecture.

### The dependency-injection container

There is no magic DI framework. [`ServiceContainer`](backend/app/api/dependencies.py) is a plain object that constructs every concrete adapter **once** and wires the services together. It is wrapped in `@lru_cache`, so the whole graph is a process-wide singleton; FastAPI routers receive it via `Depends(get_container)`.

Why this matters: the embedding model (~130 MB) and the reranker (~280 MB) are expensive to load. Building them once at startup and sharing them across all requests — rather than per-request — is the difference between a snappy service and one that reloads half a gigabyte of weights on every question.

---

## 3. Repository tour (guided code walkthrough)

This is not just a folder dump — it explains *why each important file exists* and how it talks to the others.

```
webscraper/
├── docker-compose.yml          # redis + backend + frontend (nginx) for one-command boot
├── backend/
│   ├── app/
│   │   ├── main.py             # app assembly: middleware order, exception handlers, routers
│   │   ├── api/
│   │   │   ├── dependencies.py # ServiceContainer — builds & wires the whole object graph
│   │   │   └── routers/        # ingestion.py · chat.py · health.py (thin HTTP adapters)
│   │   ├── application/
│   │   │   ├── interfaces/     # PORTS: cache · embedding · llm · scraper · vector_store
│   │   │   └── services/       # ingestion_service · chat_service · chunker · prompts · task_manager
│   │   ├── domain/
│   │   │   ├── entities.py     # IngestionRecord, CrawledPage, TextChunk (dataclasses, StrEnum)
│   │   │   └── schemas.py      # Pydantic request/response models + URL/SSRF validation at the edge
│   │   ├── infrastructure/
│   │   │   ├── scraping/       # website_scraper.py (aiohttp→Playwright tiered crawler)
│   │   │   ├── embeddings/     # sentence_transformer_embedder.py · reranker.py
│   │   │   ├── vectorstore/    # hybrid_store.py (FAISS+BM25, active) · faiss_store.py
│   │   │   ├── llm/            # failover_router.py · groq_provider.py · together_provider.py
│   │   │   ├── cache/          # redis_cache.py (Redis with in-memory fallback)
│   │   │   └── repositories/   # ingestion_repository.py (SQLite, thread-offloaded)
│   │   └── core/               # config · middleware · security · circuit_breaker · rate_limiter
│   │                           # · idempotency · errors · logging
│   ├── tests/                  # unit/ (security, chunking, rate limiter) · integration/ (api)
│   ├── requirements.txt        # pinned runtime deps
│   └── Dockerfile
└── frontend/
    ├── src/
    │   ├── App.tsx             # the whole UX: ingest form, 3s status polling, chat, typewriter
    │   ├── api/client.ts       # fetch wrapper: idempotency keys, API key, typed ApiClientError
    │   └── components/         # MessageBubble.tsx · QuestionComposer.tsx
    ├── nginx.conf              # serves built SPA, proxies /api → backend
    └── Dockerfile
```

### The files that matter most

**[`backend/app/main.py`](backend/app/main.py)** — application assembly. Registers the middleware stack (order is load-bearing; see [§9](#9-security-deep-dive)), the CORS policy, the global exception handler that turns a Pydantic `RequestValidationError` into a consistent `422` envelope with a `request_id`, and mounts the three routers under `/api/v1`. *Interacts with:* every middleware in `core`, the DI container, all routers.

**[`api/dependencies.py`](backend/app/api/dependencies.py)** — the composition root. The one place that knows about concrete classes. Constructs the scraper, embedder, reranker, hybrid store, cache, both LLM providers, the circuit breaker, the failover router, then the three services. *Interacts with:* everything in infrastructure + the services.

**[`application/services/ingestion_service.py`](backend/app/application/services/ingestion_service.py)** — orchestrates ingestion: crawl → boilerplate removal (`_remove_boilerplate` drops lines appearing on ≥70% of pages) → chunk → build `TextChunk` entities → embed in batches → upsert to the hybrid store → write final status. Depends only on the `ScraperPort`, `EmbeddingPort`, `VectorStorePort` interfaces. *Interacts with:* the repository for status transitions; the chunker.

**[`application/services/chat_service.py`](backend/app/application/services/chat_service.py)** — the heart of retrieval-and-answer. Validates the ingestion (404/409), checks the cache, embeds the query, runs hybrid search, reranks, filters by relevance floor, builds the grounded prompt, calls the failover router, assembles sources, and caches the response. *Interacts with:* embedder, vector store, reranker, LLM router, cache, repository.

**[`application/services/chunker.py`](backend/app/application/services/chunker.py)** — pure, dependency-free text-splitting. Splits on Markdown headings → sentences → packs into ~1000-char chunks with 2-sentence overlap, prepends `title\nheading` to each chunk, dedups. Pure functions = trivially unit-testable.

**[`infrastructure/scraping/website_scraper.py`](backend/app/infrastructure/scraping/website_scraper.py)** — the largest and most defensive file. A tiered crawler: try `aiohttp` first (fast), fall back to a real headless Chromium (Playwright) only when a page is blocked (403/429), too thin, or shows SPA fingerprints. Handles sitemaps, RSS/Atom feeds, boilerplate-stripping, structured text extraction (headings/lists/FAQ pairs), same-registered-domain enforcement, and emits a diagnostic crawl summary.

**[`infrastructure/vectorstore/hybrid_store.py`](backend/app/infrastructure/vectorstore/hybrid_store.py)** — the dense+sparse index. Persists a FAISS `IndexFlatIP` plus the chunk text and pre-tokenized BM25 corpus per ingestion namespace. `search()` runs vector + BM25, normalizes, and fuses with a weighted sum.

**[`infrastructure/llm/failover_router.py`](backend/app/infrastructure/llm/failover_router.py)** — provider resilience. Calls Groq through the circuit breaker with retry/backoff; on failure, transparently falls back to Together AI; if both fail, raises a `503`.

**[`core/security.py`](backend/app/core/security.py)** — the SSRF guard and input sanitizers. `normalize_url`, `is_public_hostname` (DNS-resolves and rejects private/loopback ranges), `is_safe_crawl_url`, `sanitize_text_input`.

**[`core/middleware.py`](backend/app/core/middleware.py)** — the cross-cutting request pipeline: error envelopes, request IDs + Prometheus metrics, security headers, body-size limits, optional API-key auth, rate limiting, idempotency replay.

**[`frontend/src/App.tsx`](frontend/src/App.tsx)** — the entire client UX in one component: submit a URL, poll status every 3 seconds until `completed`, then ask questions with a typewriter-animated answer and a sources list.

---

## 4. End-to-end request lifecycle

There are exactly two flows. Trace them once and you understand the whole system.

### 4.1 `POST /api/v1/ingestions` — crawl & index (asynchronous)

The endpoint returns `202 Accepted` immediately; the heavy work runs in a background `asyncio` task bounded by a semaphore ([`IngestionTaskManager`](backend/app/application/services/task_manager.py), default concurrency 4).

```mermaid
sequenceDiagram
    actor U as Client (React)
    participant R as Ingestion Router
    participant V as IngestionRequest<br/>(Pydantic + SSRF)
    participant Repo as SQLite Repository
    participant TM as TaskManager
    participant S as Scraper
    participant C as Chunker
    participant E as Embedder (BGE)
    participant H as HybridStore<br/>(FAISS + BM25)

    U->>R: POST /ingestions {url, max_pages, max_depth}
    R->>V: validate · normalize · SSRF check
    V-->>R: normalized URL (or 422 at the edge)
    R->>Repo: create(ing_id) → status=queued
    R->>TM: submit(ing_id, request)
    R-->>U: 202 Accepted {ingestion_id, status}

    Note over TM,H: background task (semaphore-bounded)
    TM->>Repo: status = running
    TM->>S: crawl(url, max_pages, max_depth)
    S-->>TM: List[CrawledPage]  (or [] → FAILED with diagnostics)
    TM->>TM: remove cross-page boilerplate
    loop per page
        TM->>C: chunk_text(text, title, url)
        C-->>TM: self-describing, overlapping chunks
    end
    TM->>E: embed_texts(chunks)  (batched, threaded)
    E-->>TM: float32[N, 384] L2-normalized
    TM->>H: upsert(namespace=ing_id, vectors, chunks)
    H-->>TM: writes <hash>.index + <hash>.json
    TM->>Repo: status = completed {total_pages, total_chunks}
```

**Step by step:**

1. **Router** ([`routers/ingestion.py`](backend/app/api/routers/ingestion.py)) receives the request. By the time the handler runs, Pydantic has already validated and SSRF-checked the URL.
2. **Validation at the edge** — [`IngestionRequest`](backend/app/domain/schemas.py) runs `normalize_url` + `is_safe_crawl_url` *inside the validator*, so a malicious or malformed target is rejected with `422` before any work is scheduled.
3. **Repository** creates the job row in SQLite with status `queued` and returns an `ing_<uuid4hex>` id.
4. **TaskManager** spawns a background task under an `asyncio.Semaphore`. The HTTP response returns now.
5. **Crawler** fetches same-domain pages (tiered aiohttp→Playwright). Empty result → the job fails with a *diagnostic* message (how many URLs were visited and why each was skipped).
6. **Boilerplate removal** drops nav/footer lines that repeat across the crawl.
7. **Chunker** splits each page into overlapping, heading-prefixed chunks.
8. **Embedder** encodes chunks to 384-dim normalized vectors (in a worker thread, off the event loop).
9. **HybridStore** writes the FAISS index + BM25 corpus to disk under a namespace hashed from the ingestion id.
10. **Repository** flips status to `completed` with page/chunk counts. The frontend's 3-second poll picks this up.

### 4.2 `POST /api/v1/chat` — grounded question answering (synchronous)

```mermaid
sequenceDiagram
    actor U as Client
    participant R as Chat Router
    participant CS as ChatService
    participant Repo as SQLite Repository
    participant Cache
    participant E as Embedder
    participant H as HybridStore
    participant RR as Reranker<br/>(cross-encoder)
    participant LLM as FailoverLLMRouter

    U->>R: POST /chat {ingestion_id, question, top_k}
    R->>CS: ask(request)
    CS->>Repo: get(ingestion_id)
    alt not found
        CS-->>U: 404 NOT_FOUND
    else still indexing
        CS-->>U: 409 CONFLICT
    end
    CS->>Cache: get(sha256(id:top_k:question))
    alt cache hit
        Cache-->>CS: ChatResponse
        CS-->>U: answer (served from cache)
    end
    CS->>E: embed_query(question)  (BGE instruction prefix)
    E-->>CS: query vector [1, 384]
    CS->>H: search(top_k=30, k_vector=25, k_bm25=25, alpha=0.6)
    H-->>CS: fused candidate chunks
    CS->>RR: rerank(query, candidates[:30], top_k)
    RR-->>CS: candidates scored & sorted
    CS->>CS: keep rerank_score > -2.0
    alt nothing clears the floor
        CS-->>U: guarded "not in the content" (no LLM call)
    end
    CS->>LLM: generate(SYSTEM_PROMPT, grounded user prompt)
    LLM-->>CS: (answer_text, provider)
    CS->>Cache: set(response, ttl=600s)
    CS-->>U: {answer, provider, latency_ms, sources[]}
```

The key design choice: **the LLM is the last and cheapest step.** Everything before it exists to guarantee that *if* we call the model, we hand it the right evidence — and that if we have no evidence, we don't call it at all.

---

## 5. Retrieval pipeline deep dive

This is the core of the system. The pipeline:

```
User Query
   │
   ├──────────────────────────────┐
   ▼                              ▼
Embedding (BGE + prefix)     Tokenize (lowercase words)
   ▼                              ▼
FAISS Search (top 25)        BM25 Search (top 25)
   │                              │
   └──────────────┬───────────────┘
                  ▼
         Weighted Fusion  (0.6·vec + 0.4·bm25)
                  ▼
       Cross-Encoder Rerank  (bge-reranker-base, ~30 pairs)
                  ▼
       Relevance Filter  (rerank_score > −2.0)
                  ▼
        Grounded Context Block
                  ▼
               LLM (Groq → Together)
                  ▼
        Answer + provider + sources
```

```mermaid
flowchart TD
    Q["User Query"] --> EP["BGE query embedding + instruction prefix"]
    Q --> TOK["Tokenize for BM25"]
    EP --> FA["FAISS IndexFlatIP — top 25 · cosine"]
    TOK --> BM["BM25Okapi — top 25 · lexical"]
    FA --> FU["Weighted fusion — 0.6·vec + 0.4·bm25"]
    BM --> FU
    FU --> CE["Cross-encoder rerank — bge-reranker-base · ~30 pairs"]
    CE --> FL{"rerank score above −2.0?"}
    FL -->|yes| CTX["Grounded context block"]
    FL -->|no| GUARD["Guarded no-answer — no LLM call"]
    CTX --> GEN["LLM generation — Groq then Together"]
```

Each stage below follows the same template: **purpose · input · output · why it exists · what it solves · what breaks if removed.**

### 5.1 Embeddings

- **Purpose:** convert text into a vector so that *meaning* becomes *geometry* — semantically similar text lands close together in 384-dimensional space.
- **Input:** a chunk of text (during ingestion) or the user's question (during chat).
- **Output:** a 384-dimensional, L2-normalized `float32` vector.
- **Why it exists:** keyword matching can't tell that "how much does it cost?" relates to a page titled "Pricing." Embeddings capture semantic relatedness that share no words.
- **What it solves:** vocabulary mismatch between how users ask and how content is written.
- **If removed:** you'd be left with pure keyword search — blind to synonyms, paraphrases, and conceptual matches.

**Implementation detail that matters:** the model is `BAAI/bge-small-en-v1.5`, an **asymmetric** retrieval model. Queries must be embedded with an instruction prefix — `"Represent this sentence for searching relevant passages: "` — while documents are embedded *without* it (see [`sentence_transformer_embedder.py`](backend/app/infrastructure/embeddings/sentence_transformer_embedder.py)). Forget the prefix and retrieval quality silently degrades. Vectors are L2-normalized so that the inner product used by FAISS equals cosine similarity.

### 5.2 Vector search (FAISS)

- **Purpose:** find the chunks whose embeddings are closest to the query embedding.
- **Input:** the query vector + the per-namespace FAISS index.
- **Output:** the top `k_vector` (25) chunk indices with cosine-similarity scores.
- **Why it exists:** this is the *semantic* recall channel — it finds passages that mean the same thing as the question even with no shared words.
- **What it solves:** "What's the return window?" matching a paragraph about "refund eligibility period."
- **If removed:** you lose all semantic matching and fall back to exact lexical overlap.

FAISS uses `IndexFlatIP` — an **exact, brute-force** inner-product index. Because vectors are normalized, inner product = cosine similarity. Exact (not approximate) is the right call at this scale: a single website is thousands of chunks, where brute force is microseconds and gives perfect recall. (At millions of vectors you'd switch to an approximate index — IVF or HNSW — trading a little recall for big speed; see [§12](#12-from-side-project-to-enterprise-scale-up-roadmap).)

### 5.3 BM25 (lexical search)

- **Purpose:** find chunks that share the *exact words* of the query, weighted by term rarity.
- **Input:** the tokenized query + the pre-tokenized chunk corpus.
- **Output:** the top `k_bm25` (25) chunks with BM25 scores (normalized to 0–1 by dividing by the max).
- **Why it exists:** embeddings *smooth over* exactly the tokens that often matter most — product codes, SKUs, error codes, version numbers, prices, proper nouns. A dense model maps `SKU-123` and `SKU-456` to nearly the same point; BM25 keeps them distinct.
- **What it solves:** precise term matching that vectors blur together.
- **If removed:** queries like *"What does error E504 mean?"* or *"Is SKU-123 in stock?"* would retrieve semantically-adjacent-but-wrong passages.

BM25 (Best Match 25) is the workhorse ranking function behind decades of search engines. It rewards query terms appearing in a chunk (term frequency), discounts terms that appear everywhere (inverse document frequency), and normalizes for chunk length. We use [`rank-bm25`](backend/app/infrastructure/vectorstore/hybrid_store.py)'s `BM25Okapi`.

### 5.4 Hybrid search & fusion

- **Purpose:** combine the semantic channel (FAISS) and the lexical channel (BM25) into one ranked list, so a chunk that's strong in either signal surfaces.
- **Input:** the two score dictionaries (vector scores, normalized BM25 scores).
- **Output:** a single fused, sorted candidate list (~30 chunks).
- **Why it exists:** vector-only misses exact terms; keyword-only misses paraphrases. Each covers the other's blind spot.
- **What it solves:** the precision/recall trade-off between dense and sparse retrieval (see [§6](#6-why-hybrid-retrieval) for worked examples).
- **If removed:** you'd pick one channel and inherit its specific failure mode on every query.

**Fusion method (stated precisely):** this project uses **weighted linear fusion**, not Reciprocal Rank Fusion:

```
fused_score = α · vector_score + (1 − α) · normalized_bm25_score      with α = 0.6
```

The 0.6 weight favors semantic similarity while still letting a strong exact-keyword match pull a chunk up. A chunk present in only one channel contributes 0 for the missing channel.

> **Honesty note for readers and reviewers:** a code comment in [`chat_service.py`](backend/app/application/services/chat_service.py) refers to this as "RRF fusion," but the implementation in [`hybrid_store.py`](backend/app/infrastructure/vectorstore/hybrid_store.py) is the weighted linear sum shown above. The comment is mislabeled; the math is what's documented here. (RRF — Reciprocal Rank Fusion — would instead combine `1/(k + rank)` across lists and is rank-based rather than score-based. It's a reasonable future swap because it sidesteps score-normalization entirely.)

### 5.5 Cross-encoder reranking

- **Purpose:** re-score the fused candidates with a far more accurate (and far more expensive) model that reads the query and the chunk *together*.
- **Input:** the query + each of the ~30 candidate chunks, as pairs.
- **Output:** the candidates re-scored and re-sorted; the top `top_k` returned.
- **Why it exists:** first-pass retrieval compares *pre-computed, independent* vectors — the query never "sees" the document. A cross-encoder (`BAAI/bge-reranker-base`) runs full attention over the concatenated `[query, chunk]` pair, so it can judge actual relevance, negation, and specificity.
- **What it solves:** the "embeddings are a lossy summary" problem. Two chunks with similar embeddings can have very different *actual* relevance; the cross-encoder tells them apart.
- **If removed:** the LLM gets noisier context — plausible-but-off passages slip in, and answer quality drops.

**Why not just cross-encode everything?** Because it's quadratic-feeling expensive: a cross-encoder forward pass per (query, chunk) pair. Running it over the whole corpus would be unacceptably slow. The pattern here — *cheap recall, then expensive precision on a small candidate set* — is the standard two-stage **retrieve-then-rerank** architecture used in production search. We cross-encode ~30 candidates, not thousands.

### 5.6 Relevance filtering (the grounding gate)

- **Purpose:** decide whether the best candidates are actually good enough to answer from.
- **Input:** the reranked candidates with their cross-encoder scores.
- **Output:** either a "strong" subset (scores above the floor) or *nothing*.
- **Why it exists:** this is the anti-hallucination tripwire. `bge-reranker` outputs logits; the floor is `−2.0`. If no chunk clears it, the service short-circuits and returns the guarded *"the provided website content does not contain information to answer this question"* — **without calling the LLM at all.**
- **What it solves:** confidently-wrong answers to questions the site simply doesn't address.
- **If removed:** the model would be handed weak, irrelevant context and would dutifully fabricate a plausible answer from it. This single threshold is what lets the system say "I don't know."

### 5.7 Grounded generation

The survivors become a numbered context block (`[1] (source: …) <text>`), assembled by [`build_user_prompt`](backend/app/application/services/prompts.py). The [system prompt](backend/app/application/services/prompts.py) is strict: answer only from context, cite `[n]`, quote figures verbatim, never invent URLs/products/prices, and emit the exact no-answer sentence if the context is insufficient. Temperature is `0.1` — we want faithful extraction, not creativity. The call goes through the failover router ([§8](#8-failure-modes-and-recovery)).

---

## 6. Why hybrid retrieval?

The single most important retrieval decision in this project. Here's the reasoning, with concrete examples.

### Vector search only

| Pros | Cons |
| --- | --- |
| Understands meaning, synonyms, paraphrase | Blurs exact identifiers (`SKU-123` ≈ `SKU-456`) |
| Robust to vocabulary mismatch | Can miss rare but critical keywords |
| Great for conceptual / "how do I…" questions | Struggles with codes, prices, version numbers, names |

### Keyword (BM25) search only

| Pros | Cons |
| --- | --- |
| Exact, interpretable term matching | No notion of synonyms or meaning |
| Excellent for codes, SKUs, error numbers, names | "Cost" won't match a page titled "Pricing" |
| No model, no embeddings, cheap | Brittle to phrasing differences |

### Hybrid retrieval (this project)

| Pros | Cons |
| --- | --- |
| Covers both semantic *and* exact-match queries | Two indexes to build and store |
| One channel rescues the other's blind spot | Fusion weight (α) needs tuning |
| Strong recall before the precise reranker | Slightly more compute per query |

### Worked examples — why one channel alone fails

| User asks | Vector-only | Keyword-only | Hybrid wins because |
| --- | --- | --- | --- |
| *"How much does it **cost**?"* | ✅ finds the **Pricing** page (synonym) | ❌ no literal "cost" on the page | vector supplies the synonym bridge |
| *"What does error **E504** mean?"* | ⚠️ drifts to generic "error handling" prose | ✅ exact-matches `E504` | BM25 nails the rare token |
| *"Is **SKU-123** available?"* | ❌ collapses `SKU-123`/`SKU-456` together | ✅ matches the exact SKU | BM25 distinguishes identifiers vectors blur |
| *"What's your **refund window**?"* | ✅ matches "return eligibility period" | ❌ different words entirely | vector handles paraphrase |
| *"**Pricing** vs **cost** of the Pro plan"* | ✅ semantic | ✅ literal "pricing" | both fire; fusion ranks the right chunk first |

**Why this project chose hybrid:** website content is a mix of prose (where meaning matters) and identifiers (where exact tokens matter) — pricing tables, product IDs, error codes, proper nouns sitting right next to descriptive paragraphs. Neither channel alone is acceptable for a general "ask my website" tool, so the system runs both and fuses, then lets the cross-encoder make the final precise cut.

---

## 7. Key engineering decisions (ADRs)

Lightweight Architecture Decision Records: what was chosen, why, and the trade-offs we accepted.

### Why FastAPI?

Async-native (crucial — every request touches network I/O: crawling, LLM calls, Redis), first-class Pydantic validation (the SSRF check lives *in the schema*), automatic OpenAPI docs, and Starlette's clean middleware model. **Trade-off:** less batteries-included than Django; we hand-rolled the middleware stack — which for this project is a feature, since it makes the request pipeline explicit and teachable.

### Why React (+ Vite + TypeScript)?

The UI is genuinely stateful — ingestion status polling, a streaming-feel typewriter answer, and a sources panel — which suits React's component model. Vite gives instant HMR; TypeScript catches API-contract drift between client and server at compile time. **Trade-off:** a SPA is heavier than server-rendered HTML for what is a small UI, but it keeps the chat interaction smooth.

### Why FAISS instead of Pinecone (or another managed vector DB)?

| Advantages | Disadvantages |
| --- | --- |
| Zero external service, zero per-query cost, zero network hop | Single-node; index lives on local disk |
| Exact search (`IndexFlatIP`) = perfect recall at this scale | No built-in replication, sharding, or metadata filtering |
| Microsecond lookups for thousands of vectors | You manage persistence and namespacing yourself |
| Trivial to run locally and in CI | Doesn't scale to billions of vectors without IVF/HNSW + ops work |

**Decision:** for a per-website knowledge base (thousands of chunks), a managed vector DB is operational overhead and cost we don't need. FAISS is faster, free, and exact. The `VectorStorePort` interface means swapping in Qdrant/pgvector/Pinecone later is an adapter change, not a rewrite.

### Why BM25 alongside vectors?

Because dense embeddings are demonstrably weak on exact identifiers (see [§6](#6-why-hybrid-retrieval)). BM25 is a 25-year-proven lexical ranker with no model to host. **Trade-off:** in this implementation the BM25 scorer is reconstructed from the persisted token lists on each query rather than kept as a warm in-memory object — simple and correct, but see the [performance note in §10](#10-performance-characteristics).

### Why BGE embeddings (`bge-small-en-v1.5`)?

Strong retrieval quality per parameter, only 384 dimensions (compact index, fast search), runs comfortably on CPU, and — critically — it's **asymmetric** with a query-instruction prefix tuned for exactly this retrieval task. **Trade-off:** English-centric and a fixed 512-token window; multilingual sites would want a multilingual BGE variant (a one-line config change).

### Why the BGE reranker (`bge-reranker-base`)?

A cross-encoder dramatically outperforms bi-encoder similarity for final ranking because the query attends to the document directly. `bge-reranker-base` pairs naturally with the BGE embedder and runs on CPU. **Trade-off:** it's the most expensive per-item step, which is *why* it only ever sees ~30 candidates, never the full corpus.

### Why SQLite (initially) instead of PostgreSQL?

| Advantages | Disadvantages |
| --- | --- |
| Zero setup — a file on disk; perfect for single-node + CI | Single-writer; concurrent writers serialize |
| Transactional, indexed, more than fast enough for job metadata | No network access for multiple app instances |
| No service to run, secure, or back up separately | Doesn't fit horizontal scaling |

**Decision:** ingestion job metadata is low-volume and single-node, so SQLite removes an entire moving part. Access is offloaded to worker threads ([`ingestion_repository.py`](backend/app/infrastructure/repositories/ingestion_repository.py)) so it never blocks the event loop. Postgres is the documented next step the moment you run more than one backend instance.

### Why Groq as the primary LLM?

Groq's LPU inference is extremely fast and exposes an OpenAI-compatible API, so latency on the user-facing chat path is low and integration is trivial. Model: `llama-3.3-70b-versatile`. **Trade-off:** it's an external dependency with its own availability — which is precisely why there's a fallback.

### Why Together AI as the fallback?

Same OpenAI-compatible shape, hosting an equivalent `Llama-3.3-70B` model, from a *different* provider — so a Groq outage doesn't take the system down. Provider diversity is the point. **Trade-off:** a second API key and a second account to manage; the fallback is optional and the system degrades gracefully without it.

---

## 8. Failure modes and recovery

Every external dependency can fail. The design assumes it will, and each failure has an explicit, bounded recovery path.

| Failure | Detection | Recovery |
| --- | --- | --- |
| **Website page unavailable / flaky** | aiohttp connection error or timeout | Retry with exponential backoff (`crawl_max_retries`); skip the page and record the reason; keep crawling |
| **Page is JS-rendered / bot-blocked (403/429/thin)** | status code, content thinness, SPA fingerprints | Fall back to headless Chromium (Playwright); if that fails too, skip with a logged reason |
| **Whole crawl yields zero pages** | empty page list | Ingestion marked `FAILED` with a *diagnostic* message (URLs visited + top skip reasons) |
| **Groq unavailable / errors** | HTTP error → retries exhausted | Fail over to Together AI automatically |
| **Groq failing repeatedly** | circuit breaker trips at 5 consecutive failures | Breaker opens for 45s and requests **skip Groq entirely**, going straight to fallback |
| **Both LLM providers down** | fallback also exhausts retries | `503 SERVICE_UNAVAILABLE` with a clean error envelope |
| **Redis unavailable** | connection error on get/set | Cache silently degrades to an in-process dict; the request still succeeds |
| **No relevant chunks found** | rerank floor (`−2.0`) filters everything | Guarded "not in the content" answer; **the LLM is never called** |
| **Empty/blank model output** | post-call check | Replaced with the guarded no-answer sentence |
| **Oversized request body** | `Content-Length` / streamed size check | `413 PAYLOAD_TOO_LARGE` before handler runs |
| **Client floods the API** | token-bucket per client IP | `429` with a `Retry-After` header |

### Provider failover (sequence)

```mermaid
sequenceDiagram
    participant CS as ChatService
    participant FR as FailoverRouter
    participant CB as CircuitBreaker
    participant G as Groq (primary)
    participant T as Together (fallback)

    CS->>FR: generate(system, user)
    FR->>CB: call(groq.generate_text)  [retry ×(max_retries+1)]
    alt breaker OPEN
        CB-->>FR: CircuitBreakerOpenError (Groq skipped)
    else breaker CLOSED / HALF-OPEN
        CB->>G: POST /chat/completions
        alt success
            G-->>CB: text
            CB->>CB: reset failures → CLOSED
            CB-->>FR: text
            FR-->>CS: (text, "groq")
        else failure
            G-->>CB: HTTP error
            CB->>CB: failures++ ; OPEN at threshold
        end
    end
    Note over FR,T: primary failed or skipped
    FR->>T: together.generate_text  [retry]
    alt success
        T-->>FR: text
        FR-->>CS: (text, "together")
    else failure
        FR-->>CS: 503 SERVICE_UNAVAILABLE
    end
```

### The circuit breaker (state machine)

A circuit breaker stops a service from hammering a dependency that is clearly down — it "fails fast" instead of making every user wait through a timeout, and it gives the dependency room to recover.

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Closed: success (reset count to 0)
    Closed --> Open: 5 consecutive failures
    Open --> HalfOpen: after 45s recovery window
    HalfOpen --> Closed: trial call succeeds
    HalfOpen --> Open: trial call fails
```

- **Closed** — normal. Calls go to Groq; consecutive failures are counted.
- **Open** — Groq is presumed down. For 45 seconds every call is rejected *instantly* with `CircuitBreakerOpenError`, and the failover router goes straight to Together. No user waits on a dead provider.
- **Half-open** — after the recovery window, exactly one trial call is allowed through. Success closes the breaker (full traffic resumes); failure re-opens it for another window.

Implemented in [`circuit_breaker.py`](backend/app/core/circuit_breaker.py); configured via `CIRCUIT_BREAKER_FAILURE_THRESHOLD` and `CIRCUIT_BREAKER_RECOVERY_SECONDS`.

---

## 9. Security deep dive

A service that fetches arbitrary user-supplied URLs is a juicy target. The threat model and defenses:

### SSRF (Server-Side Request Forgery) — the marquee risk

**The attack:** the user gives you a URL and your server fetches it. If unguarded, an attacker submits an *internal* URL and your server — which sits inside your trusted network — fetches it on their behalf and returns the content.

**Concrete attack examples this system blocks:**

| Malicious URL | What the attacker is after |
| --- | --- |
| `http://169.254.169.254/latest/meta-data/` | Cloud instance metadata → IAM credentials, tokens (the classic cloud-takeover vector) |
| `http://localhost:8000/` , `http://127.0.0.1/` | The service's own internal endpoints / loopback-only admin panels |
| `http://10.0.0.5/` , `http://192.168.1.1/` , `http://172.16.0.1/` | Internal RFC-1918 hosts: databases, dashboards, routers |
| `http://[::1]/` , `http://[fd00::1]/` | IPv6 loopback / unique-local equivalents |
| `file:///etc/passwd` , `gopher://…` | Non-HTTP scheme abuse |
| `http://user:pass@internal-host/` | Credential-stuffing / parser-confusion in the authority |

**The defense** ([`core/security.py`](backend/app/core/security.py)), applied in two places — at the API edge *and* on every link the crawler discovers:

- **Scheme allowlist** — only `http`/`https`. `file://`, `gopher://`, etc. are rejected by `normalize_url`.
- **No credentials in the authority** — `is_safe_crawl_url` rejects any URL containing `user:pass@`.
- **DNS resolution + IP classification** — `is_public_hostname` resolves the host and rejects it if it maps to private, loopback, link-local, multicast, reserved, or unspecified ranges. This catches `localhost`, `*.local`, raw private IPs, **and** public hostnames that *resolve* to internal IPs.
- **Production vs development** — in `production`, private/loopback targets are blocked outright; in `development` they're allowed so you can crawl `localhost` test servers. Controlled by `ENV`.
- **Defense in depth on redirects & discovered links** — the crawler re-validates *every* link it extracts and every redirect target through the same guard, so a public page can't redirect the crawler to `169.254.169.254`.

> **Note on DNS rebinding:** the guard validates at resolution time. A determined attacker controlling DNS could still attempt a time-of-check/time-of-use rebind. A hardened deployment would pin the resolved IP and connect to that pinned address — called out in [§11](#11-production-readiness-analysis) as a known gap.

### Same-domain enforcement

Crawling is bounded to the seed's **registered domain** (`_get_registered_domain` handles multi-level TLDs like `co.uk`). This prevents a crawl of `example.com` from wandering off to crawl the entire internet — both a security and a resource-exhaustion control.

### Request & payload limits

- **Body size cap** ([`BodySizeLimitMiddleware`](backend/app/core/middleware.py)) — checks `Content-Length` (`413` if over `MAX_REQUEST_BODY_BYTES`, default 1 MiB), then re-checks the *actual* streamed body size to defeat a lying header (`400` on a malformed `Content-Length`).
- **Crawl bounds** — `max_pages` and `max_depth` are validated by the schema *and* clamped server-side (`MAX_PAGES_PER_INGESTION`, `MAX_DEPTH_PER_INGESTION`), so a client can't request a 10,000-page crawl.
- **Input sanitization** — `sanitize_text_input` strips control characters and collapses whitespace on the chat question; the question length is bounded (1–4000).

### Rate limiting

A **token-bucket** limiter per client IP ([`rate_limiter.py`](backend/app/core/rate_limiter.py)): each IP gets `RATE_LIMIT_PER_MINUTE` tokens (default 120) refilled continuously; an empty bucket yields `429` + `Retry-After`. The client IP is taken from the first hop of `X-Forwarded-For` (for deployments behind a proxy) or the socket peer. Stale buckets are garbage-collected.

### API-key authentication (optional)

`X-API-Key` gate ([`APIKeyAuthMiddleware`](backend/app/core/middleware.py)), **off by default**, with health/docs/metrics paths exempt. Enable via `REQUIRE_API_KEY=true` + `API_KEYS=[...]` for non-public deployments.

### Security headers

Every response carries `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, and HSTS ([`SecurityHeadersMiddleware`](backend/app/core/middleware.py)).

### Idempotency-key abuse prevention

The idempotency layer ([`idempotency.py`](backend/app/core/idempotency.py)) replays the stored response when the *same* `Idempotency-Key` arrives with the *same* request fingerprint (`sha256(method + path + body)`). Reusing a key with a **different body** is rejected with `409 IDEMPOTENCY_KEY_REUSED` — preventing a replayed key from silently masking a different, possibly malicious, request. Only responses with status `< 500` are stored, so transient server errors aren't cached as "the answer."

### Middleware order (it's load-bearing)

The stack is assembled in [`main.py`](backend/app/main.py) so that cheap rejections happen before expensive work: body-size and auth and rate-limiting gate the request before it ever reaches a service, while the outermost error handler guarantees that *any* failure still returns the consistent `{error_code, message, request_id}` envelope rather than a stack trace.

---

## 10. Performance characteristics

Let **P** = pages crawled, **N** = total chunks, **C** = candidate pool size (~30), **d** = embedding dimension (384), **Q** = query token count.

| Stage | Complexity | Notes & bottlenecks |
| --- | --- | --- |
| **Crawl** | O(P), network-bound | The dominant *wall-clock* cost of ingestion. Bounded by `max_pages`/`max_depth`, concurrency-limited. Playwright fallback adds seconds per JS page. |
| **Embedding (ingest)** | O(N) model forward passes | The dominant *CPU* cost of ingestion. Batched (32) and run in a worker thread. Scales linearly with chunk count. |
| **FAISS lookup (query)** | O(N · d) per query | Exact brute force over normalized vectors. Microseconds for thousands of chunks; linear in N. Switch to IVF/HNSW (≈ O(log N)) only at very large N. |
| **BM25 lookup (query)** | O(N) scoring + O(N) build | `get_scores` is linear in corpus size. **Note:** the scorer is rebuilt from persisted tokens each query (see below). |
| **Fusion** | O(k) | Trivial — a weighted sum over ≤ ~50 candidate ids. |
| **Cross-encoder rerank** | O(C) forward passes | Highest cost *per item*, which is exactly why C ≈ 30, not N. Each pair is truncated to 512 tokens. |
| **LLM generation** | one network call | Latency depends on the provider and `max_tokens` (700). Cached responses skip it entirely. |

### Honest bottlenecks (where time actually goes)

1. **Per-query index I/O.** On each chat call, [`hybrid_store.py`](backend/app/infrastructure/vectorstore/hybrid_store.py) reads the FAISS `.index` and the metadata `.json` from disk and **reconstructs the BM25 scorer** from the persisted token lists. This keeps the design stateless and simple, but it means retrieval pays a deserialization cost per query instead of holding warm objects in memory. For a single-user / demo workload it's negligible; under load it's the first thing to cache in memory.
2. **Cross-encoder on CPU.** Reranking ~30 pairs is the heaviest compute in the chat path. A GPU or a smaller reranker would cut it.
3. **Crawl latency.** Playwright rendering is intentionally patient (network-idle waits, scroll-to-bottom) to capture lazy-loaded content, which trades speed for completeness.

### Memory

- **Resident models:** embedding model ~130 MB + cross-encoder reranker ~280 MB, loaded once and shared via the singleton container.
- **Per chunk:** 384 × 4 bytes = ~1.5 KB in the FAISS index, plus the raw text and token list in JSON.
- **In-memory state:** rate-limiter buckets, idempotency records, and the fallback cache all live in-process and are garbage-collected/capped — fine for one node, but **not shared across instances** (see scaling).

### Scaling concerns

The whole system is single-node by design. The state that prevents trivial horizontal scaling — in-memory rate limits, idempotency, fallback cache, on-disk FAISS, single-writer SQLite — is enumerated with its fix in [§11](#11-production-readiness-analysis) and [§12](#12-from-side-project-to-enterprise-scale-up-roadmap).

---

## 11. Production readiness analysis

An honest accounting. This is built to *production-quality standards* on a single node — it is not yet a horizontally-scaled multi-tenant service, and it's explicit about the gap.

### What's already here

| Capability | Status | Where |
| --- | --- | --- |
| Input validation | ✅ Pydantic schemas, edge SSRF check | [`schemas.py`](backend/app/domain/schemas.py) |
| SSRF protection | ✅ scheme/credential/IP-range guard, applied to every link | [`security.py`](backend/app/core/security.py) |
| Rate limiting | ✅ token bucket per IP, `Retry-After` | [`rate_limiter.py`](backend/app/core/rate_limiter.py) |
| Idempotency | ✅ replay + reuse-detection on writes | [`idempotency.py`](backend/app/core/idempotency.py) |
| Retry + backoff | ✅ crawl fetches and LLM calls | scraper, [`failover_router.py`](backend/app/infrastructure/llm/failover_router.py) |
| Circuit breaker | ✅ in front of the primary LLM | [`circuit_breaker.py`](backend/app/core/circuit_breaker.py) |
| Provider failover | ✅ Groq → Together, automatic | [`failover_router.py`](backend/app/infrastructure/llm/failover_router.py) |
| Caching | ✅ Redis with in-memory fallback | [`redis_cache.py`](backend/app/infrastructure/cache/redis_cache.py) |
| Structured logging | ✅ stage-by-stage, request-scoped | [`logging.py`](backend/app/core/logging.py) |
| Metrics | ✅ Prometheus counter + latency histogram | [`middleware.py`](backend/app/core/middleware.py) |
| Request tracing | ✅ `X-Request-ID` end to end | [`middleware.py`](backend/app/core/middleware.py) |
| Security headers | ✅ CSP, HSTS, frame/sniff protection | [`middleware.py`](backend/app/core/middleware.py) |
| Health/readiness | ✅ `/healthz`, `/readyz`, `/metrics` | [`health.py`](backend/app/api/routers/health.py) |
| Graceful degradation | ✅ works with no Redis, no fallback key | container, cache |
| Containerization | ✅ Docker Compose (redis + api + nginx) | [`docker-compose.yml`](docker-compose.yml) |

### What's still missing before true production scale

| Gap | Why it matters | Direction |
| --- | --- | --- |
| **Durable job queue** | Ingestion runs in-process; a restart loses in-flight jobs | Celery / RQ / Dramatiq + a broker |
| **Distributed workers** | One process does all crawling/embedding | Separate worker pool, scale independently |
| **Shared state** | Rate limit, idempotency, cache are per-process | Back them all with Redis |
| **Shared vector store** | FAISS files are local to one box | Qdrant / pgvector / Pinecone behind the existing port |
| **Concurrent-write DB** | SQLite is single-writer | PostgreSQL |
| **Authentication & multi-tenancy** | Only an optional shared API key today | Per-user accounts, tenant isolation, per-tenant namespaces |
| **Streaming responses** | Answers arrive whole, not token-by-token | SSE / WebSocket streaming from the provider |
| **Horizontal scaling** | Single node, in-memory singletons | Stateless app tier + externalized state + load balancer |
| **DNS-rebinding hardening** | Guard validates at resolve time | Pin resolved IP, connect to the pinned address |
| **Approximate vector index** | `IndexFlatIP` is exact brute force | IVF / HNSW at large corpus sizes |
| **Ingestion lifecycle** | No cancel/delete/re-index endpoints | Add lifecycle routes |

---

## 12. From side project to enterprise (scale-up roadmap)

The architecture is intentionally a straight line from "runs on my laptop" to "multi-tenant SaaS." Because every dependency sits behind a port, each step is an **adapter swap plus ops**, not a rewrite.

```
  Current (single node)
        │  metadata: SQLite → PostgreSQL
        ▼
   Postgres                  (concurrent writers, real connection pooling)
        │  shared state: in-memory → Redis
        ▼
   Redis-backed              (rate limit, idempotency, cache shared across instances)
        │  ingestion: asyncio task → durable queue
        ▼
   Celery / RQ workers       (jobs survive restarts; crawl/embed scale independently)
        │  vectors: local FAISS → networked vector DB
        ▼
   Qdrant / pgvector         (shared, replicated, metadata-filterable; per-tenant namespaces)
        │  packaging: containers → orchestration
        ▼
   Kubernetes                (stateless app tier, HPA, rolling deploys, health probes wired in)
        │  product: single key → accounts
        ▼
   Multi-Tenant SaaS         (auth, per-tenant isolation, quotas, billing, streaming UX)
```

Each transition maps to an existing seam:

| Step | Swap | Touches |
| --- | --- | --- |
| Postgres | new `IngestionRepository` impl | repository only |
| Redis everywhere | point `REDIS_URL`; move limiter/idempotency to Redis | config + two core modules |
| Celery | replace `IngestionTaskManager.submit` with an enqueue | one class |
| Qdrant/pgvector | new adapter implementing `VectorStorePort` | one adapter |
| Kubernetes | manifests; app is already stateless once state is externalized | infra/ops |
| Multi-tenant | auth middleware + namespace-per-tenant | middleware + namespacing |

---

## 13. API reference

All endpoints are under `/api/v1`. Full interactive docs at `/docs` (Swagger) and `/redoc` when the server is running.

### `POST /api/v1/ingestions`

Start a crawl-and-index job. Returns immediately (`202`); work runs in the background.

```json
// request
{ "url": "https://example.com", "max_pages": 8, "max_depth": 2 }

// response — 202 Accepted
{ "ingestion_id": "ing_1234567890abcdef", "status": "queued", "submitted_at": "2026-06-02T10:20:30Z" }
```

| Field | Rules |
| --- | --- |
| `url` | Non-empty `http`/`https`; normalized and SSRF-checked **in the validator** |
| `max_pages` | 1–100 in schema; clamped to `MAX_PAGES_PER_INGESTION` server-side |
| `max_depth` | 0–6 in schema; clamped to `MAX_DEPTH_PER_INGESTION` server-side |

Optional headers: `Idempotency-Key`, `X-API-Key` (if auth enabled).

### `GET /api/v1/ingestions/{ingestion_id}`

```json
{
  "ingestion_id": "ing_1234567890abcdef",
  "url": "https://example.com/",
  "status": "completed",
  "total_pages": 8,
  "total_chunks": 43,
  "created_at": "2026-06-02T10:20:30Z",
  "updated_at": "2026-06-02T10:21:41Z",
  "error_message": null
}
```

Statuses: `queued` → `running` → `completed` | `failed`.

### `GET /api/v1/ingestions?page=1&size=20`

Lists ingestion records, newest first. `page ≥ 1`, `size` ∈ 1–100.

### `POST /api/v1/chat`

Ask a grounded question against a **completed** ingestion.

```json
// request
{ "ingestion_id": "ing_1234567890abcdef", "question": "What does the site say about pricing?", "top_k": 5 }

// response
{
  "answer": "Pricing starts at $29/month for the Pro plan ... [1]",
  "provider": "groq",
  "latency_ms": 842,
  "sources": [
    { "chunk_id": "ing_1234567890abcdef:3", "source_url": "https://example.com/pricing", "score": 0.82, "excerpt": "..." }
  ]
}
```

| Field | Rules / behavior |
| --- | --- |
| `ingestion_id` | 8–128 chars; `404` if unknown |
| `question` | 1–4000 chars; sanitized (control chars stripped, whitespace collapsed) |
| `top_k` | 1–15 |
| (state) | `409 CONFLICT` if the ingestion is still indexing |
| (retrieval) | Guarded "not in the content" answer with `provider: "none"` when nothing clears the relevance floor |

### Operations

| Endpoint | Purpose |
| --- | --- |
| `GET /` | Service name + status |
| `GET /healthz` | Liveness |
| `GET /readyz` | Readiness |
| `GET /metrics` | Prometheus metrics |
| `GET /docs`, `GET /redoc` | Swagger UI, ReDoc |

### Error envelope

```json
{ "error_code": "REQUEST_VALIDATION_ERROR", "message": "Request validation failed", "request_id": "…" }
```

Codes: `REQUEST_VALIDATION_ERROR`, `VALIDATION_ERROR`, `NOT_FOUND`, `CONFLICT`, `SERVICE_UNAVAILABLE`, `DEPENDENCY_ERROR`, `CIRCUIT_OPEN`, `RATE_LIMIT_EXCEEDED`, `PAYLOAD_TOO_LARGE`, `INVALID_CONTENT_LENGTH`, `UNAUTHORIZED`, `IDEMPOTENCY_KEY_REUSED`, `INTERNAL_SERVER_ERROR`.

---

## 14. Configuration

[`backend/.env.example`](backend/.env.example) and [`frontend/.env.example`](frontend/.env.example) are the source of truth. The variables you'll most likely touch:

| Variable | Default | Notes |
| --- | --- | --- |
| `ENV` | `development` | `production` enforces the SSRF block on private/loopback targets |
| `GROQ_API_KEY` | _(empty)_ | Required for generation |
| `TOGETHER_API_KEY` | _(empty)_ | Optional fallback provider |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Primary model |
| `TOGETHER_MODEL` | `meta-llama/Llama-3.3-70B-Instruct-Turbo` | Fallback model |
| `MAX_PAGES_PER_INGESTION` | `50` | Server-side crawl cap |
| `MAX_DEPTH_PER_INGESTION` | `3` | Server-side crawl cap |
| `INGESTION_WORKER_CONCURRENCY` | `4` | Concurrent background ingestions |
| `EMBEDDINGS_MODEL_NAME` | `BAAI/bge-small-en-v1.5` | Embedding model (384-dim) |
| `RERANKER_MODEL_NAME` | `BAAI/bge-reranker-base` | Cross-encoder reranker |
| `CHUNK_SIZE` | `1000` | Target chunk size (chars) |
| `RATE_LIMIT_PER_MINUTE` | `120` | Token-bucket capacity per IP |
| `MAX_REQUEST_BODY_BYTES` | `1048576` | Body cap (1 MiB → `413`) |
| `IDEMPOTENCY_TTL_SECONDS` | `3600` | Idempotency record lifetime |
| `CACHE_TTL_SECONDS` | `600` | Chat-response cache lifetime |
| `REDIS_URL` | _(empty locally)_ | Enables Redis caching; degrades gracefully if unset/unreachable |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD` | `5` | Failures before the breaker opens |
| `CIRCUIT_BREAKER_RECOVERY_SECONDS` | `45` | How long the breaker stays open |
| `ENABLE_PLAYWRIGHT` | `true` | JS-rendering fallback toggle |
| `REQUIRE_API_KEY` / `API_KEYS` | `false` / `[]` | Optional `X-API-Key` gate |

> `CHUNK_OVERLAP` still exists in config for backward compatibility, but the current chunker overlaps by **sentences** (two trailing sentences), not by a fixed character count — the variable is unused by [`chunker.py`](backend/app/application/services/chunker.py).

Frontend: `VITE_API_BASE_URL`, `VITE_API_KEY`.

---

## 15. Installation and quick start

### Prerequisites

- Python 3.11+ · Node.js 18+ and npm
- A **Groq** API key (free, from console.groq.com). A **Together AI** key is optional and enables the fallback.
- Docker + Docker Compose (only for the containerized path).

### Backend

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1            # Windows
# source .venv/bin/activate           # macOS / Linux

pip install -r requirements-dev.txt
playwright install chromium
# playwright install-deps chromium    # Linux only
```

The first ingestion/chat downloads the embedding model (`bge-small-en-v1.5`, ~130 MB) and reranker (`bge-reranker-base`, ~280 MB) from Hugging Face — once, then cached.

### Configure & run

```powershell
cd backend
Copy-Item .env.example .env
# set GROQ_API_KEY (and TOGETHER_API_KEY if you have one)
# leave REDIS_URL blank for local non-Docker runs; keep ENV=development to crawl localhost

python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Using `python -m uvicorn` invokes the venv's interpreter and sidesteps the "uvicorn is not recognized" issue on Windows. API at http://localhost:8000, docs at http://localhost:8000/docs.

### Frontend

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

UI at http://localhost:5173. Submit a URL, wait for `completed`, then ask.

### Everything via Docker

```powershell
$env:GROQ_API_KEY="your_key"
$env:TOGETHER_API_KEY="your_key"
docker compose up --build
```

| Service | URL |
| --- | --- |
| Frontend | http://localhost:5173 |
| Backend API | http://localhost:8000 |
| Redis | localhost:6379 |

Nginx serves the built SPA and proxies `/api/` to the backend; `./backend/data` is mounted so indexes survive restarts; Playwright's Chromium is cached in a named volume.

### From the command line

```bash
# start an ingestion
curl -X POST http://localhost:8000/api/v1/ingestions \
  -H "Content-Type: application/json" \
  -d '{"url":"https://example.com","max_pages":5,"max_depth":1}'

# poll status
curl http://localhost:8000/api/v1/ingestions/ing_xxxxx

# ask, once completed
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"ingestion_id":"ing_xxxxx","question":"What is this site about?","top_k":5}'
```

---

## 16. Contributing and extension points

The architecture is built for extension. The general rule: **implement the relevant port in `infrastructure/`, then wire it in [`api/dependencies.py`](backend/app/api/dependencies.py).** No service code changes.

### Add a new embedding model

The simplest case — usually just config. `EMBEDDINGS_MODEL_NAME` accepts any sentence-transformers model. If your model isn't BGE-style, adjust the query-prefix logic in [`sentence_transformer_embedder.py`](backend/app/infrastructure/embeddings/sentence_transformer_embedder.py) (`_BGE_IDENTIFIERS`). For a non-sentence-transformers backend (e.g. an OpenAI embeddings API), write a new class implementing [`EmbeddingPort`](backend/app/application/interfaces/embedding.py) (`embed_texts`, `embed_query`) and swap it in the container.

### Add a new LLM provider

1. Create `infrastructure/llm/<name>_provider.py` with a `provider_name` attribute and an `async generate_text(*, system_prompt, user_prompt, temperature, max_tokens) -> str` method (model the OpenAI-compatible shape on [`groq_provider.py`](backend/app/infrastructure/llm/groq_provider.py)). Raise `RetryableDependencyError` on transient failures so retry/failover engage.
2. Pass it as `primary=` or `fallback=` into [`FailoverLLMRouter`](backend/app/infrastructure/llm/failover_router.py) in the container.

### Add a new vector database

Implement [`VectorStorePort`](backend/app/application/interfaces/vector_store.py) — `upsert(namespace, vectors, chunks)` and `search(namespace, query_vector, top_k, query_text, *, k_vector, k_bm25, alpha)` — in a new adapter (e.g. `qdrant_store.py`). Keep the `query_text` parameter so hybrid behavior is preserved (or document that your store does fusion internally). Construct it in the container in place of `HybridStore`. Nothing in `ChatService` or `IngestionService` changes.

### Add a new reranker

The reranker is a small surface. Mirror [`reranker.py`](backend/app/infrastructure/embeddings/reranker.py): an `async rerank(query, docs, top_k) -> list[dict]` that adds a `rerank_score` to each doc and returns them sorted. To use a hosted reranking API instead of a local cross-encoder, swap the `model.predict` call for an HTTP request. Tune `_RERANK_RELEVANCE_FLOOR` in [`chat_service.py`](backend/app/application/services/chat_service.py) to your model's score scale (the floor is calibrated to `bge-reranker` logits).

### General contribution flow

- Keep `domain/` dependency-free and services depending only on ports.
- Add unit tests under [`backend/tests/unit`](backend/tests/unit) for pure logic, integration tests under [`backend/tests/integration`](backend/tests/integration) for API behavior.
- Run `pytest` before opening a PR. Never commit real API keys.

---

## 17. Testing

```bash
cd backend
pytest
```

The suite covers the SSRF URL checks, idempotency request-body replay, the payload-size limit, asking against a missing ingestion, chunk generation, and the rate limiter. Unit tests live in [`tests/unit`](backend/tests/unit), integration tests in [`tests/integration`](backend/tests/integration).

---

## 18. Glossary (learn the concepts)

Short, practical definitions for the ideas this project is built on — read top to bottom and you've learned the shape of modern AI engineering.

- **RAG (Retrieval-Augmented Generation)** — instead of trusting an LLM's memory, you *retrieve* relevant text first and make the model answer from it. Separates knowledge (retrieval) from reasoning (generation), and is the main defense against hallucination.
- **Embedding** — a vector (here, 384 numbers) representing the *meaning* of text, such that similar meanings are geometrically close. Turns "search by meaning" into "find nearby points."
- **Vector database / FAISS** — a store optimized for "find the nearest vectors to this one." FAISS is Meta's high-performance similarity-search library; `IndexFlatIP` does exact cosine search.
- **BM25** — a classic, model-free lexical ranking function. Scores documents by query-term frequency, down-weights common words (IDF), and normalizes for length. Unbeatable for exact tokens like codes and IDs.
- **Hybrid retrieval** — running dense (vector) and sparse (BM25) search together and fusing the results, so semantic *and* exact-match queries both work.
- **Fusion** — combining two ranked lists into one. This project uses a weighted linear sum (`0.6·vector + 0.4·bm25`); an alternative is Reciprocal Rank Fusion (rank-based).
- **Cross-encoder / reranker** — a model that reads the query and a candidate together (full attention across both) to judge relevance precisely. Too slow for the whole corpus, so it's applied to a small candidate set — the "retrieve cheap, rerank precise" pattern.
- **Grounding** — constraining the model to answer only from supplied context, with citations, and to say "not found" otherwise.
- **Chunking** — splitting documents into passages small enough to retrieve precisely and fit in a prompt, with overlap so answers aren't severed at boundaries.
- **Circuit breaker** — a resilience pattern that "trips" after repeated failures and fails fast (skipping the dead dependency) until a recovery window passes, instead of making every request wait on a timeout.
- **Rate limiting (token bucket)** — each client gets a bucket of tokens refilled over time; each request spends one; an empty bucket is throttled. Smooths bursts and protects the service.
- **Idempotency** — making a repeated request safe: the same idempotency key replays the original response instead of doing the work twice (and rejects key reuse with a different payload).
- **SSRF (Server-Side Request Forgery)** — tricking a server into fetching internal URLs on the attacker's behalf. Defended here by scheme allowlisting and rejecting private/loopback IPs after DNS resolution.
- **Ports & adapters (hexagonal architecture)** — business logic depends on interfaces (ports); concrete tools (adapters) plug in at the edges. Makes the LLM, vector store, and cache swappable without touching core logic.

---

## Author

**Abhilash Maguluri**

A note on secrets: never commit real API keys. Keep them in your local `.env` (gitignored) or a secret manager, and rotate anything that ever landed in git history.
