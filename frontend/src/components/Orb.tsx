import { useEffect, useRef } from "react";
import type { AssistantState } from "../useAssistant";

/**
 * The reactor-style orb. Everything that moves is a CSS transform/opacity animation (compositor
 * friendly, cheap on integrated graphics). Only while LISTENING or SPEAKING does a requestAnimationFrame
 * loop run, and it only writes one CSS variable (--level, the live loudness of the mic / the voice).
 */
export function Orb({
  state,
  paused,
  getLevel,
}: {
  state: AssistantState;
  paused: boolean;
  getLevel: () => number;
}) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const live = (state === "listening" || state === "speaking") && !paused;
    if (!live) {
      el.style.setProperty("--level", "0");
      return;
    }
    let raf = 0;
    let smooth = 0;
    let frame = 0;
    let shown = "";
    const tick = () => {
      raf = requestAnimationFrame(tick);
      if (++frame % 2) return; // 30 Hz is plenty for a glow and halves the style work
      smooth = Math.max(getLevel(), smooth * 0.8); // quick attack, gentle release
      const v = (Math.round(smooth * 40) / 40).toFixed(3); // quantized: no write (and no style recalc) if unchanged
      if (v !== shown) {
        shown = v;
        el.style.setProperty("--level", v);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [state, paused, getLevel]);

  return (
    <div className="orb" ref={ref} data-state={state} data-paused={paused} aria-hidden="true">
      <div className="orb-glow" />
      <div className="orb-ripple r1" />
      <div className="orb-ripple r2" />
      <div className="orb-ripple r3" />
      <div className="orb-ticks" />
      <div className="orb-ring ring-a" />
      <div className="orb-ring ring-b" />
      <div className="orb-ring ring-c" />
      {/* outer = live audio level (only changes while listening/speaking); inner = breathing animation
          with literal keyframes, so it runs on the compositor with no main-thread work */}
      <div className="orb-core">
        <i />
      </div>
    </div>
  );
}
