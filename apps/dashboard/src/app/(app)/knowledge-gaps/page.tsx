"use client";

import { useState } from "react";

import { PageHeader, RequireProject } from "@/components/page";
import {
  Badge,
  Button,
  Card,
  CardBody,
  InlineError,
  InlineNotice,
  InlineSuccess,
  LoadingBlock,
  StateBlock,
  Textarea,
} from "@/components/ui";
import { useAuth } from "@/lib/auth/context";
import type { KnowledgeGap } from "@/lib/api/types";
import { errorMessage, useAsyncData } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";

// Blanks the API's draft template leaves for the administrator; the API refuses to publish them.
const BLANK = /【待補充|\[To fill in/;

function GapCard({ gap, t, onChange }: { gap: KnowledgeGap; t: TranslateFn; onChange: () => void }) {
  const { api } = useAuth();
  const [answer, setAnswer] = useState(gap.draft_answer ?? "");
  const [busy, setBusy] = useState<"draft" | "approve" | "resolve" | null>(null);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hasBlank = BLANK.test(answer);

  async function run(kind: "draft" | "approve" | "resolve", action: () => Promise<void>) {
    setBusy(kind);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(null);
    }
  }

  const draft = () =>
    run("draft", async () => {
      const result = await api.knowledgeGaps.draft(gap.id);
      setAnswer(result.draft_answer);
    });

  const approve = () =>
    run("approve", async () => {
      await api.knowledgeGaps.approve(gap.id, { answer });
      setDone(true);
      onChange();
    });

  const resolve = () =>
    run("resolve", async () => {
      await api.knowledgeGaps.resolve(gap.id);
      onChange();
    });

  const tone =
    gap.status === "resolved" ? "success" : gap.status === "draft_ready" ? "accent" : "neutral";

  return (
    <Card>
      <CardBody>
        <div className="gap-head">
          <div>
            <div className="gap-question">{gap.question_text}</div>
            <div className="muted">{t("knowledgeGaps.occurrences", { count: gap.occurrence_count })}</div>
          </div>
          <Badge tone={tone}>{t(`knowledgeGaps.status${statusKey(gap.status)}`)}</Badge>
        </div>

        {done ? (
          <InlineSuccess>{t("knowledgeGaps.approvedNote")}</InlineSuccess>
        ) : gap.status === "resolved" ? (
          // Already a document: show what was published, and only the way off the list (#227).
          <>
            <p className="gap-published">{gap.draft_answer}</p>
            <div className="row-actions">
              <Button onClick={() => void api.knowledgeGaps.dismiss(gap.id).then(onChange)}>
                {t("knowledgeGaps.dismiss")}
              </Button>
            </div>
          </>
        ) : (
          <>
            {gap.answerable_at ? (
              <div className="gap-answerable">
                <InlineNotice>{t("knowledgeGaps.answerable")}</InlineNotice>
                <Button size="sm" loading={busy === "resolve"} onClick={() => void resolve()}>
                  {t("knowledgeGaps.markResolved")}
                </Button>
              </div>
            ) : null}
            <Textarea
              rows={4}
              value={answer}
              placeholder={t("knowledgeGaps.answerPlaceholder")}
              onChange={(e) => setAnswer(e.target.value)}
            />
            {hasBlank ? <p className="muted">{t("knowledgeGaps.fillBlanks")}</p> : null}
            {error ? <InlineError>{error}</InlineError> : null}
            <div className="row-actions">
              <Button loading={busy === "draft"} onClick={() => void draft()}>
                {answer ? t("knowledgeGaps.regenerate") : t("knowledgeGaps.generateDraft")}
              </Button>
              <Button
                variant="primary"
                disabled={!answer.trim() || hasBlank}
                loading={busy === "approve"}
                onClick={() => void approve()}
              >
                {t("knowledgeGaps.approve")}
              </Button>
              <Button onClick={() => void api.knowledgeGaps.dismiss(gap.id).then(onChange)}>
                {t("knowledgeGaps.dismiss")}
              </Button>
            </div>
          </>
        )}
      </CardBody>
    </Card>
  );
}

function statusKey(status: string): string {
  if (status === "draft_ready") return "DraftReady";
  if (status === "resolved") return "Resolved";
  return "Open";
}

function Gaps({ projectId, t }: { projectId: string; t: TranslateFn }) {
  const { api } = useAuth();
  const { data, loading, error, reload } = useAsyncData(
    () => api.knowledgeGaps.list(projectId),
    [projectId],
  );

  const [recheck, setRecheck] = useState<{ busy: boolean; note: string | null; error: string | null }>({
    busy: false,
    note: null,
    error: null,
  });

  async function checkAgain() {
    setRecheck({ busy: true, note: null, error: null });
    try {
      const { questions } = await api.knowledgeGaps.recheck(projectId);
      setRecheck({ busy: false, note: t("knowledgeGaps.recheckStarted", { count: questions }), error: null });
    } catch (err) {
      setRecheck({ busy: false, note: null, error: errorMessage(t, err) });
    }
  }

  if (loading && !data) return <LoadingBlock label={t("common.loading")} />;
  if (error) return <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, error)} />;
  if (!data || data.length === 0) return <StateBlock tone="done" title={t("knowledgeGaps.noGaps")} text={t("knowledgeGaps.noGapsHint")} />;

  return (
    <div className="stack">
      {data.some((gap) => gap.status !== "resolved") ? (
        <div className="row-actions">
          <Button loading={recheck.busy} onClick={() => void checkAgain()}>
            {t("knowledgeGaps.recheck")}
          </Button>
          <Button variant="ghost" onClick={reload}>
            {t("common.refresh")}
          </Button>
          <span className="muted" aria-live="polite">
            {recheck.note ?? t("knowledgeGaps.recheckHint")}
          </span>
        </div>
      ) : null}
      {recheck.error ? <InlineError>{recheck.error}</InlineError> : null}
      {data.map((gap) => (
        <GapCard key={gap.id} gap={gap} t={t} onChange={reload} />
      ))}
    </div>
  );
}

export default function KnowledgeGapsPage() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("knowledgeGaps.title")} subtitle={t("knowledgeGaps.subtitle")} />
      <RequireProject>{(projectId) => <Gaps projectId={projectId} t={t} />}</RequireProject>
    </>
  );
}
