import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { AssistantApi } from "../useAssistant";
import type { Message } from "../useConversations";
import { ArrowDownIcon, SendIcon, TrashIcon, VolumeIcon } from "./icons";

const SUGGESTIONS = ["What's the capital of France?", "Explain how a black hole forms, briefly.", "Tell me a short joke."];

const time = (at: number) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const full = (at: number) => new Date(at).toLocaleString();

function MessageItem({ m, canSpeak, onReplay }: { m: Message; canSpeak: boolean; onReplay: (t: string) => void }) {
  const typing = m.status === "streaming" && !m.content;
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
    </article>
  );
}

export function Conversation({
  a,
  messages,
  canSpeak,
  sendDisabled,
}: {
  a: AssistantApi;
  messages: Message[];
  canSpeak: boolean;
  sendDisabled: boolean;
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
          messages.map((m) => <MessageItem key={m.id} m={m} canSpeak={canSpeak} onReplay={a.replay} />)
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
