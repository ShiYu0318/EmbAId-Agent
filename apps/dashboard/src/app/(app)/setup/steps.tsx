"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { IconArrowRight, IconCheck, IconUpload } from "@/components/icons";
import { InstallVerifier } from "@/components/install-verifier";
import { toEmbedConfig, useChatWidget } from "@/components/live-widget";
import { SplitPane } from "@/components/split-pane";
import { Button, Card, CardBody, CardHeader, Field, InlineError, InlineNotice, InlineSuccess, Input, LoadingBlock } from "@/components/ui";
import { apiBaseUrl } from "@/lib/api/config";
import type { ProjectTemplate, Source, WidgetConfig } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { errorMessage, useAsyncData, useCopy } from "@/lib/hooks";
import { useI18n } from "@/lib/i18n";
import { refreshLaunchStatus, type LaunchStatus } from "@/lib/launch";
import { UPLOAD_ACCEPT, activeCrawl, buildSnippet, failedImport, crawlOrigin, normalizeSiteUrl, setupHref, siteOrigin, templateInUse, withTemplate } from "@/lib/setup";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";
import { ColorField } from "../widget/appearance-fields";
import { formatSourceError } from "../knowledge/crawl-error-messages";
import { CrawlProgress, DEFAULT_CRAWL_PAGES } from "../knowledge/crawl-progress";
import { useSetupKey } from "./use-setup-key";
import styles from "./setup.module.css";

/** The quiet way out of the quick flow into the full settings page. */
function AdvancedLink({ href }: { href: string }) {
  const { t } = useI18n();
  return (
    <Link href={href} className={styles.advanced}>
      {t("setup.advanced")}
      <IconArrowRight size={13} />
    </Link>
  );
}

function CrawlStatus({ sources }: { sources: Source[] }) {
  const { t, locale } = useI18n();
  const crawl = activeCrawl(sources);
  if (!crawl?.progress) return null;
  return <CrawlProgress progress={crawl.progress} sourceReady={false} locale={locale} t={t} />;
}

export function SourceStep({
  projectId,
  status,
  sources,
  onChanged,
}: {
  projectId: string;
  status: LaunchStatus;
  sources: Source[];
  onChanged: () => void;
}) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const router = useRouter();
  const fileInput = useRef<HTMLInputElement>(null);
  const failed = failedImport(sources, status.hasDocuments);
  const failedUrl = typeof failed?.config.url === "string" ? failed.config.url : "";
  // A blocked address comes back ready to edit, so trying another page is one change away.
  const [url, setUrl] = useState(failedUrl);
  const [busy, setBusy] = useState<"crawl" | "upload" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const origin = siteOrigin(url);

  function proceed() {
    onChanged();
    refreshLaunchStatus(projectId);
    router.push(setupHref(2));
  }

  async function crawl() {
    if (!origin || busy) return;
    setBusy("crawl");
    setError(null);
    try {
      const address = normalizeSiteUrl(url) as string;
      await api.sources.create(projectId, { type: "url_crawl", config: { url: address, max_pages: DEFAULT_CRAWL_PAGES } });
      proceed();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(null);
    }
  }

  async function upload(files: File[]) {
    if (!files.length || busy) return;
    setBusy("upload");
    setError(null);
    try {
      for (const file of files) await api.documents.upload(projectId, file);
      proceed();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card>
      <CardHeader title={t("setup.sourceTitle")} subtitle={t("setup.sourceSubtitle")} action={<AdvancedLink href="/knowledge" />} />
      <CardBody>
        {status.hasDocuments ? (
          <div className={styles.already}>
            <span className={styles.alreadyMark} aria-hidden>
              <IconCheck size={14} />
            </span>
            <div>
              <b>{t("setup.sourceHave")}</b>
              <CrawlStatus sources={sources} />
            </div>
            <Link href={setupHref(2)} className={styles.next}>
              {t("setup.toTry")}
              <IconArrowRight size={14} />
            </Link>
          </div>
        ) : null}

        {failed ? (
          <InlineError>
            <b>{t("setup.importFailed", { url: failedUrl })}</b>
            {failed.last_error ? ` ${formatSourceError(failed.last_error, locale)}` : ""}
            <br />
            {t("setup.importFailedHint")}
          </InlineError>
        ) : null}

        <form
          className={styles.sourceForm}
          onSubmit={(event) => {
            event.preventDefault();
            void crawl();
          }}
        >
          <Field label={t("setup.siteUrl")} htmlFor="setup-url" hint={t("setup.siteUrlHint", { n: DEFAULT_CRAWL_PAGES })}>
            <Input
              id="setup-url"
              inputMode="url"
              autoComplete="url"
              placeholder="https://www.example.edu"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
            />
          </Field>
          <div className={styles.sourceActions}>
            <Button type="submit" variant="primary" loading={busy === "crawl"} disabled={!origin || busy !== null}>
              {t("setup.startCrawl")}
            </Button>
            <span className={styles.or}>{t("setup.or")}</span>
            <Button type="button" loading={busy === "upload"} disabled={busy !== null} onClick={() => fileInput.current?.click()}>
              <IconUpload size={15} />
              {t("setup.uploadDocs")}
            </Button>
          </div>
          <input
            ref={fileInput}
            type="file"
            hidden
            multiple
            accept={UPLOAD_ACCEPT}
            onChange={(event) => {
              void upload(Array.from(event.target.files ?? []));
              event.target.value = "";
            }}
          />
        </form>
        {error ? <InlineError>{error}</InlineError> : null}
      </CardBody>
    </Card>
  );
}

const SAVE_DELAY_MS = 500;

export function TryStep({ projectId, status, sources }: { projectId: string; status: LaunchStatus; sources: Source[] }) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const { key, ensure } = useSetupKey(projectId, t("setup.keyName"));
  const loaded = useAsyncData(() => api.projects.getWidgetConfig(projectId), [projectId]);
  const templates = useAsyncData<ProjectTemplate[]>(() => api.projects.templates(), []);
  const [config, setConfig] = useState<WidgetConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const saveTimer = useRef<number | null>(null);
  const origin = crawlOrigin(sources);

  useEffect(() => {
    if (loaded.data) setConfig({ ...DEFAULT_WIDGET_CONFIG, ...loaded.data });
  }, [loaded.data]);

  // Testing needs a real key, so mint it as soon as the user arrives here.
  const minted = useRef(false);
  useEffect(() => {
    if (minted.current) return;
    minted.current = true;
    ensure([origin]).catch((err: unknown) => setError(errorMessage(t, err)));
  }, [ensure, origin, t]);

  useEffect(() => () => {
    if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
  }, []);

  const preview = useRef<HTMLDivElement>(null);
  useChatWidget(
    key ? { apiKey: key, projectId, apiUrl: apiBaseUrl(), mode: "inline", persist: false } : null,
    () => preview.current,
    config ? toEmbedConfig(config, locale) : undefined,
  );

  function save(next: WidgetConfig, systemPrompt?: string) {
    if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(() => {
      saveTimer.current = null;
      void Promise.all([
        api.projects.putWidgetConfig(projectId, next),
        systemPrompt === undefined ? null : api.projects.update(projectId, { system_prompt: systemPrompt }),
      ]).then(
        () => refreshLaunchStatus(projectId),
        (err: unknown) => setError(errorMessage(t, err)),
      );
    }, SAVE_DELAY_MS);
  }

  function pick(template: ProjectTemplate) {
    if (!config) return;
    const next = withTemplate(config, template);
    setConfig(next);
    save(next, template.system_prompt);
  }

  function recolor(value: string | null) {
    if (!config || !value) return;
    const next = { ...config, accent_color: value };
    setConfig(next);
    save(next);
  }

  function repaint(value: string | null) {
    if (!config) return;
    const next = { ...config, panel_background: value };
    setConfig(next);
    save(next);
  }

  const picked = config ? templateInUse(config, templates.data ?? []) : null;

  return (
    <SplitPane id="setup-try" label={t("common.resizePanes")} initial={0.42}>
      <Card>
        <CardHeader title={t("setup.tryTitle")} subtitle={t("setup.trySubtitle")} action={<AdvancedLink href="/widget" />} />
        <CardBody>
          {!config ? (
            <LoadingBlock label={t("common.loading")} />
          ) : (
            <div className={styles.tryControls}>
              <fieldset className={styles.templates}>
                <legend>{t("setup.persona")}</legend>
                {(templates.data ?? []).map((template) => (
                  <button
                    key={template.key}
                    type="button"
                    className={styles.template}
                    aria-pressed={picked === template.key}
                    onClick={() => pick(template)}
                  >
                    <b>{template.name}</b>
                    <span>{template.description}</span>
                  </button>
                ))}
              </fieldset>
              <div className={styles.colors}>
                <ColorField label={t("widget.accentColor")} value={config.accent_color} onChange={recolor} t={t} />
                <ColorField
                  label={t("widget.panelBackground")}
                  value={config.panel_background}
                  fallback="#ffffff"
                  onChange={repaint}
                  clearLabel={t("widget.followTheme")}
                  t={t}
                />
              </div>
            </div>
          )}
          {error ? <InlineError>{error}</InlineError> : null}
          <div className={styles.tryFooter}>
            <span className={styles.tested} data-done={status.tested || undefined}>
              {status.tested ? <IconCheck size={14} /> : null}
              {t(status.tested ? "setup.tested" : "setup.notTested")}
            </span>
            <Link href={setupHref(3)} className={styles.next}>
              {t("setup.toDeploy")}
              <IconArrowRight size={14} />
            </Link>
          </div>
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={t("setup.previewTitle")} subtitle={t("setup.previewSubtitle")} />
        <CardBody>
          <CrawlStatus sources={sources} />
          {status.hasDocuments || activeCrawl(sources) ? (
            !status.indexed ? <InlineNotice>{t("setup.indexingNote")}</InlineNotice> : null
          ) : (
            <InlineNotice>
              {t(failedImport(sources, false) ? "setup.importFailedShort" : "setup.noContentYet")}{" "}
              <Link href={setupHref(1)} className="text-link">{t("setup.backToSource")}</Link>
            </InlineNotice>
          )}
          <div className={styles.preview} ref={preview} aria-busy={!key} />
        </CardBody>
      </Card>
    </SplitPane>
  );
}

export function DeployStep({ projectId, sources }: { projectId: string; sources: Source[] }) {
  const { t } = useI18n();
  const { key, ensure } = useSetupKey(projectId, t("setup.keyName"));
  const [site, setSite] = useState(() => crawlOrigin(sources) ?? "");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, copy] = useCopy();
  const origin = siteOrigin(site);

  async function authorize() {
    if (!origin) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await ensure([origin]);
      setNotice(t("setup.originAllowed", { origin }));
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(false);
    }
  }

  const snippet = key ? buildSnippet(projectId, key) : null;

  return (
    <div className="stack">
      <Card>
        <CardHeader title={t("setup.deployTitle")} subtitle={t("setup.deploySubtitle")} action={<AdvancedLink href="/embed" />} />
        <CardBody>
          <form
            className={styles.siteRow}
            onSubmit={(event) => {
              event.preventDefault();
              void authorize();
            }}
          >
            <Field label={t("setup.deploySite")} htmlFor="setup-site" hint={t("setup.deploySiteHint")}>
              <Input id="setup-site" inputMode="url" placeholder="https://www.example.edu" value={site} onChange={(event) => setSite(event.target.value)} />
            </Field>
            <Button type="submit" variant="primary" loading={busy} disabled={!origin}>
              {t(key ? "setup.allowOrigin" : "setup.makeSnippet")}
            </Button>
          </form>
          {notice ? <InlineSuccess>{notice}</InlineSuccess> : null}
          {error ? <InlineError>{error}</InlineError> : null}
          {snippet ? (
            <div className={styles.snippet}>
              <pre className="code-block">{snippet}</pre>
              <Button onClick={() => copy(snippet)}>{copied ? t("common.copied") : t("embed.copySnippet")}</Button>
            </div>
          ) : null}
        </CardBody>
      </Card>
      <InstallVerifier projectId={projectId} />
    </div>
  );
}
