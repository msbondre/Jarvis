import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, sendChat, transcribeAudio, type ChatMessage } from "./api";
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
      if (epoch.current === myEpoch) setMessages([...history, reply.message]);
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

  const toggleMic = () => {
    setNotice(null);
    setError(null);
    if (recording) rec.stop();
    else if (!working && rec.state === "idle") void rec.start();
  };

  const sendDraft = () => {
    const text = draft.trim();
    if (!text || working) return;
    setDraft("");
    setError(null);
    setNotice(null);
    void ask(text);
  };

  const clear = () => {
    epoch.current += 1;
    setMessages([]);
    setBusy("idle");
    setError(null);
    setNotice(null);
    setDraft("");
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
            : "Click the microphone and speak";

  const shownError = rec.error ?? error;

  return (
    <section className="card voice">
      <div className="voice-head">
        <h2>Talk to JARVIS</h2>
        <button className="link" onClick={clear} disabled={!messages.length && !working}>
          Clear
        </button>
      </div>

      <div className="log" aria-live="polite">
        {messages.length === 0 && <p className="muted">Your conversation will appear here.</p>}
        {messages.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>
            <span className="who">{m.role === "user" ? "You" : "JARVIS"}</span>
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
          {status}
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
    </section>
  );
}
