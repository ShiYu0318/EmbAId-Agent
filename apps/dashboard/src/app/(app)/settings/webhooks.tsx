"use client";

import { useEffect, useId, useState } from "react";

import { IconTrash } from "@/components/icons";
import {
  Badge, Button, Card, CardBody, CardHeader, Field, IconButton, InlineNotice, InlineSuccess,
  Input, LoadingBlock, StateBlock,
} from "@/components/ui";
import type { Webhook, WebhookDelivery } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { formatDateTime } from "@/lib/format";
import { errorMessage, useAsyncData, usePoll } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import styles from "./webhooks.module.css";

const TEST_POLL_SECONDS = 30;

function deliveryState(delivery: WebhookDelivery): "delivered" | "failed" | "pending" {
  if (delivery.error) return "failed";
  if (delivery.status_code !== null) {
    return delivery.status_code >= 200 && delivery.status_code < 300 ? "delivered" : "failed";
  }
  return delivery.attempts === 0 ? "pending" : "failed";
}

const deliveryTone = { delivered: "success", failed: "danger", pending: "warning" } as const;
const deliveryLabels = {
  delivered: "settings.deliveryDelivered",
  failed: "settings.deliveryFailed",
  pending: "settings.deliveryPending",
} as const;

function TestResult({ delivery, t }: { delivery: WebhookDelivery; t: TranslateFn }) {
  const state = deliveryState(delivery);
  const status = { status: delivery.status_code ?? "" };
  if (state === "pending") return <InlineNotice>{t("settings.testQueued")}</InlineNotice>;
  if (state === "delivered") {
    return <InlineSuccess>{t("settings.testDelivered", status)}</InlineSuccess>;
  }
  return (
    <InlineNotice>
      {delivery.status_code === null
        ? t("settings.testDeliveryFailed")
        : t("settings.testDeliveryFailedHttp", status)}
    </InlineNotice>
  );
}

function WebhookRow({ hook, onRemoved }: { hook: Webhook; onRemoved: () => void }) {
  const { api } = useAuth();
  const { t, locale } = useI18n();
  const historyId = useId();
  const [open, setOpen] = useState(false);
  const [requested, setRequested] = useState(false);
  const [testing, setTesting] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [test, setTest] = useState<WebhookDelivery | null>(null);
  const [polling, setPolling] = useState(false);
  const { data, loading, error, reload } = useAsyncData(
    (signal) => requested ? api.webhooks.deliveries(hook.id, signal) : Promise.resolve(null),
    [hook.id, requested, test?.id],
  );
  const latestTest = data?.find((delivery) => delivery.id === test?.id) ?? test;
  const awaitingDelivery = latestTest !== null && deliveryState(latestTest) === "pending";

  useEffect(() => {
    if (!polling) return;
    const timer = window.setTimeout(() => setPolling(false), TEST_POLL_SECONDS * 1000);
    return () => window.clearTimeout(timer);
  }, [polling, test?.id]);
  usePoll(open && polling && awaitingDelivery && !loading, reload, 2000);

  function toggleHistory() {
    if (!open) {
      if (requested) reload();
      setRequested(true);
    }
    setOpen(!open);
  }

  async function sendTest() {
    setTesting(true);
    setActionError(null);
    setTest(null);
    try {
      const result = await api.webhooks.test(hook.id);
      setTest(result);
      setPolling(deliveryState(result) === "pending");
      setRequested(true);
      setOpen(true);
    } catch {
      setActionError(t("settings.testRequestFailed"));
    } finally {
      setTesting(false);
    }
  }

  async function remove() {
    setRemoving(true);
    setActionError(null);
    try {
      await api.webhooks.remove(hook.id);
      onRemoved();
    } catch {
      setActionError(t("settings.webhookRemoveFailed"));
    } finally {
      setRemoving(false);
    }
  }

  return (
    <>
      <tr>
        <td className={styles.endpoint}>{hook.url}</td>
        <td>{hook.subscribed_events.join(", ")}</td>
        <td>
          <div className={styles.actions}>
            <Button type="button" size="sm" loading={testing} disabled={removing} onClick={() => void sendTest()}>
              {t(testing ? "settings.testing" : "settings.testWebhook")}
            </Button>
            <Button
              type="button" size="sm" aria-expanded={open} aria-controls={historyId}
              onClick={toggleHistory}
            >
              {t("settings.deliveries")}
            </Button>
            <IconButton type="button" label={t("settings.deleteWebhook")} disabled={testing || removing} onClick={() => void remove()}>
              <IconTrash size={17} aria-hidden="true" />
            </IconButton>
          </div>
          <div className={styles.feedback} role="status">
            {testing ? t("settings.testing") : latestTest && <TestResult delivery={latestTest} t={t} />}
          </div>
          {actionError && <div className={styles.feedback} role="alert"><InlineNotice>{actionError}</InlineNotice></div>}
        </td>
      </tr>
      <tr id={historyId} hidden={!open}>
        <td colSpan={3} className={styles.history}>
          {open && (
            <>
              <div className={styles.historyHeader}>
                <strong>{t("settings.deliveries")}</strong>
                <Button type="button" size="sm" onClick={reload} disabled={loading}>{t("common.refresh")}</Button>
              </div>
              {loading && !data ? <LoadingBlock label={t("common.loading")} /> :
                error ? <p role="alert">{t("settings.deliveryHistoryFailed")}</p> :
                !data?.length ? <p>{t("settings.noDeliveries")}</p> : (
                  <table className="data-table" aria-label={t("settings.deliveryHistoryFor", { url: hook.url })}>
                    <thead>
                      <tr>
                        <th scope="col">{t("settings.deliveryEvent")}</th>
                        <th scope="col">{t("common.status")}</th>
                        <th scope="col">HTTP</th>
                        <th scope="col">{t("settings.attempts")}</th>
                        <th scope="col">{t("settings.deliveryTime")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.map((delivery) => {
                        const state = deliveryState(delivery);
                        return (
                          <tr key={delivery.id}>
                            <td>{delivery.event}</td>
                            <td><Badge tone={deliveryTone[state]}>{t(deliveryLabels[state])}</Badge></td>
                            <td>{delivery.status_code ?? "—"}</td>
                            <td>{delivery.attempts}</td>
                            <td><time dateTime={delivery.created_at}>{formatDateTime(delivery.created_at)}</time></td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
            </>
          )}
        </td>
      </tr>
    </>
  );
}

export function Webhooks({ projectId }: { projectId: string }) {
  const { api } = useAuth();
  const { t } = useI18n();
  const { data, loading, error, reload } = useAsyncData(() => api.webhooks.list(projectId), [projectId]);
  const [url, setUrl] = useState("");
  const [creating, setCreating] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function create() {
    setCreating(true);
    setNotice(null);
    setSecret(null);
    try {
      const created = await api.webhooks.create(projectId, {
        url: url.trim(),
        subscribed_events: ["document.indexed", "knowledge_gap.created"],
      });
      setSecret(created.secret);
      setUrl("");
      reload();
    } catch (error) {
      setNotice(errorMessage(t, error));
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="stack">
      <Card>
        <CardHeader title={t("settings.addWebhook")} />
        <CardBody>
          <Field label={t("settings.webhookUrl")}>
            <Input
              value={url}
              placeholder={t("settings.webhookUrlPlaceholder")}
              onChange={(e) => setUrl(e.target.value)}
            />
          </Field>
          {notice && <div role="alert"><InlineNotice>{notice}</InlineNotice></div>}
          <Button variant="primary" loading={creating} disabled={!url.trim()} onClick={() => void create()}>
            {t("settings.addWebhook")}
          </Button>
          {secret && (
            <div className="key-reveal">
              <strong>{t("settings.webhookSecretTitle")}</strong>
              <InlineNotice>{t("settings.webhookSecretOnce")}</InlineNotice>
              <pre className="code-block">{secret}</pre>
            </div>
          )}
        </CardBody>
      </Card>
      <Card>
        <CardHeader title={t("settings.webhooks")} />
        <CardBody>
          {loading && !data ? (
            <LoadingBlock label={t("common.loading")} />
          ) : error ? (
            <StateBlock tone="error" title={t("common.loadFailed")} />
          ) : !data?.length ? (
            <StateBlock title={t("settings.noWebhooks")} />
          ) : (
            <div className={styles.tableScroll}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">URL</th>
                    <th scope="col">{t("settings.events")}</th>
                    <th scope="col">{t("settings.webhookActions")}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.map((hook) => <WebhookRow key={hook.id} hook={hook} onRemoved={reload} />)}
                </tbody>
              </table>
            </div>
          )}
        </CardBody>
      </Card>
    </div>
  );
}
