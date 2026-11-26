import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, sendChat, transcribeAudio, type ChatMessage } from "./api";
import { useSpeech } from "./useSpeech";
import { MAX_RECORD_SECONDS, useRecorder } from "./useRecorder";

type Busy = "idle" | "transcribing" | "thinking";

/** Keep requests comfortably under the backend's per-request message limit. */
const MAX_HISTORY = 20;

const fmt = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

/** Friendlier wording for the error codes the backend can return. */
function describeError(e: unknown): string {
  if (!(e instanceof ApiError)) return "Something went wrong.";
  switch (e.code) {
    case "audio_too_short":
      return "That recording was too short – click the microphone, speak, then click it again.";
    case "ollama_unavailable":
      return `${e.message} (Your speech was transcribed, but the AI model is offline.)`;
    default:
      return e.message;
  }
}

export default function VoicePanel() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [busy, setBusy] = useState<Busy>("idle");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [autoSend, setAutoSend] = useState(true);
  const messagesRef = useRef<ChatMessage[]>([]);
  const epoch = useRef(0); // bumped by "Clear" so late replies from an old conversation are ignored
  const logEnd = useRef<HTMLDivElement>(null);

  const speech = useSpeech();
  const speechRef = useRef(speech);
  speechRef.current = speech; // async callbacks below always see the latest voice settings

  useEffect(() => {
    messagesRef.current = messages;
    logEnd.current?.scrollIntoView?.({ behavior: "smooth" });
  }, [messages]);

  const ask = useCallback(async (text: string) => {
    const myEpoch = epoch.current;
    const history = [...messagesRef.current, { role: "user" as const, content: text }];
    setMessages(history);
    setBusy("thinking");
    try {
      const reply = await sendChat(history.slice(-MAX_HISTORY));
      if (epoch.current === myEpoch) {
        setMessages([...history, reply.message]); // the text is always shown first...
        if (speechRef.current.shouldAutoSpeak()) speechRef.current.speak(reply.message.content); // ...then spoken
      }
    } catch (e) {
      if (epoch.current === myEpoch) setError(describeError(e));
    } finally {
      if (epoch.current === myEpoch) setBusy("idle");
    }
  }, []);

  const onRecorded = useCallback(
    async (audio: Blob | null) => {
      if (!audio) {
        setError("No audio was captured. Please try again.");
        return;
      }
      setBusy("transcribing");
      try {
        const result = await transcribeAudio(audio);
        if (result.no_speech) {
          setNotice("I didn't hear any speech. Try again a little closer to the microphone.");
          setBusy("idle");
        } else if (autoSend) {
          await ask(result.text);
        } else {
          setDraft(result.text); // let the user review/edit before sending
          setBusy("idle");
        }
      } catch (e) {
        setError(describeError(e));
        setBusy("idle");
      }
    },
    [ask, autoSend],
  );

  const rec = useRecorder(onRecorded);
  const working = busy !== "idle";
  const recording = rec.state === "recording";
  const speaking = speech.state !== "idle";

  const toggleMic = () => {
    speech.unlock(); // a click is the browser's permission to play audio later
    setNotice(null);
    setError(null);
    if (recording) rec.stop();
    else if (!working && rec.state === "idle") {
      speech.stop(); // don't talk over the user (and keep the speaker out of the mic)
      void rec.start();
    }
  };

  const sendDraft = () => {
    const text = draft.trim();
    if (!text || working) return;
    speech.unlock();
    speech.stop();
    setDraft("");
    setError(null);
    setNotice(null);
    void ask(text);
  };

  const clear = () => {
    epoch.current += 1;
    speech.stop();
    setMessages([]);
    setBusy("idle");
    setError(null);
    setNotice(null);
    setDraft("");
  };

  const replay = (text: string) => {
    speech.unlock();
    speech.speak(text);
  };

  const status =
    rec.state === "requesting"
      ? "Waiting for microphone permission…"
      : recording
        ? `Listening… ${fmt(rec.seconds)} / ${fmt(MAX_RECORD_SECONDS)} – click to stop`
        : busy === "transcribing"
          ? "Transcribing your speech locally…"
          : busy === "thinking"
            ? "JARVIS is thinking…"
            : speech.state === "loading"
              ? "Preparing voice…"
              : speech.state === "speaking"
                ? "JARVIS is speaking…"
                : speech.state === "paused"
                  ? "Speech paused"
                  : "Click the microphone and speak";

  const shownError = rec.error ?? error;
  const speechVoices = speech.status?.voices ?? [];
  const currentVoice = speech.prefs.voice || speech.status?.voice || "";

  return (
    <section className="card voice">
      <div className="voice-head">
        <h2>Talk to JARVIS</h2>
        <button className="link" onClick={clear} disabled={!messages.length && !working && !speaking}>
          Clear
        </button>
      </div>

      <div className="log" aria-live="polite">
        {messages.length === 0 && <p className="muted">Your conversation will appear here.</p>}
        {messages.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>
            <span className="who">
              {m.role === "user" ? "You" : "JARVIS"}
              {m.role === "assistant" && speech.available && (
                <button className="link replay" onClick={() => replay(m.content)} title="Speak this reply again">
                  🔊 Replay
                </button>
              )}
            </span>
            <p>{m.content}</p>
          </div>
        ))}
        {busy !== "idle" && (
          <div className="msg assistant pending">
            <span className="spinner" aria-hidden />
            <span>{busy === "transcribing" ? "Transcribing…" : "Thinking…"}</span>
          </div>
        )}
        <div ref={logEnd} />
      </div>

      <div className="controls">
        <button
          className={`mic ${recording ? "recording" : ""}`}
          onClick={toggleMic}
          disabled={working || rec.state === "requesting"}
          aria-label={recording ? "Stop recording" : "Start recording"}
          title={recording ? "Stop recording" : "Start recording"}
        >
          {recording ? "■" : "🎤"}
        </button>
        <span className="status" role="status">
          {(speech.state === "loading" || busy !== "idle") && <span className="spinner" aria-hidden />} {status}
        </span>
      </div>

      {notice && <p className="notice">{notice}</p>}
      {shownError && (
        <p className="alert" role="alert">
          {shownError}
          <button className="link" onClick={() => (rec.clearError(), setError(null))}>
            Dismiss
          </button>
        </p>
      )}
      {speech.error && (
        <p className="notice" role="alert">
          Couldn't speak this reply: {speech.error} The text is still shown above.
          <button className="link" onClick={speech.clearError}>
            Dismiss
          </button>
        </p>
      )}

      <div className="compose">
        <textarea
          rows={2}
          value={draft}
          placeholder={autoSend ? "Or type a message…" : "Your transcript appears here – edit, then send"}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              sendDraft();
            }
          }}
        />
        <button onClick={sendDraft} disabled={!draft.trim() || working}>
          Send
        </button>
      </div>
      <label className="check">
        <input type="checkbox" checked={autoSend} onChange={(e) => setAutoSend(e.target.checked)} />
        Send automatically after speaking
      </label>

      <fieldset className="speech" aria-label="Voice output">
        <legend>Voice output</legend>
        <label className="check">
          <input
            type="checkbox"
            checked={speech.prefs.autoSpeak && speech.available}
            disabled={!speech.available}
            onChange={(e) => speech.set("autoSpeak", e.target.checked)}
          />
          Speak replies aloud
        </label>
        {!speech.available && (
          <p className="muted small">{speech.unavailableReason} Replies are shown as text.</p>
        )}

        <div className="transport">
          {speech.state === "paused" ? (
            <button onClick={speech.resume} aria-label="Resume speech">
              ▶ Resume
            </button>
          ) : (
            <button onClick={speech.pause} disabled={speech.state !== "speaking"} aria-label="Pause speech">
              ⏸ Pause
            </button>
          )}
          <button onClick={speech.stop} disabled={!speaking} aria-label="Stop speech">
            ■ Stop
          </button>
        </div>

        <div className="sliders">
          <label>
            Volume {Math.round(speech.prefs.volume * 100)}%
            <input
              type="range"
              min={0}
              max={100}
              value={Math.round(speech.prefs.volume * 100)}
              onChange={(e) => speech.set("volume", Number(e.target.value) / 100)}
              aria-label="Volume"
            />
          </label>
          <label>
            Speed {speech.prefs.speed.toFixed(2)}×
            <input
              type="range"
              min={0.7}
              max={1.5}
              step={0.05}
              value={speech.prefs.speed}
              onChange={(e) => speech.set("speed", Number(e.target.value))}
              aria-label="Speech speed"
            />
          </label>
          {speechVoices.length > 1 && (
            <label>
              Voice
              <select
                value={currentVoice}
                onChange={(e) => speech.set("voice", e.target.value)}
                aria-label="Voice"
              >
                {speechVoices.map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <p className="muted small">Speed and voice apply to the next reply.</p>
      </fieldset>
    </section>
  );
}
