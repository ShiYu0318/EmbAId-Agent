"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";

import { IconArrowRight, IconCheck, IconChevronDown } from "@/components/icons";
import { usePoll } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import { useLaunchStatus, type LaunchStatus } from "@/lib/launch";
import { SETUP_STEPS, setupHref, stepDone, type SetupStep } from "@/lib/setup";

interface LaunchStep {
  id: string;
  title: string;
  cta: string;
  href: string;
  done: boolean;
}

const CTA: Record<SetupStep, string> = { 1: "onboarding.ctaSource", 2: "onboarding.ctaTry", 3: "onboarding.ctaDeploy" };
const TITLE: Record<SetupStep, string> = { 1: "setup.stepSource", 2: "setup.stepTry", 3: "setup.stepDeploy" };

function stepsFor(data: LaunchStatus, t: TranslateFn): LaunchStep[] {
  return SETUP_STEPS.map((n) => ({
    id: String(n),
    title: t(TITLE[n]),
    cta: t(CTA[n]),
    href: setupHref(n),
    done: stepDone(n, data),
  }));
}

export function OnboardingBar({ projectId }: { projectId: string }) {
  const { t } = useI18n();
  const { data, reload } = useLaunchStatus(projectId);
  const [open, setOpen] = useState<boolean | null>(null);
  const [completed, setCompleted] = useState<string[]>([]);
  const previousDone = useRef<Set<string> | null>(null);
  const announcementTimer = useRef<number | null>(null);
  const steps = useMemo(() => data ? stepsFor(data, t) : [], [data, t]);
  usePoll(Boolean(data?.hasDocuments && !data.indexed), reload);
  // The bar lives in the app shell, so re-read progress whenever the user moves on.
  const pathname = usePathname();
  useEffect(() => reload(), [pathname, reload]);

  useEffect(() => {
    if (!steps.length) return;
    const done = new Set(steps.filter((step) => step.done).map((step) => step.id));
    const newlyDone = previousDone.current
      ? [...done].filter((id) => !previousDone.current?.has(id))
      : [];
    previousDone.current = done;
    if (!newlyDone.length) return;
    const frame = window.requestAnimationFrame(() => {
      setCompleted(newlyDone);
      if (announcementTimer.current !== null) window.clearTimeout(announcementTimer.current);
      announcementTimer.current = window.setTimeout(() => setCompleted([]), 4500);
    });
    return () => window.cancelAnimationFrame(frame);
  }, [steps]);

  useEffect(() => () => {
    if (announcementTimer.current !== null) window.clearTimeout(announcementTimer.current);
  }, []);

  // The setup page shows the same three steps in full.
  if (!data || pathname === "/setup") return null;

  const doneCount = steps.filter((s) => s.done).length;
  const next = steps.find((s) => !s.done);
  // New projects see every step; once most of the work is done the bar stays compact.
  const expanded = open ?? doneCount < 2;

  return (
    <section className="launch" aria-label={t("onboarding.title")}>
      <div className="launch__head">
        <div className="launch__summary">
          <span className="launch__title">{t("onboarding.title")}</span>
          <span className="launch__count">
            {doneCount}/{steps.length}
          </span>
        </div>

        <div
          className="launch__meter"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={steps.length}
          aria-valuenow={doneCount}
          aria-label={t("onboarding.title")}
        >
          {steps.map((s) => (
            <span key={s.id} data-done={s.done || undefined} data-recent={completed.includes(s.id) || undefined} title={s.title} />
          ))}
        </div>

        {next ? (
          <Link href={next.href} className="launch__next">
            <span>{t("onboarding.next")}</span>
            <b>{next.title}</b>
            <IconArrowRight size={14} />
          </Link>
        ) : (
          <span className="launch__done">
            <IconCheck size={14} />
            {t("onboarding.allDone")}
          </span>
        )}

        <button type="button" className="launch__toggle" aria-expanded={expanded} onClick={() => setOpen(!expanded)}>
          {expanded ? t("onboarding.collapse") : t("onboarding.showAll")}
          <IconChevronDown size={14} />
        </button>
      </div>

      <div className="launch__announcement" aria-live="polite">
        {completed.length ? t("onboarding.completedStep", {
          step: steps.filter((step) => completed.includes(step.id)).map((step) => step.title).join(" · "),
        }) : null}
      </div>

      {expanded ? (
        <ol className="launch__steps">
          {steps.map((step, i) => (
            <li key={step.id} data-done={step.done || undefined} data-next={step === next || undefined} data-recent={completed.includes(step.id) || undefined}>
              <span className="launch__mark" aria-hidden>
                {step.done ? <IconCheck size={13} /> : i + 1}
              </span>
              <div className="launch__step">
                <b>{step.title}</b>
                {step.done ? <small>{t("onboarding.done")}</small> : <Link href={step.href}>{step.cta}</Link>}
              </div>
            </li>
          ))}
        </ol>
      ) : null}
    </section>
  );
}
