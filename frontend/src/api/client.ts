import type {
  ChatRequest,
  ChatResponse,
  IngestionAcceptedResponse,
  IngestionRequest,
  IngestionStatusResponse,
  ApiErrorPayload,
} from "../types";
import { ApiClientError } from "../types";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000/api/v1";
const API_KEY = import.meta.env.VITE_API_KEY ?? "";

type RequestOptions = Omit<RequestInit, "body"> & {
  body?: unknown;
  idempotencyKey?: string;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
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

function extractStringField(payload: unknown, field: "error_code" | "request_id"): string | undefined {
  if (!isRecord(payload)) {
    return undefined;
  }
  const value = payload[field];
  return typeof value === "string" && value.trim().length > 0 ? value : undefined;
}

function extractErrorDetails(payload: unknown): unknown {
  if (!isRecord(payload)) {
    return undefined;
  }
  if (payload.details !== undefined) {
    return payload.details;
  }
  if (payload.detail !== undefined) {
    return payload.detail;
  }
  return undefined;
}

function extractErrorMessage(payload: unknown): string {
  if (!isRecord(payload)) {
    return "API request failed";
  }

  if (typeof payload.message === "string" && payload.message.trim().length > 0) {
    return payload.message;
  }
  if (typeof payload.error_message === "string" && payload.error_message.trim().length > 0) {
    return payload.error_message;
  }
  if (typeof payload.detail === "string" && payload.detail.trim().length > 0) {
    return payload.detail;
  }

  const details = extractErrorDetails(payload);
  if (details !== undefined) {
    const detailsText = detailsToText(details);
    if (detailsText) {
      return `API request failed: ${detailsText}`;
    }
  }

  return "API request failed";
}

async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = (options.method ?? "GET").toUpperCase();
  const url = `${API_BASE_URL}${path}`;
  const payload = options.body;

  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  headers.set("Content-Type", "application/json");

  if (API_KEY) {
    headers.set("X-API-Key", API_KEY);
  }
  if (options.idempotencyKey) {
    headers.set("Idempotency-Key", options.idempotencyKey);
  }

  console.info("[API] Request", {
    method,
    url,
    payload,
    idempotencyKey: options.idempotencyKey ?? null,
  });

  let response: Response;
  try {
    response = await fetch(url, {
      ...options,
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
  } catch (networkError) {
    console.error("[API] Network error", {
      method,
      url,
      payload,
      error: networkError,
    });

    throw new ApiClientError(
      networkError instanceof Error && networkError.message
        ? networkError.message
        : "Unable to reach API server",
      0,
      undefined,
      undefined,
      undefined,
      networkError,
    );
  }

  let data: unknown;
  try {
    data = await response.json();
  } catch (parseError) {
    console.error("[API] Failed to parse JSON response", {
      method,
      url,
      status: response.status,
      ok: response.ok,
      error: parseError,
    });

    throw new ApiClientError(
      "API returned a non-JSON response",
      response.status,
      undefined,
      response.headers.get("X-Request-ID") ?? undefined,
      undefined,
      parseError,
    );
  }

  console.info("[API] Response", {
    method,
    url,
    status: response.status,
    ok: response.ok,
    data,
  });

  if (!response.ok) {
    const errorPayload = data as ApiErrorPayload;
    const details = extractErrorDetails(errorPayload);
    const detailsText = detailsToText(details);
    const message = extractErrorMessage(errorPayload);

    console.error("Backend Error:", data);

    throw new ApiClientError(
      detailsText ? `${message} | details: ${detailsText}` : message,
      response.status,
      extractStringField(errorPayload, "error_code"),
      extractStringField(errorPayload, "request_id"),
      details,
      data,
    );
  }

  return data as T;
}

export async function submitIngestion(
  payload: IngestionRequest,
  idempotencyKey: string,
): Promise<IngestionAcceptedResponse> {
  return apiRequest<IngestionAcceptedResponse>("/ingestions", {
    method: "POST",
    body: payload,
    idempotencyKey,
  });
}

export async function getIngestionStatus(ingestionId: string): Promise<IngestionStatusResponse> {
  return apiRequest<IngestionStatusResponse>(`/ingestions/${ingestionId}`, {
    method: "GET",
  });
}

export async function askChat(payload: ChatRequest, idempotencyKey: string): Promise<ChatResponse> {
  return apiRequest<ChatResponse>("/chat", {
    method: "POST",
    body: payload,
    idempotencyKey,
  });
}
