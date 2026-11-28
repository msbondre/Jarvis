import type { Alert } from "../useReminders";
import { BellIcon, XIcon } from "./icons";

/** Reminders that have just come due, shown over whichever screen is open until the user answers them. */
export function ReminderAlerts({
  alerts,
  onDismiss,
  onSnooze,
  onComplete,
}: {
  alerts: Alert[];
  onDismiss: (key: string) => void;
  onSnooze: (a: Alert, minutes: number) => Promise<void>;
  onComplete: (a: Alert) => Promise<void>;
}) {
  if (alerts.length === 0) return null;
  return (
    <div className="alerts" role="region" aria-label="Reminders" aria-live="assertive">
      {alerts.map((a) => (
        <div key={a.key} className={`alert ${a.kind} ${a.late ? "late" : ""}`} role="alert">
          <BellIcon size={18} />
          <div className="alert-body">
            <p className="alert-title">{a.kind === "info" ? "Test notification" : a.late ? "Overdue reminder" : "Reminder"}</p>
            <p className="alert-text">{a.text}</p>
            {a.kind === "reminder" && (
              <div className="alert-actions">
                <button className="btn small primary" onClick={() => void onComplete(a).catch(() => {})}>
                  Done
                </button>
                <button className="btn small" onClick={() => void onSnooze(a, 10).catch(() => {})}>
                  Snooze 10 min
                </button>
              </div>
            )}
          </div>
          <button className="btn icon small" onClick={() => onDismiss(a.key)} aria-label="Dismiss" title="Dismiss">
            <XIcon size={14} />
          </button>
        </div>
      ))}
    </div>
  );
}
