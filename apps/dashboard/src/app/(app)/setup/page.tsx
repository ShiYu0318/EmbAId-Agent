"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { IconCheck } from "@/components/icons";
import { PageHeader, RequireProject } from "@/components/page";
import { LoadingBlock } from "@/components/ui";
import { useAuth } from "@/lib/auth/context";
import { useAsyncData, usePoll } from "@/lib/hooks";
import { useI18n } from "@/lib/i18n";
import { useLaunchStatus } from "@/lib/launch";
import { SETUP_STEPS, activeCrawl, firstOpenStep, parseStep, setupHref, stepDone, type SetupStep } from "@/lib/setup";
import { DeployStep, SourceStep, TryStep } from "./steps";
import styles from "./setup.module.css";

const STEP_KEYS: Record<SetupStep, string> = { 1: "setup.stepSource", 2: "setup.stepTry", 3: "setup.stepDeploy" };

function SetupFlow({ projectId }: { projectId: string }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const params = useSearchParams();
  const launch = useLaunchStatus(projectId);
  const sources = useAsyncData(() => api.sources.list(projectId), [projectId]);
  const crawling = Boolean(sources.data && activeCrawl(sources.data));
  usePoll(crawling, sources.reload, 2500);
  usePoll(crawling || Boolean(launch.data && !launch.data.indexed && launch.data.hasDocuments), launch.reload, 4000);

  if (!launch.data || !sources.data) return <LoadingBlock label={t("common.loading")} />;
  const status = launch.data;
  const step = parseStep(params.get("step")) ?? firstOpenStep(status);

  return (
    <div className={styles.flow}>
      <nav aria-label={t("setup.stepsLabel")}>
        <ol className={styles.stepper}>
          {SETUP_STEPS.map((n) => {
            const done = stepDone(n, status);
            return (
              <li key={n} data-done={done || undefined} data-current={n === step || undefined}>
                <Link href={setupHref(n)} aria-current={n === step ? "step" : undefined} className={styles.stepLink}>
                  <span className={styles.stepMark} aria-hidden>
                    {done ? <IconCheck size={13} /> : n}
                  </span>
                  <span className={styles.stepText}>
                    <b>{t(STEP_KEYS[n])}</b>
                    <small>{done ? t("setup.stepDone") : t(`${STEP_KEYS[n]}Hint`)}</small>
                  </span>
                </Link>
              </li>
            );
          })}
        </ol>
      </nav>

      <div className={styles.body} key={step}>
        {step === 1 ? (
          <SourceStep projectId={projectId} status={status} sources={sources.data} onChanged={sources.reload} />
        ) : step === 2 ? (
          <TryStep projectId={projectId} status={status} sources={sources.data} />
        ) : (
          <DeployStep projectId={projectId} sources={sources.data} />
        )}
      </div>
    </div>
  );
}

function SetupContent() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("setup.title")} subtitle={t("setup.subtitle")} />
      <RequireProject>{(projectId) => <SetupFlow key={projectId} projectId={projectId} />}</RequireProject>
    </>
  );
}

export default function SetupPage() {
  const { t } = useI18n();
  return (
    <Suspense fallback={<LoadingBlock label={t("common.loading")} />}>
      <SetupContent />
    </Suspense>
  );
}
