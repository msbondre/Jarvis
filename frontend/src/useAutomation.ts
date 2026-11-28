// Live automation status: the server pushes a snapshot of the current run every time a step changes. Provides the Stop control.
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchAutomation, isAbort, listenEvents, stopAutomation, type AutomationRun } from "./api";

export function useAutomation(online: boolean) {
  const [run, setRun] = useState<AutomationRun | null>(null);
  const [stopping, setStopping] = useState(false);
  const hideTimer = useRef<number | undefined>(undefined);

  const show = useCallback((r: AutomationRun) => {
    setRun(r);
    window.clearTimeout(hideTimer.current);
    if (r.status === "done") hideTimer.current = window.setTimeout(() => setRun((cur) => (cur?.id === r.id ? null : cur)), 6000); // a success tidies itself away
    if (r.status !== "running") setStopping(false);
  }, []);

  useEffect(() => {
    if (!online) return;
    const ctrl = new AbortController();
    fetchAutomation().then((i) => i.current && show(i.current)).catch(() => {}); // pick up a run that started before this window opened
    let delay = 1500;
    (async () => {
      while (!ctrl.signal.aborted) {
        try {
          await listenEvents((ev) => {
            if (ev.type === "ready") delay = 1500;
            else if (ev.type === "automation") show(ev.run as AutomationRun);
          }, ctrl.signal);
        } catch (e) {
          if (isAbort(e)) return;
        }
        await new Promise((r) => setTimeout(r, delay));
        delay = Math.min(delay * 2, 15000);
      }
    })();
    return () => {
      ctrl.abort();
      window.clearTimeout(hideTimer.current);
    };
  }, [online, show]);

  const stop = useCallback(async () => {
    setStopping(true);
    try {
      const r = await stopAutomation();
      if (r.run) show(r.run);
    } catch {
      /* the backend may be gone: nothing is running then either */
    } finally {
      setStopping(false);
    }
  }, [show]);

  // Esc is the keyboard emergency stop while an automation is running.
  const runningRef = useRef(false);
  runningRef.current = run?.status === "running";
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && runningRef.current) void stop();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [stop]);

  const dismiss = useCallback(() => setRun(null), []);
  return { run, stopping, stop, dismiss };
}
