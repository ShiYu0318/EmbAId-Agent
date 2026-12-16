"use client";

import { useCallback, useState, type ReactNode } from "react";

import { Button } from "@/components/ui";
import { errorMessage } from "@/lib/hooks";
import type { TranslateFn } from "@/lib/i18n";

export type SaveState = { busy: boolean; saved: boolean; error: string | null };

/** Save one settings card: tracks its own progress so cards never send each other's fields. */
export function useSave(t: TranslateFn) {
  const [state, setState] = useState<SaveState>({ busy: false, saved: false, error: null });
  const run = useCallback(
    async (action: () => Promise<unknown>) => {
      setState({ busy: true, saved: false, error: null });
      try {
        await action();
        setState({ busy: false, saved: true, error: null });
        return true;
      } catch (err) {
        setState({ busy: false, saved: false, error: errorMessage(t, err) });
        return false;
      }
    },
    [t],
  );
  const reset = useCallback(() => setState((s) => ({ ...s, saved: false })), []);
  return { state, run, reset };
}

export function SettingsCard({
  id,
  title,
  description,
  children,
  footnote,
  dirty,
  save,
  onSave,
  saveLabel,
  tone,
  t,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  children: ReactNode;
  footnote?: ReactNode;
  dirty?: boolean;
  save?: SaveState;
  onSave?: () => void;
  saveLabel?: string;
  tone?: "danger";
  t: TranslateFn;
}) {
  return (
    <section
      id={id}
      className={tone === "danger" ? "set-card set-card--danger" : "set-card"}
      aria-labelledby={`${id}-title`}
    >
      <div className="set-card__body">
        <h2 id={`${id}-title`} className="set-card__title">
          {title}
        </h2>
        {description ? <p className="set-card__text">{description}</p> : null}
        <div className="set-card__fields">{children}</div>
      </div>
      {(onSave || footnote) && (
        <div className="set-card__foot">
          <span className="set-card__note" role="status">
            {save?.error ? (
              <span className="set-card__error" role="alert">{save.error}</span>
            ) : save?.saved && !dirty ? (
              <span className="set-card__saved">{t("settings.saved")}</span>
            ) : (
              footnote
            )}
          </span>
          {onSave && (
            <Button
              variant="primary"
              size="sm"
              loading={save?.busy}
              disabled={!dirty}
              onClick={onSave}
            >
              {saveLabel ?? t("common.save")}
            </Button>
          )}
        </div>
      )}
    </section>
  );
}
