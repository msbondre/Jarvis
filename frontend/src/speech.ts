import { ApiError, failure } from "./api";
import { sseEvents } from "./sse";

export type SpeechState = "idle" | "loading" | "speaking" | "paused";
export interface SpeechSnapshot {
  state: SpeechState;
  error: string | null;
}
export interface SpeakOptions {
  voice?: string;
  speed?: number;
}

function base64ToBytes(b64: string): ArrayBuffer {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes.buffer;
}

/**
 * Plays JARVIS's voice. The backend streams one WAV per sentence (Server-Sent Events); each is decoded and
 * scheduled back-to-back on a Web Audio timeline, so speech starts after the FIRST sentence is
 * ready and sentences play gaplessly. Pause/resume freeze/unfreeze the whole timeline.
 *
 * Browsers only allow audio after a user gesture: call unlock() from a click handler.
 */
export class SpeechPlayer {
  private ctx: AudioContext | null = null;
  private gain: GainNode | null = null;
  private analyser: AnalyserNode | null = null;
  private levelBuf: Uint8Array<ArrayBuffer> | null = null;
  private abort: AbortController | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private nextStart = 0;
  private generation = 0; // identifies the current utterance; stale async work checks it
  private streamDone = true;
  private userPaused = false;
  private volume = 0.9;
  private snapshot: SpeechSnapshot = { state: "idle", error: null };
  private listeners = new Set<() => void>();

  // ---- observable state (for useSyncExternalStore) ----
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  getSnapshot = () => this.snapshot;

  private update(patch: Partial<SpeechSnapshot>) {
    this.snapshot = { ...this.snapshot, ...patch };
    this.listeners.forEach((l) => l());
  }

  private ensureContext(): AudioContext {
    if (!this.ctx) {
      this.ctx = new AudioContext();
      this.gain = this.ctx.createGain();
      this.gain.gain.value = this.volume;
      // gain -> analyser -> speakers; the analyser only *reads* the signal (drives the orb animation)
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 256;
      this.levelBuf = new Uint8Array(new ArrayBuffer(this.analyser.fftSize));
      this.gain.connect(this.analyser);
      this.analyser.connect(this.ctx.destination);
    }
    return this.ctx;
  }

  /** Call from a click/keypress handler so the browser allows audio later. */
  unlock() {
    const ctx = this.ensureContext();
    if (ctx.state === "suspended" && !this.userPaused) void ctx.resume();
  }

  setVolume(v: number) {
    this.volume = Math.min(1, Math.max(0, v));
    if (this.gain) this.gain.gain.value = this.volume;
  }

  /** Current loudness of the voice, 0..1 (0 when not speaking). Cheap enough to call every frame. */
  getLevel = (): number => {
    if (!this.analyser || !this.levelBuf || this.snapshot.state !== "speaking") return 0;
    this.analyser.getByteTimeDomainData(this.levelBuf);
    let sum = 0;
    for (let i = 0; i < this.levelBuf.length; i++) {
      const v = (this.levelBuf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.min(1, Math.sqrt(sum / this.levelBuf.length) * 3);
  };

  /** A short rising two-tone "I heard you" sound, through the same (already unlocked) output and volume as the voice. */
  async chime(): Promise<void> {
    const ctx = this.ensureContext();
    if (ctx.state === "suspended" && !this.userPaused) await ctx.resume().catch(() => {});
    const t0 = ctx.currentTime + 0.02;
    const tone = (freq: number, start: number, dur: number) => {
      const osc = ctx.createOscillator();
      const env = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      env.gain.setValueAtTime(0.0001, t0 + start);
      env.gain.exponentialRampToValueAtTime(0.5, t0 + start + 0.015);
      env.gain.exponentialRampToValueAtTime(0.0001, t0 + start + dur);
      osc.connect(env);
      env.connect(this.gain!);
      osc.start(t0 + start);
      osc.stop(t0 + start + dur + 0.02);
    };
    tone(880, 0, 0.13);
    tone(1318.5, 0.11, 0.2);
    await new Promise((r) => setTimeout(r, 420));
  }

  /** Speak and resolve only when the voice has finished playing (used for a spoken acknowledgement). */
  async speakAndWait(text: string, opts: SpeakOptions = {}, timeoutMs = 6000): Promise<void> {
    await this.speak(text, opts);
    if (this.snapshot.state === "idle") return;
    await new Promise<void>((resolve) => {
      const done = () => {
        clearTimeout(timer);
        unsubscribe();
        resolve();
      };
      const timer = setTimeout(done, timeoutMs);
      const unsubscribe = this.subscribe(() => this.snapshot.state === "idle" && done());
    });
  }

  async speak(text: string, opts: SpeakOptions = {}) {
    this.stop();
    const gen = this.generation; // stop() bumped it; this utterance owns the new value
    const ctx = this.ensureContext();
    if (ctx.state === "suspended") void ctx.resume();
    this.streamDone = false;
    this.nextStart = 0;
    this.update({ state: "loading", error: null });
    const abort = (this.abort = new AbortController());
    try {
      const res = await fetch("/api/tts/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, ...opts }),
        signal: abort.signal,
      });
      if (!res.ok) throw await failure(res);
      if (!res.body) throw new ApiError(0, "no_stream", "The browser could not read the audio stream.");

      for await (const msg of sseEvents(res.body)) {
        if (gen !== this.generation) return; // stopped or replaced meanwhile (closing the loop cancels the stream)
        await this.handleEvent(msg, gen);
        if (gen !== this.generation) return;
      }
      if (gen !== this.generation) return;
      this.streamDone = true;
      this.maybeFinish(gen);
    } catch (e) {
      if (gen !== this.generation) return; // aborted on purpose
      this.hardStop();
      this.update({
        state: "idle",
        error: e instanceof ApiError ? e.message : "Could not play the voice reply.",
      });
    }
  }

  private async handleEvent(msg: { error?: { code: string; message: string }; audio?: string }, gen: number) {
    if (msg.error) throw new ApiError(0, msg.error.code, msg.error.message);
    if (!msg.audio) return; // the final {"done": true} event
    const ctx = this.ensureContext();
    const buffer = await ctx.decodeAudioData(base64ToBytes(msg.audio));
    if (gen !== this.generation) return;
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(this.gain!);
    const startAt = Math.max(ctx.currentTime + 0.03, this.nextStart);
    src.start(startAt);
    this.nextStart = startAt + buffer.duration;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      this.maybeFinish(gen);
    };
    if (this.snapshot.state === "loading") this.update({ state: "speaking" });
  }

  private maybeFinish(gen: number) {
    if (gen === this.generation && this.streamDone && this.sources.size === 0 && !this.userPaused) {
      this.update({ state: "idle" });
    }
  }

  pause() {
    if (this.snapshot.state !== "speaking" || !this.ctx) return;
    this.userPaused = true;
    void this.ctx.suspend();
    this.update({ state: "paused" });
  }

  resume() {
    if (this.snapshot.state !== "paused" || !this.ctx) return;
    this.userPaused = false;
    void this.ctx.resume();
    if (this.sources.size > 0) this.update({ state: "speaking" });
    else if (this.streamDone) this.update({ state: "idle" });
    else this.update({ state: "loading" });
  }

  /** Stop immediately and cancel the download (the backend stops synthesizing). */
  stop() {
    this.generation++;
    this.hardStop();
    if (this.snapshot.state !== "idle" || this.snapshot.error) this.update({ state: "idle", error: null });
  }

  private hardStop() {
    this.abort?.abort();
    this.abort = null;
    this.sources.forEach((s) => {
      s.onended = null;
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
      s.disconnect();
    });
    this.sources.clear();
    this.nextStart = 0;
    this.streamDone = true;
    this.userPaused = false;
    if (this.ctx?.state === "suspended") void this.ctx.resume(); // never leave the context frozen
  }

  clearError() {
    if (this.snapshot.error) this.update({ error: null });
  }
}

/** One player for the whole app. */
export const speechPlayer = new SpeechPlayer();
