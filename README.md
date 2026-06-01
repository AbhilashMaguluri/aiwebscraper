# AI Website Knowledge Chatbot

Production-ready website-to-RAG pipeline built with FastAPI, React, FAISS, SentenceTransformers, Playwright, Groq, and Together AI.

This project crawls a website, extracts meaningful text, chunks it, embeds it locally, stores vectors on disk, and answers grounded questions against that indexed content. It is designed as a small but serious full-stack system with background ingestion, retrieval, provider failover, rate limiting, idempotency, caching, and observable API behavior.

## What This Project Does

Given a website URL, the system:

1. Validates and normalizes the URL.
2. Blocks unsafe crawl targets in production to reduce SSRF risk.
3. Crawls same-domain pages asynchronously up to configured page and depth limits.
4. Extracts structured text from headings, paragraphs, lists, Q/A blocks, and blockquotes.
5. Chunks text into overlap-aware semantic segments.
6. Embeds chunks with `sentence-transformers/all-MiniLM-L6-v2`.
7. Persists embeddings in FAISS and metadata in SQLite.
8. Accepts natural-language questions for a completed ingestion.
9. Retrieves relevant chunks, reranks them, and sends grounded context to the LLM.
10. Uses Groq first and automatically falls back to Together AI if needed.

## Core Features

- Async website ingestion with background task execution
- Tiered scraping with aiohttp fast path and Playwright fallback for JS-rendered pages
- Same-domain crawling with depth and page controls
- Structured content extraction instead of raw HTML dumping
- Local embedding generation using SentenceTransformers
- FAISS vector storage persisted to disk
- SQLite ingestion metadata tracking
- Retrieval-augmented question answering with source snippets
- Query reranking using vector score plus lexical overlap
- Response caching with optional Redis backend
- LLM failover router with retry logic and circuit breaker protection
- Token-bucket rate limiting
- Idempotency support for POST requests
- API key middleware for protected deployments
- Payload size enforcement
- Structured error envelopes with request IDs
- Prometheus metrics and JSON logging
- React chat UI with ingestion polling and source display

## Tech Stack

### Backend

- FastAPI
- Pydantic / pydantic-settings
- aiohttp
- BeautifulSoup4
- Playwright / Chromium for JavaScript rendering fallback
- SentenceTransformers
- FAISS CPU
- SQLite
- Redis (optional cache backend)
- Prometheus client

### Frontend

- React 18
- TypeScript
- Vite
- Tailwind CSS

### Infrastructure

- Docker / Docker Compose
- Nginx for frontend container serving and API proxying

## End-to-End Flow

### Ingestion flow

1. Frontend sends `POST /api/v1/ingestions`.
2. Backend validates the payload with Pydantic.
3. URL is normalized and checked against SSRF rules.
4. An ingestion record is created in SQLite with status `queued`.
5. Background task manager schedules processing with semaphore-based concurrency control.
6. Scraper crawls same-host pages and extracts structured text.
7. Ingestion service builds chunks with overlap and long-segment splitting.
8. Embedder converts chunks into vectors.
9. FAISS store writes the namespace index and JSON metadata to disk.
10. SQLite record is updated to `completed` or `failed`.

### Chat flow

1. Frontend sends `POST /api/v1/chat`.
2. Backend checks ingestion existence and completion state.
3. Query is sanitized and embedded.
4. Vector store retrieves candidate chunks.
5. Chat service reranks candidates using lexical overlap plus vector score.
6. Retrieved chunks are assembled into a strict grounded prompt.
7. LLM router tries Groq first, then Together AI on failure.
8. Answer is returned with provider name, latency, and supporting sources.

## Architecture

The backend follows a layered architecture:

- `api`: FastAPI routers, DI container wiring, request entrypoints
- `application`: service layer and abstract interfaces
- `domain`: entities and request/response schemas
- `infrastructure`: adapters for scraping, embeddings, vector store, LLMs, cache, repository
- `core`: config, middleware, security helpers, errors, rate limiter, circuit breaker, logging

This separation keeps business logic inside services while external details stay behind adapters.

## API Reference

Base prefix: `/api/v1`

### `POST /api/v1/ingestions`

Creates a new ingestion job.

Request body:

```json
{
  "url": "https://example.com",
  "max_pages": 8,
  "max_depth": 2
}
```

Success response: `202 Accepted`

```json
{
  "ingestion_id": "ing_1234567890abcdef",
  "status": "queued",
  "submitted_at": "2026-04-26T10:20:30.000000+00:00"
}
```

Validation rules:

- `url` must be a non-empty HTTP or HTTPS URL
- `max_pages` schema range: `1..100`
- `max_depth` schema range: `0..6`

Important runtime note:

- even if the request sends larger values, processing is capped by settings:
  - `MAX_PAGES_PER_INGESTION` default: `50`
  - `MAX_DEPTH_PER_INGESTION` default: `3`

Headers:

- optional `Idempotency-Key`
- optional `X-API-Key` if backend auth is enabled

### `GET /api/v1/ingestions/{ingestion_id}`

Returns current ingestion status.

Response:

```json
{
  "ingestion_id": "ing_1234567890abcdef",
  "url": "https://example.com/",
  "status": "completed",
  "total_pages": 8,
  "total_chunks": 43,
  "created_at": "2026-04-26T10:20:30.000000+00:00",
  "updated_at": "2026-04-26T10:21:41.000000+00:00",
  "error_message": null
}
```

Statuses:

- `queued`
- `running`
- `completed`
- `failed`

### `GET /api/v1/ingestions?page=1&size=20`

Lists paginated ingestion records ordered by newest first.

Response:

```json
{
  "page": 1,
  "size": 20,
  "total": 5,
  "items": []
}
```

Query params:

- `page >= 1`
- `size` range: `1..100`

### `POST /api/v1/chat`

Asks a grounded question against an existing completed ingestion.

Request body:

```json
{
  "ingestion_id": "ing_1234567890abcdef",
  "question": "What does this website say about pricing?",
  "top_k": 5
}
```

Success response:

```json
{
  "answer": "Pricing is described on the site ... [1]",
  "provider": "groq",
  "latency_ms": 842,
  "sources": [
    {
      "chunk_id": "ing_1234567890abcdef:3",
      "source_url": "https://example.com/pricing",
      "score": 0.82,
      "excerpt": "..."
    }
  ]
}
```

Validation rules:

- `ingestion_id` length: `8..128`
- `question` length: `1..4000`
- `top_k` range: `1..15`

Behavior notes:

- question input is sanitized for control characters and whitespace
- if no ingestion exists: `404`
- if ingestion is still indexing: `409`
- if no useful hits are found: retrieval returns a fallback answer instead of hallucinating

### Health and Ops Endpoints

- `GET /` -> service name and online status
- `GET /healthz` -> liveness signal
- `GET /readyz` -> readiness signal
- `GET /metrics` -> Prometheus metrics
- `GET /docs` -> Swagger UI
- `GET /redoc` -> ReDoc

## Error Model

The API returns structured error payloads like:

```json
{
  "error_code": "REQUEST_VALIDATION_ERROR",
  "message": "Request validation failed",
  "details": [],
  "request_id": "..."
}
```

Common error codes in this project:

- `REQUEST_VALIDATION_ERROR`
- `VALIDATION_ERROR`
- `NOT_FOUND`
- `CONFLICT`
- `SERVICE_UNAVAILABLE`
- `DEPENDENCY_ERROR`
- `CIRCUIT_OPEN`
- `RATE_LIMIT_EXCEEDED`
- `PAYLOAD_TOO_LARGE`
- `INVALID_CONTENT_LENGTH`
- `UNAUTHORIZED`
- `INTERNAL_SERVER_ERROR`
- `IDEMPOTENCY_KEY_REUSED`

## Security and Resilience Features

### SSRF protection

- only `http` and `https` URLs are allowed
- credentials in crawl URLs are rejected
- private IPs and localhost are blocked in production
- development mode allows private targets for local testing
- same-domain crawl filtering prevents cross-site link expansion

### Middleware protections

- request body size cap with `413` on oversized payloads
- API key auth via `X-API-Key` when enabled
- token-bucket rate limiting by client IP
- idempotent replay for `POST`, `PUT`, `PATCH` on configured routes
- request ID injection via `X-Request-ID`
- security headers:
  - `X-Content-Type-Options`
  - `X-Frame-Options`
  - `Referrer-Policy`
  - `Content-Security-Policy`
  - `Strict-Transport-Security`

### LLM resilience

- primary provider: Groq
- fallback provider: Together AI
- exponential retry logic
- circuit breaker protects the primary provider after repeated failures

## Retrieval and Chunking Details

### Crawl extraction behavior

The scraper uses a tiered strategy:

- aiohttp fetches every page first as the fast path
- Playwright renders the page only when the aiohttp result is blocked, empty, thin, or has SPA/JS framework indicators
- XML sitemaps are parsed for `<loc>` URLs and used as crawl candidates
- RSS and Atom feeds are parsed for title, description, summary, and content fields
- binary and unsupported non-HTML/non-XML responses are skipped

Supported site types include static HTML, PHP, JSP, ASP/ASPX, server-rendered apps, React SPA, Vue SPA, Angular, Next.js, Nuxt.js, XML, RSS, and Atom.

The scraper removes noisy content such as:

- `script`, `style`, `noscript`, `iframe`, `svg`, `canvas`
- common layout noise like headers, footers, nav, sidebars, cookie banners, ads, newsletters

It prefers main content roots such as:

- `main`
- `article`
- `[role='main']`
- `#content`
- `.content`
- `.main-content`

It also turns page structure into semantically useful text:

- headings become markdown-style headings
- `dt` / `dd` pairs become `Q:` / `A:`
- short question-like lines can be tagged as `Q:`
- list items become `- ...`
- blockquotes become `Quote: ...`

### Chunking behavior

- raw page text is capped at `500000` characters before processing
- control characters are removed
- title is prepended when useful
- sentence boundaries are split with regex heuristics
- long segments are split safely if they exceed chunk size
- overlap is preserved using trailing words from the previous chunk
- duplicate consecutive chunks are removed

Default chunk settings:

- `CHUNK_SIZE=1000`
- `CHUNK_OVERLAP=150`

### Retrieval behavior

- vector similarity search uses FAISS `IndexFlatIP`
- vectors are normalized for inner-product similarity
- retrieval top-k can be increased internally based on query complexity
- reranking combines vector score and lexical overlap
- minimum useful hits are preserved before aggressive filtering

## Caching and Persistence

### Persistent data

- SQLite metadata DB: `backend/data/metadata.db`
- FAISS index files: `backend/data/vector_store/*.index`
- chunk metadata files: `backend/data/vector_store/*.json`

### Cache behavior

- chat responses are cached by a SHA-256 digest of ingestion ID, top-k, and normalized question
- default cache TTL: `600` seconds
- cache adapter supports Redis when `REDIS_URL` is configured
- when Redis is unavailable, the cache layer degrades gracefully through the optional cache adapter

## Frontend Behavior

The React app provides:

- URL submission form
- ingestion status card
- polling every 3 seconds while ingestion is queued or running
- chat composer with `top_k` control
- inline display of provider, latency, and sources
- surfaced backend error details including request IDs
- animated answer typing effect for completed chat responses

Default UI behavior:

- chat is disabled until ingestion reaches `completed`
- submitting ingestion generates a client-side idempotency key
- asking a question also generates a client-side idempotency key

## Environment Variables

Use `backend/.env.example` and `frontend/.env.example` as the source of truth.

### Backend

Application:

- `APP_NAME`
- `ENV` = `development | staging | production`
- `HOST`
- `PORT`
- `API_PREFIX`
- `LOG_LEVEL`
- `ALLOWED_ORIGINS`

Auth / traffic control:

- `REQUIRE_API_KEY`
- `API_KEYS`
- `RATE_LIMIT_PER_MINUTE`
- `MAX_REQUEST_BODY_BYTES`
- `IDEMPOTENCY_TTL_SECONDS`

Ingestion / crawl:

- `MAX_PAGES_PER_INGESTION`
- `MAX_DEPTH_PER_INGESTION`
- `INGESTION_WORKER_CONCURRENCY`
- `CRAWL_TIMEOUT_SECONDS`
- `CRAWL_MAX_CONCURRENCY`
- `CRAWL_USER_AGENT`
- `CRAWL_MAX_RETRIES`
- `ENABLE_PLAYWRIGHT`
- `PLAYWRIGHT_TIMEOUT_MS`
- `PLAYWRIGHT_WAIT_AFTER_LOAD_MS`
- `JS_CONTENT_THRESHOLD`
- `SKIP_BINARY_CONTENT_TYPES`
- `PLAYWRIGHT_HEADLESS`

Embeddings / vector store:

- `CHUNK_SIZE`
- `CHUNK_OVERLAP`
- `EMBEDDINGS_MODEL_NAME`
- `EMBEDDING_BATCH_SIZE`
- `VECTOR_STORE_PATH`
- `METADATA_DB_PATH`

LLM providers:

- `GROQ_API_KEY`
- `GROQ_MODEL`
- `TOGETHER_API_KEY`
- `TOGETHER_MODEL`
- `LLM_TIMEOUT_SECONDS`
- `LLM_MAX_RETRIES`
- `LLM_TEMPERATURE`
- `LLM_MAX_TOKENS`

Reliability / cache:

- `CIRCUIT_BREAKER_FAILURE_THRESHOLD`
- `CIRCUIT_BREAKER_RECOVERY_SECONDS`
- `CACHE_TTL_SECONDS`
- `REDIS_URL`

### Frontend

- `VITE_API_BASE_URL`
- `VITE_API_KEY`

## Local Development Setup

### Backend

```bash
cd backend
python -m venv .venv
```

Windows PowerShell:

```bash
.venv\Scripts\Activate.ps1
```

macOS / Linux:

```bash
source .venv/bin/activate
```

Install dependencies and start server:

```bash
pip install -r requirements-dev.txt
playwright install chromium
playwright install-deps chromium
copy .env.example .env
uvicorn app.main:app --reload
```

`playwright install-deps chromium` is needed on Linux. On Windows/macOS, installing Chromium is usually enough.

Backend runs by default at `http://localhost:8000`.

### Frontend

```bash
cd frontend
npm install
copy .env.example .env
npm run dev
```

Frontend runs by default at `http://localhost:5173`.

## Docker Setup

Run everything:

```bash
docker compose up --build
```

Services:

- frontend: `http://localhost:5173`
- backend API: `http://localhost:8000`
- redis: `localhost:6379`

Docker notes:

- frontend is built with Vite, then served by Nginx
- Nginx proxies `/api/` to the backend container
- backend persists `./backend/data` from the host into the container
- backend installs Playwright Chromium at `/root/.cache/ms-playwright`
- `playwright_cache` can cache browser binaries between container rebuilds

## Testing

Backend tests are already organized into:

- `backend/tests/unit`
- `backend/tests/integration`

Run:

```bash
cd backend
pytest
```

Current tests cover:

- SSRF-related URL safety behavior
- request body replay with idempotency middleware
- payload-too-large protection
- chat behavior for missing ingestions
- chunk generation behavior
- token-bucket rate limiting

## Repository Structure

```text
webscraoer/
|-- README.md
|-- docker-compose.yml
|-- backend/
|   |-- .env.example
|   |-- Dockerfile
|   |-- requirements.txt
|   |-- requirements-dev.txt
|   |-- pytest.ini
|   |-- app/
|   |   |-- main.py
|   |   |-- api/
|   |   |   |-- dependencies.py
|   |   |   `-- routers/
|   |   |       |-- chat.py
|   |   |       |-- health.py
|   |   |       `-- ingestion.py
|   |   |-- application/
|   |   |   |-- interfaces/
|   |   |   |   |-- cache.py
|   |   |   |   |-- embedding.py
|   |   |   |   |-- llm.py
|   |   |   |   |-- scraper.py
|   |   |   |   `-- vector_store.py
|   |   |   `-- services/
|   |   |       |-- chat_service.py
|   |   |       |-- ingestion_service.py
|   |   |       `-- task_manager.py
|   |   |-- core/
|   |   |   |-- circuit_breaker.py
|   |   |   |-- config.py
|   |   |   |-- errors.py
|   |   |   |-- idempotency.py
|   |   |   |-- logging.py
|   |   |   |-- middleware.py
|   |   |   |-- rate_limiter.py
|   |   |   `-- security.py
|   |   |-- domain/
|   |   |   |-- entities.py
|   |   |   `-- schemas.py
|   |   `-- infrastructure/
|   |       |-- cache/redis_cache.py
|   |       |-- embeddings/sentence_transformer_embedder.py
|   |       |-- llm/
|   |       |   |-- failover_router.py
|   |       |   |-- groq_provider.py
|   |       |   `-- together_provider.py
|   |       |-- repositories/ingestion_repository.py
|   |       |-- scraping/website_scraper.py
|   |       `-- vectorstore/faiss_store.py
|   |-- data/
|   |   |-- metadata.db
|   |   `-- vector_store/
|   `-- tests/
|       |-- integration/test_api_validation.py
|       `-- unit/
|           |-- test_ingestion_chunking.py
|           |-- test_rate_limiter.py
|           `-- test_security.py
`-- frontend/
    |-- .env.example
    |-- Dockerfile
    |-- nginx.conf
    |-- package.json
    |-- vite.config.ts
    |-- tailwind.config.ts
    `-- src/
        |-- App.tsx
        |-- main.tsx
        |-- index.css
        |-- api/client.ts
        |-- components/
        |   |-- MessageBubble.tsx
        |   `-- QuestionComposer.tsx
        `-- types/index.ts
```

## Important Edge Cases and Behavioral Notes

### Validation and limits

- schema allows `max_pages` up to `100`, but processing is capped by settings at `50` by default
- schema allows `max_depth` up to `6`, but processing is capped by settings at `3` by default
- huge request bodies are rejected before hitting application logic
- malformed `Content-Length` returns `400`

### Crawl edge cases

- pages returning unsupported non-HTML/non-XML content are skipped
- PDF, image, video, audio, zip, and octet-stream responses are skipped
- unreachable or failing pages are skipped after retries
- external-domain links are ignored
- JS-heavy pages are rendered with Playwright when the aiohttp response is thin or contains JS framework indicators
- private or localhost targets are blocked in production

### Ingestion edge cases

- if no crawlable pages are found, ingestion is marked `failed`
- if pages are crawled but text is not usable, ingestion is marked `failed`
- unexpected processing exceptions become a generic ingestion failure
- repeated submission of the same request with the same idempotency key replays the original result

### Chat edge cases

- asking before ingestion exists returns `404`
- asking while ingestion is still running returns `409`
- empty or whitespace-only questions are rejected
- no-hit retrieval returns a guarded fallback answer
- if the LLM returns text without citations, the service appends source references automatically
- if all LLM providers fail, the API returns `503`

### Operational edge cases

- `healthz` and `readyz` are simple status endpoints; they do not deeply verify downstream dependencies
- FAISS files are per-ingestion namespace and stored locally, so horizontal scale needs shared storage or a managed vector DB
- SQLite works for single-node or light workloads, but should be replaced for heavier concurrent production usage

## Known Limitations

- no authentication, tenancy, or user accounts beyond optional API key middleware
- no streaming token responses
- no ingestion cancellation endpoint
- no deletion endpoint for ingestion data
- no distributed job queue yet; ingestion runs in-process

## Production Upgrade Path

If you want to evolve this into a higher-scale deployment, the most natural next steps are:

- move ingestion tasks to Celery, RQ, Dramatiq, or another queue
- replace SQLite with PostgreSQL
- replace local FAISS files with Qdrant, pgvector, Pinecone, or Weaviate
- move rate limiting and idempotency state to Redis-backed shared infrastructure
- move browser rendering to a dedicated browser pool service for high crawl volume
- add auth, tenancy, and per-user storage isolation
- add streaming responses with SSE or WebSockets

## Security Note

Do not commit real provider keys into `.env` files. Use `.env.example` as the template, keep actual secrets local or in a secret manager, and rotate any credential that was ever committed to source control.
