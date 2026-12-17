"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { PageHeader, RequireProject } from "@/components/page";
import { TraceViewer } from "@/components/trace-viewer";
import { LoadingBlock, StateBlock } from "@/components/ui";
import type { RetrievalTrace } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { conversationHref } from "@/lib/conversation-links";
import { errorMessage, useAsyncData } from "@/lib/hooks";
import { useI18n } from "@/lib/i18n";
import styles from "../conversations/conversations.module.css";

function TraceHeader({ conversationId, query }: { conversationId: string | null; query: string | null }) {
  const { t } = useI18n();
  return (
    <PageHeader
      title={t("trace.title")}
      subtitle={t("trace.subtitle")}
      actions={
        <Link className={styles.link} href={conversationHref(conversationId, query)}>
          {t(conversationId ? "trace.backToConversation" : "conversations.backToList")}
        </Link>
      }
    />
  );
}

function hasRetrievalTrace(trace: RetrievalTrace | undefined): boolean {
  return typeof trace?.original_query === "string"
    && Array.isArray(trace.vector_hits)
    && Array.isArray(trace.lexical_hits)
    && Array.isArray(trace.fused_hits)
    && Array.isArray(trace.reranked_hits)
    && typeof trace.timings_ms === "object"
    && trace.timings_ms !== null;
}

function TraceBody({ messageId, projectId, query }: {
  messageId: string;
  projectId: string;
  query: string | null;
}) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { data, loading, error } = useAsyncData(
    async (signal) => {
      const result = await api.messages.trace(messageId, signal);
      const conversation = await api.conversations.get(result.conversation_id, signal);
      return conversation.project_id === projectId ? result : null;
    },
    [messageId, projectId],
  );

  return (
    <>
      <TraceHeader conversationId={data?.conversation_id ?? null} query={query} />
      {loading ? <LoadingBlock label={t("common.loading")} /> :
        error || !data || !hasRetrievalTrace(data.trace) ? (
          <StateBlock tone="error" title={t("trace.notAvailable")} text={error ? errorMessage(t, error) : undefined} />
        ) : <TraceViewer trace={data.trace} chunks={data.chunks} />}
    </>
  );
}

function TraceContent() {
  const { t } = useI18n();
  const params = useSearchParams();
  const messageId = params.get("message");
  const conversationId = params.get("conversation");
  const query = params.get("q");

  return messageId ? (
    <RequireProject>
      {(projectId) => (
        <TraceBody key={projectId + "/" + messageId} messageId={messageId} projectId={projectId} query={query} />
      )}
    </RequireProject>
  ) : (
    <>
      <TraceHeader conversationId={conversationId} query={query} />
      <StateBlock title={t("trace.notAvailable")} />
    </>
  );
}

export default function TracePage() {
  const { t } = useI18n();
  return (
    <Suspense fallback={<LoadingBlock label={t("common.loading")} />}>
      <TraceContent />
    </Suspense>
  );
}
