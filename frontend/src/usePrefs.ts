import { useCallback, useEffect, useState } from "react";

const KEY = "jarvis.voice"; // same key as before, so existing settings carry over

export interface Prefs {
  autoSpeak: boolean; // speak replies aloud automatically
  autoSend: boolean; // send automatically after speaking (otherwise the transcript is put in the box)
  volume: number; // 0..1
  speed: number; // 0.5..2
  voice: string; // "" = server default
}
const DEFAULTS: Prefs = { autoSpeak: true, autoSend: true, volume: 0.9, speed: 1.0, voice: "" };

function load(): Prefs {
  try {
    return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(KEY) ?? "{}") };
  } catch {
    return DEFAULTS; // storage unavailable (private mode etc.) - just use defaults
  }
}

/** User preferences, persisted in localStorage (per browser / desktop profile). */
export function usePrefs() {
  const [prefs, setPrefs] = useState<Prefs>(load);
  useEffect(() => {
    try {
      localStorage.setItem(KEY, JSON.stringify(prefs));
    } catch {
      /* ignore */
    }
  }, [prefs]);
  const set = useCallback(
    <K extends keyof Prefs>(key: K, value: Prefs[K]) => setPrefs((p) => ({ ...p, [key]: value })),
    [],
  );
  return { prefs, set };
}
