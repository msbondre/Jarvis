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

// ===================================================================== Phase 7: memory, tasks, history
export type MemoryCategory = "personal" | "preference" | "work" | "relationship" | "health" | "note";
export const MEMORY_CATEGORIES: MemoryCategory[] = ["personal", "preference", "work", "relationship", "health", "note"];

export interface MemoryItem {
  id: number;
  text: string;
  category: MemoryCategory;
  slot: string | null;
  source: "explicit" | "suggested" | "auto" | "manual";
  previous_text: string | null;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
  use_count: number;
}

export interface TaskItem {
  id: number;
  kind: "task" | "reminder";
  title: string;
  notes: string;
  status: "open" | "done";
  due_at: string | null; // UTC, "YYYY-MM-DDTHH:MM:SSZ"
  remind_at: string | null;
  notified_at: string | null;
  notify: boolean;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  overdue: boolean;
}

export interface TaskCounts {
  tasks_open: number;
  tasks_done: number;
  reminders_open: number;
  reminders_done: number;
  overdue: number;
}

/** A fact JARVIS noticed in a message and is offering to remember. Nothing is saved until the user agrees. */
export interface Suggestion {
  text: string;
  category: MemoryCategory;
  sensitive: boolean;
  status: "new" | "update";
  previous: string | null;
}

/** Something JARVIS really did this turn (reported by the server after the database call succeeded). */
export interface ChatAction {
  type: string;
  auto?: boolean;
  status?: string;
  memory?: MemoryItem;
  task?: TaskItem;
  [key: string]: unknown;
}

/** One tool JARVIS used for a reply, and how it went. `needs_confirmation` = JARVIS is waiting for your yes. */
export interface ToolRun {
  tool: string;
  status: "ok" | "error" | "denied" | "unavailable" | "needs_confirmation" | "needs_choice" | "cancelled";
  summary: string;
  ms: number;
}

/** One step of an automation run (opening an app, moving files, a browser click...). */
export interface AutomationStep {
  n: number;
  label: string;
  status: "pending" | "running" | "done" | "failed" | "skipped" | "stopped";
  detail: string;
}

export interface AutomationRun {
  id: string;
  title: string;
  status: "running" | "done" | "failed" | "stopped";
  started: number;
  ended: number | null;
  steps: AutomationStep[];
}

export interface AutomationInfo {
  enabled: boolean;
  browser: { enabled: boolean; open: boolean };
  desktop_input: { enabled: boolean; reason: string | null };
  folders: string[];
  running: boolean;
  current: AutomationRun | null;
  last: AutomationRun | null;
}

export interface Source {
  title: string;
  url: string;
}

export interface GoogleStatus {
  configured: boolean;
  authorized: boolean;
  encrypted_at_rest: boolean;
  error: string | null;
}

export interface Integrations {
  web: { mode: "off" | "ask" | "on"; providers: string[]; searxng: boolean };
  google: GoogleStatus;
  files: { roots: string[] };
}

export interface SavedConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface SavedConversation {
  id: string;
  title: string;
  messages: { id: string; role: "user" | "assistant"; content: string; status: "done" | "stopped" | "error"; created_at: string }[];
}

export interface AssistantStatus {
  memory: { enabled: boolean; count: number; learning: "ask" | "auto" | "off" };
  history: { enabled: boolean; count: number };
  tasks: { enabled: boolean; counts: TaskCounts | null };
  scheduler: { running: boolean; poll_seconds: number; fired_total: number; last_tick: string | null; open_windows: number };
  notifications: {
    windows: { supported: boolean; enabled: boolean; last_result: { ok: boolean | null; at: number | null; error: string | null } };
    in_app: boolean;
  };
}

export interface NotificationTest {
  in_app: { windows_reached: number };
  windows: { attempted: boolean; ok: boolean | null; error: string | null; supported: boolean };
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const fetchMemories = () => request<{ items: MemoryItem[]; count: number }>("/api/memories?limit=1000");
export const addMemory = (text: string, o: { category?: MemoryCategory; source?: "manual" | "suggested"; allowSensitive?: boolean } = {}) =>
  request<{ status: "created" | "updated" | "duplicate"; memory: MemoryItem; previous: string | null }>(
    "/api/memories",
    json("POST", { text, category: o.category, source: o.source ?? "manual", allow_sensitive: o.allowSensitive ?? false }),
  );
export const editMemory = (id: number, patch: { text?: string; category?: MemoryCategory; allowSensitive?: boolean }) =>
  request<MemoryItem>(`/api/memories/${id}`, json("PATCH", { text: patch.text, category: patch.category, allow_sensitive: patch.allowSensitive ?? false }));
export const deleteMemory = (id: number) => request<{ deleted: MemoryItem }>(`/api/memories/${id}`, json("DELETE"));
export const deleteAllMemories = () => request<{ deleted: number }>("/api/memories?confirm=true", json("DELETE"));
export const exportMemories = () => request<{ exported_at: string; memories: MemoryItem[] }>("/api/memories/export");

export const fetchTasks = () => request<{ items: TaskItem[]; counts: TaskCounts }>("/api/tasks?limit=1000");
export interface TaskInput {
  kind: "task" | "reminder";
  title: string;
  notes?: string;
  due?: string | null; // "YYYY-MM-DDTHH:MM" local time, or ISO with offset
  notify?: boolean;
}
export const addTask = (t: TaskInput) => request<TaskItem>("/api/tasks", json("POST", t));
export const editTask = (id: number, patch: Partial<Omit<TaskInput, "kind">> & { status?: "open" | "done" }) =>
  request<TaskItem>(`/api/tasks/${id}`, json("PATCH", patch));
export const snoozeTask = (id: number, minutes: number) => request<TaskItem>(`/api/tasks/${id}/snooze`, json("POST", { minutes }));
export const deleteTask = (id: number) => request<{ deleted: TaskItem }>(`/api/tasks/${id}`, json("DELETE"));
export const clearCompleted = (kind: "task" | "reminder") => request<{ deleted: number }>(`/api/tasks?confirm=true&kind=${kind}`, json("DELETE"));

export const fetchConversations = () => request<{ enabled: boolean; items: SavedConversationSummary[] }>("/api/conversations");
export const fetchConversation = (id: string) => request<SavedConversation>(`/api/conversations/${encodeURIComponent(id)}`);
export const deleteSavedConversation = (id: string) => request<{ deleted: string }>(`/api/conversations/${encodeURIComponent(id)}`, json("DELETE"));
export const deleteAllConversations = () => request<{ deleted: number }>("/api/conversations?confirm=true", json("DELETE"));

export const fetchIntegrations = () => request<Integrations>("/api/integrations");
export const connectGoogle = () => request<{ auth_url: string }>("/api/integrations/google/connect", json("POST"));
export const disconnectGoogle = () => request<{ disconnected: boolean }>("/api/integrations/google", json("DELETE"));

export const fetchAutomation = () => request<AutomationInfo>("/api/automation");
/** The emergency stop: ends whatever automation is running right now. Harmless when nothing is. */
export const stopAutomation = () => request<{ stopped: boolean; run: AutomationRun | null }>("/api/automation/stop", json("POST"));

export const fetchAssistantStatus = () => request<AssistantStatus>("/api/assistant");
export const testNotification = () => request<NotificationTest>("/api/assistant/test-notification", json("POST"));

/** Events pushed by the server to open windows (reminders that came due). Resolves when the stream ends. */
export async function listenEvents(onEvent: (e: { type: string; [k: string]: any }) => void, signal: AbortSignal): Promise<void> {
  const res = await fetch("/api/events", { signal, headers: { Accept: "text/event-stream" } });
  if (!res.ok || !res.body) throw new ApiError(res.status, "events_unavailable", "Live events are unavailable.");
  for await (const ev of sseEvents(res.body)) onEvent(ev);
}

// ===================================================================== chat (streaming)
export interface ChatOptions {
  onDelta: (text: string) => void;
  signal?: AbortSignal;
  conversationId?: string;
  messageId?: string;
  learning?: "ask" | "auto" | "off";
  memory?: boolean; // use saved memories as context for this reply
  save?: boolean; // save this turn to history
  web?: "off" | "ask" | "on"; // internet search for this request (the server setting can only be tightened)
  onTools?: (tools: ToolRun[], awaiting: string | null, choices: string[]) => void;
  onSources?: (sources: Source[], online: boolean) => void;
  onActions?: (actions: ChatAction[]) => void;
  onSuggestions?: (s: Suggestion[]) => void;
  onMemories?: (m: { id: number; text: string }[]) => void;
}

/**
 * Streams the reply token by token (Server-Sent Events). `onDelta` receives each piece of text as
 * it is generated. Resolves with where the answer came from ("command" = JARVIS handled it itself, such as
 * saving a reminder; "model" = the language model) when the reply is complete; rejects with ApiError on
 * failure, or with an AbortError if `signal` was aborted (check with isAbort).
 */
export async function streamChat(messages: ChatMessage[], o: ChatOptions): Promise<{ source: "command" | "model" | "tool" | "web" }> {
  let res: Response;
  try {
    res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        messages,
        conversation_id: o.conversationId,
        message_id: o.messageId,
        learning: o.learning,
        memory: o.memory ?? true,
        save: o.save ?? true,
        web: o.web,
      }),
      signal: o.signal,
    });
  } catch (e) {
    if (isAbort(e)) throw e;
    throw unreachable();
  }
  if (!res.ok) throw await failure(res);
  if (!res.body) throw new ApiError(0, "no_stream", "The browser could not read the reply stream.");
  try {
    for await (const ev of sseEvents(res.body)) {
      if (ev.type === "delta") o.onDelta(ev.content as string);
      else if (ev.type === "tools") o.onTools?.(ev.tools as ToolRun[], (ev.awaiting as string | null) ?? null, (ev.choices as string[]) ?? []);
      else if (ev.type === "sources") o.onSources?.(ev.sources as Source[], !!ev.online);
      else if (ev.type === "actions") o.onActions?.(ev.actions as ChatAction[]);
      else if (ev.type === "suggestions") o.onSuggestions?.(ev.suggestions as Suggestion[]);
      else if (ev.type === "memories") o.onMemories?.(ev.memories as { id: number; text: string }[]);
      else if (ev.type === "error") throw new ApiError(0, ev.error.code, ev.error.message);
      else if (ev.type === "done") return { source: (["command", "tool", "web"].includes(ev.source) ? ev.source : "model") as "command" | "model" | "tool" | "web" };
    }
  } catch (e) {
    if (isAbort(e) || e instanceof ApiError) throw e;
    throw new ApiError(0, "stream_interrupted", "The reply was interrupted.");
  }
  throw new ApiError(0, "stream_interrupted", "The reply was interrupted.");
}
