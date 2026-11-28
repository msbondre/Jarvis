import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  deleteSavedConversation,
  fetchConversation,
  isAbort,
  streamChat,
  transcribeAudio,
  type ChatMessage,
  type WakeStatus,
} from "./api";
import type { Conversation, ConversationsApi, Message } from "./useConversations";
import { uid } from "./useConversations";
import type { Prefs } from "./usePrefs";
import { useRecorder } from "./useRecorder";
import type { SpeechApi } from "./useSpeech";
import { useWakeWord } from "./wake/useWakeWord";

export type AssistantState =
  | "idle" // nothing happening, microphone off
  | "waiting" // hands-free: microphone open, waiting for the wake word
  | "wakeword" // the wake word was just heard
  | "listening" // recording the user's voice
  | "processing" // transcribing / waiting for the first word of the reply
  | "responding" // the reply is streaming in (or the voice is being prepared)
  | "speaking"
  | "error";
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
 * The assistant's brain on the client: microphone (button or wake word) -> transcription -> streamed chat
 * reply -> voice. It owns the conversation flow and derives ONE state that the whole UI, and the orb in
 * particular, renders.
 */
export function useAssistant(
  conv: ConversationsApi,
  speech: SpeechApi,
  prefs: Prefs,
  wakeStatus: WakeStatus | null,
  /** Called after a turn that may have changed memories, tasks or saved history, so the other screens reload. */
  onDataChanged: () => void = () => {},
) {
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
  const changedRef = useRef(onDataChanged);
  changedRef.current = onDataChanged;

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
    const p = prefsRef.current;
    try {
      const { source } = await streamChat(history, {
        signal: ctrl.signal,
        conversationId: convRef.current.current.id,
        messageId: userMsg.id,
        learning: p.learning || undefined,
        memory: p.useMemory,
        save: p.saveHistory,
        web: p.web || undefined,
        onTools: (tools, awaiting, choices) => {
          if (epoch.current !== myEpoch) return;
          convRef.current.patch(botMsg.id, { tools, awaiting: awaiting as Message["awaiting"], choices });
        },
        onSources: (sources) => {
          if (epoch.current !== myEpoch) return;
          convRef.current.patch(botMsg.id, { sources });
        },
        onActions: (actions) => {
          if (epoch.current !== myEpoch) return;
          convRef.current.patch(botMsg.id, { actions });
        },
        onSuggestions: (suggestions) => {
          if (epoch.current !== myEpoch) return;
          convRef.current.patch(botMsg.id, { suggestions });
        },
        onMemories: (memories) => {
          if (epoch.current !== myEpoch) return;
          convRef.current.patch(botMsg.id, { memories });
        },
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
      convRef.current.patch(botMsg.id, { content: reply, status: "done", at: Date.now(), source });
      setPhase("idle");
      changedRef.current(); // a command may have saved a memory / reminder; the turn is now in History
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

  // ---------------------------------------------------- transcription (both mic paths)
  /** `handsFree`: a command captured after the wake word - always sent straight away (no review step). */
  const onRecorded = useCallback(
    async (audio: Blob | null, handsFree = false) => {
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
          setNotice(
            handsFree
              ? "I didn't catch a command – that may have been noise. Say the wake word to try again."
              : "I didn't hear any speech. Try again a little closer to the microphone.",
          );
          setPhase("idle");
        } else if (handsFree || prefsRef.current.autoSend) {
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

  // ------------------------------------------------- hands-free (wake word)
  // The wake hook is created here (the assistant owns the flow) but its callbacks need functions defined
  // below, so they are reached through refs that are filled in right after.
  const cancelWorkRef = useRef<() => void>(() => {});
  const recordedRef = useRef<(wav: Blob, handsFree: boolean) => void>(() => {});
  const phraseRef = useRef("");
  const wake = useWakeWord(wakeStatus, prefs, {
    onWake: () => cancelWorkRef.current(), // saying the wake word interrupts whatever JARVIS was doing
    onCommand: (wav) => recordedRef.current(wav, true),
    onNoCommand: () => setNotice(`I didn't hear a command. Say "${phraseRef.current || "the wake word"}" to try again.`),
    onError: (m) => setError(m),
  });
  phraseRef.current = wake.phrase;

  // --------------------------------------------------------------- actions
  const clearMessages = useCallback(() => {
    setError(null);
    setNotice(null);
    speechRef.current.clearError();
    rec.clearError();
  }, [rec]);

  /** Abort JARVIS's own work: transcription, reply generation, speech, and a manual recording. */
  const cancelWork = useCallback(() => {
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
  cancelWorkRef.current = () => {
    cancelWork();
    clearMessages();
  };
  recordedRef.current = (wav, handsFree) => void onRecorded(wav, handsFree);

  /** Abort everything, including a hands-free command that is being captured. */
  const cancel = useCallback(() => {
    cancelWork();
    wake.abortCommand();
  }, [cancelWork, wake]);

  const startListening = useCallback(() => {
    speechRef.current.unlock(); // a click is the browser's permission to play audio later
    speechRef.current.stop(); // don't talk over the user (and keep the speaker out of the mic)
    clearMessages();
    void rec.start();
  }, [clearMessages, rec]);

  /** The big button: listen / finish listening / cancel, depending on what's happening. */
  const primaryAction = useCallback(() => {
    if (wake.active) {
      // Hands-free is on, so the microphone is already open: reuse it (never open a second one).
      if (wake.phase === "capturing") wake.finishCommand();
      else if (wake.phase === "detected" || phase !== "idle" || speech.state !== "idle") cancel();
      else {
        speechRef.current.unlock();
        clearMessages();
        wake.beginCommand();
      }
      return;
    }
    if (rec.state === "recording") rec.stop();
    else if (rec.state === "requesting") return;
    else if (phase !== "idle") cancel();
    else startListening();
  }, [wake, rec, phase, speech.state, cancel, startListening, clearMessages]);

  const send = useCallback(
    (text: string) => {
      const t = text.trim();
      if (!t || phase !== "idle" || rec.state !== "idle" || wake.phase === "capturing" || wake.phase === "detected") return;
      speechRef.current.unlock();
      speechRef.current.stop();
      setDraft("");
      void ask(t);
    },
    [ask, phase, rec.state, wake.phase],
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
    const id = convRef.current.current.id;
    convRef.current.clearCurrent();
    // "Clear" means gone, so the saved copy goes too (a 404 just means it was never saved).
    void deleteSavedConversation(id).catch(() => {}).finally(() => changedRef.current());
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

  /** Open a conversation that is saved on this computer but not loaded in this window. */
  const openSaved = useCallback(
    async (id: string) => {
      cancel();
      clearMessages();
      setDraft("");
      if (convRef.current.history.some((c) => c.id === id)) {
        convRef.current.open(id);
        return;
      }
      try {
        const saved = await fetchConversation(id);
        const c: Conversation = {
          id: saved.id,
          title: saved.title,
          updatedAt: Date.now(),
          messages: saved.messages.map((m) => ({
            id: m.id,
            role: m.role,
            content: m.content,
            at: Date.parse(m.created_at) || Date.now(),
            status: m.status,
          })),
        };
        convRef.current.importConversation(c);
      } catch (e) {
        setError(describeError(e));
      }
    },
    [cancel, clearMessages],
  );

  const deleteConversation = useCallback(
    async (id: string) => {
      if (id === convRef.current.current.id) cancel();
      convRef.current.deleteConversation(id);
      try {
        await deleteSavedConversation(id);
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) setError(describeError(e));
      }
      changedRef.current();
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

  /** Turning hands-free off also drops anything half-done, so nothing is left running in the background. */
  const disableHandsFree = useCallback(() => {
    wake.disable();
    cancelWork();
  }, [wake, cancelWork]);

  // Escape = stop whatever JARVIS is doing.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const busy = phase !== "idle" || rec.state !== "idle" || speech.state !== "idle" || wake.phase === "capturing" || wake.phase === "detected";
      if (e.key === "Escape" && busy) cancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cancel, phase, rec.state, speech.state, wake.phase]);

  // The wake word is only listened for while JARVIS is idle (otherwise its own voice, or the middle of a
  // conversation, could trigger it). With "barge-in" on, it may interrupt JARVIS while speaking, but only
  // on a much more confident match.
  const bargeIn = prefs.wakeBargeIn ? prefs.wakeBargeIn === "on" : (wakeStatus?.barge_in ?? false);
  const speakingNow = speech.state === "speaking" || speech.state === "paused";
  const busyNow = phase !== "idle" || speech.state !== "idle" || rec.state !== "idle";
  const setGate = wake.setGate;
  useEffect(() => {
    if (!wake.active) return;
    setGate(!busyNow ? "open" : speakingNow && bargeIn ? "strict" : "closed");
  }, [wake.active, busyNow, speakingNow, bargeIn, setGate]);

  // A hint ("I didn't hear a command") fades by itself while hands-free is on: nobody is there to dismiss it.
  useEffect(() => {
    if (!notice || !wake.active) return;
    const t = window.setTimeout(() => setNotice(null), 7000);
    return () => window.clearTimeout(t);
  }, [notice, wake.active]);

  // ----------------------------------------------------------------- state
  const shownError = error ?? rec.error ?? (speech.error ? `Couldn't speak this reply: ${speech.error}` : null);
  const recording = rec.state === "recording" || rec.state === "requesting";
  const capturing = wake.phase === "capturing";

  const state: AssistantState = shownError
    ? "error"
    : wake.phase === "detected"
      ? "wakeword"
      : recording || capturing
        ? "listening"
        : speech.state === "speaking" || speech.state === "paused"
          ? "speaking"
          : phase === "streaming" || speech.state === "loading"
            ? "responding"
            : phase === "transcribing" || phase === "thinking" || wake.phase === "starting"
              ? "processing"
              : wake.active
                ? "waiting"
                : "idle";

  const phrase = wake.phrase || wakeStatus?.phrase || "the wake word";

  /** One line explaining what's happening right now. */
  const detail =
    state === "error"
      ? (shownError as string)
      : state === "wakeword"
        ? "Yes? I'm listening…"
        : state === "listening"
          ? capturing
            ? "Speak your question – I'll stop when you pause"
            : rec.state === "requesting"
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
                ? wake.phase === "starting"
                  ? "Starting hands-free listening…"
                  : phase === "transcribing"
                    ? "Transcribing your speech locally…"
                    : "Thinking…"
                : state === "waiting"
                  ? (notice ?? `Say "${phrase}", then your question`)
                  : (notice ?? "Click the microphone to talk, or type a message");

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
    wake,
    phrase,
    primaryAction,
    send,
    cancel,
    replay,
    newConversation,
    clearConversation,
    openConversation,
    openSaved,
    deleteConversation,
    dismissError,
    dismissNotice: () => setNotice(null),
    enableHandsFree: wake.enable,
    disableHandsFree,
  };
}

export type AssistantApi = ReturnType<typeof useAssistant>;
