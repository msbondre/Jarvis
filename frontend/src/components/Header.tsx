import { useEffect, useRef, useState } from "react";
import { connectGoogle, deleteAllConversations, disconnectGoogle, fetchAutomation, fetchIntegrations, type AutomationInfo, type Integrations } from "../api";
import type { AssistantApi } from "../useAssistant";
import type { useSaved } from "../useAssistantData";
import type { ConversationsApi } from "../useConversations";
import type { Prefs } from "../usePrefs";
import type { StatusApi } from "../useStatus";
import { ConfirmDialog } from "./ConfirmDialog";
import { HistoryIcon, PlusIcon, SlidersIcon, TrashIcon } from "./icons";
import { Popover } from "./Popover";

const CONNECTION_LABEL = { connecting: "Connecting", online: "Online", degraded: "Degraded", offline: "Offline" } as const;

/** Things that aren't working, in plain words (empty when everything is fine). */
export function systemIssues(s: StatusApi): string[] {
  const issues: string[] = [];
  if (!s.health) return issues;
  if (!s.health.database.ok) issues.push("The local database has a problem.");
  if (!s.health.ollama.ok) issues.push("The AI model server (Ollama) is not reachable – start it to get replies.");
  else if (s.health.ollama.model_available === false)
    issues.push(`The AI model "${s.health.ollama.model}" is not installed (ollama pull ${s.health.ollama.model}).`);
  if (s.stt && !s.stt.installed) issues.push("Speech recognition is not installed – voice input is unavailable.");
  if (s.tts && !s.tts.enabled) issues.push("Voice output is turned off – replies are text only.");
  else if (s.tts && !s.tts.installed) issues.push("The voice engine is not installed – replies are text only.");
  return issues;
}

function StatusPanel({ s }: { s: StatusApi }) {
  const { health, stt, tts } = s;
  const row = (name: string, value: string, ok: boolean | null) => (
    <div className="status-row" key={name}>
      <span>{name}</span>
      <span className={ok === null ? "" : ok ? "ok" : "bad"}>{value}</span>
    </div>
  );
  return (
    <div className="status-panel">
      <h3>System status</h3>
      {s.connection === "offline" && <p className="bad small">The backend is not responding. Retrying…</p>}
      {health && (
        <>
          {row("Backend", `v${health.version}`, true)}
          {row("Database", health.database.ok ? "ok" : "error", health.database.ok)}
          {row(
            "AI model",
            !health.ollama.ok ? "offline" : health.ollama.model_available === false ? "not installed" : (health.ollama.model ?? "ok"),
            health.ollama.ok && health.ollama.model_available !== false,
          )}
        </>
      )}
      {stt && row("Speech input", stt.installed ? `${stt.model} · ${stt.device}` : "not installed", stt.installed)}
      {tts &&
        row(
          "Voice output",
          !tts.enabled ? "off" : !tts.installed ? "not installed" : tts.voice,
          tts.enabled && tts.installed,
        )}
      {!health && s.connection !== "offline" && <p className="muted small">Connecting to the backend…</p>}
    </div>
  );
}

const ago = (t: number) => {
  const m = Math.round((Date.now() - t) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
};

/** Web search mode and the Google connection. Loaded when the Settings panel opens; never shows a token or secret. */
function Connections({ prefs, setPref }: { prefs: Prefs; setPref: <K extends keyof Prefs>(key: K, value: Prefs[K]) => void }) {
  const [info, setInfo] = useState<Integrations | null>(null);
  const [auto, setAuto] = useState<AutomationInfo | null>(null);
  const [link, setLink] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const poll = useRef<number | undefined>(undefined);
  const load = () => fetchIntegrations().then(setInfo).catch(() => setInfo(null));

  useEffect(() => {
    void load();
    fetchAutomation().then(setAuto).catch(() => setAuto(null));
    return () => window.clearInterval(poll.current);
  }, []);

  const connect = async () => {
    setError(null);
    try {
      const { auth_url } = await connectGoogle();
      setLink(auth_url);
      window.clearInterval(poll.current);
      let tries = 0; // after you approve on Google's page, this panel notices by itself
      poll.current = window.setInterval(async () => {
        tries += 1;
        const i = await fetchIntegrations().catch(() => null);
        if (i?.google.authorized || tries > 60) {
          window.clearInterval(poll.current);
          if (i) setInfo(i);
          if (i?.google.authorized) setLink(null);
        }
      }, 2000);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't start the sign-in.");
    }
  };

  const serverOff = info?.web.mode === "off";
  const folders = (auto?.folders ?? []).map((f) => f.split(/[\\/]/).pop()).join(", ");
  const g = info?.google;
  return (
    <>
      <h3 className="settings-sub">Connections</h3>
      <label className="field">
        <span>Internet search</span>
        <select value={serverOff ? "off" : prefs.web} onChange={(e) => setPref("web", e.target.value as Prefs["web"])} disabled={serverOff} aria-label="Internet search">
          <option value="">Ask me first (default)</option>
          <option value="ask">Ask me first</option>
          <option value="on">Search by itself when needed</option>
          <option value="off">Off, never connect</option>
        </select>
      </label>
      <p className="muted small">
        {serverOff ? "Turned off on the server (JARVIS_WEB_SEARCH=off). " : ""}Only the search phrase is sent, never your memories or chat. Answers from the web show their source links.
      </p>
      <div className="field">
        <span>Computer control</span>
        {!auto ? (
          <span className="muted small">Checking…</span>
        ) : !auto.enabled ? (
          <span className="muted small">Turned off on the server (JARVIS_AUTOMATION_ENABLED).</span>
        ) : (
          <>
            <span className="small">
              Apps, files{auto.browser.enabled ? ", browser" : ""}: <strong className="ok">on</strong> · Keyboard and mouse:{" "}
              <strong className={auto.desktop_input.enabled ? "ok" : "muted"}>{auto.desktop_input.enabled ? "on" : "off"}</strong>
            </span>
            <span className="muted small">
              Files only in: {folders || "no folders"}. Anything that changes or closes something asks you first. Stop (or Esc) ends it at once.
              {!auto.desktop_input.enabled && " Keyboard and mouse control is off unless you set JARVIS_AUTOMATION_DESKTOP=true."}
            </span>
          </>
        )}
      </div>
      <div className="field">
        <span>Google (Calendar and unread Gmail)</span>
        {!g ? (
          <span className="muted small">Checking…</span>
        ) : !g.configured ? (
          <span className="muted small">Not set up. Add your Google client in the backend settings (see the README); it is optional.</span>
        ) : g.authorized ? (
          <span className="row-inline">
            <span className="ok small">Connected</span>
            <button className="link" onClick={() => disconnectGoogle().then(load)}>
              Disconnect
            </button>
          </span>
        ) : (
          <span className="row-inline">
            <button className="btn small" onClick={() => void connect()}>
              Connect Google
            </button>
            {link && (
              <a className="link" href={link} target="_blank" rel="noopener noreferrer">
                Open Google sign-in
              </a>
            )}
          </span>
        )}
        {error && <span className="bad small">{error}</span>}
        {g?.authorized && <span className="muted small">Adding a calendar event always asks you first. JARVIS cannot send email.</span>}
      </div>
    </>
  );
}

export function Header({
  status,
  conv,
  a,
  prefs,
  setPref,
  saved,
}: {
  status: StatusApi;
  conv: ConversationsApi;
  a: AssistantApi;
  prefs: Prefs;
  setPref: <K extends keyof Prefs>(key: K, value: Prefs[K]) => void;
  saved: ReturnType<typeof useSaved>;
}) {
  const voices = status.tts?.voices ?? [];
  const currentVoice = prefs.voice || status.tts?.voice || "";
  const [ask, setAsk] = useState<{ id: string; title: string } | "all" | null>(null);
  const [busy, setBusy] = useState(false);
  const localIds = new Set(conv.history.map((c) => c.id));
  const savedOnly = saved.items.filter((c) => !localIds.has(c.id));
  const persisted = saved.enabled && prefs.saveHistory;

  const confirmDelete = async () => {
    if (!ask) return;
    setBusy(true);
    try {
      if (ask === "all") {
        await deleteAllConversations();
        for (const c of conv.history) await a.deleteConversation(c.id);
      } else {
        await a.deleteConversation(ask.id);
      }
      await saved.refresh();
    } finally {
      setBusy(false);
      setAsk(null);
    }
  };

  return (
    <header className="header">
      <div className="brand">
        <span className="brand-mark" aria-hidden="true" />
        <div>
          <h1>JARVIS</h1>
          <p className="brand-sub">Local AI assistant</p>
        </div>
      </div>

      {a.wake.active && (
        // Always visible while the microphone is open for the wake word: background listening is never hidden.
        <div className="miclive" role="status" aria-live="polite">
          <span className="live-dot" aria-hidden="true" />
          <strong>Microphone live</strong>
          <span className="miclive-note"> · listening for “{a.phrase}”</span>
          <button className="link" onClick={a.disableHandsFree}>
            Turn off
          </button>
        </div>
      )}

      <nav className="header-actions" aria-label="Main">
        <Popover
          label={CONNECTION_LABEL[status.connection]}
          icon={<span className="conn-dot" data-conn={status.connection} aria-hidden="true" />}
          className="conn"
        >
          <StatusPanel s={status} />
        </Popover>

        <Popover label="History" icon={<HistoryIcon size={18} />}>
          {(close) => (
            <div className="history-panel">
              <h3>Conversations</h3>
              {conv.history.length === 0 && savedOnly.length === 0 && <p className="muted small">No conversations yet.</p>}
              <ul>
                {conv.history.map((c) => (
                  <li key={c.id} className={c.id === conv.current.id ? "current" : ""}>
                    <button
                      className="history-item"
                      onClick={() => {
                        a.openConversation(c.id);
                        close();
                      }}
                    >
                      <span className="history-title">{c.title}</span>
                      <span className="muted small mono">
                        {c.messages.length} msg · {ago(c.updatedAt)}
                        {c.id === conv.current.id ? " · current" : ""}
                      </span>
                    </button>
                    <button className="btn icon small" onClick={() => setAsk({ id: c.id, title: c.title })} aria-label={`Delete conversation: ${c.title}`} title="Delete">
                      <TrashIcon size={15} />
                    </button>
                  </li>
                ))}
                {savedOnly.map((c) => (
                  <li key={c.id}>
                    <button
                      className="history-item"
                      onClick={() => {
                        void a.openSaved(c.id);
                        close();
                      }}
                    >
                      <span className="history-title">{c.title}</span>
                      <span className="muted small mono">
                        {c.message_count} msg · {ago(Date.parse(c.updated_at))} · saved
                      </span>
                    </button>
                    <button className="btn icon small" onClick={() => setAsk({ id: c.id, title: c.title })} aria-label={`Delete conversation: ${c.title}`} title="Delete">
                      <TrashIcon size={15} />
                    </button>
                  </li>
                ))}
              </ul>
              <p className="muted small">
                {persisted
                  ? "Saved on this computer, so they are still here after a restart. Nothing leaves your machine."
                  : "Saving is off, so these disappear when you close this window (Settings, Save conversations)."}
              </p>
              {(conv.history.length > 0 || savedOnly.length > 0) && (
                <button className="link danger-link" onClick={() => setAsk("all")}>
                  <TrashIcon size={14} /> Delete all conversations…
                </button>
              )}
            </div>
          )}
        </Popover>

        <button className="btn ghost" onClick={a.newConversation} title="Start a new conversation">
          <PlusIcon size={18} />
          <span className="btn-label">New</span>
        </button>

        <Popover label="Settings" icon={<SlidersIcon size={18} />}>
          <div className="settings-panel">
            <h3>Voice &amp; behaviour</h3>
            <label className="check">
              <input
                type="checkbox"
                checked={prefs.autoSpeak}
                onChange={(e) => setPref("autoSpeak", e.target.checked)}
              />
              Speak replies aloud
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={prefs.autoSend}
                onChange={(e) => setPref("autoSend", e.target.checked)}
              />
              Send automatically after speaking
            </label>
            <label className="field">
              <span>Speech speed {prefs.speed.toFixed(2)}×</span>
              <input
                type="range"
                min={0.7}
                max={1.5}
                step={0.05}
                value={prefs.speed}
                onChange={(e) => setPref("speed", Number(e.target.value))}
                aria-label="Speech speed"
              />
            </label>
            {voices.length > 1 && (
              <label className="field">
                <span>Voice</span>
                <select value={currentVoice} onChange={(e) => setPref("voice", e.target.value)} aria-label="Voice">
                  {voices.map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <p className="muted small">Speed and voice apply to the next reply. Esc stops JARVIS at any time.</p>

            <h3 className="settings-sub">Memory &amp; privacy</h3>
            <label className="check">
              <input type="checkbox" checked={prefs.saveHistory} onChange={(e) => setPref("saveHistory", e.target.checked)} />
              Save conversations on this computer
            </label>
            <label className="check">
              <input type="checkbox" checked={prefs.useMemory} onChange={(e) => setPref("useMemory", e.target.checked)} />
              Use my saved memories in replies
            </label>
            <label className="field">
              <span>Facts I mention in chat</span>
              <select value={prefs.learning} onChange={(e) => setPref("learning", e.target.value as Prefs["learning"])} aria-label="Learning mode">
                <option value="">Ask me first (default)</option>
                <option value="ask">Ask me first</option>
                <option value="auto">Remember automatically</option>
                <option value="off">Never learn from chat</option>
              </select>
            </label>
            <p className="muted small">Everything is stored in a local database. Manage it in the Memory tab.</p>

            <Connections prefs={prefs} setPref={setPref} />

            <h3 className="settings-sub">Reminders</h3>
            <label className="check">
              <input type="checkbox" checked={prefs.reminderSound} onChange={(e) => setPref("reminderSound", e.target.checked)} />
              Play a sound when a reminder is due
            </label>
            <label className="check">
              <input type="checkbox" checked={prefs.speakReminders} onChange={(e) => setPref("speakReminders", e.target.checked)} />
              Read reminders aloud
            </label>

            <h3 className="settings-sub">Hands-free (wake word)</h3>
            {status.wake && (
              <>
                <label className="field">
                  <span>Wake word</span>
                  <select value={prefs.wakeModel || status.wake.model} onChange={(e) => setPref("wakeModel", e.target.value)} aria-label="Wake word">
                    {status.wake.models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.phrase}
                        {m.downloaded ? "" : " (downloads on first use)"}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  <span>When I hear it, JARVIS…</span>
                  <select
                    value={prefs.wakeAck || status.wake.ack}
                    onChange={(e) => setPref("wakeAck", e.target.value as Prefs["wakeAck"])}
                    aria-label="Acknowledgement"
                  >
                    <option value="chime">plays a short chime</option>
                    <option value="voice">says “Yes?”</option>
                    <option value="none">stays silent</option>
                  </select>
                </label>
                <label className="field">
                  <span>Wait for my command up to {prefs.wakeTimeout || status.wake.listen_timeout_seconds} s</span>
                  <input
                    type="range"
                    min={3}
                    max={15}
                    step={1}
                    value={prefs.wakeTimeout || status.wake.listen_timeout_seconds}
                    onChange={(e) => setPref("wakeTimeout", Number(e.target.value))}
                    aria-label="Listening timeout"
                  />
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={prefs.wakeBargeIn ? prefs.wakeBargeIn === "on" : status.wake.barge_in}
                    onChange={(e) => setPref("wakeBargeIn", e.target.checked ? "on" : "off")}
                  />
                  Let the wake word interrupt JARVIS while it speaks
                </label>
                <p className="muted small">
                  A new wake word applies the next time you turn hands-free on. Hands-free is always off when JARVIS opens.
                </p>
              </>
            )}
          </div>
        </Popover>
      </nav>

      {ask && (
        <ConfirmDialog
          title={ask === "all" ? "Delete all conversations?" : "Delete this conversation?"}
          message={
            ask === "all"
              ? "Every saved conversation is permanently deleted from this computer. Your memories, tasks and reminders are not affected."
              : `“${ask.title}” is permanently deleted from this computer.`
          }
          confirmLabel={ask === "all" ? "Delete all" : "Delete"}
          busy={busy}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setAsk(null)}
        />
      )}
    </header>
  );
}
