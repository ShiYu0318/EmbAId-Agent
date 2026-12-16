"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { IconPlus, IconRefresh, IconSparkle, IconTrash } from "@/components/icons";
import { previewTransport, toEmbedConfig, useChatWidget } from "@/components/live-widget";
import { SplitPane } from "@/components/split-pane";
import { ColorField, ImageUpload, LauncherFields, WindowSizeFields } from "./appearance-fields";
import { PageHeader, RequireProject } from "@/components/page";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Dialog,
  Field,
  IconButton,
  InlineError,
  InlineSuccess,
  Input,
  LoadingBlock,
  Select,
  StateBlock,
  Textarea,
} from "@/components/ui";
import { useAuth } from "@/lib/auth/context";
import type { GeneratedQuestions, ProjectTemplate, WidgetConfig } from "@/lib/api/types";
import { formatRelative } from "@/lib/format";
import { errorMessage, useAsyncData } from "@/lib/hooks";
import { refreshLaunchStatus } from "@/lib/launch";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";
import { useI18n, type Locale, type TranslateFn } from "@/lib/i18n";

const MAX_SUGGESTED = 6;

/** Drafts the API wrote from the crawled site; tapping one adds it to the editable list. */
function GeneratedSuggestions({
  projectId,
  current,
  onAdd,
  t,
  locale,
}: {
  projectId: string;
  current: string[];
  onAdd: (question: string) => void;
  t: TranslateFn;
  locale: Locale;
}) {
  const { api } = useAuth();
  const [drafts, setDrafts] = useState<GeneratedQuestions | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    api.projects
      .generatedQuestions(projectId)
      .then((result) => {
        if (active) setDrafts(result);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [api, projectId]);

  async function regenerate() {
    setBusy(true);
    setError(null);
    try {
      setDrafts(await api.projects.regenerateQuestions(projectId));
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(false);
    }
  }

  const taken = new Set(current.map((question) => question.trim()));
  const offered = (drafts?.questions ?? []).filter((question) => !taken.has(question));
  const full = current.filter((question) => question.trim()).length >= MAX_SUGGESTED;
  const hasDrafts = (drafts?.questions.length ?? 0) > 0;

  return (
    <section className="generated-suggestions" aria-labelledby="generated-suggestions-title">
      <div className="generated-suggestions__head">
        <div>
          <h3 id="generated-suggestions-title" className="generated-suggestions__title">
            <IconSparkle size={15} aria-hidden="true" />
            {t("widget.generatedTitle")}
          </h3>
          <p className="generated-suggestions__hint">
            {hasDrafts ? t("widget.generatedHint") : t("widget.generatedEmpty")}
            {drafts?.generated_at && (
              <>
                {" "}
                <span className="generated-suggestions__time">
                  {t("widget.generatedAt", {
                    time: formatRelative(drafts.generated_at, locale, t("common.justNow")),
                  })}
                </span>
              </>
            )}
          </p>
        </div>
        <Button size="sm" loading={busy} onClick={() => void regenerate()}>
          <IconRefresh size={14} aria-hidden="true" />
          {hasDrafts ? t("widget.regenerate") : t("widget.generate")}
        </Button>
      </div>
      {error && <InlineError>{error}</InlineError>}
      {hasDrafts && offered.length === 0 && (
        <p className="generated-suggestions__hint">{t("widget.generatedAllAdded")}</p>
      )}
      {offered.length > 0 && (
        <ul className="generated-suggestions__list">
          {offered.map((question) => (
            <li key={question}>
              <button
                type="button"
                className="generated-chip"
                disabled={full}
                title={full ? t("widget.generatedFull") : undefined}
                aria-label={t("widget.generatedAdd", { question })}
                onClick={() => onAdd(question)}
              >
                <IconPlus size={13} aria-hidden="true" />
                {question}
              </button>
            </li>
          ))}
        </ul>
      )}
      {full && offered.length > 0 && (
        <p className="generated-suggestions__hint">{t("widget.generatedFull")}</p>
      )}
    </section>
  );
}

function Studio({ projectId, t, locale }: { projectId: string; t: TranslateFn; locale: Locale }) {
  const { api } = useAuth();
  const router = useRouter();
  const { data, loading, error } = useAsyncData(
    () => api.projects.getWidgetConfig(projectId),
    [projectId],
  );
  const [config, setConfig] = useState<WidgetConfig>(DEFAULT_WIDGET_CONFIG);
  const [templates, setTemplates] = useState<ProjectTemplate[]>([]);
  const [templateKey, setTemplateKey] = useState("");
  // Template picked from the selector, held until the overwrite dialog is confirmed.
  const [pendingTemplate, setPendingTemplate] = useState<ProjectTemplate | null>(null);
  // system_prompt from an applied template, PATCHed onto the project when saved.
  const [appliedSystemPrompt, setAppliedSystemPrompt] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (data) setConfig({ ...DEFAULT_WIDGET_CONFIG, ...data });
  }, [data]);

  useEffect(() => {
    let active = true;
    api.projects
      .templates()
      .then((list) => {
        if (active) setTemplates(list);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [api]);

  const previewConfig = {
    ...toEmbedConfig(config, locale),
    greeting: config.greeting || t("widget.previewGreetingFallback"),
  };

  // The preview is the real widget, inline, answering with a canned reply.
  const previewRef = useRef<HTMLDivElement>(null);
  useChatWidget(
    loading || error
      ? null
      : {
          apiKey: "",
          projectId,
          apiUrl: `preview:${locale}`,
          mode: "inline",
          fetchConfig: false,
          transport: previewTransport({
            query: t("widget.previewSampleQuery"),
            answer: t("widget.previewSampleAnswer"),
            source: t("widget.previewSampleSource"),
            followUps: [t("widget.previewSampleFollowUp1"), t("widget.previewSampleFollowUp2")],
          }),
        },
    () => previewRef.current,
    previewConfig,
  );

  if (loading) return <LoadingBlock label={t("common.loading")} />;
  if (error) return <StateBlock title={t("common.loadFailed")} text={errorMessage(t, error)} />;

  async function uploadAsset(file: File): Promise<string> {
    return (await api.projects.uploadAsset(projectId, file)).url;
  }

  function set<K extends keyof WidgetConfig>(key: K, value: WidgetConfig[K]) {
    setConfig((prev) => ({ ...prev, [key]: value }));
    setSaved(false);
  }

  function onTemplatePick(key: string) {
    if (!key) {
      setTemplateKey("");
      return;
    }
    // Confirm before overwriting — the Select value only moves on confirm, so a
    // cancelled dialog leaves the dropdown on its previous selection.
    const tpl = templates.find((item) => item.key === key);
    if (tpl) setPendingTemplate(tpl);
  }

  function applyTemplate(tpl: ProjectTemplate) {
    // Replace only the fields controlled by the template, preserving other appearance settings.
    setConfig((prev) => ({
      ...prev,
      bot_name: tpl.bot_name,
      greeting: tpl.greeting,
      persona: tpl.persona,
      // Starter questions already in the list were written from this site; a generic
      // template set only fills an empty list.
      suggested_questions: prev.suggested_questions.some((q) => q.trim())
        ? prev.suggested_questions
        : [...tpl.suggested_questions],
    }));
    setAppliedSystemPrompt(tpl.system_prompt);
    setTemplateKey(tpl.key);
    setSaved(false);
    setPendingTemplate(null);
  }

  async function save() {
    setBusy(true);
    try {
      await api.projects.putWidgetConfig(projectId, {
        ...config,
        suggested_questions: config.suggested_questions.map((q) => q.trim()).filter(Boolean),
      });
      // Applying a template also updates the project's system prompt on save.
      if (appliedSystemPrompt !== null) {
        await api.projects.update(projectId, { system_prompt: appliedSystemPrompt });
        setAppliedSystemPrompt(null);
      }
      setSaved(true);
      refreshLaunchStatus(projectId);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="widget-studio">
      <SplitPane id="widget-studio" label={t("common.resizePanes")} initial={0.56}>
      <Card>
        <CardHeader title={t("widget.appearance")} />
        <CardBody>
          <Field label={t("project.template")} info={t("widget.templateHint")}>
            <Select value={templateKey} onChange={(e) => onTemplatePick(e.target.value)}>
              <option value="">{t("project.noTemplate")}</option>
              {templates.map((tpl) => (
                <option key={tpl.key} value={tpl.key}>
                  {tpl.name}
                </option>
              ))}
            </Select>
          </Field>

          <Field label={t("widget.botName")}>
            <Input
              value={config.bot_name}
              placeholder={t("widget.botNamePlaceholder")}
              onChange={(e) => set("bot_name", e.target.value)}
            />
          </Field>
          <Field label={t("widget.greeting")}>
            <Textarea
              rows={2}
              value={config.greeting}
              placeholder={t("widget.greetingPlaceholder")}
              onChange={(e) => set("greeting", e.target.value)}
            />
          </Field>
          <Field label={t("widget.persona")}>
            <Textarea
              rows={2}
              value={config.persona}
              placeholder={t("widget.personaPlaceholder")}
              onChange={(e) => set("persona", e.target.value)}
            />
          </Field>
          <ColorField
            label={t("widget.accentColor")}
            value={config.accent_color}
            fallback={DEFAULT_WIDGET_CONFIG.accent_color}
            onChange={(value) => set("accent_color", value ?? "")}
            t={t}
          />
          <ColorField
            label={t("widget.panelBackground")}
            value={config.panel_background}
            fallback="#ffffff"
            onChange={(value) => set("panel_background", value)}
            clearLabel={t("widget.followTheme")}
            t={t}
          />
          <Field label={t("widget.theme")}>
            <Select
              value={config.theme}
              onChange={(e) => set("theme", e.target.value as WidgetConfig["theme"])}
            >
              <option value="auto">{t("widget.themeAuto")}</option>
              <option value="light">{t("widget.themeLight")}</option>
              <option value="dark">{t("widget.themeDark")}</option>
            </Select>
          </Field>
          <Field label={t("widget.position")}>
            <Select
              value={config.position}
              onChange={(e) => set("position", e.target.value as WidgetConfig["position"])}
            >
              <option value="bottom-right">{t("widget.positionBottomRight")}</option>
              <option value="bottom-left">{t("widget.positionBottomLeft")}</option>
              <option value="top-right">{t("widget.positionTopRight")}</option>
              <option value="top-left">{t("widget.positionTopLeft")}</option>
            </Select>
          </Field>
          <ImageUpload
            label={t("widget.avatar")}
            value={config.bot_avatar_url}
            onChange={(url) => set("bot_avatar_url", url)}
            upload={uploadAsset}
            t={t}
          />
          <LauncherFields config={config} set={set} upload={uploadAsset} t={t} />
          <Field label={t("widget.windowSize")} info={t("widget.windowSizeHint")}>
            <WindowSizeFields config={config} set={set} t={t} />
          </Field>
          <Field label={t("widget.suggestedQuestions")}>
            <div className="question-editor">
              {config.suggested_questions.map((q, i) => (
                <div key={i} className="question-row">
                  <Input
                    value={q}
                    placeholder={t("widget.questionPlaceholder")}
                    aria-label={t("widget.suggestedQuestionLabel", { index: i + 1 })}
                    onChange={(e) =>
                      set(
                        "suggested_questions",
                        config.suggested_questions.map((item, j) => (j === i ? e.target.value : item)),
                      )
                    }
                  />
                  <IconButton
                    type="button"
                    label={`${t("common.remove")} · ${t("widget.suggestedQuestions")} ${i + 1}`}
                    onClick={() =>
                      set(
                        "suggested_questions",
                        config.suggested_questions.filter((_, j) => j !== i),
                      )
                    }
                  >
                    <IconTrash size={17} aria-hidden="true" />
                  </IconButton>
                </div>
              ))}
              {config.suggested_questions.length < MAX_SUGGESTED && (
                <Button size="sm" onClick={() => set("suggested_questions", [...config.suggested_questions, ""])}>
                  {t("widget.addQuestion")}
                </Button>
              )}
            </div>
          </Field>
          <GeneratedSuggestions
            projectId={projectId}
            current={config.suggested_questions}
            t={t}
            locale={locale}
            onAdd={(question) => {
              // Fill an empty row first, so "Add suggested question" leftovers are reused.
              const list = [...config.suggested_questions];
              const empty = list.findIndex((item) => !item.trim());
              if (empty >= 0) list[empty] = question;
              else list.push(question);
              set("suggested_questions", list.slice(0, MAX_SUGGESTED));
            }}
          />

          {saved && <InlineSuccess>{t("widget.savedConfig")}</InlineSuccess>}
          <div className="row-actions">
            <Button variant="primary" loading={busy} onClick={() => void save()}>
              {t("widget.saveConfig")}
            </Button>
            {saved && (
              <Button variant="secondary" onClick={() => router.push("/embed")}>
                {t("widget.goToEmbed")}
              </Button>
            )}
          </div>
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={t("widget.preview")} />
        <CardBody>
          <div className="widget-preview" ref={previewRef} />
          <p className="muted widget-preview__hint">{t("widget.previewHint")}</p>
        </CardBody>
      </Card>
      </SplitPane>

      {pendingTemplate && (
        <Dialog
          title={t("widget.templateOverwriteTitle")}
          onClose={() => setPendingTemplate(null)}
          closeLabel={t("common.close")}
          footer={
            <>
              <Button onClick={() => setPendingTemplate(null)}>{t("common.cancel")}</Button>
              <Button variant="primary" onClick={() => applyTemplate(pendingTemplate)}>
                {t("widget.templateOverwriteCta")}
              </Button>
            </>
          }
        >
          <p className="muted">{t("widget.templateOverwriteConfirm")}</p>
        </Dialog>
      )}
    </div>
  );
}

export default function WidgetPage() {
  const { t, locale } = useI18n();
  return (
    <>
      <PageHeader title={t("widget.title")} subtitle={t("widget.subtitle")} />
      <div id="widget-studio" tabIndex={-1} className="launch-target">
        <RequireProject>{(projectId) => <Studio projectId={projectId} t={t} locale={locale} />}</RequireProject>
      </div>
    </>
  );
}
