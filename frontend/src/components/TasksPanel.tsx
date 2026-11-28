import { useMemo, useState } from "react";
import { testNotification, type AssistantStatus, type NotificationTest, type TaskItem } from "../api";
import { messageOf, type useTasks } from "../useAssistantData";
import { ConfirmDialog } from "./ConfirmDialog";
import { BellIcon, CheckIcon, PencilIcon, PlusIcon, TrashIcon } from "./icons";

type Api = ReturnType<typeof useTasks>;
type Filter = "open" | "done" | "all";

const pad = (n: number) => String(n).padStart(2, "0");
/** The value a <input type="datetime-local"> wants, in the user's local time. */
export const toLocalInput = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
const fromIso = (iso: string | null) => (iso ? toLocalInput(new Date(iso)) : "");

/** "Today, 5:00 PM" / "Tomorrow, 9:00 AM" / "Fri 4 Dec, 3:00 PM" */
export function formatDue(iso: string): string {
  const d = new Date(iso);
  const clock = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const days = Math.round((new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() - new Date(new Date().setHours(0, 0, 0, 0)).getTime()) / 86_400_000);
  if (days === 0) return `Today, ${clock}`;
  if (days === 1) return `Tomorrow, ${clock}`;
  if (days === -1) return `Yesterday, ${clock}`;
  return `${d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", ...(d.getFullYear() !== new Date().getFullYear() ? { year: "numeric" } : {}) })}, ${clock}`;
}

const soon = (minutes: number) => toLocalInput(new Date(Date.now() + minutes * 60_000));
const tomorrow9 = () => {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  d.setHours(9, 0, 0, 0);
  return toLocalInput(d);
};

export function TasksPanel({
  kind,
  data,
  info,
  live,
  onChanged,
}: {
  kind: "task" | "reminder";
  data: Api;
  info: AssistantStatus | null;
  live: boolean; // is this window connected to the server's reminder events?
  onChanged: () => void;
}) {
  const isRem = kind === "reminder";
  const word = isRem ? "reminder" : "task";
  const [filter, setFilter] = useState<Filter>("open");
  const [q, setQ] = useState("");
  const [title, setTitle] = useState("");
  const [due, setDue] = useState("");
  const [notify, setNotify] = useState(false);
  const [editing, setEditing] = useState<{ id: number; title: string; due: string; notes: string } | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "one"; item: TaskItem } | { kind: "done" } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [test, setTest] = useState<NotificationTest | "running" | null>(null);

  const disabled = info !== null && !info.tasks.enabled;
  const mine = useMemo(() => data.items.filter((t) => t.kind === kind), [data.items, kind]);
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return mine
      .filter((t) => filter === "all" || t.status === filter)
      .filter((t) => !needle || `${t.title} ${t.notes}`.toLowerCase().includes(needle));
  }, [mine, filter, q]);
  const doneCount = mine.filter((t) => t.status === "done").length;
  const overdueCount = mine.filter((t) => t.overdue).length;

  const attempt = async (fn: () => Promise<unknown>, ok?: string) => {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      await fn();
      if (ok) setNotice(ok);
      onChanged();
      return true;
    } catch (e) {
      setError(messageOf(e));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return;
    if (isRem && !due) {
      setError("Pick a date and time for the reminder.");
      return;
    }
    const saved = await attempt(
      () => data.add({ kind, title: title.trim(), due: due || null, notify: !isRem && notify && !!due }),
      isRem ? "Reminder saved." : "Task added.",
    );
    if (saved) {
      setTitle("");
      setDue("");
      setNotify(false);
    }
  };

  const saveEdit = async () => {
    if (!editing) return;
    if (isRem && !editing.due) {
      setError("A reminder needs a date and time.");
      return;
    }
    const ok = await attempt(
      () => data.edit(editing.id, { title: editing.title, notes: editing.notes, due: editing.due || null }),
      "Changes saved.",
    );
    if (ok) setEditing(null);
  };

  const runTest = async () => {
    setTest("running");
    try {
      setTest(await testNotification());
    } catch (e) {
      setTest(null);
      setError(messageOf(e));
    }
  };

  const testText = (t: NotificationTest) => {
    const w = t.windows;
    const inApp = `${t.in_app.windows_reached} open JARVIS window${t.in_app.windows_reached === 1 ? "" : "s"} received the in-app alert.`;
    if (!w.supported) return `Windows notifications are not available on this system. ${inApp}`;
    if (!w.attempted) return `Windows notifications are turned off (JARVIS_REMINDER_TOAST=false). ${inApp}`;
    if (w.ok) return `Windows accepted the notification. If you don't see it, check Focus Assist / Do Not Disturb. ${inApp}`;
    return `Windows could not show it${w.error ? ` (${w.error})` : ""}. ${inApp}`;
  };

  return (
    <section className="panel workspace" aria-label={isRem ? "Reminders" : "Tasks"}>
      <header className="panel-head">
        <h2>{isRem ? "Reminders" : "Tasks"}</h2>
        <span className="muted small mono">
          {mine.length - doneCount} open{overdueCount ? ` · ${overdueCount} overdue` : ""}
        </span>
        <button className="link" onClick={() => setConfirm({ kind: "done" })} disabled={doneCount === 0} title={`Delete finished ${word}s`}>
          <TrashIcon size={14} /> Clear done
        </button>
      </header>

      {disabled ? (
        <div className="empty-block">
          <p className="empty-title">Tasks and reminders are turned off</p>
          <p className="muted">Set JARVIS_REMINDERS_ENABLED=true in the backend settings to use them.</p>
        </div>
      ) : (
        <>
          {isRem && (
            <div className="notify-box" aria-label="Notification status">
              <div className="notify-line">
                <BellIcon size={16} />
                <span>
                  In-app alerts:{" "}
                  <strong className={live ? "ok" : "bad"}>{live ? "connected" : "not connected"}</strong>
                  {" · "}Windows notifications:{" "}
                  {info === null ? (
                    <span className="muted">checking…</span>
                  ) : !info.notifications.windows.supported ? (
                    <strong className="bad">not available</strong>
                  ) : !info.notifications.windows.enabled ? (
                    <strong className="muted">turned off</strong>
                  ) : info.notifications.windows.last_result.ok === true ? (
                    <strong className="ok">last one was shown</strong>
                  ) : info.notifications.windows.last_result.ok === false ? (
                    <strong className="bad">last one failed</strong>
                  ) : (
                    <strong className="muted">not tested yet</strong>
                  )}
                </span>
                <button className="btn small" onClick={() => void runTest()} disabled={test === "running"}>
                  {test === "running" ? "Sending…" : "Send test notification"}
                </button>
              </div>
              {test && test !== "running" && <p className="muted small" role="status">{testText(test)}</p>}
              {info && !info.scheduler.running && <p className="bad small">The reminder scheduler is not running, so reminders will not fire.</p>}
            </div>
          )}

          <form className="add-row stack" onSubmit={add}>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={isRem ? "Remind me to…" : "Add a task…"}
              aria-label={`New ${word} title`}
              maxLength={200}
            />
            <input type="datetime-local" value={due} onChange={(e) => setDue(e.target.value)} aria-label={isRem ? "Reminder time" : "Due date (optional)"} />
            <button className="btn primary" type="submit" disabled={!title.trim() || busy}>
              <PlusIcon size={16} /> <span className="btn-label">Add</span>
            </button>
          </form>
          <div className="quick-row">
            <span className="muted small">{isRem ? "Quick:" : "Due:"}</span>
            {[
              ["in 10 min", () => soon(10)],
              ["in 1 hour", () => soon(60)],
              ["tomorrow 9 AM", tomorrow9],
            ].map(([label, fn]) => (
              <button type="button" key={label as string} className="chip small" onClick={() => setDue((fn as () => string)())}>
                {label as string}
              </button>
            ))}
            {!isRem && (
              <label className="check small">
                <input type="checkbox" checked={notify} disabled={!due} onChange={(e) => setNotify(e.target.checked)} /> notify me
              </label>
            )}
          </div>

          <div className="filter-row">
            <div className="seg" role="group" aria-label="Show">
              {(["open", "done", "all"] as Filter[]).map((f) => (
                <button key={f} className={filter === f ? "on" : ""} aria-pressed={filter === f} onClick={() => setFilter(f)}>
                  {f}
                </button>
              ))}
            </div>
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${word}s…`} aria-label={`Search ${word}s`} />
          </div>

          {error && (
            <div className="banner bad inner" role="alert">
              {error}
            </div>
          )}
          {data.error && !error && (
            <div className="banner bad inner" role="alert">
              {data.error}
            </div>
          )}
          {notice && (
            <p className="notice-line" role="status">
              {notice}
            </p>
          )}

          <ul className="rows" aria-label={isRem ? "Reminders" : "Tasks"}>
            {shown.map((t) => (
              <li key={t.id} className={`row ${t.status} ${t.overdue ? "overdue" : ""}`}>
                {editing?.id === t.id ? (
                  <div className="row-edit">
                    <input value={editing.title} onChange={(e) => setEditing({ ...editing, title: e.target.value })} aria-label="Edit title" maxLength={200} autoFocus />
                    <input type="datetime-local" value={editing.due} onChange={(e) => setEditing({ ...editing, due: e.target.value })} aria-label="Edit time" />
                    <textarea value={editing.notes} rows={2} placeholder="Notes (optional)" onChange={(e) => setEditing({ ...editing, notes: e.target.value })} aria-label="Edit notes" />
                    <div className="row-actions">
                      <button className="btn primary small" onClick={() => void saveEdit()} disabled={!editing.title.trim() || busy}>
                        Save
                      </button>
                      <button className="btn small" onClick={() => setEditing(null)}>
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <button
                      className={`tick ${t.status === "done" ? "on" : ""}`}
                      onClick={() => void attempt(() => data.edit(t.id, { status: t.status === "done" ? "open" : "done" }))}
                      aria-label={t.status === "done" ? `Mark not done: ${t.title}` : `Mark done: ${t.title}`}
                      aria-pressed={t.status === "done"}
                      title={t.status === "done" ? "Mark as not done" : "Mark as done"}
                    >
                      {t.status === "done" && <CheckIcon size={14} />}
                    </button>
                    <div className="row-main">
                      <p className="row-text">{t.title}</p>
                      <p className="row-meta">
                        {t.due_at && (
                          <span className={`tag ${t.overdue ? "bad" : ""}`}>
                            {t.overdue ? "Overdue · " : ""}
                            {formatDue(t.due_at)}
                          </span>
                        )}
                        {!t.due_at && <span className="muted small">no due date</span>}
                        {t.status === "open" && t.notify && t.notified_at && <span className="muted small">reminded</span>}
                        {t.status === "done" && t.completed_at && <span className="muted small">done {formatDue(t.completed_at)}</span>}
                      </p>
                      {t.notes && <p className="row-prev muted small">{t.notes}</p>}
                    </div>
                    <div className="row-actions">
                      {isRem && t.status === "open" && (
                        <button className="btn small" onClick={() => void attempt(() => data.snooze(t.id, 10), "Snoozed for 10 minutes.")} title="Remind me again in 10 minutes">
                          Snooze 10 min
                        </button>
                      )}
                      <button
                        className="btn icon small"
                        onClick={() => setEditing({ id: t.id, title: t.title, due: fromIso(t.due_at), notes: t.notes })}
                        aria-label={`Edit ${word}: ${t.title}`}
                        title="Edit"
                      >
                        <PencilIcon size={15} />
                      </button>
                      <button className="btn icon small" onClick={() => setConfirm({ kind: "one", item: t })} aria-label={`Delete ${word}: ${t.title}`} title="Delete">
                        <TrashIcon size={15} />
                      </button>
                    </div>
                  </>
                )}
              </li>
            ))}
          </ul>
          {data.loaded && shown.length === 0 && (
            <div className="empty-block">
              <p className="empty-title">{mine.length === 0 ? `No ${word}s yet` : `No ${filter === "all" ? "" : filter + " "}${word}s match`}</p>
              <p className="muted">
                {mine.length === 0
                  ? isRem
                    ? "Add one above, or say “remind me to call mom at 5 PM”."
                    : "Add one above, or say “add a task to buy milk”."
                  : "Try a different filter or search."}
              </p>
            </div>
          )}
        </>
      )}

      {confirm && (
        <ConfirmDialog
          title={confirm.kind === "one" ? `Delete this ${word}?` : `Delete finished ${word}s?`}
          message={confirm.kind === "one" ? `“${confirm.item.title}” will be permanently deleted.` : `All ${doneCount} finished ${word}s will be permanently deleted. Open ones are not touched.`}
          busy={busy}
          onConfirm={async () => {
            await attempt(() => (confirm.kind === "one" ? data.remove(confirm.item.id) : data.clearDone(kind)), "Deleted.");
            setConfirm(null);
          }}
          onCancel={() => setConfirm(null)}
        />
      )}
    </section>
  );
}
