import { useEffect, useId, useRef, useState, type ReactNode } from "react";

/** A button that opens a floating panel; closes on outside click or Escape. */
export function Popover({
  label,
  icon,
  badge,
  align = "right",
  className = "",
  children,
}: {
  label: string;
  icon?: ReactNode;
  badge?: ReactNode;
  align?: "left" | "right";
  className?: string;
  children: ReactNode | ((close: () => void) => ReactNode);
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => !root.current?.contains(e.target as Node) && setOpen(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className={`popover ${className}`} ref={root}>
      <button
        className="btn ghost"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        title={label}
      >
        {icon}
        <span className="btn-label">{label}</span>
        {badge}
      </button>
      {open && (
        <div id={id} className={`popover-panel ${align}`} role="dialog" aria-label={label}>
          {typeof children === "function" ? children(() => setOpen(false)) : children}
        </div>
      )}
    </div>
  );
}
