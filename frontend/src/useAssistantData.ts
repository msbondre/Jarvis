// Data hooks for Phase 7: memories, tasks/reminders, saved conversations and the assistant's status.
// Each keeps one list in memory, reloads it after every change, and exposes a plain message when it fails.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  addMemory,
  addTask,
  clearCompleted,
  deleteMemory,
  deleteSavedConversation,
  deleteTask,
  editMemory,
  editTask,
  fetchAssistantStatus,
  fetchConversations,
  fetchMemories,
  fetchTasks,
  snoozeTask,
  type AssistantStatus,
  type MemoryItem,
  type SavedConversationSummary,
  type TaskCounts,
  type TaskInput,
  type TaskItem,
} from "./api";

export const messageOf = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong.");

/** Reload `load` now, whenever `online` flips on, and every `everyMs` while visible. */
function useReload(load: () => Promise<void>, online: boolean, everyMs: number) {
  useEffect(() => {
    if (!online) return;
    void load();
    const t = window.setInterval(() => {
      if (!document.hidden) void load();
    }, everyMs);
    return () => window.clearInterval(t);
  }, [load, online, everyMs]);
}

// ------------------------------------------------------------------------- status
export function useAssistantInfo(online: boolean) {
  const [info, setInfo] = useState<AssistantStatus | null>(null);
  const refresh = useCallback(async () => {
    try {
      setInfo(await fetchAssistantStatus());
    } catch {
      /* the connection banner already says so */
    }
  }, []);
  useReload(refresh, online, 30_000);
  return { info, refresh };
}

// ------------------------------------------------------------------------ memories
export function useMemories(online: boolean) {
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const r = await fetchMemories();
      setItems(r.items);
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setLoaded(true);
    }
  }, []);
  useReload(refresh, online, 30_000);

  /** Every mutation reloads the list afterwards, so the screen always shows what is really stored. */
  const wrap = useCallback(
    <A extends unknown[], R>(fn: (...a: A) => Promise<R>) =>
      async (...a: A) => {
        try {
          return await fn(...a);
        } finally {
          void refresh();
        }
      },
    [refresh],
  );
  const ops = useMemo(
    () => ({
      add: wrap(addMemory),
      edit: wrap(editMemory),
      remove: wrap(deleteMemory),
    }),
    [wrap],
  );
  return { items, loaded, error, refresh, ...ops };
}

// ------------------------------------------------------------------------- tasks
const ZERO: TaskCounts = { tasks_open: 0, tasks_done: 0, reminders_open: 0, reminders_done: 0, overdue: 0 };

export function useTasks(online: boolean) {
  const [raw, setRaw] = useState<TaskItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now());

  const refresh = useCallback(async () => {
    try {
      const r = await fetchTasks();
      setRaw(r.items);
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setLoaded(true);
    }
  }, []);
  useReload(refresh, online, 20_000);
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 15_000); // "overdue" turns on by itself, with no reload
    return () => window.clearInterval(t);
  }, []);

  const items = useMemo(
    () => raw.map((t) => ({ ...t, overdue: t.status === "open" && !!t.due_at && Date.parse(t.due_at) < now })),
    [raw, now],
  );
  const counts = useMemo<TaskCounts>(() => {
    const c = { ...ZERO };
    for (const t of items) {
      if (t.kind === "task") t.status === "open" ? c.tasks_open++ : c.tasks_done++;
      else t.status === "open" ? c.reminders_open++ : c.reminders_done++;
      if (t.overdue) c.overdue++;
    }
    return c;
  }, [items]);

  const wrap = useCallback(
    <A extends unknown[], R>(fn: (...a: A) => Promise<R>) =>
      async (...a: A) => {
        try {
          return await fn(...a);
        } finally {
          void refresh();
        }
      },
    [refresh],
  );
  const ops = useMemo(
    () => ({
      add: wrap((t: TaskInput) => addTask(t)),
      edit: wrap(editTask),
      remove: wrap(deleteTask),
      snooze: wrap(snoozeTask),
      clearDone: wrap(clearCompleted),
    }),
    [wrap],
  );
  return { items, counts, loaded, error, refresh, ...ops };
}

// ------------------------------------------------------------ saved conversations
export function useSaved(online: boolean) {
  const [enabled, setEnabled] = useState(true);
  const [items, setItems] = useState<SavedConversationSummary[]>([]);
  const alive = useRef(true);
  useEffect(() => () => void (alive.current = false), []);

  const refresh = useCallback(async () => {
    try {
      const r = await fetchConversations();
      if (!alive.current) return;
      setEnabled(r.enabled);
      setItems(r.items);
    } catch {
      /* offline: keep what we have */
    }
  }, []);
  useReload(refresh, online, 60_000);

  const remove = useCallback(
    async (id: string) => {
      try {
        await deleteSavedConversation(id);
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) throw e; // already gone is fine
      } finally {
        void refresh();
      }
    },
    [refresh],
  );
  return { enabled, items, refresh, remove };
}
