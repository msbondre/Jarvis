// Single API client used by every UI (browser + desktop shell).

export interface Health {
  status: "ok" | "degraded" | "error";
  app: string;
  version: string;
  uptime_seconds: number;
  system: { platform: string; python: string };
  database: { ok: boolean; path: string; schema_version?: number; error?: string };
  ollama: { ok: boolean; url: string; models: string[]; error?: string };
}

export async function fetchHealth(): Promise<Health> {
  const res = await fetch("/api/health");
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}
