import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { fetchTtsStatus, type TtsStatus } from "./api";
import { speechPlayer } from "./speech";

const KEY = "jarvis.voice";
interface Prefs {
  autoSpeak: boolean;
  volume: number; // 0..1
  speed: number; // 0.5..2
  voice: string; // "" = server default
}
const DEFAULTS: Prefs = { autoSpeak: true, volume: 0.9, speed: 1.0, voice: "" };

function loadPrefs(): Prefs {
  try {
    return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(KEY) ?? "{}") };
  } catch {
    return DEFAULTS; // storage unavailable (private mode etc.) - just use defaults
  }
}

/** Voice output: playback state + persisted preferences + backend availability. */
export function useSpeech() {
  const player = useSyncExternalStore(speechPlayer.subscribe, speechPlayer.getSnapshot);
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs);
  const [status, setStatus] = useState<TtsStatus | null>(null);
  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;

  useEffect(() => {
    try {
      localStorage.setItem(KEY, JSON.stringify(prefs));
    } catch {
      /* ignore */
    }
  }, [prefs]);
  useEffect(() => speechPlayer.setVolume(prefs.volume), [prefs.volume]);

  const refresh = useCallback(() => {
    fetchTtsStatus()
      .then(setStatus)
      .catch(() => setStatus(null));
  }, []);
  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 15000);
    return () => clearInterval(id);
  }, [refresh]);

  const available = !!status && status.enabled && status.installed;
  const unavailableReason = !status
    ? "Voice output status unavailable."
    : !status.enabled
      ? "Voice output is turned off on the server (JARVIS_TTS_ENABLED)."
      : !status.installed
        ? "The voice engine (Piper) is not installed."
        : null;

  /** Speak text with the current preferences. Safe to call anytime; never throws. */
  const speak = useCallback((text: string) => {
    const p = prefsRef.current;
    void speechPlayer.speak(text, { speed: p.speed, ...(p.voice ? { voice: p.voice } : {}) });
  }, []);

  const set = useCallback(<K extends keyof Prefs>(key: K, value: Prefs[K]) => setPrefs((p) => ({ ...p, [key]: value })), []);

  return {
    state: player.state,
    error: player.error,
    prefs,
    set,
    status,
    available,
    unavailableReason,
    /** True when a reply should be spoken automatically right now. */
    shouldAutoSpeak: () => prefsRef.current.autoSpeak && available,
    speak,
    pause: () => speechPlayer.pause(),
    resume: () => speechPlayer.resume(),
    stop: () => speechPlayer.stop(),
    unlock: () => speechPlayer.unlock(),
    clearError: () => speechPlayer.clearError(),
  };
}
