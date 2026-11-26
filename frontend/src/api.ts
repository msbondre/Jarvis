// Single API client used by every UI (browser + desktop shell).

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

export interface ChatReply {
  message: ChatMessage;
  model: string;
  stats: { total_ms?: number; tokens_per_second?: number | null };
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError(0, "network_error", "Cannot reach the JARVIS backend. Is it running?");
  }
  if (!res.ok) throw await failure(res);
  return res.json();
}

export const fetchHealth = () => request<Health>("/api/health");
export const fetchSttStatus = () => request<SttStatus>("/api/stt/status");
export const fetchTtsStatus = () => request<TtsStatus>("/api/tts/status");

/** Upload recorded audio as the raw request body; it is transcribed locally by the backend. */
export const transcribeAudio = (audio: Blob) =>
  request<Transcription>("/api/stt/transcribe", {
    method: "POST",
    headers: { "Content-Type": audio.type || "application/octet-stream" },
    body: audio,
  });

export const sendChat = (messages: ChatMessage[]) =>
  request<ChatReply>("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages }),
  });
