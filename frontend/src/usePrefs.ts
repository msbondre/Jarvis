import { useCallback, useEffect, useState } from "react";

const KEY = "jarvis.voice"; // same key as before, so existing settings carry over

export interface Prefs {
  autoSpeak: boolean; // speak replies aloud automatically
  autoSend: boolean; // send automatically after speaking (otherwise the transcript is put in the box)
  volume: number; // 0..1
  speed: number; // 0.5..2
  voice: string; // "" = server default
  // Hands-free (wake word). Whether listening is ON is deliberately NOT stored: the microphone is never
  // switched on by itself - the user turns it on, every time JARVIS is opened.
  wakeModel: string; // "" = server default ("Hey Jarvis")
  wakeAck: "" | "chime" | "voice" | "none"; // "" = server default
  wakeTimeout: number; // seconds to wait for the command after the wake word; 0 = server default
  wakeBargeIn: "" | "on" | "off"; // may the wake word interrupt JARVIS while it speaks; "" = server default
  // Memory & assistant (Phase 7)
  saveHistory: boolean; // keep conversations on this computer so they survive a restart
  useMemory: boolean; // let JARVIS use saved memories as context
  learning: "" | "ask" | "auto" | "off"; // what to do with facts mentioned in chat; "" = server default (ask)
  web: "" | "off" | "ask" | "on"; // internet search: "" = server default (ask first)
  reminderSound: boolean; // play a chime when a reminder comes due
  speakReminders: boolean; // read reminders aloud
}
const DEFAULTS: Prefs = {
  autoSpeak: true,
  autoSend: true,
  volume: 0.9,
  speed: 1.0,
  voice: "",
  wakeModel: "",
  wakeAck: "",
  wakeTimeout: 0,
  wakeBargeIn: "",
  saveHistory: true,
  useMemory: true,
  learning: "",
  web: "",
  reminderSound: true,
  speakReminders: true,
};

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
