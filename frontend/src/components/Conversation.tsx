import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { AssistantApi } from "../useAssistant";
import type { Message } from "../useConversations";
import type { Suggestion, ToolRun } from "../api";
import { ArrowDownIcon, CheckIcon, SendIcon, TrashIcon, VolumeIcon, XIcon } from "./icons";

const SUGGESTIONS = ["What's the capital of France?", "Remind me to stretch in 30 minutes", "What do you remember about me?"];

const safeHost = (url: string) => {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
};

const time = (at: number) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const full = (at: number) => new Date(at).toLocaleString();

export interface SuggestionHandlers {
  accept: (m: Message, s: Suggestion) => void;
  dismiss: (m: Message, s: Suggestion) => void;
  undo: (m: Message, memoryId: number) => void;
}

const TOOL_LABEL: Record<string, string> = {
  "app.launch": "App",
  "app.close": "App",
  "app.force_close": "App",
  "apps.running": "Apps",
  "window.active": "Window",
  "system.open": "Open",
  "system.volume": "Volume",
  "system.lock": "Lock",
  "files.create_folder": "Files",
  "files.create_file": "Files",
  "files.rename": "Files",
  "files.move": "Files",
  "files.copy": "Files",
  "files.trash": "Files",
  "files.read": "Files",
  "files.search_content": "File search",
  "files.organize": "Files",
  "files.undo": "Files",
  "browser.open": "Browser",
  "browser.read": "Browser",
  "browser.click": "Browser",
  "browser.type": "Browser",
  "browser.close": "Browser",
  "desktop.type": "Keyboard",
  "desktop.press": "Keyboard",
  "desktop.click": "Mouse",
  "automation.workflow": "Workflow",
  "automation.stop": "Stop",
  "datetime.now": "Clock",
  "system.info": "System info",
  "files.search": "File search",
  "memory.search": "Memory",
  "tasks.list": "Tasks",
  "web.search": "Web search",
  "calendar.list": "Calendar",
  "calendar.create": "Calendar",
  "gmail.unread": "Gmail",
};
const STATUS_WORD: Record<ToolRun["status"], string> = {
  ok: "done",
  error: "failed",
  denied: "turned off",
  unavailable: "unavailable",
  needs_confirmation: "waiting for you",
  needs_choice: "which one?",
  cancelled: "cancelled",
};

function ToolChips({ tools }: { tools: ToolRun[] }) {
  return (
    <div className="tool-chips" aria-label="Tools used">
      {tools.map((t, i) => (
        <span key={i} className={`tool-chip ${t.status}`} title={`${t.tool}: ${t.summary} (${t.ms} ms)`}>
          <span className="tool-dot" aria-hidden="true" />
          {TOOL_LABEL[t.tool] ?? t.tool} · {t.status === "ok" && t.summary === "started" ? "started" : STATUS_WORD[t.status]}
          {t.status === "ok" && t.ms > 0 ? <span className="mono"> {t.ms < 1000 ? `${t.ms} ms` : `${(t.ms / 1000).toFixed(1)} s`}</span> : null}
        </span>
      ))}
    </div>
  );
}

function MessageItem({
  m,
  canSpeak,
  onReplay,
  sug,
  waiting,
  onAnswer,
}: {
  m: Message;
  canSpeak: boolean;
  onReplay: (t: string) => void;
  sug: SuggestionHandlers;
  waiting: boolean; // JARVIS's last question is open and nothing else is happening
  onAnswer: (text: string) => void;
}) {
  const typing = m.status === "streaming" && !m.content;
  const learned = (m.actions ?? []).filter((a) => a.type === "memory_saved" && a.auto && a.memory);
  return (
    <article className={`msg ${m.role} ${m.status}`} aria-label={m.role === "user" ? "You" : "JARVIS"}>
      <header className="msg-head">
        <span className="who">{m.role === "user" ? "You" : "JARVIS"}</span>
        <time className="mono" dateTime={new Date(m.at).toISOString()} title={full(m.at)}>
          {time(m.at)}
        </time>
        {m.status === "stopped" && <span className="tag">stopped</span>}
        {m.status === "error" && <span className="tag bad">interrupted</span>}
        {m.role === "assistant" && m.status !== "streaming" && canSpeak && m.content && (
          <button className="link replay" onClick={() => onReplay(m.content)} title="Speak this reply again">
            <VolumeIcon size={14} /> Replay
          </button>
        )}
      </header>
      {typing ? (
        <p className="typing" aria-label="JARVIS is thinking">
          <span />
          <span />
          <span />
        </p>
      ) : (
        <p className="msg-text">{m.content}</p>
      )}
      {m.role === "assistant" && m.status === "done" && (
        <>
          {(m.source === "command" || m.source === "tool") && <p className="msg-note">Done by JARVIS itself, not by the AI model.</p>}
          {m.source === "web" && (
            <p className="msg-note online">
              <span className="tag online">From the web</span> Written by the local AI from the search results below. Only your search phrase was sent.
            </p>
          )}
          {m.tools && m.tools.length > 0 && <ToolChips tools={m.tools} />}
          {m.sources && m.sources.length > 0 && (
            <ol className="sources" aria-label="Sources">
              {m.sources.map((s, i) => (
                <li key={s.url}>
                  <a href={s.url} target="_blank" rel="noopener noreferrer" title={s.url}>
                    {s.title || s.url}
                  </a>
                  <span className="muted small mono"> {safeHost(s.url)}</span>
                </li>
              ))}
            </ol>
          )}
          {m.awaiting === "choice" && waiting && m.choices && m.choices.length > 0 && (
            <div className="confirm-row" role="group" aria-label="Choose one">
              {m.choices.map((c, i) => (
                <button key={i} className="btn small" onClick={() => onAnswer(String(i + 1))} title={c}>
                  {i + 1}. {c.length > 36 ? c.slice(0, 35) + "…" : c}
                </button>
              ))}
              <button className="btn small" onClick={() => onAnswer("no")}>
                <XIcon size={13} /> Never mind
              </button>
            </div>
          )}
          {m.awaiting === "confirmation" && waiting && (
            <div className="confirm-row" role="group" aria-label="Confirm">
              <button className="btn small primary" onClick={() => onAnswer("yes")}>
                <CheckIcon size={13} /> Yes
              </button>
              <button className="btn small" onClick={() => onAnswer("no")}>
                <XIcon size={13} /> No
              </button>
            </div>
          )}
          {m.memories && m.memories.length > 0 && (
            <details className="msg-note memories-used">
              <summary>
                Used {m.memories.length} saved {m.memories.length === 1 ? "memory" : "memories"}
              </summary>
              <ul>
                {m.memories.map((x) => (
                  <li key={x.id}>{x.text}</li>
                ))}
              </ul>
            </details>
          )}
          {learned.map((a) => (
            <p className="msg-note learned" key={a.memory!.id}>
              <CheckIcon size={13} /> Remembered automatically: “{a.memory!.text}”
              <button className="link" onClick={() => sug.undo(m, a.memory!.id)}>
                Undo
              </button>
            </p>
          ))}
          {(m.suggestions ?? []).map((s) => (
            <div className="suggest" key={s.text}>
              <span className="suggest-text">
                {s.status === "update" ? "Update memory" : "Remember"}: <strong>“{s.text}”</strong>
                {s.status === "update" && s.previous && <span className="muted small"> (was “{s.previous}”)</span>}
                {s.sensitive && <span className="tag"> sensitive</span>}
              </span>
              <button className="btn small primary" onClick={() => sug.accept(m, s)}>
                <CheckIcon size={13} /> {s.status === "update" ? "Update" : "Remember"}
              </button>
              <button className="btn small" onClick={() => sug.dismiss(m, s)} aria-label="No thanks" title="No thanks">
                <XIcon size={13} />
              </button>
            </div>
          ))}
        </>
      )}
    </article>
  );
}

export function Conversation({
  a,
  messages,
  canSpeak,
  sendDisabled,
  sug,
}: {
  a: AssistantApi;
  messages: Message[];
  canSpeak: boolean;
  sendDisabled: boolean;
  sug: SuggestionHandlers;
}) {
  const log = useRef<HTMLDivElement>(null);
  const stick = useRef(true); // follow new text unless the user scrolled up to read history
  const [away, setAway] = useState(false);

  const toBottom = (smooth = false) => {
    const el = log.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
  };

  useLayoutEffect(() => {
    if (messages.length === 0) {
      log.current?.scrollTo({ top: 0 }); // the empty-state greeting is read from the top
      setAway(false);
    } else if (stick.current) toBottom();
    else setAway(true);
  }, [messages]);

  // Switching conversations jumps to the end of the new one.
  const firstId = messages[0]?.id;
  useEffect(() => {
    stick.current = true;
    setAway(false);
    if (firstId) toBottom();
  }, [firstId]);

  const onScroll = () => {
    const el = log.current!;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
    if (stick.current) setAway(false);
  };

  const submit = () => a.send(a.draft);
  const idle = a.state === "idle" || a.state === "error";
  const canSend = !!a.draft.trim() && !sendDisabled && !a.busy && a.rec.state === "idle";

  return (
    <section className="panel chat" aria-label="Conversation">
      <header className="panel-head">
        <h2>Conversation</h2>
        <span className="muted small mono">{messages.length ? `${messages.length} messages` : "empty"}</span>
        <button
          className="link"
          onClick={a.clearConversation}
          disabled={messages.length === 0}
          title="Delete this conversation"
        >
          <TrashIcon size={14} /> Clear
        </button>
      </header>

      <div className="log" ref={log} onScroll={onScroll} role="log" aria-live="off" tabIndex={0}>
        {messages.length === 0 ? (
          <div className="empty">
            <p className="empty-title">Good day. How can I help?</p>
            <p className="muted">Click the microphone and speak, or type below. Everything runs on this computer.</p>
            <div className="chips">
              {SUGGESTIONS.map((s) => (
                <button key={s} className="chip" disabled={sendDisabled || !idle} onClick={() => a.send(s)}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((m, i) => (
            <MessageItem
              key={m.id}
              m={m}
              canSpeak={canSpeak}
              onReplay={a.replay}
              sug={sug}
              waiting={i === messages.length - 1 && idle && !sendDisabled}
              onAnswer={a.send}
            />
          ))
        )}
      </div>

      {away && (
        <button
          className="jump"
          onClick={() => {
            stick.current = true;
            setAway(false);
            toBottom(true);
          }}
        >
          <ArrowDownIcon size={14} /> Latest
        </button>
      )}

      <div className="composer">
        <textarea
          rows={1}
          value={a.draft}
          placeholder={sendDisabled ? "Backend offline…" : "Type a message…  (Enter to send, Shift+Enter for a new line)"}
          aria-label="Message"
          onChange={(e) => a.setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              if (canSend) submit();
            }
          }}
        />
        <button className="btn primary" onClick={submit} disabled={!canSend} aria-label="Send message" title="Send">
          <SendIcon size={18} />
          <span className="btn-label">Send</span>
        </button>
      </div>
    </section>
  );
}
