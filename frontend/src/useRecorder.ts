import { useCallback, useEffect, useRef, useState } from "react";

export type RecorderState = "idle" | "requesting" | "recording";

/** Safety cap so a forgotten recording can't run forever (backend limit is larger). */
export const MAX_RECORD_SECONDS = 60;

/** Turn getUserMedia / MediaRecorder failures into actionable messages. */
export function describeMicError(err: unknown): string {
  const name = err instanceof DOMException ? err.name : "";
  switch (name) {
    case "NotAllowedError":
    case "SecurityError":
      return "Microphone permission was denied. Allow microphone access for this site (lock icon in the address bar), then try again.";
    case "NotFoundError":
    case "OverconstrainedError":
      return "No microphone was found. Connect one and try again.";
    case "NotReadableError":
    case "AbortError":
      return "The microphone is unavailable – another app may be using it.";
    default:
      return `Could not start recording${err instanceof Error && err.message ? `: ${err.message}` : "."}`;
  }
}

function pickMimeType(): string | undefined {
  const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
  return candidates.find((t) => MediaRecorder.isTypeSupported(t));
}

/**
 * Microphone recording. start() asks for permission and begins; stop() ends it and delivers the audio
 * to `onRecorded` (also when the time cap ends it, with null if nothing was captured); cancel() ends it
 * and throws the audio away. Failures are exposed via `error`. getLevel() is the live mic loudness
 * (0..1) used to animate the orb.
 */
export function useRecorder(onRecorded: (audio: Blob | null) => void) {
  const [state, setState] = useState<RecorderState>("idle");
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const chunks = useRef<Blob[]>([]);
  const timer = useRef<number | undefined>(undefined);
  const discard = useRef(false);
  const callback = useRef(onRecorded);
  callback.current = onRecorded; // always call the latest handler

  const meter = useRef<{ ctx: AudioContext; analyser: AnalyserNode; buf: Uint8Array<ArrayBuffer> } | null>(null);

  const release = useCallback(() => {
    window.clearInterval(timer.current);
    stream.current?.getTracks().forEach((t) => t.stop()); // turns the mic indicator off
    stream.current = null;
    recorder.current = null;
    void meter.current?.ctx.close().catch(() => {});
    meter.current = null;
  }, []);

  // Never leave the microphone open if the component goes away.
  useEffect(() => release, [release]);

  const stop = useCallback(() => {
    const rec = recorder.current;
    if (rec && rec.state !== "inactive") rec.stop();
  }, []);

  const cancel = useCallback(() => {
    discard.current = true;
    stop();
  }, [stop]);

  const getLevel = useCallback((): number => {
    const m = meter.current;
    if (!m) return 0;
    m.analyser.getByteTimeDomainData(m.buf);
    let sum = 0;
    for (let i = 0; i < m.buf.length; i++) {
      const v = (m.buf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.min(1, Math.sqrt(sum / m.buf.length) * 4);
  }, []);

  const start = useCallback(async () => {
    setError(null);
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("This browser cannot access the microphone (it needs a secure page such as http://127.0.0.1 or https).");
      return;
    }
    if (typeof MediaRecorder === "undefined") {
      setError("This browser does not support audio recording (MediaRecorder).");
      return;
    }
    setState("requesting");
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
      try {
        // Read-only tap on the mic signal for the orb animation (never connected to the speakers).
        const ctx = new AudioContext();
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 256;
        ctx.createMediaStreamSource(stream.current).connect(analyser);
        meter.current = { ctx, analyser, buf: new Uint8Array(new ArrayBuffer(analyser.fftSize)) };
      } catch {
        meter.current = null; // the animation is optional
      }
      const mimeType = pickMimeType();
      const rec = new MediaRecorder(stream.current, mimeType ? { mimeType } : undefined);
      chunks.current = [];
      discard.current = false;
      rec.ondataavailable = (e) => e.data.size > 0 && chunks.current.push(e.data);
      rec.onerror = () => setError("The recording failed unexpectedly.");
      rec.onstop = () => {
        const blob =
          chunks.current.length && !discard.current
            ? new Blob(chunks.current, { type: rec.mimeType || mimeType || "audio/webm" })
            : null;
        const wasDiscarded = discard.current;
        release();
        setState("idle");
        if (!wasDiscarded) callback.current(blob);
      };
      recorder.current = rec;
      rec.start();
      setSeconds(0);
      setState("recording");
      const startedAt = Date.now();
      timer.current = window.setInterval(() => {
        const s = Math.floor((Date.now() - startedAt) / 1000);
        setSeconds(s);
        if (s >= MAX_RECORD_SECONDS && rec.state !== "inactive") rec.stop();
      }, 250);
    } catch (err) {
      release();
      setState("idle");
      setError(describeMicError(err));
    }
  }, [release]);

  return { state, seconds, error, start, stop, cancel, getLevel, clearError: () => setError(null) };
}

export type RecorderApi = ReturnType<typeof useRecorder>;
