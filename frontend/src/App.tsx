import { useEffect } from "react";
import { Conversation } from "./components/Conversation";
import { Header, systemIssues } from "./components/Header";
import { Stage } from "./components/Stage";
import { useAssistant, type AssistantState } from "./useAssistant";
import { useConversations } from "./useConversations";
import { usePrefs } from "./usePrefs";
import { useSpeech } from "./useSpeech";
import { useStatus } from "./useStatus";

const TITLES: Record<AssistantState, string> = {
  idle: "Idle",
  waiting: "Waiting for wake word",
  wakeword: "Wake word detected",
  listening: "Listening",
  processing: "Processing",
  responding: "Responding",
  speaking: "Speaking",
  error: "Error",
};

export default function App() {
  const { prefs, set } = usePrefs();
  const status = useStatus();
  const speech = useSpeech(prefs, status.tts);
  const conv = useConversations();
  const a = useAssistant(conv, speech, prefs, status.wake);

  const offline = status.connection === "offline";
  const issues = systemIssues(status);
  const handsFreeBlockedReason = offline
    ? "The backend is offline."
    : !status.wake
      ? "Wake-word status is unavailable."
      : !status.wake.enabled
        ? "The wake word is turned off on the server (JARVIS_WAKE_ENABLED)."
        : status.stt && !status.stt.installed
          ? "Speech recognition is not installed."
          : status.wake.in_use && !a.wake.active
            ? "Another JARVIS window is already listening for the wake word."
            : null;

  // The shell overrides the assistant's state when the backend itself is unreachable.
  const state: AssistantState = offline ? "error" : a.state;
  const detail = offline ? "Cannot reach the JARVIS backend – reconnecting…" : a.detail;
  const micBlockedReason = offline
    ? "The backend is offline."
    : status.stt && !status.stt.installed
      ? "Speech recognition is not installed."
      : null;

  useEffect(() => {
    document.title = `JARVIS · ${TITLES[state]}`;
  }, [state]);

  return (
    <div className="shell" data-state={state}>
      <Header status={status} conv={conv} a={a} prefs={prefs} setPref={set} />

      {offline && (
        <div className="banner bad" role="alert">
          <strong>Backend offline.</strong> JARVIS can't reach its local server. Retrying automatically…
        </div>
      )}
      {!offline && issues.length > 0 && (
        <div className="banner warn" role="status">
          {issues.map((i) => (
            <span key={i}>{i}</span>
          ))}
        </div>
      )}

      <main className="main">
        <Stage
          a={a}
          speech={speech}
          state={state}
          detail={detail}
          volume={prefs.volume}
          onVolume={(v) => set("volume", v)}
          micBlockedReason={micBlockedReason}
          handsFreeBlockedReason={handsFreeBlockedReason}
        />
        <Conversation a={a} messages={conv.messages} canSpeak={speech.available} sendDisabled={offline} />
      </main>
    </div>
  );
}
