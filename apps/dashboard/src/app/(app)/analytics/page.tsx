"use client";

import { useState } from "react";

import { HBarList } from "@/components/charts";
import { NumberTicker } from "@/components/motion";
import { StatStrip } from "@/components/stat-strip";
import { PageHeader, RequireProject } from "@/components/page";
import { Card, CardBody, CardHeader, LoadingBlock, StateBlock } from "@/components/ui";
import { DataTable, Delta, Histogram, SegmentBar, StackedColumns, TimeSeries } from "@/components/viz";
import type { Analytics, FeedbackReason } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { channelLabel } from "@/lib/channels";
import { formatDecimal, formatNumber, formatPercent } from "@/lib/format";
import { errorMessage, useAsyncData } from "@/lib/hooks";
import { useI18n, type Locale, type TranslateFn } from "@/lib/i18n";

const RANGES = [7, 30, 90] as const;
const CHANNEL_COLORS: Record<string, string> = { widget: "--chart-1", dashboard: "--chart-3", api: "--chart-5" };

function Report({ data, t, locale }: { data: Analytics; t: TranslateFn; locale: Locale }) {
  const prev = data.previous;
  const dates = data.conversations_by_day.map((p) => p.date);
  const answerRate = data.answers ? 1 - data.refusal_rate : null;
  const prevAnswerRate = prev && prev.answers ? 1 - prev.refusal_rate : null;
  const vs = t("analytics.vsPrevious");
  const reasons = (Object.entries(data.feedback_reasons ?? {}) as [FeedbackReason, number][])
    .sort(([, a], [, b]) => b - a);
  const channelName = (label: string) => channelLabel(t, label);

  return (
    <>
      <StatStrip
        stats={[
          {
            label: t("analytics.conversations"),
            value: <NumberTicker value={data.conversations} format={(v) => formatNumber(Math.round(v), locale)} />,
            delta: <Delta current={data.conversations} previous={prev?.conversations ?? null} label={vs} emptyLabel={t("analytics.noPrevious")} />,
          },
          {
            label: t("analytics.answerRate"),
            value: answerRate === null ? t("common.none") : <NumberTicker value={answerRate} format={(v) => formatPercent(v, locale)} />,
            delta: <Delta current={answerRate} previous={prevAnswerRate} label={vs} emptyLabel={t("analytics.noPrevious")} points />,
          },
          {
            label: t("analytics.satisfaction"),
            value: data.satisfaction_rate === null ? t("common.none") : <NumberTicker value={data.satisfaction_rate} format={(v) => formatPercent(v, locale)} />,
            delta: <Delta current={data.satisfaction_rate} previous={prev?.satisfaction_rate ?? null} label={vs} emptyLabel={t("analytics.noPrevious")} points />,
          },
          {
            label: t("analytics.averageConfidence"),
            value: data.average_confidence === null ? t("common.none") : <NumberTicker value={data.average_confidence} format={(v) => formatDecimal(v)} />,
            delta: <Delta current={data.average_confidence} previous={prev?.average_confidence ?? null} label={vs} emptyLabel={t("analytics.noPrevious")} />,
          },
        ]}
      />

      <div className="viz-grid">
        <Card className="viz-span-2">
          <CardHeader title={t("analytics.volume")} subtitle={t(`analytics.range${data.range_days}`)} />
          <CardBody>
            <TimeSeries
              ariaLabel={t("analytics.volume")}
              locale={locale}
              dates={dates}
              series={[
                { key: "conversations", label: t("analytics.conversations"), colorVar: "--chart-1", values: data.conversations_by_day.map((p) => p.value) },
                { key: "messages", label: t("analytics.messages"), colorVar: "--chart-2", values: data.messages_by_day.map((p) => p.value) },
              ]}
            />
            <DataTable
              caption={t("analytics.showTable")}
              columns={[t("analytics.date"), t("analytics.conversations"), t("analytics.messages")]}
              rows={dates.map((d, i) => [d, data.conversations_by_day[i]?.value ?? 0, data.messages_by_day[i]?.value ?? 0])}
            />
          </CardBody>
        </Card>

        <Card className="viz-span-2">
          <CardHeader title={t("analytics.answerQuality")} />
          <CardBody>
            <StackedColumns
              ariaLabel={t("analytics.answerQuality")}
              locale={locale}
              dates={data.answers_by_day.map((p) => p.date)}
              series={[
                { key: "answered", label: t("analytics.answered"), colorVar: "--chart-1", values: data.answers_by_day.map((p) => p.value) },
                { key: "refused", label: t("analytics.refused"), colorVar: "--chart-4", values: data.refusals_by_day.map((p) => p.value) },
              ]}
            />
            <DataTable
              caption={t("analytics.showTable")}
              columns={[t("analytics.date"), t("analytics.answered"), t("analytics.refused")]}
              rows={data.answers_by_day.map((p, i) => [p.date, p.value, data.refusals_by_day[i]?.value ?? 0])}
            />
          </CardBody>
        </Card>

        <Card>
          <CardHeader title={t("analytics.confidenceDist")} info={t("analytics.confidenceHint")} />
          <CardBody>
            {data.confidence_histogram.some((count) => count > 0) ? (
              <Histogram
                ariaLabel={t("analytics.confidenceDist")}
                counts={data.confidence_histogram}
                threshold={data.confidence_threshold}
                labels={{
                  below: t("analytics.belowThreshold"),
                  above: t("analytics.aboveThreshold"),
                  threshold: t("analytics.threshold"),
                  count: t("analytics.answersUnit"),
                }}
              />
            ) : (
              <StateBlock title={t("analytics.noData")} />
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader title={t("analytics.channels")} />
          <CardBody>
            {data.channels.length === 0 ? (
              <StateBlock title={t("analytics.noData")} />
            ) : (
              <SegmentBar
                locale={locale}
                items={data.channels.map((c) => ({
                  label: channelName(c.label),
                  value: c.count,
                  colorVar: CHANNEL_COLORS[c.label] ?? "--chart-3",
                }))}
              />
            )}
            {reasons.length > 0 && (
              <>
                <div className="viz-subhead">{t("analytics.feedbackReasons")}</div>
                <dl className="mini-stats">
                  {reasons.map(([reason, count]) => (
                    <div key={reason}>
                      <dt>{t(`feedbackReasons.${reason}`)}</dt>
                      <dd>{formatNumber(count, locale)}</dd>
                    </div>
                  ))}
                </dl>
              </>
            )}
            <div className="viz-subhead">{t("analytics.efficiency")}</div>
            <dl className="mini-stats">
              <div>
                <dt>{t("analytics.tokenUsage")}</dt>
                <dd>{formatNumber(data.prompt_tokens + data.completion_tokens, locale)}</dd>
              </div>
              <div>
                <dt>{t("analytics.staleDocuments")}</dt>
                <dd>{formatNumber(data.stale_documents, locale)}</dd>
              </div>
            </dl>
          </CardBody>
        </Card>

        <Card className="viz-span-2">
          <CardHeader title={t("analytics.topQuestions")} />
          <CardBody>
            {data.top_questions.length === 0 ? (
              <StateBlock title={t("analytics.noData")} />
            ) : (
              <HBarList
                items={data.top_questions.map((q) => ({ label: q.question, value: q.count, valueLabel: String(q.count) }))}
              />
            )}
          </CardBody>
        </Card>
      </div>
    </>
  );
}

type Range = (typeof RANGES)[number];

function RangePicker({ days, onChange, t }: { days: Range; onChange: (days: Range) => void; t: TranslateFn }) {
  return (
    <span className="set-segment" role="radiogroup" aria-label={t("analytics.range")}>
      {RANGES.map((r) => (
        <button key={r} type="button" role="radio" aria-checked={days === r} onClick={() => onChange(r)}>
          {t(`analytics.range${r}`)}
        </button>
      ))}
    </span>
  );
}

function Body({ projectId, days, t, locale }: { projectId: string; days: Range; t: TranslateFn; locale: Locale }) {
  const { api } = useAuth();
  const { data, loading, error } = useAsyncData(() => api.analytics.get(projectId, days, false), [projectId, days]);

  return (
    <div className="stack">
      {error ? (
        <StateBlock tone="error" title={t("common.loadFailed")} text={errorMessage(t, error)} />
      ) : !data ? (
        loading ? <LoadingBlock label={t("common.loading")} /> : <StateBlock title={t("analytics.noData")} />
      ) : (
        // Refetch keeps the frame: the previous render dims instead of flashing a skeleton.
        <div className={loading ? "viz-frame is-refreshing" : "viz-frame"}>
          <Report data={data} t={t} locale={locale} />
        </div>
      )}
    </div>
  );
}

export default function AnalyticsPage() {
  const { t, locale } = useI18n();
  const [days, setDays] = useState<Range>(30);
  return (
    <>
      <PageHeader
        title={t("analytics.title")}
        subtitle={t("analytics.subtitle")}
        actions={<RangePicker days={days} onChange={setDays} t={t} />}
      />
      <RequireProject>{(projectId) => <Body projectId={projectId} days={days} t={t} locale={locale} />}</RequireProject>
    </>
  );
}
