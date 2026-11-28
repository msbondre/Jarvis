import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, type Suggestion } from "./api";
import { Conversation, type SuggestionHandlers } from "./components/Conversation";
import { Header, systemIssues } from "./components/Header";
import { AutomationBar } from "./components/AutomationBar";
import { BellIcon, BrainIcon, ChatIcon, ListIcon } from "./components/icons";
import { MemoryPanel } from "./components/MemoryPanel";
import { ReminderAlerts } from "./components/ReminderAlerts";
import { Stage } from "./components/Stage";
import { TasksPanel } from "./components/TasksPanel";
import { useAssistant, type AssistantState } from "./useAssistant";
import { useAssistantInfo, useMemories, useSaved, useTasks } from "./useAssistantData";
import { useAutomation } from "./useAutomation";
import { useConversations, type Message } from "./useConversations";
import { usePrefs } from "./usePrefs";
import { useReminders } from "./useReminders";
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

type View = "assistant" | "memory" | "tasks" | "reminders";

export default function App() {
  const { prefs, set } = usePrefs();
  const status = useStatus();
  const speech = useSpeech(prefs, status.tts);
  const conv = useConversations();
  const [view, setView] = useState<View>("assistant");
  const [flash, setFlash] = useState<string | null>(null);
  const flashTimer = useRef<number | undefined>(undefined);
  const say = useCallback((m: string) => {
    setFlash(m);
    window.clearTimeout(flashTimer.current);
    flashTimer.current = window.setTimeout(() => setFlash(null), 6000);
  }, []);

  const online = status.connection === "online" || status.connection === "degraded";
  const memories = useMemories(online);
  const tasks = useTasks(online);
  const saved = useSaved(online);
  const { info, refresh: refreshInfo } = useAssistantInfo(online);

  /** Something may have changed in the database (a command ran, a reminder fired...): reload what is on screen. */
  const refreshAll = useCallback(() => {
    void memories.refresh();
    void tasks.refresh();
    void saved.refresh();
    void refreshInfo();
  }, [memories, tasks, saved, refreshInfo]);
  const refreshRef = useRef(refreshAll);
  refreshRef.current = refreshAll;
  const changed = useCallback(() => refreshRef.current(), []);

  const a = useAssistant(conv, speech, prefs, status.wake, changed);
  const reminders = useReminders(online, prefs, speech, changed);
  const automation = useAutomation(online);

  // ---- answers to "I noticed X, remember it?" and "Remembered automatically. Undo"
  const convRef = useRef(conv);
  convRef.current = conv;
  const sug = useMemo<SuggestionHandlers>(() => {
    const fresh = (m: Message) => convRef.current.messages.find((x) => x.id === m.id);
    const without = (m: Message, s: Suggestion) => {
      const cur = fresh(m);
      if (cur) convRef.current.patch(m.id, { suggestions: (cur.suggestions ?? []).filter((x) => x.text !== s.text) });
    };
    return {
      accept: async (m, s) => {
        try {
          const r = await memories.add(s.text, { category: s.category, source: "suggested" });
          without(m, s);
          say(r.status === "duplicate" ? "I already remembered that." : r.status === "updated" ? "Memory updated." : "Remembered.");
          changed();
        } catch (e) {
          say(e instanceof ApiError ? e.message : "I couldn't save that.");
        }
      },
      dismiss: (m, s) => without(m, s),
      undo: async (m, id) => {
        try {
          await memories.remove(id);
          const cur = fresh(m);
          if (cur) convRef.current.patch(m.id, { actions: (cur.actions ?? []).filter((x) => x.memory?.id !== id) });
          say("Forgotten.");
          changed();
        } catch (e) {
          say(e instanceof ApiError ? e.message : "I couldn't undo that.");
        }
      },
    };
  }, [memories.add, memories.remove, say, changed]);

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

  const overdueOf = (kind: "task" | "reminder") => tasks.items.filter((t) => t.kind === kind && t.overdue).length;
  const tabs: { id: View; label: string; icon: ReactNode; count?: number; warn?: number }[] = [
    { id: "assistant", label: "Assistant", icon: <ChatIcon size={16} /> },
    { id: "memory", label: "Memory", icon: <BrainIcon size={16} />, count: memories.items.length },
    { id: "tasks", label: "Tasks", icon: <ListIcon size={16} />, count: tasks.counts.tasks_open, warn: overdueOf("task") },
    { id: "reminders", label: "Reminders", icon: <BellIcon size={16} />, count: tasks.counts.reminders_open, warn: overdueOf("reminder") },
  ];

  return (
    <div className="shell" data-state={state}>
      <Header status={status} conv={conv} a={a} prefs={prefs} setPref={set} saved={saved} />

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

      <nav className="tabs" role="tablist" aria-label="Sections">
        {tabs.map((t) => (
          <button
            key={t.id}
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={view === t.id}
            aria-controls={`view-${t.id}`}
            className={`tab ${view === t.id ? "on" : ""}`}
            onClick={() => setView(t.id)}
          >
            {t.icon}
            <span>{t.label}</span>
            {t.count !== undefined && t.count > 0 && <span className="count">{t.count}</span>}
            {t.warn !== undefined && t.warn > 0 && (
              <span className="count warn" title={`${t.warn} overdue`}>
                {t.warn} overdue
              </span>
            )}
          </button>
        ))}
        {flash && (
          <span className="flash" role="status">
            {flash}
          </span>
        )}
      </nav>

      <AutomationBar run={automation.run} stopping={automation.stopping} onStop={automation.stop} onDismiss={automation.dismiss} />
      <ReminderAlerts alerts={reminders.alerts} onDismiss={reminders.dismiss} onSnooze={reminders.snooze} onComplete={reminders.complete} />

      <main className={`main ${view === "assistant" ? "" : "hidden-view"}`} id="view-assistant" role="tabpanel" aria-labelledby="tab-assistant">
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
        <Conversation a={a} messages={conv.messages} canSpeak={speech.available} sendDisabled={offline} sug={sug} />
      </main>

      {view === "memory" && (
        <main className="main single" id="view-memory" role="tabpanel" aria-labelledby="tab-memory">
          <MemoryPanel data={memories} info={info} prefs={prefs} setPref={set} onChanged={changed} />
        </main>
      )}
      {view === "tasks" && (
        <main className="main single" id="view-tasks" role="tabpanel" aria-labelledby="tab-tasks">
          <TasksPanel kind="task" data={tasks} info={info} live={reminders.connected} onChanged={changed} />
        </main>
      )}
      {view === "reminders" && (
        <main className="main single" id="view-reminders" role="tabpanel" aria-labelledby="tab-reminders">
          <TasksPanel kind="reminder" data={tasks} info={info} live={reminders.connected} onChanged={changed} />
        </main>
      )}

    </div>
  );
}
