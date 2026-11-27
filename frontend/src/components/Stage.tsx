import { useCallback } from "react";
import type { AssistantApi, AssistantState } from "../useAssistant";
import type { SpeechApi } from "../useSpeech";
import { MAX_RECORD_SECONDS } from "../useRecorder";
import { CloseIcon, MicIcon, PauseIcon, PlayIcon, StopIcon, VolumeIcon } from "./icons";
import { Orb } from "./Orb";

const NAMES: Record<AssistantState, string> = {
  idle: "Idle",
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
}: {
  a: AssistantApi;
  speech: SpeechApi;
  state: AssistantState; // may be overridden by the shell (e.g. backend offline)
  detail: string;
  volume: number;
  onVolume: (v: number) => void;
  micBlockedReason: string | null;
}) {
  const recording = a.rec.state === "recording";
  const requesting = a.rec.state === "requesting";
  const cancelling = !recording && !requesting && a.busy;
  const paused = speech.state === "paused";

  const getLevel = useCallback(
    () => (state === "listening" ? a.rec.getLevel() : speech.getLevel()),
    [state, a.rec, speech],
  );

  const micLabel = recording ? "Stop recording" : cancelling ? "Cancel" : "Start recording";
  const hint = recording ? `${fmt(a.rec.seconds)} / ${fmt(MAX_RECORD_SECONDS)}` : null;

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
          title={micBlockedReason ?? (recording ? "Stop and send" : cancelling ? "Cancel (Esc)" : "Talk to JARVIS")}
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
    </section>
  );
}
