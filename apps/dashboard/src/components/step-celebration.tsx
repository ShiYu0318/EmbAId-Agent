"use client";

import { useEffect, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";

import { useI18n } from "@/lib/i18n";

export interface Celebration {
  /** Changes for every completion, so the same step finishing twice still replays. */
  id: number;
  step: number;
  total: number;
  title: string;
  /** The step to do next, or null when this completion finished the whole launch. */
  next: string | null;
}

const STEP_MS = 2600;
const FINAL_MS = 3600;
const EXIT_MS = 320;

/**
 * A moment in the middle of the screen when a launch step is done: a check that draws itself,
 * the step's name and what comes next. It never takes focus or blocks a click, and it
 * leaves on its own.
 */
export function StepCelebration({ celebration, onDone }: { celebration: Celebration | null; onDone: () => void }) {
  if (!celebration || typeof document === "undefined") return null;
  // A new completion remounts the moment, so its timers and exit state start fresh.
  return createPortal(<Moment key={celebration.id} celebration={celebration} onDone={onDone} />, document.body);
}

function Moment({ celebration, onDone }: { celebration: Celebration; onDone: () => void }) {
  const { t } = useI18n();
  const [leaving, setLeaving] = useState(false);
  const final = celebration.next === null;

  useEffect(() => {
    const stay = final ? FINAL_MS : STEP_MS;
    const exit = window.setTimeout(() => setLeaving(true), stay - EXIT_MS);
    const done = window.setTimeout(onDone, stay);
    return () => {
      window.clearTimeout(exit);
      window.clearTimeout(done);
    };
  }, [final, onDone]);

  return (
    <div
      className="celebrate"
      data-final={final || undefined}
      data-leaving={leaving || undefined}
      role="status"
      aria-live="polite"
    >
      <div className="celebrate__card">
        <div className="celebrate__badge" aria-hidden>
          {final ? (
            <span className="celebrate__burst">
              {Array.from({ length: 12 }, (_, i) => (
                <i key={i} style={{ "--angle": `${i * 30}deg` } as CSSProperties} />
              ))}
            </span>
          ) : null}
          <span className="celebrate__ripple" />
          <svg viewBox="0 0 64 64" width="72" height="72">
            <circle className="celebrate__ring" cx="32" cy="32" r="28" pathLength={1} />
            <path className="celebrate__check" d="M20 33.5 28.5 42 45 24" pathLength={1} />
          </svg>
        </div>
        <span className="celebrate__eyebrow">
          {final
            ? t("onboarding.celebrateAll")
            : t("onboarding.celebrateStep", { n: celebration.step, total: celebration.total })}
        </span>
        <b className="celebrate__title">{final ? t("onboarding.celebrateAllTitle") : celebration.title}</b>
        <span className="celebrate__next">
          {final ? t("onboarding.celebrateAllHint") : t("onboarding.celebrateNext", { step: celebration.next ?? "" })}
        </span>
      </div>
    </div>
  );
}
