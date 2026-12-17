"use client";

import { useState } from "react";

import { IconCheck } from "@/components/icons";
import { Field, Input, PasswordInput } from "@/components/ui";
import { useAuth } from "@/lib/auth/context";
import { useAsyncData } from "@/lib/hooks";
import { LOCALE_LABELS, LOCALES, useI18n, type TranslateFn } from "@/lib/i18n";
import { useTheme, type Theme } from "@/lib/theme";
import { SettingsCard, useSave } from "./card";

const MIN_PASSWORD = 10;

export function ProfileSection({ t }: { t: TranslateFn }) {
  const { api, user, updateUser } = useAuth();
  const [name, setName] = useState(user?.display_name ?? "");
  const { state, run } = useSave(t);
  const dirty = name.trim() !== (user?.display_name ?? "");

  return (
    <SettingsCard
      id="profile"
      title={t("settings.profileTitle")}
      description={t("settings.profileText")}
      dirty={dirty}
      save={state}
      onSave={() => void run(async () => updateUser(await api.auth.updateMe({ display_name: name.trim() })))}
      t={t}
    >
      <Field label={t("auth.displayName")}>
        <Input
          value={name}
          maxLength={120}
          placeholder={t("auth.displayNamePlaceholder")}
          onChange={(e) => setName(e.target.value)}
        />
      </Field>
      <Field label={t("auth.email")} hint={t("settings.emailHint")}>
        <Input value={user?.email ?? ""} readOnly />
      </Field>
    </SettingsCard>
  );
}

export function passwordProblem(
  next: string,
  confirm: string,
): "short" | "mismatch" | null {
  if (next.length > 0 && next.length < MIN_PASSWORD) return "short";
  if (confirm.length > 0 && next !== confirm) return "mismatch";
  return null;
}

export function PasswordSection({ t }: { t: TranslateFn }) {
  const { api, user } = useAuth();
  const needsCurrent = user?.has_password !== false;
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const { state, run } = useSave(t);
  const problem = passwordProblem(next, confirm);
  const ready = (!needsCurrent || current.length > 0) && next.length >= MIN_PASSWORD && next === confirm;

  return (
    <SettingsCard
      id="password"
      title={t("settings.passwordTitle")}
      description={needsCurrent ? t("settings.passwordText") : t("settings.passwordFirst")}
      dirty={ready}
      save={state}
      saveLabel={t("settings.passwordSave")}
      onSave={() =>
        void run(async () => {
          await api.auth.changePassword({
            current_password: needsCurrent ? current : undefined,
            new_password: next,
          });
          setCurrent("");
          setNext("");
          setConfirm("");
        })
      }
      t={t}
    >
      {needsCurrent && (
        <Field label={t("settings.currentPassword")}>
          <PasswordInput
            autoComplete="current-password"
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
          />
        </Field>
      )}
      <div className="set-grid">
        <Field
          label={t("settings.newPassword")}
          hint={t("auth.passwordHint")}
          error={problem === "short" ? t("settings.passwordShort") : undefined}
        >
          <PasswordInput
            meter
            autoComplete="new-password"
            value={next}
            onChange={(e) => setNext(e.target.value)}
          />
        </Field>
        <Field
          label={t("settings.confirmPassword")}
          error={problem === "mismatch" ? t("settings.passwordMismatch") : undefined}
          hint={confirm && confirm === next ? (
            <span className="password-match">
              <IconCheck size={13} aria-hidden />
              {t("password.match")}
            </span>
          ) : undefined}
        >
          <PasswordInput
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
          />
        </Field>
      </div>
    </SettingsCard>
  );
}

export function OrganizationSection({ t }: { t: TranslateFn }) {
  const { api } = useAuth();
  const { data, reload } = useAsyncData(() => api.auth.organization(), []);
  // The draft is null until the user types, so the field shows the loaded name without an effect.
  const [draft, setDraft] = useState<string | null>(null);
  const name = draft ?? data?.name ?? "";
  const { state, run } = useSave(t);

  return (
    <SettingsCard
      id="organization"
      title={t("settings.organizationTitle")}
      description={t("settings.organizationText")}
      dirty={Boolean(data && name.trim() && name.trim() !== data.name)}
      save={state}
      onSave={() =>
        void run(async () => {
          await api.auth.renameOrganization(name.trim());
          reload();
        })
      }
      t={t}
    >
      <Field label={t("auth.organizationName")}>
        <Input
          value={name}
          maxLength={160}
          disabled={!data}
          placeholder={t("auth.organizationPlaceholder")}
          onChange={(e) => setDraft(e.target.value)}
        />
      </Field>
    </SettingsCard>
  );
}

export function AppearanceSection({ t }: { t: TranslateFn }) {
  const { theme, setTheme } = useTheme();
  const { locale, setLocale } = useI18n();
  const themes: Theme[] = ["light", "dark"];

  return (
    <SettingsCard
      id="appearance"
      title={t("settings.appearanceTitle")}
      description={t("settings.appearanceText")}
      t={t}
    >
      <Field label={t("settings.theme")}>
        <span className="set-segment" role="radiogroup" aria-label={t("settings.theme")}>
          {themes.map((option) => (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={theme === option}
              onClick={() => setTheme(option)}
            >
              {t(`settings.theme_${option}`)}
            </button>
          ))}
        </span>
      </Field>
      <Field label={t("settings.language")}>
        <span className="set-segment" role="radiogroup" aria-label={t("settings.language")}>
          {LOCALES.map((option) => (
            <button
              key={option}
              type="button"
              role="radio"
              lang={option}
              aria-checked={locale === option}
              onClick={() => setLocale(option)}
            >
              {LOCALE_LABELS[option]}
            </button>
          ))}
        </span>
      </Field>
    </SettingsCard>
  );
}
