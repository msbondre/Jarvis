import { useMemo, useState } from "react";
import { ApiError, MEMORY_CATEGORIES, exportMemories, deleteAllMemories, type AssistantStatus, type MemoryCategory, type MemoryItem } from "../api";
import type { Prefs } from "../usePrefs";
import { messageOf, type useMemories } from "../useAssistantData";
import { ConfirmDialog } from "./ConfirmDialog";
import { DownloadIcon, PencilIcon, PlusIcon, TrashIcon } from "./icons";

const SOURCE: Record<MemoryItem["source"], string> = {
  explicit: "you asked",
  suggested: "you approved",
  auto: "learned automatically",
  manual: "added by you",
};

const when = (iso: string) => new Date(iso).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });

type Api = ReturnType<typeof useMemories>;

/** A refused save (it looks like a password/card number) that the user may still insist on. */
interface Refusal {
  message: string;
  retry: () => Promise<void>;
}

export function MemoryPanel({
  data,
  info,
  prefs,
  setPref,
  onChanged,
}: {
  data: Api;
  info: AssistantStatus | null;
  prefs: Prefs;
  setPref: <K extends keyof Prefs>(key: K, value: Prefs[K]) => void;
  onChanged: () => void;
}) {
  const [q, setQ] = useState("");
  const [cat, setCat] = useState<"" | MemoryCategory>("");
  const [draft, setDraft] = useState("");
  const [draftCat, setDraftCat] = useState<"" | MemoryCategory>("");
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "one"; item: MemoryItem } | { kind: "all" } | null>(null);
  const [busy, setBusy] = useState(false);

  const disabled = info !== null && !info.memory.enabled;
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return data.items.filter((m) => (!cat || m.category === cat) && (!needle || m.text.toLowerCase().includes(needle)));
  }, [data.items, q, cat]);

  const run = async (fn: (allow: boolean) => Promise<string | void>, label: string) => {
    setError(null);
    setNotice(null);
    setRefusal(null);
    setBusy(true);
    try {
      const msg = await fn(false);
      if (msg) setNotice(msg);
      onChanged();
    } catch (e) {
      if (e instanceof ApiError && e.code === "sensitive_content") {
        setRefusal({
          message: e.message,
          retry: async () => {
            setRefusal(null);
            try {
              const msg = await fn(true);
              if (msg) setNotice(msg);
              onChanged();
            } catch (e2) {
              setError(messageOf(e2));
            }
          },
        });
      } else setError(`${label}: ${messageOf(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const add = (e: React.FormEvent) => {
    e.preventDefault();
    const text = draft.trim();
    if (!text) return;
    void run(async (allow) => {
      const r = await data.add(text, { category: draftCat || undefined, allowSensitive: allow });
      setDraft("");
      return r.status === "created"
        ? "Saved."
        : r.status === "updated"
          ? `Updated. It used to say “${r.previous}”.`
          : "I already remember that.";
    }, "Couldn't save");
  };

  const saveEdit = () => {
    if (!editing) return;
    const { id, text } = editing;
    void run(async (allow) => {
      await data.edit(id, { text, allowSensitive: allow });
      setEditing(null);
      return "Changes saved.";
    }, "Couldn't save the change");
  };

  const doDelete = async () => {
    if (!confirm) return;
    setBusy(true);
    setError(null);
    try {
      if (confirm.kind === "one") await data.remove(confirm.item.id);
      else {
        await deleteAllMemories();
        await data.refresh();
      }
      setNotice(confirm.kind === "one" ? "Forgotten." : "All memories deleted.");
      onChanged();
    } catch (e) {
      setError(`Couldn't delete: ${messageOf(e)}`);
    } finally {
      setBusy(false);
      setConfirm(null);
    }
  };

  const download = async () => {
    try {
      const body = await exportMemories();
      const url = URL.createObjectURL(new Blob([JSON.stringify(body, null, 2)], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = "jarvis-memories.json";
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(messageOf(e));
    }
  };

  return (
    <section className="panel workspace" aria-label="Memory">
      <header className="panel-head">
        <h2>Memory</h2>
        <span className="muted small mono">
          {data.items.length} saved · stored only on this computer
        </span>
        <button className="link" onClick={download} disabled={data.items.length === 0} title="Download everything as a JSON file">
          <DownloadIcon size={14} /> Export
        </button>
      </header>

      {disabled ? (
        <div className="empty-block">
          <p className="empty-title">Memory is turned off</p>
          <p className="muted">Set JARVIS_MEMORY_ENABLED=true in the backend settings to use it.</p>
        </div>
      ) : (
        <>
          <div className="controls">
            <label className="check">
              <input type="checkbox" checked={prefs.useMemory} onChange={(e) => setPref("useMemory", e.target.checked)} />
              Use my memories in replies
            </label>
            <label className="inline-field">
              <span>When I mention facts in chat</span>
              <select value={prefs.learning} onChange={(e) => setPref("learning", e.target.value as Prefs["learning"])} aria-label="Learning mode">
                <option value="">Ask me first (default)</option>
                <option value="ask">Ask me first</option>
                <option value="auto">Remember automatically</option>
                <option value="off">Never learn from chat</option>
              </select>
            </label>
          </div>
          <p className="muted small hint">
            Say “remember that …”, “what do you remember about me?” or “forget …” in chat. Passwords and card numbers are never saved. Only the few
            memories relevant to your question are given to the AI, never the whole list.
          </p>

          <form className="add-row" onSubmit={add}>
            <input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="Add a memory, e.g. “My sister's name is Priya”"
              aria-label="New memory"
              maxLength={500}
            />
            <select value={draftCat} onChange={(e) => setDraftCat(e.target.value as "" | MemoryCategory)} aria-label="Category for the new memory">
              <option value="">auto category</option>
              {MEMORY_CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
            <button className="btn primary" type="submit" disabled={!draft.trim() || busy}>
              <PlusIcon size={16} /> <span className="btn-label">Add</span>
            </button>
          </form>

          <div className="filter-row">
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search memories…" aria-label="Search memories" />
            <select value={cat} onChange={(e) => setCat(e.target.value as "" | MemoryCategory)} aria-label="Filter by category">
              <option value="">all categories</option>
              {MEMORY_CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>

          {refusal && (
            <div className="banner warn inner" role="alert">
              <span>{refusal.message}</span>
              <button className="link" onClick={() => void refusal.retry()}>
                Save it anyway
              </button>
              <button className="link" onClick={() => setRefusal(null)}>
                Cancel
              </button>
            </div>
          )}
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

          <ul className="rows" aria-label="Saved memories">
            {shown.map((m) => (
              <li key={m.id} className="row">
                {editing?.id === m.id ? (
                  <div className="row-edit">
                    <textarea
                      value={editing.text}
                      rows={2}
                      maxLength={500}
                      aria-label="Edit memory"
                      autoFocus
                      onChange={(e) => setEditing({ id: m.id, text: e.target.value })}
                      onKeyDown={(e) => {
                        if (e.key === "Escape") setEditing(null);
                        if (e.key === "Enter" && !e.shiftKey) {
                          e.preventDefault();
                          saveEdit();
                        }
                      }}
                    />
                    <div className="row-actions">
                      <button className="btn primary small" onClick={saveEdit} disabled={!editing.text.trim() || busy}>
                        Save
                      </button>
                      <button className="btn small" onClick={() => setEditing(null)}>
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="row-main">
                      <p className="row-text">{m.text}</p>
                      <p className="row-meta">
                        <span className={`tag cat-${m.category}`}>{m.category}</span>
                        <span className="muted small">
                          {SOURCE[m.source]} · {when(m.updated_at)}
                          {m.use_count > 0 ? ` · used ${m.use_count}×` : ""}
                        </span>
                      </p>
                      {m.previous_text && <p className="row-prev muted small">Earlier it said: “{m.previous_text}”</p>}
                    </div>
                    <div className="row-actions">
                      <button className="btn icon small" onClick={() => setEditing({ id: m.id, text: m.text })} aria-label={`Edit memory: ${m.text}`} title="Edit">
                        <PencilIcon size={15} />
                      </button>
                      <button className="btn icon small" onClick={() => setConfirm({ kind: "one", item: m })} aria-label={`Delete memory: ${m.text}`} title="Delete">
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
              <p className="empty-title">{data.items.length === 0 ? "Nothing remembered yet" : "No matches"}</p>
              <p className="muted">{data.items.length === 0 ? "Tell JARVIS something about yourself and say “remember that …”." : "Try a different search or category."}</p>
            </div>
          )}

          <footer className="panel-foot">
            <button className="link danger-link" onClick={() => setConfirm({ kind: "all" })} disabled={data.items.length === 0}>
              <TrashIcon size={14} /> Delete all memories…
            </button>
          </footer>
        </>
      )}

      {confirm && (
        <ConfirmDialog
          title={confirm.kind === "one" ? "Forget this?" : "Delete all memories?"}
          message={
            confirm.kind === "one"
              ? `JARVIS will permanently forget: “${confirm.item.text}”`
              : `This permanently deletes all ${data.items.length} memories. It can't be undone.`
          }
          confirmLabel={confirm.kind === "one" ? "Forget" : "Delete everything"}
          busy={busy}
          onConfirm={() => void doDelete()}
          onCancel={() => setConfirm(null)}
        />
      )}
    </section>
  );
}
