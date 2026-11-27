import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isAbort, streamChat, transcribeAudio, type ChatMessage } from "./api";
import type { ConversationsApi, Message } from "./useConversations";
import { uid } from "./useConversations";
import type { Prefs } from "./usePrefs";
import { useRecorder } from "./useRecorder";
import type { SpeechApi } from "./useSpeech";

export type AssistantState = "idle" | "listening" | "processing" | "responding" | "speaking" | "error";
type Phase = "idle" | "transcribing" | "thinking" | "streaming";

/** Keep requests comfortably under the backend's per-request message limit. */
const MAX_HISTORY = 20;

function describeError(e: unknown): string {
  if (!(e instanceof ApiError)) return "Something went wrong.";
  switch (e.code) {
    case "audio_too_short":
      return "That recording was too short – click the microphone, speak, then click it again.";
    case "ollama_unavailable":
      return `${e.message} The AI model is offline.`;
    default:
      return e.message;
  }
}

const toApi = (messages: Message[]): ChatMessage[] =>
  messages
    .filter((m) => m.content.trim() && (m.status === "done" || m.status === "stopped"))
    .map((m) => ({ role: m.role, content: m.content }));

/**
 * The assistant's brain on the client: microphone -> transcription -> streamed chat reply -> voice.
 * It owns the conversation flow and derives ONE state (idle / listening / processing / responding /
 * speaking / error) that the whole UI, and the orb in particular, renders.
 */
export function useAssistant(conv: ConversationsApi, speech: SpeechApi, prefs: Prefs) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [draft, setDraft] = useState("");

  // Latest values for async callbacks (which outlive a render).
  const convRef = useRef(conv);
  convRef.current = conv;
  const speechRef = useRef(speech);
  speechRef.current = speech;
  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;

  const abort = useRef<AbortController | null>(null);
  const epoch = useRef(0); // bumped on cancel / new conversation so late results are ignored
  // The reply currently being written, so cancel() can finalize it (the stale-result guard in ask()
  // deliberately ignores everything after a cancel, including the abort error).
  const writing = useRef<{ id: string; text: string } | null>(null);

  // ------------------------------------------------------------------ chat
  const ask = useCallback(async (text: string) => {
    const myEpoch = epoch.current;
    const ctrl = new AbortController();
    abort.current = ctrl;

    const userMsg: Message = { id: uid(), role: "user", content: text, at: Date.now(), status: "done" };
    const botMsg: Message = { id: uid(), role: "assistant", content: "", at: Date.now(), status: "streaming" };
    const history = toApi([...convRef.current.messages, userMsg]).slice(-MAX_HISTORY);
    convRef.current.append([userMsg, botMsg]);
    setError(null);
    setNotice(null);
    setPhase("thinking");

    let reply = "";
    writing.current = { id: botMsg.id, text: "" };
    try {
      await streamChat(history, {
        signal: ctrl.signal,
        onDelta: (d) => {
          if (epoch.current !== myEpoch) return;
          reply += d;
          if (writing.current) writing.current.text = reply;
          setPhase("streaming");
          convRef.current.patch(botMsg.id, { content: reply });
        },
      });
      if (epoch.current !== myEpoch) return;
      writing.current = null;
      convRef.current.patch(botMsg.id, { content: reply, status: "done", at: Date.now() });
      setPhase("idle");
      // The text is always shown first; then spoken (if voice output is on and available).
      if (reply.trim() && speechRef.current.shouldAutoSpeak()) speechRef.current.speak(reply);
    } catch (e) {
      if (epoch.current !== myEpoch) return; // cancelled: cancel() already finalized the message
      writing.current = null;
      setPhase("idle");
      if (isAbort(e)) {
        if (reply) convRef.current.patch(botMsg.id, { status: "stopped" });
        else convRef.current.remove(botMsg.id);
        return;
      }
      if (reply) convRef.current.patch(botMsg.id, { status: "error" });
      else convRef.current.remove(botMsg.id);
      setError(describeError(e));
    }
  }, []);

  // ------------------------------------------------------------ microphone
  const onRecorded = useCallback(
    async (audio: Blob | null) => {
      if (!audio) {
        setError("No audio was captured. Please try again.");
        return;
      }
      const myEpoch = epoch.current;
      const ctrl = new AbortController();
      abort.current = ctrl;
      setPhase("transcribing");
      try {
        const result = await transcribeAudio(audio, ctrl.signal);
        if (epoch.current !== myEpoch) return;
        if (result.no_speech) {
          setNotice("I didn't hear any speech. Try again a little closer to the microphone.");
          setPhase("idle");
        } else if (prefsRef.current.autoSend) {
          await ask(result.text);
        } else {
          setDraft(result.text); // let the user review / edit before sending
          setPhase("idle");
        }
      } catch (e) {
        if (epoch.current !== myEpoch) return;
        setPhase("idle");
        if (!isAbort(e)) setError(describeError(e));
      }
    },
    [ask],
  );

  const rec = useRecorder(onRecorded);

  // --------------------------------------------------------------- actions
  const clearMessages = useCallback(() => {
    setError(null);
    setNotice(null);
    speechRef.current.clearError();
    rec.clearError();
  }, [rec]);

  /** Abort everything in flight: recording (discarded), transcription, reply generation, speech. */
  const cancel = useCallback(() => {
    epoch.current += 1;
    const w = writing.current; // finalize the half-written reply: keep what was written, mark it stopped
    writing.current = null;
    if (w) {
      if (w.text.trim()) convRef.current.patch(w.id, { status: "stopped" });
      else convRef.current.remove(w.id);
    }
    abort.current?.abort();
    abort.current = null;
    rec.cancel();
    speechRef.current.stop();
    setPhase("idle");
  }, [rec]);

  const startListening = useCallback(() => {
    speechRef.current.unlock(); // a click is the browser's permission to play audio later
    speechRef.current.stop(); // don't talk over the user (and keep the speaker out of the mic)
    clearMessages();
    void rec.start();
  }, [clearMessages, rec]);

  /** The big button: listen / finish listening / cancel, depending on what's happening. */
  const primaryAction = useCallback(() => {
    if (rec.state === "recording") rec.stop();
    else if (rec.state === "requesting") return;
    else if (phase !== "idle") cancel();
    else startListening();
  }, [rec, phase, cancel, startListening]);

  const send = useCallback(
    (text: string) => {
      const t = text.trim();
      if (!t || phase !== "idle" || rec.state !== "idle") return;
      speechRef.current.unlock();
      speechRef.current.stop();
      setDraft("");
      void ask(t);
    },
    [ask, phase, rec.state],
  );

  const newConversation = useCallback(() => {
    cancel();
    clearMessages();
    setDraft("");
    convRef.current.startNew();
  }, [cancel, clearMessages]);

  const clearConversation = useCallback(() => {
    cancel();
    clearMessages();
    setDraft("");
    convRef.current.clearCurrent();
  }, [cancel, clearMessages]);

  const openConversation = useCallback(
    (id: string) => {
      cancel();
      clearMessages();
      setDraft("");
      convRef.current.open(id);
    },
    [cancel, clearMessages],
  );

  const deleteConversation = useCallback(
    (id: string) => {
      if (id === convRef.current.current.id) cancel();
      convRef.current.deleteConversation(id);
    },
    [cancel],
  );

  const replay = useCallback((text: string) => {
    speechRef.current.unlock();
    speechRef.current.speak(text);
  }, []);

  const dismissError = useCallback(() => {
    clearMessages();
  }, [clearMessages]);

  // Escape = stop whatever JARVIS is doing.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && (phase !== "idle" || rec.state !== "idle" || speech.state !== "idle")) cancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cancel, phase, rec.state, speech.state]);

  // ----------------------------------------------------------------- state
  const shownError = error ?? rec.error ?? (speech.error ? `Couldn't speak this reply: ${speech.error}` : null);
  const recording = rec.state === "recording" || rec.state === "requesting";

  const state: AssistantState = shownError
    ? "error"
    : recording
      ? "listening"
      : speech.state === "speaking" || speech.state === "paused"
        ? "speaking"
        : phase === "streaming" || speech.state === "loading"
          ? "responding"
          : phase === "transcribing" || phase === "thinking"
            ? "processing"
            : "idle";

  /** One line explaining what's happening right now. */
  const detail =
    state === "error"
      ? (shownError as string)
      : state === "listening"
        ? rec.state === "requesting"
          ? "Waiting for microphone permission…"
          : "Speak now – click the button when you're done"
        : state === "speaking"
          ? speech.state === "paused"
            ? "Speech paused"
            : "Speaking the reply"
          : state === "responding"
            ? phase === "streaming"
              ? "Writing the reply…"
              : "Preparing the voice…"
            : state === "processing"
              ? phase === "transcribing"
                ? "Transcribing your speech locally…"
                : "Thinking…"
              : notice ?? "Click the microphone to talk, or type a message";

  return {
    state,
    detail,
    phase,
    busy: phase !== "idle",
    notice,
    error: shownError,
    draft,
    setDraft,
    rec,
    primaryAction,
    send,
    cancel,
    replay,
    newConversation,
    clearConversation,
    openConversation,
    deleteConversation,
    dismissError,
    dismissNotice: () => setNotice(null),
  };
}

export type AssistantApi = ReturnType<typeof useAssistant>;
