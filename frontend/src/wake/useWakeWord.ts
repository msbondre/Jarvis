import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type WakeStatus } from "../api";
import { speechPlayer } from "../speech";
import { describeMicError } from "../useRecorder";
import type { Prefs } from "../usePrefs";
import { CommandCapture } from "./commandCapture";
import { MicSession, type MicFrame } from "./micSession";
import { encodeWav } from "./pcm";
import { WakeClient } from "./wakeClient";

/**
 * off        nothing is open (the default: the microphone is not in use)
 * starting   asking for the microphone / connecting to the wake-word engine
 * waiting    microphone open, listening for the wake word
 * detected   the wake word was just heard: acknowledging (chime or "Yes?")
 * capturing  recording the user's command
 */
export type WakePhase = "off" | "starting" | "waiting" | "detected" | "capturing";

/** open = listen for the wake word; strict = only a very confident match (JARVIS is speaking); closed = ignore. */
export type Gate = "open" | "strict" | "closed";

export interface WakeHandlers {
  onWake: () => void; // the wake word was heard (also while JARVIS was speaking, if barge-in is on)
  onCommand: (wav: Blob) => void; // the user's command, as a WAV
  onNoCommand: (reason: "timeout" | "silence") => void; // the wake word was followed by nothing
  onError: (message: string) => void;
}

/**
 * Hands-free listening. ONE microphone stream feeds both the wake-word engine (on the local backend) and
 * the command recorder, so they can never conflict. Nothing here runs until the user calls enable().
 */
export function useWakeWord(status: WakeStatus | null, prefs: Prefs, handlers: WakeHandlers) {
  const [phase, setPhaseState] = useState<WakePhase>("off");
  const [phrase, setPhrase] = useState("");

  const phaseRef = useRef<WakePhase>("off");
  const go = useCallback((p: WakePhase) => {
    phaseRef.current = p;
    setPhaseState(p);
  }, []);
  // Read the phase through a function: TypeScript would otherwise assume `phaseRef.current` cannot have
  // changed across an `await`, but it can (the user may switch listening off meanwhile).
  const now = (): WakePhase => phaseRef.current;

  const mic = useRef<MicSession | null>(null);
  const client = useRef<WakeClient | null>(null);
  const capture = useRef<CommandCapture | null>(null);
  const gate = useRef<Gate>("open");
  const level = useRef(0);
  const ambient = useRef<number[]>([]); // recent frame loudness while waiting: the room's background level

  const hRef = useRef(handlers);
  hRef.current = handlers;
  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;
  const statusRef = useRef(status);
  statusRef.current = status;

  const teardown = useCallback(() => {
    capture.current?.cancel();
    capture.current = null;
    client.current?.close();
    client.current = null;
    mic.current?.close(); // releases the microphone (the OS indicator goes off)
    mic.current = null;
    ambient.current = [];
    level.current = 0;
  }, []);

  /** Something broke while listening: turn listening off completely (never leave a half-working open mic). */
  const fail = useCallback(
    (message: string) => {
      teardown();
      go("off");
      hRef.current.onError(message);
    },
    [teardown, go],
  );

  // ------------------------------------------------------------ command capture
  const startCapture = useCallback(
    (manual: boolean) => {
      const st = statusRef.current;
      const quiet = ambient.current.length ? Math.min(...ambient.current) : 0.004;
      go("capturing");
      capture.current = new CommandCapture(
        {
          listenTimeoutMs: (prefsRef.current.wakeTimeout || st?.listen_timeout_seconds || 6) * 1000,
          silenceMs: (st?.silence_seconds ?? 1.2) * 1000,
          maxMs: (st?.max_command_seconds ?? 20) * 1000,
          initialFloor: quiet,
        },
        (r) => {
          capture.current = null;
          go("waiting");
          if (r.kind === "speech") {
            gate.current = "closed"; // the assistant takes over; it re-opens the gate when it is idle again
            hRef.current.onCommand(encodeWav(r.frames));
          } else {
            client.current?.reset(0.5); // forget the audio we just recorded
            if (r.kind === "timeout" || r.kind === "silence") hRef.current.onNoCommand(r.kind);
          }
        },
      );
      void manual;
    },
    [go],
  );

  // -------------------------------------------------------------- wake word heard
  const onWake = useCallback(async () => {
    if (phaseRef.current !== "waiting" || gate.current === "closed") return;
    go("detected");
    hRef.current.onWake();
    const p = prefsRef.current;
    const mode = p.wakeAck || statusRef.current?.ack || "chime";
    try {
      if (mode === "chime") await speechPlayer.chime();
      else if (mode === "voice") await speechPlayer.speakAndWait("Yes?", { speed: p.speed, ...(p.voice ? { voice: p.voice } : {}) });
    } catch {
      /* an acknowledgement is a courtesy: never let it block listening */
    }
    if (now() !== "detected") return; // switched off or cancelled while acknowledging
    startCapture(false);
  }, [go, startCapture]);

  const onFrame = useCallback((f: MicFrame) => {
    level.current = f.rms;
    const p = phaseRef.current;
    if (p === "capturing") capture.current?.push(f.pcm, f.rms);
    else if (p === "waiting") {
      const a = ambient.current;
      a.push(f.rms);
      if (a.length > 30) a.shift(); // ~2.4 s of history
      if (gate.current !== "closed") client.current?.sendFrame(f.pcm);
    }
  }, []);

  // ------------------------------------------------------------------ controls
  const enable = useCallback(async () => {
    if (phaseRef.current !== "off") return;
    go("starting");
    speechPlayer.unlock(); // we are inside a click: lets the chime / voice play later
    try {
      mic.current = await MicSession.open(onFrame, () =>
        fail("The microphone was disconnected or its permission was revoked, so hands-free listening was turned off."),
      );
    } catch (e) {
      go("off");
      hRef.current.onError(describeMicError(e));
      return;
    }
    try {
      client.current = await WakeClient.connect(prefsRef.current.wakeModel || undefined, {
        onWake: () => void onWake(),
        onError: (e) => fail(`${e.message} Hands-free listening was turned off.`),
      });
      setPhrase(client.current.ready.phrase);
    } catch (e) {
      mic.current?.close();
      mic.current = null;
      go("off");
      hRef.current.onError(e instanceof ApiError ? e.message : "Could not start the wake-word engine.");
      return;
    }
    if (now() !== "starting") {
      teardown(); // turned off again while we were connecting
      return;
    }
    gate.current = "open";
    go("waiting");
  }, [go, onFrame, onWake, fail, teardown]);

  const disable = useCallback(() => {
    teardown();
    go("off");
  }, [teardown, go]);

  /** The assistant tells us when we may listen for the wake word (it is busy thinking / speaking otherwise). */
  const setGate = useCallback((g: Gate) => {
    const prev = gate.current;
    if (prev === g) return;
    gate.current = g;
    const c = client.current;
    if (!c) return;
    if (prev === "closed" && g !== "closed") c.reset(0.7); // fresh buffers; ignore the tail of whatever just played
    c.setStrict(g === "strict");
  }, []);

  /** The big mic button while hands-free is on: start a command right away, without the wake word. */
  const beginCommand = useCallback(() => {
    if (phaseRef.current === "waiting") startCapture(true);
  }, [startCapture]);
  const finishCommand = useCallback(() => capture.current?.stop(), []);
  const abortCommand = useCallback(() => {
    if (phaseRef.current === "capturing") capture.current?.cancel();
    else if (phaseRef.current === "detected") go("waiting");
  }, [go]);

  // Never leave the microphone open when the window goes away.
  useEffect(() => {
    window.addEventListener("pagehide", teardown);
    return () => {
      window.removeEventListener("pagehide", teardown);
      teardown();
    };
  }, [teardown]);

  const getLevel = useCallback(() => Math.min(1, level.current * 4), []);

  return { phase, active: phase !== "off", phrase, enable, disable, setGate, beginCommand, finishCommand, abortCommand, getLevel };
}

export type WakeApi = ReturnType<typeof useWakeWord>;
