"use client";

import Link from "next/link";
import { useState } from "react";

import { PageHeader, RequireProject } from "@/components/page";
import {
  Badge,
  Button,
  Card,
  CardBody,
  InlineError,
  LoadingBlock,
  StateBlock,
  Tabs,
} from "@/components/ui";
import type { ContactRequest, ContactStatus } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { conversationHref } from "@/lib/conversation-links";
import { formatDateTime } from "@/lib/format";
import { errorMessage, useAsyncData, useCopy } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";

const PAGE_SIZE = 20;
const EMAIL = /^[^\s@<>"?&]+@[^\s@<>"?&]+\.[^\s@<>"?&]+$/;

function RequestCard({ request, t, onChange }: { request: ContactRequest; t: TranslateFn; onChange: () => void }) {
  const { api } = useAuth();
  const [copied, copy] = useCopy();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const open = request.status === "open";

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      onChange();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardBody>
        <div className="gap-head">
          <div>
            <div className="gap-question">{request.question_text}</div>
            <div className="muted">{formatDateTime(request.created_at)}</div>
          </div>
          <Badge tone={open ? "accent" : "success"}>
            {t(open ? "contactRequests.filterOpen" : "contactRequests.filterHandled")}
          </Badge>
        </div>
        <dl className="contact-details">
          <dt>{t("contactRequests.contact")}</dt>
          <dd>
            {EMAIL.test(request.contact) ? (
              <a href={`mailto:${request.contact}`}>{request.contact}</a>
            ) : (
              request.contact
            )}
          </dd>
          {request.note ? (
            <>
              <dt>{t("contactRequests.note")}</dt>
              <dd>{request.note}</dd>
            </>
          ) : null}
        </dl>
        {error ? <InlineError>{error}</InlineError> : null}
        <div className="row-actions">
          <Button
            variant={open ? "primary" : "secondary"}
            loading={busy}
            onClick={() => void run(() => api.contactRequests.setStatus(request.id, open ? "handled" : "open"))}
          >
            {t(open ? "contactRequests.markHandled" : "contactRequests.reopen")}
          </Button>
          <Button onClick={() => copy(request.contact)}>{t(copied ? "common.copied" : "common.copy")}</Button>
          <Link href={conversationHref(request.conversation_id)}>{t("contactRequests.viewConversation")}</Link>
          <Button
            variant="ghost"
            disabled={busy}
            onClick={() => {
              if (window.confirm(t("contactRequests.deleteConfirm"))) void run(() => api.contactRequests.remove(request.id));
            }}
          >
            {t("common.delete")}
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}

function RequestList({
  projectId,
  status,
  offset,
  setOffset,
  t,
}: {
  projectId: string;
  status: ContactStatus;
  offset: number;
  setOffset: (offset: number) => void;
  t: TranslateFn;
}) {
  const { api } = useAuth();
  const { data, loading, error, reload } = useAsyncData(
    () => api.contactRequests.list(projectId, { status, limit: PAGE_SIZE, offset }),
    [projectId, status, offset],
  );

  function changed() {
    // The last request of a later page is gone from this list: show the page before it.
    if (data?.items.length === 1 && offset > 0) setOffset(offset - PAGE_SIZE);
    else reload();
  }

  if (error) return <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, error)} />;
  // A reload after a change keeps the list in place until the new one arrives.
  if (loading && !data) return <LoadingBlock label={t("common.loading")} />;
  if (!data || data.items.length === 0) {
    return status === "open" ? (
      <StateBlock
        tone="done"
        title={t("contactRequests.noneOpen")}
        text={t("contactRequests.noneOpenHint")}
        action={<Link href="/widget">{t("contactRequests.formSettings")}</Link>}
      />
    ) : (
      <StateBlock title={t("contactRequests.noneHandled")} />
    );
  }

  return (
    <>
      {data.items.map((request) => (
        <RequestCard key={request.id} request={request} t={t} onChange={changed} />
      ))}
      {data.total > PAGE_SIZE ? (
        <div className="row-actions">
          <Button disabled={offset === 0} onClick={() => setOffset(offset - PAGE_SIZE)}>
            {t("common.previous")}
          </Button>
          <span className="muted">
            {t("contactRequests.range", { from: offset + 1, to: offset + data.items.length, total: data.total })}
          </span>
          <Button disabled={offset + PAGE_SIZE >= data.total} onClick={() => setOffset(offset + PAGE_SIZE)}>
            {t("common.next")}
          </Button>
        </div>
      ) : null}
    </>
  );
}

function Requests({ projectId, t }: { projectId: string; t: TranslateFn }) {
  const [status, setStatus] = useState<ContactStatus>("open");
  const [offset, setOffset] = useState(0);

  return (
    <div className="stack">
      <Tabs
        value={status}
        onChange={(value) => {
          setStatus(value);
          setOffset(0);
        }}
        options={[
          { value: "open", label: t("contactRequests.filterOpen") },
          { value: "handled", label: t("contactRequests.filterHandled") },
        ]}
      />
      <RequestList
        key={`${status}-${offset}`}
        projectId={projectId}
        status={status}
        offset={offset}
        setOffset={setOffset}
        t={t}
      />
    </div>
  );
}

export default function ContactRequestsPage() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("contactRequests.title")} subtitle={t("contactRequests.subtitle")} />
      <RequireProject>{(projectId) => <Requests key={projectId} projectId={projectId} t={t} />}</RequireProject>
    </>
  );
}
