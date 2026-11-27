import { useCallback } from "react";
import type { AssistantApi, AssistantState } from "../useAssistant";
import type { SpeechApi } from "../useSpeech";
import { MAX_RECORD_SECONDS } from "../useRecorder";
import { CloseIcon, MicIcon, PauseIcon, PlayIcon, StopIcon, VolumeIcon } from "./icons";
import { Orb } from "./Orb";

const NAMES: Record<AssistantState, string> = {
  idle: "Idle",
  waiting: "Waiting for wake word",
  wakeword: "Wake word detected",
  listening: "Listening",
  processing: "Processing",
  responding: "Responding",
  speaking: "Speaking",
  error: "Error",
};

const fmt = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

export function Stage({
  a,
  speech,
  state,
  detail,
  volume,
  onVolume,
  micBlockedReason,
  handsFreeBlockedReason,
}: {
  a: AssistantApi;
  speech: SpeechApi;
  state: AssistantState; // may be overridden by the shell (e.g. backend offline)
  detail: string;
  volume: number;
  onVolume: (v: number) => void;
  micBlockedReason: string | null;
  handsFreeBlockedReason: string | null;
}) {
  const wake = a.wake;
  const manualRecording = a.rec.state === "recording";
  const recording = manualRecording || wake.phase === "capturing";
  const requesting = a.rec.state === "requesting" || wake.phase === "starting";
  const cancelling = !recording && !requesting && (a.busy || wake.phase === "detected");
  const paused = speech.state === "paused";

  const getLevel = useCallback(
    () => (state === "listening" ? (wake.active ? wake.getLevel() : a.rec.getLevel()) : speech.getLevel()),
    [state, wake, a.rec, speech],
  );

  const micLabel = recording ? "Stop recording" : cancelling ? "Cancel" : "Start recording";
  const hint = manualRecording ? `${fmt(a.rec.seconds)} / ${fmt(MAX_RECORD_SECONDS)}` : null;

  return (
    <section className="stage" data-state={state} aria-label="JARVIS status">
      <Orb state={state} paused={paused && state === "speaking"} getLevel={getLevel} />

      <div className="stage-readout" role="status" aria-live="polite">
        <h2 className="stage-state">
          <span className="state-dot" aria-hidden="true" />
          {NAMES[state]}
          {paused && state === "speaking" && <span className="state-tag">paused</span>}
        </h2>
        <p className="stage-detail">
          {detail}
          {hint && <span className="mono"> · {hint}</span>}
        </p>
        {(a.state === "error" || a.notice) && (  /* not shown for "backend offline": that can't be dismissed */
          <button className="link" onClick={a.dismissError}>
            Dismiss
          </button>
        )}
      </div>

      <div className="stage-controls">
        <div className="transport" role="group" aria-label="Voice playback">
          {paused ? (
            <button className="btn icon" onClick={speech.resume} aria-label="Resume speech" title="Resume speech">
              <PlayIcon />
            </button>
          ) : (
            <button
              className="btn icon"
              onClick={speech.pause}
              disabled={speech.state !== "speaking"}
              aria-label="Pause speech"
              title="Pause speech"
            >
              <PauseIcon />
            </button>
          )}
          <button
            className="btn icon"
            onClick={speech.stop}
            disabled={speech.state === "idle"}
            aria-label="Stop speech"
            title="Stop speech"
          >
            <StopIcon />
          </button>
        </div>

        <button
          className={`mic ${recording ? "recording" : ""} ${cancelling ? "cancel" : ""}`}
          onClick={a.primaryAction}
          disabled={requesting || !!micBlockedReason}
          aria-label={micLabel}
          title={
            micBlockedReason ??
            (recording ? "Stop and send" : cancelling ? "Cancel (Esc)" : wake.active ? "Talk now (no wake word needed)" : "Talk to JARVIS")
          }
        >
          {recording ? <StopIcon size={26} /> : cancelling ? <CloseIcon size={26} /> : <MicIcon size={26} />}
        </button>

        <label className="volume" title="Voice volume">
          <VolumeIcon size={18} />
          <input
            type="range"
            min={0}
            max={100}
            value={Math.round(volume * 100)}
            onChange={(e) => onVolume(Number(e.target.value) / 100)}
            aria-label="Volume"
          />
          <span className="mono volume-value">{Math.round(volume * 100)}</span>
        </label>
      </div>
      {micBlockedReason && <p className="muted small center">{micBlockedReason}</p>}

      <div className="handsfree">
        <button
          className={`hf-toggle ${wake.active ? "on" : ""}`}
          role="switch"
          aria-checked={wake.active}
          aria-label="Hands-free wake word"
          onClick={wake.active ? a.disableHandsFree : a.enableHandsFree}
          disabled={wake.phase === "starting" || (!wake.active && !!handsFreeBlockedReason)}
          title={handsFreeBlockedReason ?? (wake.active ? "Turn hands-free listening off (releases the microphone)" : "Turn on the microphone and listen for the wake word")}
        >
          <span className="hf-track" aria-hidden="true">
            <span className="hf-knob" />
          </span>
          <span className="hf-text">
            {wake.phase === "starting"
              ? "Starting hands-free…"
              : wake.active
                ? `Hands-free ON – say “${a.phrase}”`
                : "Hands-free (wake word) is off"}
          </span>
        </button>
        {!wake.active && handsFreeBlockedReason && <p className="muted small center">{handsFreeBlockedReason}</p>}
        <p className="muted small center hf-note">
          {wake.active
            ? "The microphone is open and processed on this computer only. Nothing is recorded or sent anywhere."
            : "Off: the microphone is not in use."}
        </p>
      </div>
    </section>
  );
}
