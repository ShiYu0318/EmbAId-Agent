"use client";

import { useId, useState, type ReactNode } from "react";

import { IconChevronDown } from "@/components/icons";

import type { IngestionStep } from "@/lib/api/types";
import { createTranslator, type Locale, type TranslateFn } from "@/lib/i18n";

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
        <FailureDetail reason={formatSourceError(lastError, locale)} t={t ?? createTranslator(locale)} />
      ) : null}
    </div>
  );
}

// A failure reason can run to several lines; folded, it keeps the table row one line tall.
function FailureDetail({ reason, t }: { reason: string; t: TranslateFn }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <>
      <button
        type="button"
        className={styles.detailToggle}
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((value) => !value)}
      >
        {t(open ? "knowledge.hideErrorDetail" : "knowledge.showErrorDetail")}
        <IconChevronDown size={14} aria-hidden="true" />
      </button>
      <div id={id} className={styles.detail} data-open={open}>
        <div>{open && <p className={styles.error}>{reason}</p>}</div>
      </div>
    </>
  );
}
