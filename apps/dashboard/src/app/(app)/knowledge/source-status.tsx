"use client";

import type { ReactNode } from "react";

import type { IngestionStep } from "@/lib/api/types";
import type { Locale, TranslateFn } from "@/lib/i18n";

import { formatSourceError } from "./crawl-error-messages";
import styles from "./source-status.module.css";

const stepLabels = {
  fetch: "knowledge.stepFetch",
  parse: "knowledge.stepParse",
  ocr: "knowledge.stepOcr",
  embed: "knowledge.stepEmbed",
  store: "knowledge.stepStore",
} as const;

export function SourceStatus({
  status,
  lastError,
  locale,
  children,
  currentStep,
  failedStep,
  t,
}: {
  status: string;
  lastError: string | null;
  locale: Locale;
  children: ReactNode;
  currentStep?: IngestionStep | null;
  failedStep?: IngestionStep | null;
  t?: TranslateFn;
}) {
  return (
    <div className={styles.status}>
      {children}
      {status === "processing" && currentStep && t && (
        <p>{t("knowledge.currentStep", { step: t(stepLabels[currentStep]) })}</p>
      )}
      {status === "failed" && failedStep && t && (
        <p className={styles.error}>
          {t("knowledge.failedStep", { step: t(stepLabels[failedStep]) })}
        </p>
      )}
      {status === "failed" && lastError ? (
        <p className={styles.error}>{formatSourceError(lastError, locale)}</p>
      ) : null}
    </div>
  );
}
