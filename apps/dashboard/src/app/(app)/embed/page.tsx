"use client";

import { useEffect, useRef, useState } from "react";

import { InstallVerifier } from "@/components/install-verifier";
import { PageHeader, RequireProject } from "@/components/page";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Dialog,
  Field,
  InlineNotice,
  InlineSuccess,
  Input,
  LoadingBlock,
  Select,
  StateBlock,
} from "@/components/ui";
import { apiBaseUrl } from "@/lib/api/config";
import { ApiError } from "@/lib/api/errors";
import type { AllowedOriginType, ApiKey, ApiKeyType } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { errorMessage, useAsyncData, useCopy } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import { OPEN_DASHBOARD_BOT_EVENT } from "@/components/dashboard-bot";
import { refreshLaunchStatus } from "@/lib/launch";
import { useProjectKey } from "@/lib/project-key";

// The snippet points at this install's own API, which serves the widget at /widget.js.
// NEXT_PUBLIC_WIDGET_URL overrides the script source, e.g. when the widget sits on a CDN.
function buildSnippet(projectId: string, key: string): string {
  const base = apiBaseUrl().replace(/\/$/, "");
  const src = process.env.NEXT_PUBLIC_WIDGET_URL || `${base}/widget.js`;
  const attrs = [`  data-key="${key}"`, `  data-project="${projectId}"`, `  data-api-url="${base}"`];
  return `<script src="${src}"\n${attrs.join("\n")}></script>`;
}

interface KeysStore {
  data: ApiKey[] | null;
  loading: boolean;
  error: unknown;
  reload: () => void;
}

type EditMode = "rename" | "origins";
const originTypes = ["website", "app"] as const;

interface Editing {
  key: ApiKey;
  mode: EditMode;
}

function KeyEditor({
  projectId,
  editing,
  onClose,
  onSaved,
  t,
}: {
  projectId: string;
  editing: Editing;
  onClose: () => void;
  onSaved: () => void;
  t: TranslateFn;
}) {
  const { api } = useAuth();
  const [name, setName] = useState(editing.key.name);
  const [origins, setOrigins] = useState(editing.key.allowed_origins);
  const [originType, setOriginType] = useState<AllowedOriginType>("website");
  const [drafts, setDrafts] = useState({ website: "", app: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const body =
        editing.mode === "rename"
          ? { name: name.trim() || editing.key.name }
          : {
              allowed_origins: [
                ...origins,
                ...originTypes.flatMap((type) =>
                  drafts[type]
                    .split(",")
                    .map((item) => item.trim())
                    .filter(Boolean)
                    .map((value) => ({ type, value })),
                ),
              ],
            };
      await api.apiKeys.update(projectId, editing.key.id, body);
      refreshLaunchStatus(projectId);
      onSaved();
      onClose();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      title={editing.mode === "rename" ? t("embed.renameTitle") : t("embed.editOrigins")}
      onClose={onClose}
      closeLabel={t("common.close")}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant="primary" loading={busy} onClick={() => void save()}>
            {t("common.save")}
          </Button>
        </>
      }
    >
      {editing.mode === "rename" ? (
        <Field label={t("embed.keyName")}>
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
      ) : (
        <>
          {origins.length > 0 && (
            <ul>
              {origins.map((origin) => (
                <li key={origin}>
                  {origin}{" "}
                  <Button
                    aria-label={`${t("embed.removeOrigin")} ${origin}`}
                    onClick={() => setOrigins(origins.filter((item) => item !== origin))}
                  >
                    {t("embed.removeOrigin")}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          <Field label={t("embed.originType")} htmlFor="origin-type">
            <Select
              id="origin-type"
              value={originType}
              onChange={(e) => setOriginType(e.target.value === "app" ? "app" : "website")}
            >
              <option value="website">{t("embed.websiteOrigin")}</option>
              <option value="app">{t("embed.nativeAppId")}</option>
            </Select>
          </Field>
          <Field
            label={t("embed.newOrigins")}
            htmlFor="new-origins"
            hint={
              <>
                {t(originType === "website" ? "embed.allowedOriginsHint" : "embed.appIdsHint")}{" "}
                {t("embed.emptyOriginsHint")}
              </>
            }
          >
            <Input
              id="new-origins"
              value={drafts[originType]}
              placeholder={originType === "website" ? "https://example.com" : "com.example.app"}
              onChange={(e) => setDrafts({ ...drafts, [originType]: e.target.value })}
            />
          </Field>
        </>
      )}
      {error && <InlineNotice>{error}</InlineNotice>}
    </Dialog>
  );
}

function KeysPanel({
  projectId,
  keys,
  onCreated,
  t,
}: {
  projectId: string;
  keys: KeysStore;
  onCreated: (key: string) => void;
  t: TranslateFn;
}) {
  const { api } = useAuth();
  const { data, loading, error, reload } = keys;
  const [type, setType] = useState<ApiKeyType>("publishable");
  const [name, setName] = useState("");
  const [rawKey, setRawKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [copiedRaw, copyRaw] = useCopy();
  const [copiedPrefix, copyPrefix] = useCopy();

  async function create() {
    setBusy(true);
    try {
      const created = await api.apiKeys.create(projectId, { type, name: name || "default" });
      setRawKey(created.key);
      setName("");
      // A publishable key is what the embed snippet needs — offer it to the right panel.
      if (created.type === "publishable") onCreated(created.key);
      reload();
      refreshLaunchStatus(projectId);
    } finally {
      setBusy(false);
    }
  }

  async function revoke(key: ApiKey) {
    if (!window.confirm(t("embed.revokeConfirm"))) return;
    await api.apiKeys.revoke(projectId, key.id);
    reload();
    refreshLaunchStatus(projectId);
  }

  return (
    <div className="stack">
      <Card>
        <CardHeader title={t("embed.createKey")} />
        <CardBody>
          <div className="form-row">
            <Field label={t("embed.keyType")}>
              <Select value={type} onChange={(e) => setType(e.target.value as ApiKeyType)}>
                <option value="publishable">{t("embed.keyTypePublishable")}</option>
                <option value="secret">{t("embed.keyTypeSecret")}</option>
                <option value="sandbox">{t("embed.keyTypeSandbox")}</option>
              </Select>
            </Field>
            <Field label={t("embed.keyName")}>
              <Input
                value={name}
                placeholder={t("embed.keyNamePlaceholder")}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
          </div>
          {type === "secret" && <InlineNotice>{t("embed.keyWarning")}</InlineNotice>}
          <Button variant="primary" loading={busy} onClick={() => void create()}>
            {t("embed.createKey")}
          </Button>

          {rawKey && (
            <div className="key-reveal">
              <strong>{t("embed.keyShownOnceTitle")}</strong>
              <InlineNotice>{t("embed.keyShownOnce")}</InlineNotice>
              <pre className="code-block">{rawKey}</pre>
              <Button onClick={() => copyRaw(rawKey)}>
                {copiedRaw ? t("common.copied") : t("embed.copyKey")}
              </Button>
            </div>
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={t("embed.keysTitle")} subtitle={t("embed.copyPrefixHint")} />
        <CardBody>
          {loading ? (
            <LoadingBlock label={t("common.loading")} />
          ) : error ? (
            <StateBlock title={t("common.loadFailed")} text={errorMessage(t, error)} />
          ) : !data || data.length === 0 ? (
            <StateBlock title={t("embed.noKeys")} />
          ) : (
            <ul className="key-list">
              {data.map((key) => (
                <li key={key.id} className={key.revoked_at ? "key-card is-revoked" : "key-card"}>
                  <div className="key-card__head">
                    <span className="key-card__name" title={key.name}>
                      {key.name}
                    </span>
                    <Badge tone={key.type === "secret" ? "danger" : "neutral"}>{key.type}</Badge>
                    {key.revoked_at && <Badge tone="neutral">{t("embed.revoked")}</Badge>}
                  </div>

                  <code className="key-card__prefix">{key.key_prefix}</code>

                  <div className="key-card__meta">
                    <span>
                      {t("embed.allowedOrigins")}:{" "}
                      {key.allowed_origins.length > 0 ? key.allowed_origins.join(", ") : "*"}
                    </span>
                    <span>
                      {t("embed.rateLimit")}: {key.rate_limit_per_minute}
                    </span>
                  </div>

                  {!key.revoked_at && (
                    <div className="key-card__actions">
                      <Button size="sm" onClick={() => copyPrefix(key.key_prefix)}>
                        {copiedPrefix ? t("common.copied") : t("embed.copyPrefix")}
                      </Button>
                      <Button size="sm" onClick={() => setEditing({ key, mode: "rename" })}>
                        {t("embed.rename")}
                      </Button>
                      <Button size="sm" onClick={() => setEditing({ key, mode: "origins" })}>
                        {t("embed.editOrigins")}
                      </Button>
                      <Button size="sm" variant="danger" onClick={() => void revoke(key)}>
                        {t("embed.revoke")}
                      </Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardBody>
      </Card>

      {editing && (
        <KeyEditor
          projectId={projectId}
          editing={editing}
          onClose={() => setEditing(null)}
          onSaved={reload}
          t={t}
        />
      )}
    </div>
  );
}

function isInvalidPublishableKey(error: unknown): boolean {
  return error instanceof ApiError
    && error.status === 404
    && error.code === "invalid_publishable_key";
}

function SnippetPanel({
  projectId,
  keys,
  candidateKey,
  t,
}: {
  projectId: string;
  keys: KeysStore;
  candidateKey: string | null;
  t: TranslateFn;
}) {
  const { api } = useAuth();
  const { verifyPublishable } = api.apiKeys;
  // The deployed key doubles as the "is this project live?" flag that unlocks the
  // floating dashboard bot — see DashboardBot.
  const { key: deployedKey, setKey, clearKey } = useProjectKey(projectId, "embed");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [savedKeyInvalid, setSavedKeyInvalid] = useState(false);
  const verifiedKey = useRef<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, copy] = useCopy();

  // A key minted on the left lands here so the user never has to copy it by hand.
  useEffect(() => {
    if (candidateKey) {
      setDraft(candidateKey);
      setError(null);
    }
  }, [candidateKey]);

  // Recheck keys already stored by an older visit. A transport error says nothing
  // about the key, and an outdated response must never remove its replacement.
  useEffect(() => {
    if (!deployedKey || verifiedKey.current === deployedKey) return;
    let active = true;
    void verifyPublishable(projectId, deployedKey).then(
      () => { if (active) verifiedKey.current = deployedKey; },
      (err: unknown) => {
        if (active && isInvalidPublishableKey(err) && clearKey(deployedKey)) {
          setSavedKeyInvalid(true);
          refreshLaunchStatus(projectId);
        }
      },
    );
    return () => { active = false; };
  }, [deployedKey, projectId, verifyPublishable, clearKey]);

  async function deploy() {
    const value = draft.trim();
    if (!value.startsWith("pub_")) {
      setError(t("embed.keyMustBePublishable"));
      return;
    }
    setError(null);
    setNotice(null);
    setSavedKeyInvalid(false);
    setBusy(true);
    try {
      const key = await verifyPublishable(projectId, value);
      const origin = window.location.origin;
      // An empty origin list already permits the dashboard. Preserve that policy.
      if (key.allowed_origins.length > 0 && !key.allowed_origins.includes(origin)) {
        try {
          await api.apiKeys.update(projectId, key.id, {
            allowed_origins: [...key.allowed_origins, origin],
          });
          setNotice(t("embed.originAdded", { origin }));
          keys.reload();
        } catch {
          setError(t("embed.originAddFailed", { origin }));
          return;
        }
      }
      verifiedKey.current = value;
      setKey(value);
      refreshLaunchStatus(projectId);
    } catch (err) {
      setError(t(isInvalidPublishableKey(err) ? "embed.invalidPublishableKey" : "embed.keyVerificationFailed"));
    } finally {
      setBusy(false);
    }
  }

  const snippet = deployedKey ? buildSnippet(projectId, deployedKey) : null;

  return (
    <Card>
      <CardHeader title={t("embed.snippetTitle")} subtitle={t("embed.snippetSubtitle")} />
      <CardBody>
        <div id="embed-test" tabIndex={-1} className="stack launch-target">
          <Field label={t("embed.keyField")} hint={t("embed.keyFieldHint")}>
            <Input
              value={draft}
              disabled={busy}
              placeholder={t("embed.keyPlaceholder")}
              onChange={(e) => {
                setDraft(e.target.value);
                setSavedKeyInvalid(false);
                setError(null);
              }}
            />
          </Field>
          {(error || savedKeyInvalid) && (
            <div role="alert">
              <InlineNotice>{error ?? t("embed.invalidPublishableKey")}</InlineNotice>
            </div>
          )}

          <div className="row-actions">
            <Button
              variant="primary"
              loading={busy}
              disabled={!draft.trim()}
              onClick={() => void deploy()}
            >
              {deployedKey ? t("embed.redeploy") : t("embed.deploy")}
            </Button>
            {deployedKey && (
              <Button
                disabled={busy}
                onClick={() => {
                  clearKey();
                  verifiedKey.current = null;
                  setDraft("");
                  setNotice(null);
                }}
              >
                {t("embed.clearDeploy")}
              </Button>
            )}
          </div>

          {notice && <InlineNotice>{notice}</InlineNotice>}

          {deployedKey ? (
            <Button type="button" onClick={() => window.dispatchEvent(new Event(OPEN_DASHBOARD_BOT_EVENT))}>
              {t("bot.open")}
            </Button>
          ) : (
            <p className="muted">{t("bot.lockedHint")}</p>
          )}
        </div>
        {snippet ? (
          <div className="stack">
            <InlineSuccess>{t("embed.deployed")}</InlineSuccess>
            <p className="muted">{t("embed.deployHint")}</p>
            <pre className="code-block">{snippet}</pre>
            <Button onClick={() => copy(snippet)}>
              {copied ? t("common.copied") : t("embed.copySnippet")}
            </Button>
          </div>
        ) : (
          <p className="muted">{t("embed.notDeployed")}</p>
        )}
      </CardBody>
    </Card>
  );
}

function EmbedSettings({ projectId, t }: { projectId: string; t: TranslateFn }) {
  const { api } = useAuth();
  // Refresh the key list when either panel changes allowed origins.
  const keys = useAsyncData(() => api.apiKeys.list(projectId), [projectId]);
  // Full keys exist only at creation time, so hand the freshly minted one straight
  // to the snippet panel instead of asking the user to keep it somewhere.
  const [freshKey, setFreshKey] = useState<string | null>(null);

  return (
    <div className="stack">
      <InstallVerifier projectId={projectId} />
      <div className="embed-layout">
        <div id="embed-keys" tabIndex={-1} className="launch-target">
          <KeysPanel projectId={projectId} keys={keys} onCreated={setFreshKey} t={t} />
        </div>
        <SnippetPanel projectId={projectId} keys={keys} candidateKey={freshKey} t={t} />
      </div>
    </div>
  );
}

export default function EmbedPage() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("embed.title")} subtitle={t("embed.subtitle")} />
      <RequireProject>{(projectId) => <EmbedSettings key={projectId} projectId={projectId} t={t} />}</RequireProject>
    </>
  );
}
