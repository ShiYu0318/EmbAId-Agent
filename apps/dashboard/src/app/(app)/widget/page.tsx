"use client";

import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { useRouter } from "next/navigation";

import { IconPlus, IconRefresh, IconSparkle, IconTrash } from "@/components/icons";
import { previewTransport, toEmbedConfig, useChatWidget } from "@/components/live-widget";
import { SplitPane } from "@/components/split-pane";
import {
  ColorField,
  ImageUpload,
  LauncherFields,
  PositionPicker,
  Segment,
  WindowSizeFields,
} from "./appearance-fields";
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
  Input,
  LoadingBlock,
  Select,
  StateBlock,
  Textarea,
  Toggle,
} from "@/components/ui";
import { useAuth } from "@/lib/auth/context";
import type { GeneratedQuestions, ProjectTemplate, WidgetConfig } from "@/lib/api/types";
import { formatRelative } from "@/lib/format";
import { errorMessage, useAsyncData } from "@/lib/hooks";
import { refreshLaunchStatus } from "@/lib/launch";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";
import { useI18n, type Locale, type TranslateFn } from "@/lib/i18n";

const MAX_SUGGESTED = 6;

type StudioTab = "content" | "style" | "launcher";

const THEME_LABEL = {
  auto: "widget.themeAuto",
  light: "widget.themeLight",
  dark: "widget.themeDark",
} as const;

/** One titled block of settings, like a section in a properties panel. */
function StudioGroup({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="studio-group">
      <header className="studio-group__head">
        <h3>{title}</h3>
        {hint && <p>{hint}</p>}
      </header>
      <div className="studio-group__body">{children}</div>
    </section>
  );
}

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
  // Set once drafts are written on request: a slower first load must not replace them.
  const regenerated = useRef(false);

  useEffect(() => {
    let active = true;
    regenerated.current = false;
    api.projects
      .generatedQuestions(projectId)
      .then((result) => {
        if (active && !regenerated.current) setDrafts(result);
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
      const result = await api.projects.regenerateQuestions(projectId);
      regenerated.current = true;
      setDrafts(result);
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
  const [saveError, setSaveError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState<StudioTab>("content");
  // What the server holds: the save bar compares against it to know when there is work to save.
  const [baseline, setBaseline] = useState<WidgetConfig>(DEFAULT_WIDGET_CONFIG);
  // Until the saved settings are in the form, an edit would be overwritten by them.
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!data) return;
    const loaded = { ...DEFAULT_WIDGET_CONFIG, ...data };
    setConfig(loaded);
    setBaseline(loaded);
    setReady(true);
  }, [data]);

  const dirty = appliedSystemPrompt !== null || JSON.stringify(config) !== JSON.stringify(baseline);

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
    loading || error || !ready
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

  if (loading || (data && !ready)) return <LoadingBlock label={t("common.loading")} />;
  if (error) return <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, error)} />;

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

  function discard() {
    setConfig(baseline);
    setAppliedSystemPrompt(null);
    setTemplateKey("");
    setSaved(false);
  }

  async function save() {
    setBusy(true);
    setSaveError(null);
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
      setBaseline(config);
      setSaved(true);
      refreshLaunchStatus(projectId);
    } catch (err) {
      setSaveError(errorMessage(t, err));
    } finally {
      setBusy(false);
    }
  }

  const tabs: { key: StudioTab; label: string }[] = [
    { key: "content", label: t("widget.tabContent") },
    { key: "style", label: t("widget.tabStyle") },
    { key: "launcher", label: t("widget.tabLauncher") },
  ];
  const tabIndex = tabs.findIndex((item) => item.key === tab);

  function onTabKey(event: KeyboardEvent) {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = tabs[(tabIndex + step + tabs.length) % tabs.length];
    setTab(next.key);
    document.getElementById(`studio-tab-${next.key}`)?.focus();
  }

  const panel = (key: StudioTab) => ({
    id: `studio-panel-${key}`,
    role: "tabpanel",
    "aria-labelledby": `studio-tab-${key}`,
    hidden: tab !== key,
    className: "studio-panel",
  });

  return (
    <div className="widget-studio">
      <SplitPane id="widget-studio" className="studio-split" label={t("common.resizePanes")} initial={0.56}>
      <Card className="studio-editor">
        <div
          className="studio-tabs"
          role="tablist"
          aria-label={t("widget.sections")}
          style={{ "--tab-i": tabIndex, "--tab-n": tabs.length } as CSSProperties}
          onKeyDown={onTabKey}
        >
          <span className="studio-tabs__thumb" aria-hidden="true" />
          {tabs.map((item) => (
            <button
              key={item.key}
              id={`studio-tab-${item.key}`}
              type="button"
              role="tab"
              aria-selected={tab === item.key}
              aria-controls={`studio-panel-${item.key}`}
              tabIndex={tab === item.key ? 0 : -1}
              onClick={() => setTab(item.key)}
            >
              {item.label}
            </button>
          ))}
        </div>

        <CardBody className="studio-body">
          <div {...panel("content")}>
            <StudioGroup title={t("widget.groupIdentity")} hint={t("widget.groupIdentityHint")}>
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
            </StudioGroup>

            <StudioGroup title={t("widget.groupStarters")} hint={t("widget.groupStartersHint")}>
              <div className="question-editor" role="group" aria-label={t("widget.suggestedQuestions")}>
                {config.suggested_questions.map((q, i) => (
                  <div key={i} className="question-row">
                    <span className="question-row__index" aria-hidden="true">{i + 1}</span>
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
                      <IconTrash size={16} aria-hidden="true" />
                    </IconButton>
                  </div>
                ))}
                {config.suggested_questions.length < MAX_SUGGESTED && (
                  <button
                    type="button"
                    className="question-add"
                    onClick={() => set("suggested_questions", [...config.suggested_questions, ""])}
                  >
                    <IconPlus size={14} aria-hidden="true" />
                    {t("widget.addQuestion")}
                  </button>
                )}
              </div>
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
            </StudioGroup>
            <StudioGroup title={t("widget.groupMemory")} hint={t("widget.groupMemoryHint")}>
              <Toggle
                checked={config.conversation_memory === "browser"}
                onChange={(value) => set("conversation_memory", value ? "browser" : "tab")}
                label={t("widget.memoryBrowser")}
              />
            </StudioGroup>
            <StudioGroup title={t("widget.groupContact")} hint={t("widget.groupContactHint")}>
              <Toggle
                checked={config.contact_form_enabled}
                onChange={(value) => set("contact_form_enabled", value)}
                label={t("widget.contactEnabled")}
              />
              {config.contact_form_enabled ? (
                <>
                  <Field label={t("widget.contactNotice")} hint={t("widget.contactNoticeHint")}>
                    <Textarea
                      rows={2}
                      maxLength={500}
                      value={config.contact_privacy_notice}
                      placeholder={t("widget.contactNoticePlaceholder")}
                      onChange={(e) => set("contact_privacy_notice", e.target.value)}
                    />
                  </Field>
                  <Field label={t("widget.contactPrivacyUrl")}>
                    <Input
                      type="url"
                      maxLength={2000}
                      value={config.contact_privacy_url ?? ""}
                      placeholder="https://example.com/privacy"
                      onChange={(e) => set("contact_privacy_url", e.target.value.trim() || null)}
                    />
                  </Field>
                </>
              ) : null}
            </StudioGroup>
          </div>

          <div {...panel("style")}>
            <StudioGroup title={t("widget.groupColors")} hint={t("widget.groupColorsHint")}>
              <Field label={t("widget.theme")}>
                <Segment
                  label={t("widget.theme")}
                  value={config.theme}
                  options={(["auto", "light", "dark"] as const).map((theme) => {
                    const name = t(THEME_LABEL[theme]);
                    return { value: theme, label: name, name };
                  })}
                  onChange={(theme) => set("theme", theme)}
                />
              </Field>
              <div className="studio-pair">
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
              </div>
            </StudioGroup>
            <StudioGroup title={t("widget.groupAvatar")}>
              <ImageUpload
                label={t("widget.avatar")}
                value={config.bot_avatar_url}
                onChange={(url) => set("bot_avatar_url", url)}
                upload={uploadAsset}
                t={t}
              />
            </StudioGroup>
          </div>

          <div {...panel("launcher")}>
            <StudioGroup title={t("widget.groupLauncher")}>
              <LauncherFields config={config} set={set} upload={uploadAsset} t={t} />
            </StudioGroup>
            <StudioGroup title={t("widget.groupLayout")} hint={t("widget.groupLayoutHint")}>
              <Field label={t("widget.position")}>
                <PositionPicker value={config.position} onChange={(value) => set("position", value)} t={t} />
              </Field>
              <Field label={t("widget.windowSize")} info={t("widget.windowSizeHint")}>
                <WindowSizeFields config={config} set={set} t={t} />
              </Field>
            </StudioGroup>
          </div>
        </CardBody>

        {saveError ? <InlineError>{saveError}</InlineError> : null}
        <div className="studio-savebar" data-state={dirty ? "dirty" : saved ? "saved" : "clean"} aria-live="polite">
          <span className="studio-savebar__status">
            <span className="studio-savebar__dot" aria-hidden="true" />
            {dirty ? t("widget.unsaved") : saved ? t("widget.savedConfig") : t("widget.allSaved")}
          </span>
          <div className="studio-savebar__actions">
            {dirty && (
              <Button size="sm" variant="ghost" onClick={discard}>
                {t("widget.discard")}
              </Button>
            )}
            {!dirty && saved && (
              <Button size="sm" variant="secondary" onClick={() => router.push("/embed")}>
                {t("widget.goToEmbed")}
              </Button>
            )}
            <Button size="sm" variant="primary" loading={busy} disabled={!dirty} onClick={() => void save()}>
              {t("widget.saveConfig")}
            </Button>
          </div>
        </div>
      </Card>

      <Card className="studio-preview">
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
