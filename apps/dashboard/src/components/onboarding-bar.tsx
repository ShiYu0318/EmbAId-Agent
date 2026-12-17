"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";

import { IconArrowRight, IconCheck, IconX } from "@/components/icons";
import { StepCelebration, type Celebration } from "@/components/step-celebration";
import { usePoll } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import { refreshLaunchStatus, useLaunchStatus, type LaunchStatus } from "@/lib/launch";
import { SETUP_STEPS, setupHref, stepDone, type SetupStep } from "@/lib/setup";

interface LaunchStep {
  n: SetupStep;
  title: string;
  hint: string;
  cta: string;
  href: string;
  done: boolean;
}

const CTA: Record<SetupStep, string> = { 1: "onboarding.ctaSource", 2: "onboarding.ctaTry", 3: "onboarding.ctaDeploy" };
const TITLE: Record<SetupStep, string> = { 1: "setup.stepSource", 2: "setup.stepTry", 3: "setup.stepDeploy" };

function stepsFor(data: LaunchStatus, t: TranslateFn): LaunchStep[] {
  return SETUP_STEPS.map((n) => ({
    n,
    title: t(TITLE[n]),
    hint: t(`${TITLE[n]}Hint`),
    cta: t(CTA[n]),
    href: setupHref(n),
    done: stepDone(n, data),
  }));
}

const IMPORT_POLL_MS = 4000;

const dismissKey = (projectId: string) => `embaid.launch.dismissed.${projectId}`;

/**
 * The launch path on every page: three steps on one track, the one to do now lit up.
 * It keeps watching on the setup page too, where it shows nothing itself, so finishing a
 * step there still gets its moment in the middle of the screen.
 */
export function OnboardingBar({ projectId }: { projectId: string }) {
  const { t } = useI18n();
  const { data, reload } = useLaunchStatus(projectId);
  const [celebration, setCelebration] = useState<Celebration | null>(null);
  // The bar is keyed by project in the app shell, so this reads once per project.
  const [dismissed, setDismissed] = useState(
    () => typeof window !== "undefined" && window.localStorage.getItem(dismissKey(projectId)) === "1",
  );
  const previousDone = useRef<Set<SetupStep> | null>(null);
  const steps = useMemo(() => (data ? stepsFor(data, t) : []), [data, t]);
  // Importing happens in the background (a crawl can take minutes and has no documents at
  // first), so keep checking until it lands; the other steps announce themselves by event.
  usePoll(Boolean(data && !stepDone(1, data)), reload, IMPORT_POLL_MS);
  // The bar lives in the app shell, so re-read progress whenever the user moves on.
  const pathname = usePathname();
  useEffect(() => reload(), [pathname, reload]);

  useEffect(() => {
    if (!steps.length) return;
    const done = new Set(steps.filter((step) => step.done).map((step) => step.n));
    const before = previousDone.current;
    previousDone.current = done;
    // The first reading is where the user already was, not something they just did.
    if (!before) return;
    const finished = steps.filter((step) => step.done && !before.has(step.n));
    if (!finished.length) return;
    // The setup page keeps its own copy of this status; bring it level with the moment.
    refreshLaunchStatus(projectId);
    const latest = finished[finished.length - 1];
    const next = steps.find((step) => !step.done);
    const frame = window.requestAnimationFrame(() =>
      setCelebration({ id: Date.now(), step: latest.n, total: steps.length, title: latest.title, next: next?.title ?? null }),
    );
    return () => window.cancelAnimationFrame(frame);
  }, [steps, projectId]);

  const clearCelebration = useCallback(() => setCelebration(null), []);
  const moment = <StepCelebration celebration={celebration} onDone={clearCelebration} />;

  // The setup page shows the same three steps in full.
  if (!data || pathname === "/setup") return moment;

  const doneCount = steps.filter((s) => s.done).length;
  const next = steps.find((s) => !s.done);

  if (!next) {
    if (dismissed) return moment;
    return (
      <>
        <section className="launch launch--done" aria-label={t("onboarding.title")}>
          <span className="launch__done-mark" aria-hidden>
            <IconCheck size={14} />
          </span>
          <b>{t("onboarding.allDone")}</b>
          <span className="launch__done-hint">{t("onboarding.allDoneHint")}</span>
          <button
            type="button"
            className="launch__dismiss"
            aria-label={t("onboarding.dismiss")}
            title={t("onboarding.dismiss")}
            onClick={() => {
              window.localStorage.setItem(dismissKey(projectId), "1");
              setDismissed(true);
            }}
          >
            <IconX size={14} />
          </button>
        </section>
        {moment}
      </>
    );
  }

  return (
    <>
      <section className="launch" aria-label={t("onboarding.title")}>
        <div className="launch__intro">
          <span className="launch__eyebrow">{t("onboarding.title")}</span>
          <b className="launch__headline">{t("onboarding.stepOf", { n: next.n, total: steps.length })}</b>
        </div>

        <ol
          className="launch__track"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={steps.length}
          aria-valuenow={doneCount}
          aria-valuetext={t("onboarding.progressText", { done: doneCount, total: steps.length })}
          aria-label={t("onboarding.title")}
        >
          {steps.map((step, i) => {
            const state = step.done ? "done" : step === next ? "current" : "upcoming";
            // A rail segment fills once both steps it joins are done.
            const joined = step.done && Boolean(steps[i + 1]?.done);
            return (
              <li
                key={step.n}
                className="launch__step"
                data-state={state}
                data-joined={joined || undefined}
                style={{ "--i": i } as CSSProperties}
              >
                <span className="launch__node" aria-hidden>
                  {step.done ? <IconCheck size={14} /> : step.n}
                </span>
                <span className="launch__text">
                  <b>{step.title}</b>
                  {state === "done" ? (
                    <small>{t("onboarding.done")}</small>
                  ) : state === "current" ? (
                    <Link href={step.href}>{step.cta}</Link>
                  ) : (
                    <small>{step.hint}</small>
                  )}
                </span>
              </li>
            );
          })}
        </ol>

        <Link href={next.href} className="launch__next">
          <span>{t("onboarding.next")}</span>
          <b>{next.title}</b>
          <IconArrowRight size={14} />
        </Link>
      </section>
      {moment}
    </>
  );
}
