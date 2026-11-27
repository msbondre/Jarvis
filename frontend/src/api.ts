// Single API client used by every UI (browser + desktop shell).
import { sseEvents } from "./sse";

export interface Health {
  status: "ok" | "degraded" | "error";
  app: string;
  version: string;
  uptime_seconds: number;
  system: { platform: string; python: string };
  database: { ok: boolean; path: string; schema_version?: number; error?: string };
  ollama: {
    ok: boolean;
    url: string;
    models: string[];
    model?: string;
    model_available?: boolean;
    error?: string;
  };
}

export interface SttStatus {
  installed: boolean;
  model: string;
  model_downloaded: boolean;
  loaded: boolean;
  device: string;
  compute_type: string;
  language: string;
}

export interface TtsStatus {
  enabled: boolean;
  installed: boolean;
  voice: string;
  voice_downloaded: boolean;
  voices: string[];
  speed: number;
  loaded: boolean;
  sample_rate: number | null;
  max_chars: number;
}

export interface WakeModelInfo {
  id: string;
  phrase: string;
  downloaded: boolean;
}

export interface WakeStatus {
  enabled: boolean;
  model: string;
  phrase: string;
  models: WakeModelInfo[];
  model_downloaded: boolean;
  loaded: boolean;
  in_use: boolean;
  threshold: number;
  cooldown_seconds: number;
  ack: "chime" | "voice" | "none";
  barge_in: boolean;
  listen_timeout_seconds: number;
  silence_seconds: number;
  max_command_seconds: number;
}

export interface Transcription {
  text: string;
  no_speech: boolean;
  language: string | null;
  language_probability: number | null;
  duration_seconds: number;
  processing_ms: number;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

/** An error response from the backend: {"error": {"code", "message"}} (or FastAPI's 422 detail). */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

export async function failure(res: Response): Promise<ApiError> {
  try {
    const body = await res.json();
    if (body?.error?.message) return new ApiError(res.status, body.error.code, body.error.message);
    if (Array.isArray(body?.detail)) {
      return new ApiError(res.status, "invalid_request", body.detail.map((d: { msg: string }) => d.msg).join("; "));
    }
  } catch {
    /* not JSON */
  }
  return new ApiError(res.status, "http_error", `Request failed (HTTP ${res.status}).`);
}

const unreachable = () => new ApiError(0, "network_error", "Cannot reach the JARVIS backend. Is it running?");

/** True when an error came from an AbortController (a deliberate cancel, not a failure). */
export const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch (e) {
    if (isAbort(e)) throw e;
    throw unreachable();
  }
  if (!res.ok) throw await failure(res);
  return res.json();
}

export const fetchHealth = () => request<Health>("/api/health");
export const fetchSttStatus = () => request<SttStatus>("/api/stt/status");
export const fetchTtsStatus = () => request<TtsStatus>("/api/tts/status");
export const fetchWakeStatus = () => request<WakeStatus>("/api/wake/status");

/** Upload recorded audio as the raw request body; it is transcribed locally by the backend. */
export const transcribeAudio = (audio: Blob, signal?: AbortSignal) =>
  request<Transcription>("/api/stt/transcribe", {
    method: "POST",
    headers: { "Content-Type": audio.type || "application/octet-stream" },
    body: audio,
    signal,
  });

/**
 * Streams the reply token by token (Server-Sent Events). `onDelta` receives each piece of text as
 * it is generated. Resolves when the reply is complete; rejects with ApiError on failure, or with an
 * AbortError if `signal` was aborted (check with isAbort).
 */
export async function streamChat(
  messages: ChatMessage[],
  { onDelta, signal }: { onDelta: (text: string) => void; signal?: AbortSignal },
): Promise<void> {
  let res: Response;
  try {
    res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages }),
      signal,
    });
  } catch (e) {
    if (isAbort(e)) throw e;
    throw unreachable();
  }
  if (!res.ok) throw await failure(res);
  if (!res.body) throw new ApiError(0, "no_stream", "The browser could not read the reply stream.");
  try {
    for await (const ev of sseEvents(res.body)) {
      if (ev.type === "delta") onDelta(ev.content as string);
      else if (ev.type === "error") throw new ApiError(0, ev.error.code, ev.error.message);
      else if (ev.type === "done") return;
    }
  } catch (e) {
    if (isAbort(e) || e instanceof ApiError) throw e;
    throw new ApiError(0, "stream_interrupted", "The reply was interrupted.");
  }
}
