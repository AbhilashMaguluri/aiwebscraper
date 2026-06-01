export type IngestionStatus = "queued" | "running" | "completed" | "failed";

export interface IngestionRequest {
  url: string;
  max_pages: number;
  max_depth: number;
}

export interface IngestionAcceptedResponse {
  ingestion_id: string;
  status: IngestionStatus;
  submitted_at: string;
}

export interface IngestionStatusResponse {
  ingestion_id: string;
  url: string;
  status: IngestionStatus;
  total_pages: number;
  total_chunks: number;
  created_at: string;
  updated_at: string;
  error_message?: string | null;
}

export interface SourceSnippet {
  chunk_id: string;
  source_url: string;
  score: number;
  excerpt: string;
}

export interface ChatRequest {
  ingestion_id: string;
  question: string;
  top_k: number;
}

export interface ChatResponse {
  answer: string;
  provider: string;
  latency_ms: number;
  sources: SourceSnippet[];
}

export interface ApiErrorPayload {
  error_code?: string;
  message?: string;
  error_message?: string;
  details?: unknown;
  detail?: unknown;
  request_id?: string;
}

export class ApiClientError extends Error {
  status: number;
  errorCode?: string;
  requestId?: string;
  details?: unknown;
  backendPayload?: unknown;

  constructor(
    message: string,
    status: number,
    errorCode?: string,
    requestId?: string,
    details?: unknown,
    backendPayload?: unknown,
  ) {
    super(message);
    this.status = status;
    this.errorCode = errorCode;
    this.requestId = requestId;
    this.details = details;
    this.backendPayload = backendPayload;
  }
}
