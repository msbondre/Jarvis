import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchHealth,
  fetchSttStatus,
  fetchTtsStatus,
  fetchWakeStatus,
  type Health,
  type SttStatus,
  type TtsStatus,
  type WakeStatus,
} from "./api";

export type Connection = "connecting" | "online" | "degraded" | "offline";

const NORMAL_MS = 5000;
const RETRY_MS = 2000;

/**
 * Polls the backend (health + speech engines). `connection` is "offline" after two failed health
 * checks in a row (so a single hiccup doesn't flash an error), and recovers by itself.
 */
export function useStatus() {
  const [health, setHealth] = useState<Health | null>(null);
  const [stt, setStt] = useState<SttStatus | null>(null);
  const [tts, setTts] = useState<TtsStatus | null>(null);
  const [wake, setWake] = useState<WakeStatus | null>(null);
  const [failures, setFailures] = useState(0);
  const timer = useRef<number | undefined>(undefined);
  const stopped = useRef(false);
  const failuresRef = useRef(0);

  const poll = useCallback(async () => {
    window.clearTimeout(timer.current);
    try {
      const [h, s, t, w] = await Promise.all([
        fetchHealth(),
        fetchSttStatus().catch(() => null),
        fetchTtsStatus().catch(() => null),
        fetchWakeStatus().catch(() => null),
      ]);
      if (stopped.current) return;
      setHealth(h);
      setStt(s);
      setTts(t);
      setWake(w);
      failuresRef.current = 0;
      setFailures(0);
    } catch {
      if (stopped.current) return;
      failuresRef.current += 1;
      setFailures(failuresRef.current);
    }
    if (!stopped.current) {
      timer.current = window.setTimeout(poll, failuresRef.current > 0 ? RETRY_MS : NORMAL_MS);
    }
  }, []);

  useEffect(() => {
    stopped.current = false;
    void poll();
    return () => {
      stopped.current = true;
      window.clearTimeout(timer.current);
    };
  }, [poll]);

  const connection: Connection =
    failures >= 2
      ? "offline"
      : !health
        ? "connecting"
        : health.status === "ok"
          ? "online"
          : "degraded";

  return { health, stt, tts, wake, connection, refresh: poll };
}

export type StatusApi = ReturnType<typeof useStatus>;
