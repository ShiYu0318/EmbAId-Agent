"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button, Field, InlineNotice, Input, Select, Textarea } from "@/components/ui";
import type { ChatProvider, EmbeddingProvider, Project, ProjectUpdateBody } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { formatDate, formatDateTime, formatNumber } from "@/lib/format";
import { useAsyncData } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import { useProjects } from "@/lib/project-context";
import { CHAT_PROVIDER_OPTIONS, EMBEDDING_PROVIDER_OPTIONS, useApiHealth } from "@/lib/providers";
import { SettingsCard, useSave } from "./card";

const ANSWER_LOCALES = [
  { value: "zh-TW", label: "繁體中文" },
  { value: "zh-CN", label: "简体中文" },
  { value: "en", label: "English" },
  { value: "ja", label: "日本語" },
];
const MAX_SYSTEM_PROMPT_CHARS = 8000;

type SectionProps = { project: Project; t: TranslateFn };

function useProjectSave(project: Project, t: TranslateFn) {
  const { update } = useProjects();
  const { state, run } = useSave(t);
  return { state, save: (body: ProjectUpdateBody) => run(() => update(project.id, body)) };
}

function CopyField({ label, value, t }: { label: string; value: string; t: TranslateFn }) {
  const [copied, setCopied] = useState(false);
  return (
    <Field label={label}>
      <span className="set-copy">
        <Input value={value} readOnly onFocus={(event) => event.currentTarget.select()} />
        <Button
          size="sm"
          onClick={() => {
            void navigator.clipboard?.writeText(value).then(
              () => {
                setCopied(true);
                window.setTimeout(() => setCopied(false), 1600);
              },
              () => undefined,
            );
          }}
        >
          {copied ? t("settings.copied") : t("settings.copy")}
        </Button>
      </span>
    </Field>
  );
}

export function GeneralSection({ project, t }: SectionProps) {
  const [name, setName] = useState(project.name);
  const [locale, setLocale] = useState(project.default_locale);
  const { state, save } = useProjectSave(project, t);
  const dirty = name.trim() !== project.name || locale !== project.default_locale;
  const created = formatDateTime(project.created_at);

  return (
    <SettingsCard
      id="general"
      title={t("settings.generalTitle")}
      description={t("settings.generalText")}
      dirty={dirty && Boolean(name.trim())}
      save={state}
      onSave={() => void save({ name: name.trim(), default_locale: locale })}
      t={t}
    >
      <Field label={t("project.projectName")}>
        <Input value={name} maxLength={160} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label={t("project.defaultLocale")} hint={t("settings.localeHint")}>
        <Select value={locale} onChange={(e) => setLocale(e.target.value)}>
          {ANSWER_LOCALES.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>
      </Field>
      <div className="set-grid">
        <CopyField label={t("settings.projectId")} value={project.id} t={t} />
        <Field label={t("settings.createdAt")}>
          <Input value={created} readOnly />
        </Field>
      </div>
    </SettingsCard>
  );
}

export function ModelSection({ project, t }: SectionProps) {
  const [chatProvider, setChatProvider] = useState<ChatProvider>(project.chat_provider);
  const [chatModel, setChatModel] = useState(project.chat_model);
  const [embeddingProvider, setEmbeddingProvider] = useState<EmbeddingProvider>(
    project.embedding_provider,
  );
  const [embeddingModel, setEmbeddingModel] = useState(project.embedding_model);
  const { state, save } = useProjectSave(project, t);
  const health = useApiHealth();
  const providerStatus = health?.providers ?? null;
  // Only the pgvector column has a fixed size, so a mismatch breaks uploads there.
  const mismatch =
    health?.search_backend === "postgres" && health.embeddings?.status === "mismatch"
      ? health.embeddings
      : null;
  const embeddingChanged =
    embeddingProvider !== project.embedding_provider || embeddingModel !== project.embedding_model;
  const dirty =
    embeddingChanged || chatProvider !== project.chat_provider || chatModel !== project.chat_model;
  const label = (name: string | null, id: string) => {
    const text = name ?? t("project.providerCompatible");
    return providerStatus && providerStatus[id] === false
      ? t("project.providerMissing", { name: text })
      : text;
  };
  const example = (options: typeof CHAT_PROVIDER_OPTIONS, id: string) =>
    options.find((o) => o.id === id)?.example ?? "";

  return (
    <SettingsCard
      id="model"
      title={t("settings.modelTitle")}
      description={t("settings.modelText")}
      dirty={dirty && Boolean(chatModel.trim() && embeddingModel.trim())}
      save={state}
      onSave={() =>
        void save({
          chat_provider: chatProvider,
          chat_model: chatModel.trim(),
          embedding_provider: embeddingProvider,
          embedding_model: embeddingModel.trim(),
        })
      }
      t={t}
    >
      <div className="set-grid">
        <Field label={t("project.chatProvider")}>
          <Select
            value={chatProvider}
            onChange={(e) => {
              const next = e.target.value as ChatProvider;
              setChatProvider(next);
              // a model name belongs to its provider: suggest one for the new provider
              setChatModel(
                next === project.chat_provider ? project.chat_model : example(CHAT_PROVIDER_OPTIONS, next),
              );
            }}
          >
            {CHAT_PROVIDER_OPTIONS.map((option) => (
              <option key={option.id} value={option.id}>
                {label(option.label, option.id)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t("project.chatModel")}>
          <Input
            value={chatModel}
            placeholder={t("project.modelPlaceholder", {
              example: example(CHAT_PROVIDER_OPTIONS, chatProvider),
            })}
            onChange={(e) => setChatModel(e.target.value)}
          />
        </Field>
        <Field label={t("project.embeddingProvider")}>
          <Select
            value={embeddingProvider}
            onChange={(e) => {
              const next = e.target.value as EmbeddingProvider;
              setEmbeddingProvider(next);
              setEmbeddingModel(
                next === project.embedding_provider
                  ? project.embedding_model
                  : example(EMBEDDING_PROVIDER_OPTIONS, next),
              );
            }}
          >
            {EMBEDDING_PROVIDER_OPTIONS.map((option) => (
              <option key={option.id} value={option.id}>
                {label(option.label, option.id)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t("project.embeddingModel")}>
          <Input
            value={embeddingModel}
            placeholder={t("project.modelPlaceholder", {
              example: example(EMBEDDING_PROVIDER_OPTIONS, embeddingProvider),
            })}
            onChange={(e) => setEmbeddingModel(e.target.value)}
          />
        </Field>
      </div>
      {embeddingChanged && <InlineNotice>{t("project.embeddingChangeHint")}</InlineNotice>}
      {mismatch && (
        <InlineNotice>
          {t("project.dimensionMismatch", {
            configured: mismatch.configured_dimensions ?? "?",
            actual: mismatch.actual_dimensions ?? "?",
            model: mismatch.model ?? "",
          })}
        </InlineNotice>
      )}
    </SettingsCard>
  );
}

/** What the confidence threshold means at a given value, in the words a project owner uses. */
export function thresholdMeaning(value: number): "lenient" | "balanced" | "strict" {
  if (value < 0.25) return "lenient";
  if (value <= 0.5) return "balanced";
  return "strict";
}

export function AnswersSection({ project, t }: SectionProps) {
  const { api } = useAuth();
  const [threshold, setThreshold] = useState(project.confidence_threshold);
  const [staleness, setStaleness] = useState(project.staleness_days);
  const [prompt, setPrompt] = useState(project.system_prompt ?? "");
  const { state, save } = useProjectSave(project, t);
  const templates = useAsyncData(() => api.projects.templates(), []);
  const dirty =
    threshold !== project.confidence_threshold ||
    staleness !== project.staleness_days ||
    prompt !== (project.system_prompt ?? "");

  return (
    <SettingsCard
      id="answers"
      title={t("settings.answersTitle")}
      description={t("settings.answersText")}
      dirty={dirty && staleness >= 1}
      save={state}
      onSave={() =>
        void save({
          confidence_threshold: threshold,
          staleness_days: staleness,
          system_prompt: prompt.trim() ? prompt : null,
        })
      }
      t={t}
    >
      <Field label={t("project.confidenceThreshold")} hint={t(`settings.threshold_${thresholdMeaning(threshold)}`)}>
        <span className="set-range">
          <input
            type="range"
            min={0}
            max={1}
            step={0.05}
            value={threshold}
            aria-valuetext={threshold.toFixed(2)}
            onChange={(e) => setThreshold(Number(e.target.value))}
          />
          <output className="set-range__value">{threshold.toFixed(2)}</output>
        </span>
      </Field>
      <span className="set-scale" aria-hidden>
        <span>{t("settings.thresholdMoreAnswers")}</span>
        <span>{t("settings.thresholdFewerMistakes")}</span>
      </span>
      <Field label={t("project.stalenessDays")} hint={t("project.stalenessDaysHint")}>
        <Input
          type="number"
          min={1}
          max={3650}
          value={staleness}
          onChange={(e) => setStaleness(Number(e.target.value))}
        />
      </Field>
      <Field
        label={t("project.systemPrompt")}
        hint={t("settings.promptCount", { count: prompt.length, max: MAX_SYSTEM_PROMPT_CHARS })}
      >
        <Textarea
          rows={7}
          maxLength={MAX_SYSTEM_PROMPT_CHARS}
          value={prompt}
          placeholder={t("project.systemPromptPlaceholder")}
          onChange={(e) => setPrompt(e.target.value)}
        />
      </Field>
      {templates.data && templates.data.length > 0 && (
        <div className="set-chips" role="group" aria-label={t("settings.promptTemplates")}>
          <span className="set-chips__label">{t("settings.promptTemplates")}</span>
          {templates.data.map((template) => (
            <button
              key={template.key}
              type="button"
              className="set-chip"
              title={template.description}
              onClick={() => setPrompt(template.system_prompt)}
            >
              {template.name}
            </button>
          ))}
        </div>
      )}
    </SettingsCard>
  );
}

type RetrievalKey = "retrieval_candidates" | "retrieval_top_k" | "rerank_min_score";

const RETRIEVAL_FIELDS: {
  key: RetrievalKey;
  defaultKey: "candidates" | "top_k" | "rerank_min_score";
  min: number;
  max: number;
  step: number;
}[] = [
  { key: "retrieval_candidates", defaultKey: "candidates", min: 5, max: 100, step: 1 },
  { key: "retrieval_top_k", defaultKey: "top_k", min: 1, max: 12, step: 1 },
  { key: "rerank_min_score", defaultKey: "rerank_min_score", min: 0, max: 1, step: 0.01 },
];

export function RetrievalSection({ project, t }: SectionProps) {
  const initial = Object.fromEntries(
    RETRIEVAL_FIELDS.map((f) => [f.key, project[f.key] == null ? "" : String(project[f.key])]),
  ) as Record<RetrievalKey, string>;
  const [values, setValues] = useState(initial);
  const { state, save } = useProjectSave(project, t);
  const parsed = Object.fromEntries(
    RETRIEVAL_FIELDS.map((f) => [f.key, values[f.key].trim() === "" ? null : Number(values[f.key])]),
  ) as Record<RetrievalKey, number | null>;
  const valid = RETRIEVAL_FIELDS.every((f) => {
    const value = parsed[f.key];
    return value === null || (Number.isFinite(value) && value >= f.min && value <= f.max);
  });
  const dirty = RETRIEVAL_FIELDS.some((f) => parsed[f.key] !== (project[f.key] ?? null));
  const defaults = project.retrieval_defaults;

  return (
    <SettingsCard
      id="retrieval"
      title={t("settings.retrievalTitle")}
      description={t("settings.retrievalText")}
      dirty={dirty && valid}
      save={state}
      onSave={() => void save(parsed)}
      footnote={valid ? undefined : t("settings.retrievalInvalid")}
      t={t}
    >
      <div className="set-grid set-grid--3">
        {RETRIEVAL_FIELDS.map((field) => (
          <Field
            key={field.key}
            label={t(`settings.${field.key}`)}
            hint={t(`settings.${field.key}_hint`)}
          >
            <Input
              type="number"
              inputMode="decimal"
              min={field.min}
              max={field.max}
              step={field.step}
              value={values[field.key]}
              placeholder={
                defaults ? t("settings.defaultValue", { value: defaults[field.defaultKey] }) : ""
              }
              onChange={(e) => setValues((v) => ({ ...v, [field.key]: e.target.value }))}
            />
          </Field>
        ))}
      </div>
      <Button
        size="sm"
        variant="ghost"
        disabled={RETRIEVAL_FIELDS.every((f) => values[f.key] === "")}
        onClick={() => setValues({ retrieval_candidates: "", retrieval_top_k: "", rerank_min_score: "" })}
      >
        {t("settings.retrievalReset")}
      </Button>
    </SettingsCard>
  );
}

const MAX_RETENTION_DAYS = 3650;
const MAX_TOKEN_LIMIT = 10 ** 12;

/** An optional whole number: null when empty, undefined when it is not usable. */
function optionalCount(text: string, max: number): number | null | undefined {
  if (text.trim() === "") return null;
  const value = Number(text);
  return Number.isInteger(value) && value >= 1 && value <= max ? value : undefined;
}

export function DataSection({ project, t }: SectionProps) {
  const { api } = useAuth();
  const { locale } = useI18n();
  const [retention, setRetention] = useState(String(project.conversation_retention_days ?? ""));
  const [limit, setLimit] = useState(String(project.monthly_token_limit ?? ""));
  const { state, save } = useProjectSave(project, t);
  const usage = useAsyncData(() => api.usage.get(project.id), [project.id, project.monthly_token_limit]).data;
  const days = optionalCount(retention, MAX_RETENTION_DAYS);
  const tokens = optionalCount(limit, MAX_TOKEN_LIMIT);
  const savedDays = project.conversation_retention_days ?? null;
  const valid = days !== undefined && tokens !== undefined;
  const dirty = days !== savedDays || tokens !== (project.monthly_token_limit ?? null);

  return (
    <SettingsCard
      id="data"
      title={t("settings.dataTitle")}
      description={t("settings.dataText")}
      dirty={dirty && valid}
      save={state}
      footnote={valid ? undefined : t("settings.dataInvalid")}
      onSave={() => {
        // Only a shorter period deletes anything that would have stayed.
        const deletes = days != null && (savedDays === null || days < savedDays);
        if (deletes && !window.confirm(t("settings.retentionConfirm", { days }))) return;
        void save({ conversation_retention_days: days, monthly_token_limit: tokens });
      }}
      t={t}
    >
      <Field label={t("settings.retention")} hint={t("settings.retentionHint")}>
        <Input
          type="number"
          min={1}
          max={MAX_RETENTION_DAYS}
          value={retention}
          placeholder={t("settings.retentionForever")}
          onChange={(e) => setRetention(e.target.value)}
        />
      </Field>
      <Field label={t("settings.tokenLimit")} hint={t("settings.tokenLimitHint")}>
        <Input
          type="number"
          min={1}
          max={MAX_TOKEN_LIMIT}
          value={limit}
          placeholder={t("settings.tokenLimitNone")}
          onChange={(e) => setLimit(e.target.value)}
        />
      </Field>
      {usage ? (
        <p className="set-card__text">
          {t(usage.limit_reached ? "settings.usageReached" : "settings.usageSoFar", {
            used: formatNumber(usage.prompt_tokens + usage.completion_tokens, locale),
            date: formatDate(usage.resets_at),
          })}
        </p>
      ) : null}
    </SettingsCard>
  );
}

export function DangerSection({ project, t }: SectionProps) {
  const { remove } = useProjects();
  const router = useRouter();
  const [typed, setTyped] = useState("");
  const { state, run } = useSave(t);
  const matches = typed.trim() === project.name;

  return (
    <SettingsCard
      id="danger"
      tone="danger"
      title={t("settings.dangerZone")}
      description={t("project.deleteConfirm")}
      t={t}
    >
      <Field label={t("settings.deleteTypeName", { name: project.name })} error={state.error}>
        <Input value={typed} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />
      </Field>
      <div>
        <Button
          variant="dangerSolid"
          disabled={!matches}
          loading={state.busy}
          onClick={async () => {
            // Leave the danger zone: staying here would show the next project's delete form (#231).
            if (await run(() => remove(project.id))) router.replace("/projects");
          }}
        >
          {t("project.deleteProject")}
        </Button>
      </div>
    </SettingsCard>
  );
}
