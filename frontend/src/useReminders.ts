// Live reminders: the server pushes an event the moment one comes due; this shows it, plays a chime and
// (optionally) reads it aloud. It reconnects by itself if the connection drops.
import { useCallback, useEffect, useRef, useState } from "react";
import { editTask, fetchTasks, isAbort, listenEvents, snoozeTask, type TaskItem } from "./api";
import type { Prefs } from "./usePrefs";
import type { SpeechApi } from "./useSpeech";

export interface Alert {
  key: string;
  kind: "reminder" | "info";
  task?: TaskItem;
  late?: boolean;
  text: string;
  at: number;
}

let audio: AudioContext | null = null;
/** Two soft notes. Browsers only allow sound after the user has interacted with the page; if not, it is skipped. */
function chime() {
  try {
    audio ??= new (window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext)();
    void audio.resume();
    const t0 = audio.currentTime;
    [880, 1175].forEach((freq, i) => {
      const osc = audio!.createOscillator();
      const gain = audio!.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t0 + i * 0.18);
      gain.gain.exponentialRampToValueAtTime(0.18, t0 + i * 0.18 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + i * 0.18 + 0.5);
      osc.connect(gain).connect(audio!.destination);
      osc.start(t0 + i * 0.18);
      osc.stop(t0 + i * 0.18 + 0.55);
    });
  } catch {
    /* no audio available */
  }
}

export function useReminders(online: boolean, prefs: Prefs, speech: SpeechApi, onChange: () => void) {
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [connected, setConnected] = useState(false);
  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;
  const speechRef = useRef(speech);
  speechRef.current = speech;
  const changeRef = useRef(onChange);
  changeRef.current = onChange;
  const caughtUp = useRef(new Set<number>()); // reminders already shown as a catch-up alert in this window

  useEffect(() => {
    if (!online) {
      setConnected(false);
      return;
    }
    const ctrl = new AbortController();
    let delay = 1500;
    // A reminder that came due while no window was open (JARVIS was off, or this window was closed) already fired
    // as a Windows notification, but nobody saw it here: show it now, once, until it is answered.
    const catchUp = async () => {
      try {
        const missed = (await fetchTasks()).items.filter(
          (t) => t.kind === "reminder" && t.status === "open" && t.notified_at && t.due_at && Date.parse(t.due_at) < Date.now() && !caughtUp.current.has(t.id),
        );
        if (ctrl.signal.aborted || missed.length === 0) return;
        missed.forEach((t) => caughtUp.current.add(t.id));
        setAlerts((a) => [
          ...missed.slice(0, 5).map((task) => ({ key: `late-${task.id}`, kind: "reminder" as const, task, late: true, text: task.title, at: Date.now() })),
          ...a.filter((x) => !missed.some((t) => x.task?.id === t.id)),
        ].slice(0, 6));
      } catch {
        /* the next reconnect tries again */
      }
    };
    const run = async () => {
      while (!ctrl.signal.aborted) {
        try {
          await listenEvents((ev) => {
            if (ev.type === "ready") {
              setConnected(true);
              delay = 1500;
              changeRef.current(); // catch up on anything that fired while we were disconnected
              void catchUp();
            } else if (ev.type === "reminder_due") {
              const task = ev.task as TaskItem;
              caughtUp.current.add(task.id); // already shown live: a reconnect must not show it again
              setAlerts((a) => [{ key: `${task.id}-${Date.now()}`, kind: "reminder" as const, task, late: !!ev.late, text: task.title, at: Date.now() }, ...a].slice(0, 6));
              if (prefsRef.current.reminderSound) chime();
              if (prefsRef.current.speakReminders && speechRef.current.available) {
                speechRef.current.speak(`${ev.late ? "Overdue reminder" : "Reminder"}: ${task.title}`);
              }
              changeRef.current();
            } else if (ev.type === "test_notification") {
              setAlerts((a) => [{ key: `test-${Date.now()}`, kind: "info" as const, text: String(ev.message ?? "Test notification"), at: Date.now() }, ...a].slice(0, 6));
              if (prefsRef.current.reminderSound) chime();
            }
          }, ctrl.signal);
        } catch (e) {
          if (isAbort(e)) return;
        }
        setConnected(false);
        await new Promise((r) => setTimeout(r, delay));
        delay = Math.min(delay * 2, 15000);
      }
    };
    void run();
    return () => ctrl.abort();
  }, [online]);

  const dismiss = useCallback((key: string) => setAlerts((a) => a.filter((x) => x.key !== key)), []);
  const snooze = useCallback(
    async (alert: Alert, minutes: number) => {
      if (!alert.task) return;
      try {
        await snoozeTask(alert.task.id, minutes);
        dismiss(alert.key);
      } finally {
        changeRef.current();
      }
    },
    [dismiss],
  );
  const complete = useCallback(
    async (alert: Alert) => {
      if (!alert.task) return;
      try {
        await editTask(alert.task.id, { status: "done" });
        dismiss(alert.key);
      } finally {
        changeRef.current();
      }
    },
    [dismiss],
  );
  return { alerts, connected, dismiss, snooze, complete };
}
