"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { IconTrash } from "@/components/icons";
import { PageHeader, RequireProject } from "@/components/page";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Field,
  IconButton,
  InlineError,
  LoadingBlock,
  Select,
  StateBlock,
  Textarea,
} from "@/components/ui";
import type {
  DocumentSummary,
  QualityExpected,
  QualityResult,
  QualityRun,
  QualityRunDetail,
  QualityRunSettings,
} from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { formatDateTime } from "@/lib/format";
import { errorMessage, useAsyncData, usePoll } from "@/lib/hooks";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import type { Api } from "@/lib/api/resources";

const DOCUMENT_PAGE = 200;
const MAX_DOCUMENT_PAGES = 5;
const SETTINGS: (keyof QualityRunSettings)[] = [
  "chat_model",
  "embedding_model",
  "confidence_threshold",
  "candidates",
  "top_k",
  "system_prompt",
  "documents",
];

const isActive = (run: QualityRun) => run.status === "queued" || run.status === "running";

/** Documents an answer can be asked to cite, with the one a link named even if it is not among them. */
async function loadDocuments(api: Api, projectId: string, wanted: string | null): Promise<DocumentSummary[]> {
  const documents: DocumentSummary[] = [];
  for (let page = 0; page < MAX_DOCUMENT_PAGES; page += 1) {
    const batch = await api.documents.list(projectId, { limit: DOCUMENT_PAGE, offset: page * DOCUMENT_PAGE });
    documents.push(...batch);
    if (batch.length < DOCUMENT_PAGE) break;
  }
  if (wanted && !documents.some((doc) => doc.id === wanted)) {
    const found = await api.documents.get(wanted).catch(() => null);
    if (found && found.project_id === projectId) documents.unshift(found);
  }
  return documents;
}

function AddQuestion({ projectId, onAdded, t }: { projectId: string; onAdded: () => void; t: TranslateFn }) {
  const { api } = useAuth();
  const params = useSearchParams();
  const [question, setQuestion] = useState(params.get("question") ?? "");
  const [expected, setExpected] = useState<QualityExpected>("answer");
  const [documentId, setDocumentId] = useState(params.get("document") ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const documents = useAsyncData(() => loadDocuments(api, projectId, params.get("document")), [projectId]).data;

  async function add() {
    setBusy(true);
    setError(null);
    try {
      await api.quality.addCase(projectId, {
        question: question.trim(),
        expected,
        document_id: expected === "answer" && documentId ? documentId : null,
      });
      setQuestion("");
      setDocumentId("");
      onAdded();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader title={t("quality.addTitle")} />
      <CardBody>
        <form
          className="stack"
          onSubmit={(event) => {
            event.preventDefault();
            void add();
          }}
        >
          <Field label={t("quality.question")}>
            <Textarea
              rows={2}
              maxLength={4000}
              value={question}
              placeholder={t("quality.questionPlaceholder")}
              onChange={(e) => setQuestion(e.target.value)}
            />
          </Field>
          <Field label={t("quality.expected")}>
            <Select value={expected} onChange={(e) => setExpected(e.target.value as QualityExpected)}>
              <option value="answer">{t("quality.expectAnswer")}</option>
              <option value="refuse">{t("quality.expectRefuse")}</option>
            </Select>
          </Field>
          {expected === "answer" ? (
            <Field label={t("quality.source")}>
              <Select value={documents ? documentId : ""} onChange={(e) => setDocumentId(e.target.value)}>
                <option value="">{t("quality.anySource")}</option>
                {(documents ?? []).map((doc) => (
                  <option key={doc.id} value={doc.id}>
                    {doc.title}
                  </option>
                ))}
              </Select>
            </Field>
          ) : null}
          {error ? <InlineError>{error}</InlineError> : null}
          <div className="row-actions">
            <Button type="submit" variant="primary" loading={busy} disabled={!question.trim()}>
              {t("quality.add")}
            </Button>
          </div>
        </form>
      </CardBody>
    </Card>
  );
}

function reasonText(t: TranslateFn, result: QualityResult): string {
  switch (result.reason) {
    case "refused":
    case "answered":
      return t(`quality.reason_${result.reason}`);
    case "wrong_source":
    case "source_missing":
      return t(`quality.reason_${result.reason}`, { title: result.expected_title ?? "" });
    default:
      return t("quality.reason_model", { code: result.reason ?? "" });
  }
}

function stopText(t: TranslateFn, error: string | null): string {
  return error === "interrupted" || error === "internal"
    ? t(`quality.reason_${error}`)
    : t("quality.reason_model", { code: error ?? "" });
}

function ResultRow({ result, t }: { result: QualityResult; t: TranslateFn }) {
  const [open, setOpen] = useState(false);
  const change = result.change === "same" ? null : result.change;
  return (
    <li className="quality-result">
      <div className="gap-head">
        <div>
          <div className="gap-question">{result.question}</div>
          {result.passed ? null : <div className="muted">{reasonText(t, result)}</div>}
        </div>
        <div className="row-actions">
          {change ? (
            <Badge tone={change === "broken" ? "danger" : change === "fixed" ? "success" : "neutral"}>
              {t(`quality.change_${change}`)}
            </Badge>
          ) : null}
          <Badge tone={result.passed ? "success" : "warning"}>
            {t(result.passed ? "quality.passed" : "quality.notPassed")}
          </Badge>
        </div>
      </div>
      <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        {t(open ? "quality.hide" : "quality.show")}
      </Button>
      {open ? (
        <dl className="contact-details">
          <dt>{t("quality.answerNow")}</dt>
          <dd>
            {result.answer || t("common.emptyDash")}
            <div className="muted">
              {result.sources.length
                ? t("quality.sources", { list: result.sources.map((source) => source.title).join(" · ") })
                : t("quality.noSources")}
            </div>
          </dd>
          {result.previous_answer !== null ? (
            <>
              <dt>{t("quality.answerBefore")}</dt>
              <dd>{result.previous_answer || t("common.emptyDash")}</dd>
            </>
          ) : null}
        </dl>
      ) : null}
    </li>
  );
}

function RunResults({ run, t }: { run: QualityRunDetail; t: TranslateFn }) {
  const before = run.compared_with;
  const changed = before ? SETTINGS.filter((name) => before.settings[name] !== run.settings[name]) : [];
  // What got worse first, then what does not pass, in the order they were asked.
  const rank = (result: QualityResult) => (result.change === "broken" ? 0 : result.passed ? 2 : 1);
  const results = [...run.results].sort((a, b) => rank(a) - rank(b));

  return (
    <>
      <p aria-live="polite">
        {isActive(run)
          ? t("quality.progress", { done: run.results.length, total: run.total })
          : t("quality.score", { passed: run.passed, total: run.total })}
      </p>
      {run.status === "failed" ? (
        <InlineError>{t("quality.failed", { reason: stopText(t, run.error) })}</InlineError>
      ) : null}
      {before ? (
        <p className="muted">
          {t("quality.comparedWith", { time: formatDateTime(before.created_at) })}{" "}
          {changed.length
            ? t("quality.settingsChanged", { list: changed.map((name) => t(`quality.setting_${name}`)).join(" · ") })
            : t("quality.settingsSame")}
        </p>
      ) : null}
      <ul className="quality-results">
        {results.map((result) => (
          <ResultRow key={result.question} result={result} t={t} />
        ))}
      </ul>
    </>
  );
}

function Quality({ projectId, t }: { projectId: string; t: TranslateFn }) {
  const { api } = useAuth();
  const cases = useAsyncData(() => api.quality.cases(projectId), [projectId]);
  const runs = useAsyncData(() => api.quality.runs(projectId), [projectId]);
  const [picked, setPicked] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selected = runs.data?.find((run) => run.id === picked) ?? runs.data?.[0] ?? null;
  const detail = useAsyncData(
    () => (selected ? api.quality.run(selected.id) : Promise.resolve(null)),
    [selected?.id, selected?.status],
  );
  const active = Boolean(runs.data?.some(isActive));
  usePoll(active, () => {
    runs.reload();
    detail.reload();
  });

  async function start() {
    setStarting(true);
    setError(null);
    try {
      const run = await api.quality.start(projectId);
      setPicked(run.id);
      runs.reload();
    } catch (err) {
      setError(errorMessage(t, err));
    } finally {
      setStarting(false);
    }
  }

  async function remove(id: string) {
    if (!window.confirm(t("quality.deleteConfirm"))) return;
    setError(null);
    try {
      await api.quality.removeCase(id);
      cases.reload();
    } catch (err) {
      setError(errorMessage(t, err));
    }
  }

  const failed = cases.error ?? runs.error;
  if (failed) return <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, failed)} />;
  if (!cases.data || !runs.data) return <LoadingBlock label={t("common.loading")} />;

  return (
    <div className="stack">
      <AddQuestion projectId={projectId} onAdded={cases.reload} t={t} />
      <Card>
        <CardHeader title={t("quality.casesTitle")} />
        <CardBody>
          {cases.data.length === 0 ? (
            <StateBlock title={t("quality.noCases")} text={t("quality.noCasesHint")} />
          ) : (
            <>
              <ul className="quality-cases">
                {cases.data.map((item) => (
                  <li key={item.id}>
                    <div>
                      <div>{item.question}</div>
                      <div className="muted">
                        {t(item.expected === "answer" ? "quality.expectAnswer" : "quality.expectRefuse")}
                        {item.document_title ? ` · ${item.document_title}` : ""}
                      </div>
                    </div>
                    <IconButton label={`${t("common.remove")} · ${item.question}`} onClick={() => void remove(item.id)}>
                      <IconTrash size={16} />
                    </IconButton>
                  </li>
                ))}
              </ul>
              <p className="muted">{t("quality.runHint")}</p>
              {error ? <InlineError>{error}</InlineError> : null}
              <div className="row-actions">
                <Button variant="primary" loading={starting || active} onClick={() => void start()}>
                  {t(active ? "quality.running" : "quality.run")}
                </Button>
              </div>
            </>
          )}
        </CardBody>
      </Card>
      <Card>
        <CardHeader title={t("quality.runsTitle")} />
        <CardBody>
          {!selected ? (
            <StateBlock title={t("quality.noRuns")} text={t("quality.noRunsHint")} />
          ) : (
            <>
              {runs.data.length > 1 ? (
                <Field label={t("quality.runLabel")}>
                  <Select value={selected.id} onChange={(e) => setPicked(e.target.value)}>
                    {runs.data.map((run) => (
                      <option key={run.id} value={run.id}>
                        {`${formatDateTime(run.created_at)} · ${t("quality.score", { passed: run.passed, total: run.total })}`}
                      </option>
                    ))}
                  </Select>
                </Field>
              ) : null}
              {detail.error ? (
                <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, detail.error)} />
              ) : detail.data?.id === selected.id ? (
                <RunResults run={detail.data} t={t} />
              ) : (
                <LoadingBlock label={t("common.loading")} />
              )}
            </>
          )}
        </CardBody>
      </Card>
    </div>
  );
}

export default function QualityPage() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("quality.title")} subtitle={t("quality.subtitle")} />
      <Suspense fallback={<LoadingBlock label={t("common.loading")} />}>
        <RequireProject>{(projectId) => <Quality key={projectId} projectId={projectId} t={t} />}</RequireProject>
      </Suspense>
    </>
  );
}
