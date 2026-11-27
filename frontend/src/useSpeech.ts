import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import type { TtsStatus } from "./api";
import { speechPlayer } from "./speech";
import type { Prefs } from "./usePrefs";

/** Voice output: playback state + availability. Preferences and backend status are passed in. */
export function useSpeech(prefs: Prefs, status: TtsStatus | null) {
  const player = useSyncExternalStore(speechPlayer.subscribe, speechPlayer.getSnapshot);
  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;

  useEffect(() => speechPlayer.setVolume(prefs.volume), [prefs.volume]);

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

  return {
    state: player.state,
    error: player.error,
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
    getLevel: speechPlayer.getLevel,
  };
}

export type SpeechApi = ReturnType<typeof useSpeech>;
