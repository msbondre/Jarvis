import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ChatAction, Source, Suggestion, ToolRun } from "./api";

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  at: number; // epoch ms
  status: "done" | "streaming" | "stopped" | "error";
  source?: "command" | "model" | "tool" | "web"; // who produced it: JARVIS itself (command/tool), the internet (web) or the local model
  tools?: ToolRun[]; // tools used for this reply and their outcome
  sources?: Source[]; // links, when the answer came from the internet
  awaiting?: "confirmation" | "clarification" | "choice" | null; // JARVIS asked you a question and is waiting
  choices?: string[]; // for "choice": the options, shown as numbered buttons
  suggestions?: Suggestion[]; // facts offered for memory, not yet answered
  actions?: ChatAction[]; // things JARVIS really did (shown only when automatic)
  memories?: { id: number; text: string }[]; // memories that were given to the model for this reply
}

export interface Conversation {
  id: string;
  title: string;
  messages: Message[];
  updatedAt: number;
}

interface Store {
  currentId: string;
  items: Conversation[]; // includes the current one
}

// sessionStorage = the working copy for this tab / window. The server keeps the durable copy (History).
const KEY = "jarvis.session.v1";
const MAX_ITEMS = 20;

// Ids are also sent to the server, which accepts 8-64 letters, digits, "-" and "_".
export const uid = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

const blank = (): Conversation => ({ id: uid(), title: "New conversation", messages: [], updatedAt: Date.now() });

function load(): Store {
  try {
    const raw = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as Store | null;
    if (raw && Array.isArray(raw.items) && raw.items.length && raw.items.some((c) => c.id === raw.currentId)) {
      // a reply that was still streaming when the page closed can't continue: mark it stopped
      for (const c of raw.items) for (const m of c.messages) if (m.status === "streaming") m.status = "stopped";
      return raw;
    }
  } catch {
    /* storage unavailable or corrupt: start fresh */
  }
  const first = blank();
  return { currentId: first.id, items: [first] };
}

const titleOf = (messages: Message[]) => {
  const first = messages.find((m) => m.role === "user")?.content.trim();
  return first ? (first.length > 44 ? first.slice(0, 43) + "…" : first) : "New conversation";
};

/** The current conversation plus earlier ones from this session. All client-side, never sent anywhere. */
export function useConversations() {
  const [store, setStore] = useState<Store>(load);

  // Persist (debounced: a streaming reply updates many times a second).
  const writeTimer = useRef<number | undefined>(undefined);
  useEffect(() => {
    window.clearTimeout(writeTimer.current);
    writeTimer.current = window.setTimeout(() => {
      try {
        sessionStorage.setItem(KEY, JSON.stringify(store));
      } catch {
        /* ignore */
      }
    }, 400);
    return () => window.clearTimeout(writeTimer.current);
  }, [store]);

  const current = useMemo(() => store.items.find((c) => c.id === store.currentId)!, [store]);

  const mutateCurrent = useCallback((fn: (c: Conversation) => Conversation) => {
    setStore((s) => ({
      ...s,
      items: s.items.map((c) => (c.id === s.currentId ? { ...fn(c), updatedAt: Date.now() } : c)),
    }));
  }, []);

  const append = useCallback(
    (msgs: Message[]) =>
      mutateCurrent((c) => {
        const messages = [...c.messages, ...msgs];
        return { ...c, messages, title: titleOf(messages) };
      }),
    [mutateCurrent],
  );

  const patch = useCallback(
    (id: string, p: Partial<Message>) =>
      mutateCurrent((c) => ({ ...c, messages: c.messages.map((m) => (m.id === id ? { ...m, ...p } : m)) })),
    [mutateCurrent],
  );

  const remove = useCallback(
    (id: string) => mutateCurrent((c) => ({ ...c, messages: c.messages.filter((m) => m.id !== id) })),
    [mutateCurrent],
  );

  /** Start a fresh conversation. The old one stays available in History for this session. */
  const startNew = useCallback(() => {
    setStore((s) => {
      const cur = s.items.find((c) => c.id === s.currentId)!;
      if (cur.messages.length === 0) return s; // already empty
      const fresh = blank();
      return { currentId: fresh.id, items: [fresh, ...s.items].slice(0, MAX_ITEMS) };
    });
  }, []);

  /** Throw away the current conversation entirely (it does NOT go to History). */
  const clearCurrent = useCallback(() => {
    mutateCurrent((c) => ({ ...c, messages: [], title: "New conversation" }));
  }, [mutateCurrent]);

  /** Bring a conversation saved on the server into this window and show it. */
  const importConversation = useCallback((c: Conversation) => {
    setStore((s) => ({
      currentId: c.id,
      items: [c, ...s.items.filter((x) => x.id !== c.id)].slice(0, MAX_ITEMS),
    }));
  }, []);

  const open = useCallback((id: string) => setStore((s) => (s.items.some((c) => c.id === id) ? { ...s, currentId: id } : s)), []);

  const deleteConversation = useCallback((id: string) => {
    setStore((s) => {
      const items = s.items.filter((c) => c.id !== id);
      if (items.length === 0) {
        const fresh = blank();
        return { currentId: fresh.id, items: [fresh] };
      }
      return { currentId: s.currentId === id ? items[0].id : s.currentId, items };
    });
  }, []);

  return {
    current,
    messages: current.messages,
    history: store.items.filter((c) => c.messages.length > 0),
    append,
    patch,
    remove,
    startNew,
    clearCurrent,
    open,
    importConversation,
    deleteConversation,
  };
}

export type ConversationsApi = ReturnType<typeof useConversations>;
