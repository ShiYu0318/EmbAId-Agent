"use client";

import { Badge, Card, CardBody, CardHeader } from "@/components/ui";
import type {
  FusedHit,
  RerankedHit,
  RetrievalRound,
  RetrievalTrace,
  TraceChunk,
  VectorHit,
} from "@/lib/api/types";
import { useI18n, type TranslateFn } from "@/lib/i18n";

function Score({ value }: { value: number | null }) {
  return <span className="trace-score">{value === null ? "—" : value.toFixed(3)}</span>;
}

type Chunks = Record<string, TraceChunk>;

/** A passage by its page and opening words; the id stays for chunks a later crawl removed. */
function ChunkCell({ id, chunks }: { id: string; chunks: Chunks }) {
  const chunk = chunks[id];
  if (!chunk) return <code>{id}</code>;
  return (
    <span className="trace-chunk" title={id}>
      <span className="trace-chunk__title">{chunk.document_title}</span>
      <span className="trace-chunk__excerpt">{chunk.excerpt}</span>
    </span>
  );
}

function HitRows({ hits, chunks, t }: { hits: VectorHit[]; chunks: Chunks; t: TranslateFn }) {
  if (hits.length === 0) return <p className="muted">{t("trace.noHits")}</p>;
  return (
    <table className="data-table compact">
      <thead>
        <tr>
          <th>{t("trace.rank")}</th>
          <th>{t("trace.chunk")}</th>
          <th>{t("trace.score")}</th>
        </tr>
      </thead>
      <tbody>
        {hits.map((hit) => (
          <tr key={hit.chunk_id}>
            <td>{hit.rank}</td>
            <td>
              <ChunkCell id={hit.chunk_id} chunks={chunks} />
            </td>
            <td>
              <Score value={hit.score} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function FusedRows({ hits, chunks, t }: { hits: FusedHit[]; chunks: Chunks; t: TranslateFn }) {
  if (hits.length === 0) return <p className="muted">{t("trace.noHits")}</p>;
  return (
    <table className="data-table compact">
      <thead>
        <tr>
          <th>{t("trace.chunk")}</th>
          <th>{t("trace.rrfScore")}</th>
          <th>{t("trace.vectorRank")}</th>
          <th>{t("trace.lexicalRank")}</th>
          <th>{t("trace.trustScore")}</th>
        </tr>
      </thead>
      <tbody>
        {hits.map((hit) => (
          <tr key={hit.chunk_id}>
            <td>
              <ChunkCell id={hit.chunk_id} chunks={chunks} />
              {hit.is_stale ? <Badge tone="warning">{t("trace.staleFlag")}</Badge> : null}
            </td>
            <td>
              <Score value={hit.rrf_score} />
            </td>
            <td>{hit.vector_rank ?? "—"}</td>
            <td>{hit.lexical_rank ?? "—"}</td>
            <td>{hit.trust_score.toFixed(2)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RerankRows({ hits, chunks, t }: { hits: RerankedHit[]; chunks: Chunks; t: TranslateFn }) {
  if (hits.length === 0) return <p className="muted">{t("trace.noHits")}</p>;
  return (
    <table className="data-table compact">
      <thead>
        <tr>
          <th>{t("trace.rank")}</th>
          <th>{t("trace.chunk")}</th>
          <th>{t("trace.rerankScore")}</th>
        </tr>
      </thead>
      <tbody>
        {hits.map((hit, index) => (
          <tr key={hit.chunk_id}>
            <td>{index + 1}</td>
            <td>
              <ChunkCell id={hit.chunk_id} chunks={chunks} />
            </td>
            <td>
              <Score value={hit.rerank_score} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RoundRows({ rounds, t }: { rounds: RetrievalRound[]; t: TranslateFn }) {
  return (
    <table className="data-table compact">
      <thead>
        <tr>
          <th>{t("trace.round")}</th>
          <th>{t("trace.roundQuery")}</th>
          <th>{t("trace.newCandidates")}</th>
          <th>{t("trace.confidence")}</th>
        </tr>
      </thead>
      <tbody>
        {rounds.map((entry) => (
          <tr key={entry.round}>
            <td>{entry.round}</td>
            <td>{entry.query}</td>
            <td>{entry.new_candidates}</td>
            <td>
              <Score value={entry.confidence} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const ROUTE_METHODS: Record<string, string> = {
  rule: "trace.routeByRule",
  model: "trace.routeByModel",
  default: "trace.routeByDefault",
};
const REFUSAL_REASONS: Record<string, string> = {
  low_confidence: "trace.refusalLowConfidence",
  instruction_override: "trace.refusalOverride",
  model_failed: "trace.refusalModelFailed",
};
const EVIDENCE_CHECKS: Record<string, string> = {
  reranker: "trace.evidenceReranker",
  model: "trace.evidenceModel",
  fused: "trace.evidenceFused",
  document: "trace.evidenceDocument",
};
const MODEL_FAILURES: Record<string, string> = {
  model_timeout: "trace.failureModelTimeout",
  provider_auth_failed: "trace.failureProviderAuthFailed",
  provider_rate_limited: "trace.failureProviderRateLimited",
  model_not_found: "trace.failureModelNotFound",
  provider_unreachable: "trace.failureProviderUnreachable",
  provider_not_configured: "trace.failureProviderNotConfigured",
  empty_answer: "trace.failureEmptyAnswer",
  provider_error: "trace.failureProviderError",
};

/** A known value in the reader's language; anything newer than this list shows as sent. */
export function labelOf(t: TranslateFn, labels: Record<string, string>, value: string): string {
  return labels[value] ? t(labels[value]) : value;
}

export function TraceViewer({ trace, chunks = {} }: { trace: RetrievalTrace; chunks?: Chunks }) {
  const { t } = useI18n();

  const aboveThreshold =
    trace.confidence_score !== null &&
    trace.confidence_threshold !== null &&
    trace.confidence_score >= trace.confidence_threshold;

  return (
    <div className="trace-viewer">
      <Card>
        <CardHeader title={t("trace.query")} />
        <CardBody>
          <dl className="trace-defs">
            <dt>{t("trace.originalQuery")}</dt>
            <dd>{trace.original_query}</dd>
            <dt>{t("trace.rewrittenQuery")}</dt>
            <dd>{trace.rewritten_query ?? t("trace.noRewrite")}</dd>
          </dl>
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={t("trace.decision")} />
        <CardBody>
          <div className="trace-decision">
            <Badge tone={trace.answered ? "success" : "danger"}>
              {trace.answered ? t("trace.answered") : t("trace.refused")}
            </Badge>
            <span>
              {t("trace.confidence")}: <Score value={trace.confidence_score} />
            </span>
            <span>
              {t("trace.threshold")}: <Score value={trace.confidence_threshold} />
            </span>
            {trace.route === "direct" ? (
              <Badge tone="accent">{t("trace.routedDirect")}</Badge>
            ) : null}
            {trace.confidence_score !== null && trace.confidence_threshold !== null ? (
              <Badge tone={aboveThreshold ? "success" : "warning"}>
                {aboveThreshold ? t("trace.aboveThreshold") : t("trace.belowThreshold")}
              </Badge>
            ) : null}
          </div>
          {trace.route && trace.route_method ? (
            <p className="muted">
              {t("trace.routeMethod")}: {labelOf(t, ROUTE_METHODS, trace.route_method)}
            </p>
          ) : null}
          {trace.evidence_check ? (
            <p className="muted">
              {t("trace.evidenceCheck")}: {labelOf(t, EVIDENCE_CHECKS, trace.evidence_check)}
            </p>
          ) : null}
          {trace.repeats_skipped ? (
            <p className="muted">{t("trace.repeatsSkipped", { count: trace.repeats_skipped })}</p>
          ) : null}
          {trace.model_failure ? (
            <p className="muted">
              {t("trace.modelFailure")}: {labelOf(t, MODEL_FAILURES, trace.model_failure)}
            </p>
          ) : null}
          {trace.refusal_reason ? (
            <p className="muted">
              {t("trace.refusalReason")}: {labelOf(t, REFUSAL_REASONS, trace.refusal_reason)}
            </p>
          ) : null}
        </CardBody>
      </Card>

      {trace.rounds && trace.rounds.length > 1 ? (
        <Card>
          <CardHeader title={t("trace.rounds")} subtitle={t("trace.roundsSubtitle")} />
          <CardBody>
            <RoundRows rounds={trace.rounds} t={t} />
          </CardBody>
        </Card>
      ) : null}

      <div className="trace-columns">
        <Card>
          <CardHeader title={t("trace.vectorHits")} subtitle={t("trace.hitsCount", { count: trace.vector_hits.length })} />
          <CardBody>
            <HitRows hits={trace.vector_hits} chunks={chunks} t={t} />
          </CardBody>
        </Card>
        <Card>
          <CardHeader title={t("trace.lexicalHits")} subtitle={t("trace.hitsCount", { count: trace.lexical_hits.length })} />
          <CardBody>
            <HitRows hits={trace.lexical_hits} chunks={chunks} t={t} />
          </CardBody>
        </Card>
      </div>

      <Card>
        <CardHeader title={t("trace.fusedRanking")} />
        <CardBody>
          <FusedRows hits={trace.fused_hits} chunks={chunks} t={t} />
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={t("trace.rerankOrder")} />
        <CardBody>
          <RerankRows hits={trace.reranked_hits} chunks={chunks} t={t} />
        </CardBody>
      </Card>

      <Card>
        <CardHeader title={t("trace.timings")} />
        <CardBody>
          <table className="data-table compact">
            <tbody>
              {Object.entries(trace.timings_ms).map(([stage, ms]) => (
                <tr key={stage}>
                  <td>{stage}</td>
                  <td>{t("trace.milliseconds", { value: ms.toFixed(1) })}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardBody>
      </Card>
    </div>
  );
}
