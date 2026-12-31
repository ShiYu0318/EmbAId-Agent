"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { IconChat, IconDownload } from "@/components/icons";
import { PageHeader, RequireProject } from "@/components/page";
import { SplitPane } from "@/components/split-pane";
import { Badge, Button, Card, CardBody, InlineNotice, Input, LoadingBlock, StateBlock } from "@/components/ui";
import { useAuth } from "@/lib/auth/context";
import { channelLabel } from "@/lib/channels";
import { conversationHref, conversationTraceHref, qualityHref } from "@/lib/conversation-links";
import { formatDateTime, formatNumber, formatRelative, pageLabel } from "@/lib/format";
import type { ConversationMessage } from "@/lib/api/types";
import { errorMessage, useAsyncData, useDebounced } from "@/lib/hooks";
import { useI18n, type Locale } from "@/lib/i18n";
import styles from "./conversations.module.css";

/** Milliseconds as seconds with one decimal, the precision the widget uses. */
function formatSeconds(ms: number, locale: Locale): string {
  return formatNumber(Math.round(ms / 100) / 10, locale);
}


function downloadCsv(csv: string, projectId: string) {
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "conversations-" + projectId + ".csv";
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

function List({ projectId, initialQuery, selectedId, version }: {
  projectId: string;
  initialQuery: string;
  selectedId: string | null;
  /** Changes when a conversation was deleted. */
  version: number;
}) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const [query, setQuery] = useState(initialQuery);
  const debounced = useDebounced(query.trim(), 300);
  const filters = { project_id: projectId, q: debounced || undefined };
  const { data, loading, error } = useAsyncData(
    (signal) => api.conversations.list(filters, signal),
    [projectId, debounced, version],
  );
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  async function exportCsv() {
    setExportError(null);
    setExporting(true);
    try {
      downloadCsv(await api.conversations.exportCsv(filters), projectId);
    } catch (err) {
      setExportError(errorMessage(t, err));
    } finally {
      setExporting(false);
    }
  }

  return (
    <Card>
      <CardBody>
        <div className={`toolbar ${styles.toolbar}`}>
          <Input
            type="search"
            aria-label={t("conversations.searchLabel")}
            value={query}
            placeholder={t("conversations.searchPlaceholder")}
            onChange={(e) => setQuery(e.target.value)}
          />
          <Button
            type="button"
            loading={exporting}
            disabled={query.trim() !== debounced || loading || Boolean(error)}
            onClick={() => void exportCsv()}
          >
            <IconDownload size={15} aria-hidden="true" />
            {t(exporting ? "conversations.exporting" : "conversations.export")}
          </Button>
        </div>
        {exportError && <div role="alert"><InlineNotice>{exportError}</InlineNotice></div>}
        {loading ? (
          <LoadingBlock label={t("common.loading")} />
        ) : error ? (
          <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, error)} />
        ) : !data || data.items.length === 0 ? (
          <StateBlock title={t("conversations.noConversations")} />
        ) : (
          <ul className={styles.inbox}>
            {data.items.map((conversation) => (
              <li
                key={conversation.id}
                className={styles.row}
                data-selected={conversation.id === selectedId ? "true" : undefined}
              >
                <span className={styles.avatar} aria-hidden="true">
                  <IconChat size={15} />
                </span>
                <span className={styles.rowMain}>
                  <Link
                    className={styles.rowLink}
                    href={conversationHref(conversation.id, debounced)}
                    aria-current={conversation.id === selectedId ? "page" : undefined}
                  >
                    {conversation.title || conversation.id}
                  </Link>
                  <span className={styles.rowMeta}>
                    <Badge tone={conversation.is_sandbox ? "warning" : "neutral"}>
                      {conversation.is_sandbox ? t("conversations.sandbox") : channelLabel(t, conversation.channel)}
                    </Badge>
                    <span>
                      {t("conversations.messageCountHeader")} {conversation.message_count}
                    </span>
                  </span>
                </span>
                <time className={styles.rowTime} dateTime={conversation.started_at} title={formatDateTime(conversation.started_at)}>
                  {formatRelative(conversation.started_at, locale, t("common.justNow"))}
                </time>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

function Sources({ citations }: { citations: ConversationMessage["citations"] }) {
  const { t } = useI18n();
  const items = "items" in citations ? citations.items : [];
  const checks = ("checks" in citations && citations.checks) || [];
  if (items.length === 0) return null;

  return (
    <div className={styles.sources}>
      <h3>{t("conversations.sources")}</h3>
      <ol>
        {items.map((item) => (
          <li key={item.chunk_id} title={item.snippet}>
            {item.url && /^https?:/i.test(item.url) ? (
              <a href={item.url} target="_blank" rel="noopener noreferrer">{item.title}</a>
            ) : (
              item.title
            )}
            {item.page ? <span className={styles.usage}> {pageLabel(t, item.page, item.page_end)}</span> : null}
          </li>
        ))}
      </ol>
      {checks.length > 0 && (
        <>
          <InlineNotice>{t("conversations.figureCheck")}</InlineNotice>
          <ul>
            {checks.map((check) => (
              <li key={check.sentence}>
                {t("conversations.figureCheckItem", {
                  sentence: check.sentence,
                  figures: check.figures.join(", "),
                  citations: check.citations.map((n) => `[${n}]`).join(""),
                })}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function firstDocument(citations: ConversationMessage["citations"]): string | null {
  const items = "items" in citations ? citations.items : [];
  return items[0]?.document_id ?? null;
}

function Detail({ id, projectId, query, onDeleted }: {
  id: string;
  projectId: string;
  query: string;
  onDeleted: () => void;
}) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const [deleting, setDeleting] = useState<"one" | "visitor" | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const { data, loading, error } = useAsyncData(
    (signal) => api.conversations.get(id, signal),
    [id],
  );

  if (loading) return <LoadingBlock label={t("common.loading")} />;
  if (error) return <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, error)} />;
  if (!data || data.project_id !== projectId) {
    return <StateBlock tone="error" title={t("conversations.notAvailable")} />;
  }

  async function remove(kind: "one" | "visitor", question: string, action: () => Promise<unknown>) {
    if (!window.confirm(question)) return;
    setDeleting(kind);
    setDeleteError(null);
    try {
      await action();
      onDeleted();
    } catch (err) {
      setDeleteError(errorMessage(t, err));
      setDeleting(null);
    }
  }
  const visitorId = data.visitor_id;

  const totalTokens = data.messages.reduce(
    (sum, message) => sum + message.prompt_tokens + message.completion_tokens,
    0,
  );

  return (
    <Card>
      <CardBody>
        <h2 className={styles.title}>{data.title || data.id}</h2>
        {totalTokens > 0 && (
          <p className={styles.usage}>
            {t("conversations.totalTokens", { count: formatNumber(totalTokens, locale) })}
          </p>
        )}
        <div className={styles.manage}>
          <Button
            size="sm"
            loading={deleting === "one"}
            disabled={deleting !== null}
            onClick={() => void remove("one", t("conversations.deleteConfirm"), () => api.conversations.remove(data.id))}
          >
            {t("conversations.deleteConversation")}
          </Button>
          {visitorId && (
            <Button
              size="sm"
              loading={deleting === "visitor"}
              disabled={deleting !== null}
              onClick={() => void remove(
                "visitor",
                t("conversations.deleteVisitorConfirm", { visitor: visitorId }),
                () => api.conversations.removeVisitor(projectId, visitorId),
              )}
            >
              {t("conversations.deleteVisitor")}
            </Button>
          )}
        </div>
        {deleteError && <div role="alert"><InlineNotice>{deleteError}</InlineNotice></div>}
        {data.messages.length === 0 ? (
          <StateBlock title={t("conversations.noMessages")} />
        ) : (
          <ol className={styles.messages}>
            {data.messages.map((message, index) => (
              <li key={message.id} className={styles.message}>
                <div className={styles.metadata}>
                  <strong>{t("conversations." + (
                    message.role === "assistant" || message.role === "user" ? message.role : "system"
                  ))}</strong>
                  <time dateTime={message.created_at}>{formatDateTime(message.created_at)}</time>
                  {message.role === "assistant" && (
                    <Link className={styles.link} href={conversationTraceHref(message.id, data.id, query)}>
                      {t("conversations.viewTrace")}
                    </Link>
                  )}
                  {message.role === "assistant" && data.messages[index - 1]?.role === "user" && (
                    <Link
                      className={styles.link}
                      href={qualityHref(
                        data.messages[index - 1]!.content,
                        message.refused ? null : firstDocument(message.citations),
                      )}
                    >
                      {t("conversations.addToTests")}
                    </Link>
                  )}
                  {message.role === "assistant" &&
                    message.prompt_tokens + message.completion_tokens > 0 && (
                      <span className={styles.usage}>
                        {t("conversations.tokens", {
                          prompt: formatNumber(message.prompt_tokens, locale),
                          completion: formatNumber(message.completion_tokens, locale),
                        })}
                      </span>
                    )}
                  {message.role === "assistant" && message.chat_model && (
                    <span className={styles.usage}>
                      {t("conversations.answeredBy", { model: message.chat_model })}
                    </span>
                  )}
                  {message.role === "assistant" && message.duration_ms != null && (
                    <span
                      className={styles.usage}
                      title={t("conversations.durationHint")}
                    >
                      {message.thinking_ms != null && message.thinking_ms < message.duration_ms
                        ? t("conversations.thinkingAndDuration", {
                            thinking: formatSeconds(message.thinking_ms, locale),
                            seconds: formatSeconds(message.duration_ms, locale),
                          })
                        : t("conversations.duration", {
                            seconds: formatSeconds(message.duration_ms, locale),
                          })}
                    </span>
                  )}
                  {message.role === "assistant" && message.refused && (
                    <span className={styles.usage}>{t("conversations.refusedReply")}</span>
                  )}
                  {message.stopped && (
                    <span className={styles.usage}>{t("conversations.stoppedReply")}</span>
                  )}
                  {message.feedback && (
                    <span className={styles.usage}>
                      {t(message.feedback === "up" ? "conversations.thumbsUp" : "conversations.thumbsDown")}
                      {message.feedback_reason && ` · ${t(`feedbackReasons.${message.feedback_reason}`)}`}
                    </span>
                  )}
                </div>
                <p className={styles.content}>{message.content || t("conversations.emptyMessage")}</p>
                {message.role === "assistant" && <Sources citations={message.citations} />}
              </li>
            ))}
          </ol>
        )}
      </CardBody>
    </Card>
  );
}

function ConversationsContent() {
  const { t } = useI18n();
  const params = useSearchParams();
  const router = useRouter();
  const [version, setVersion] = useState(0);
  const id = params.get("id");
  const query = params.get("q") ?? "";

  return (
    <>
      <PageHeader
        title={t("conversations.title")}
        subtitle={t("conversations.subtitle")}
        actions={id && (
          <Link className={styles.link} href={conversationHref(null, query)}>
            {t("conversations.backToList")}
          </Link>
        )}
      />
      <RequireProject>
        {(projectId) => (
          // Side by side on wide screens; on narrow ones only the pane in use is shown.
          <div className={styles.workspace} data-detail={id ? "" : undefined}>
            <SplitPane id="conversations" label={t("common.resizePanes")} initial={0.45}>
              <List key={projectId} projectId={projectId} initialQuery={query} selectedId={id} version={version} />
              {id ? (
                <Detail
                  key={projectId + "/" + id}
                  id={id}
                  projectId={projectId}
                  query={query}
                  onDeleted={() => {
                    setVersion((n) => n + 1);
                    router.replace(conversationHref(null, query));
                  }}
                />
              ) : (
                <Card>
                  <CardBody>
                    <StateBlock icon={<IconChat size={20} aria-hidden="true" />} title={t("conversations.pickOne")} />
                  </CardBody>
                </Card>
              )}
            </SplitPane>
          </div>
        )}
      </RequireProject>
    </>
  );
}

export default function ConversationsPage() {
  const { t } = useI18n();
  return (
    <Suspense fallback={<LoadingBlock label={t("common.loading")} />}>
      <ConversationsContent />
    </Suspense>
  );
}
