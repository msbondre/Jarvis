import type { AutomationRun } from "../api";
import { CheckIcon, XIcon } from "./icons";

const WORD: Record<AutomationRun["status"], string> = { running: "Running", done: "Finished", failed: "Stopped by a problem", stopped: "Stopped" };
const STEP_MARK: Record<string, string> = { pending: "○", running: "◐", done: "✓", failed: "✕", skipped: "–", stopped: "■" };

/** What JARVIS is doing on the computer right now (or just did), step by step, with the emergency Stop. */
export function AutomationBar({ run, stopping, onStop, onDismiss }: { run: AutomationRun | null; stopping: boolean; onStop: () => void; onDismiss: () => void }) {
  if (!run) return null;
  const live = run.status === "running";
  const failed = run.steps.find((s) => s.status === "failed");
  return (
    <section className={`automation ${run.status}`} role="status" aria-live="polite" aria-label="Automation">
      <div className="automation-head">
        <span className="automation-dot" aria-hidden="true" />
        <strong className="automation-title">{run.title}</strong>
        <span className="automation-state">{WORD[run.status]}</span>
        {live ? (
          <button className="btn danger small stop" onClick={onStop} disabled={stopping} title="Stop right now (Esc)" aria-label="Stop automation">
            <XIcon size={13} /> {stopping ? "Stopping…" : "Stop"}
          </button>
        ) : (
          <button className="btn icon small" onClick={onDismiss} aria-label="Dismiss" title="Dismiss">
            <XIcon size={13} />
          </button>
        )}
      </div>
      {(run.steps.length > 1 || failed) && (
        <ol className="automation-steps">
          {run.steps.map((s) => (
            <li key={s.n} className={`step ${s.status}`}>
              <span className="step-mark" aria-hidden="true">
                {s.status === "done" ? <CheckIcon size={12} /> : STEP_MARK[s.status]}
              </span>
              <span>{s.label}</span>
              {s.detail && s.status !== "done" && <span className="muted small"> {s.detail}</span>}
              <span className="sr-only"> ({s.status})</span>
            </li>
          ))}
        </ol>
      )}
      {run.steps.length === 1 && failed === undefined && run.steps[0].detail && <p className="muted small">{run.steps[0].detail}</p>}
    </section>
  );
}
