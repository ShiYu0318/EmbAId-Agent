"""Adaptive retrieval: a reformulated second round when the first is below the threshold."""

from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessageChunk
from sqlalchemy import func, select

from src.config import get_settings
from src.db.models import Document, DocumentChunk, FlaggedQuestion, Project
from src.db.session import session_scope
from src.rag.pipeline import RagRuntime, _retry_rounds
from src.rag.rewrite import reformulate_query
from src.rag.types import RetrievalTrace, RetrievedChunk
from src.search.base import SearchHit
from tests.fakes import FakeChatModel, FakeEmbeddings, FakeSearchBackend, reply_with_usage
from tests.test_chat import _project_with_key, backend, parse_sse  # noqa: F401

QUESTION = "What did Sukayo get after the storm?"
WEAK = "Sukayo flew a red and yellow kite called Pip above the lighthouse."
STRONG = "Captain Hana gave Sukayo a small brass whistle that had belonged to her father."


class ReformulatingChatModel(FakeChatModel):
    """Streams a normal answer; answers reformulation requests from a list of queries."""

    def __init__(
        self, queries: list[str] | Exception, invoke_usage: tuple[int, int] | None = None
    ) -> None:
        super().__init__(reply="Captain Hana gave him a brass whistle.")
        self.queries = queries
        self.invocations = 0
        # (input, output) tokens reported by every reformulation call
        self.invoke_usage = invoke_usage

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        self.invocations += 1
        if isinstance(self.queries, Exception):
            raise self.queries
        index = min(self.invocations - 1, len(self.queries) - 1)
        return reply_with_usage(self.queries[index], self.invoke_usage)


class Scenario:
    def __init__(self, search: FakeSearchBackend) -> None:
        self.backend = search
        self.ids: dict[str, tuple[str, str]] = {}
        self.rerank_queries: list[str] = []
        # (query, passages) for every rerank call, to check which pairs were scored.
        self.rerank_calls: list[tuple[str, list[str]]] = []
        # Rerank score for (query, passage); by default only the whistle passage is relevant.
        self.score: Callable[[str, str], float] = lambda query, content: (
            0.9 if "whistle" in content else 0.1
        )

    def hit(self, name: str, rank: int = 1) -> SearchHit:
        chunk_id, document_id = self.ids[name]
        return SearchHit(chunk_id=chunk_id, document_id=document_id, score=0.5, rank=rank)

    def finds_strong_passage_when(self, word: str) -> None:
        self.backend.lexical_for = lambda query: (
            [self.hit("strong")] if word in query else [self.hit("weak")]
        )


@pytest.fixture
async def scenario(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Scenario:
    setup = Scenario(backend)
    backend.vector_results = []

    async def fake_rerank(
        query: str,
        chunks: list[RetrievedChunk],
        trace: RetrievalTrace,
        *,
        model_name: str,
        enabled: bool = True,
    ) -> list[RetrievedChunk]:
        setup.rerank_queries.append(query)
        setup.rerank_calls.append((query, [chunk.content for chunk in chunks]))
        for chunk in chunks:
            chunk.score = chunk.rerank_score = setup.score(query, chunk.content)
        ranked = sorted(chunks, key=lambda chunk: chunk.score, reverse=True)
        trace.reranked_hits = [
            {"chunk_id": c.chunk_id, "document_id": c.document_id, "rerank_score": c.score}
            for c in ranked
        ]
        return ranked

    monkeypatch.setattr("src.rag.pipeline.rerank", fake_rerank)
    monkeypatch.setattr("src.api.routers.chat.build_embeddings", lambda *a, **k: FakeEmbeddings())
    return setup


async def _seed(authed_client: AsyncClient, setup: Scenario) -> tuple[str, str]:
    project_id, key = await _project_with_key(authed_client)
    async with session_scope() as session:
        document = Document(project_id=project_id, title="Sukayo", status="indexed")
        session.add(document)
        await session.flush()
        for ordinal, (name, content) in enumerate((("weak", WEAK), ("strong", STRONG))):
            chunk = DocumentChunk(
                document_id=document.id, project_id=project_id, content=content, ordinal=ordinal
            )
            session.add(chunk)
            await session.flush()
            setup.ids[name] = (chunk.id, document.id)
    return project_id, key


def _use_model(monkeypatch: pytest.MonkeyPatch, model: FakeChatModel) -> None:
    monkeypatch.setattr("src.api.routers.chat.build_chat_model", lambda *a, **k: model)


def _settings(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


async def _ask(client: AsyncClient, key: str) -> dict[str, list[dict]]:
    response = await client.post("/v1/chat", json={"message": QUESTION}, headers={"X-API-Key": key})
    assert response.status_code == 200
    events: dict[str, list[dict]] = {}
    for name, data in parse_sse(response.text):
        events.setdefault(name, []).append(data)
    return events


def _stages(events: dict[str, list[dict]]) -> list[str]:
    return [status["stage"] for status in events["status"]]


async def _flag_count(project_id: str) -> int:
    async with session_scope() as session:
        result = await session.execute(
            select(func.count())
            .select_from(FlaggedQuestion)
            .where(FlaggedQuestion.project_id == project_id)
        )
        return result.scalar_one()


async def test_feature_off_keeps_one_round(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ReformulatingChatModel(["brass whistle"])
    _use_model(monkeypatch, model)
    project_id, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")

    events = await _ask(authed_client, key)

    assert _stages(events) == ["understand", "search", "rerank", "abstain"]
    assert events["trace"][0]["rounds"] == []
    assert "reformulate" not in events["trace"][0]["timings_ms"]
    assert model.invocations == 0
    assert await _flag_count(project_id) == 1


async def test_weak_first_round_is_rescued_by_a_reformulated_search(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true")
    model = ReformulatingChatModel(['"Captain Hana brass whistle reward"'])
    _use_model(monkeypatch, model)
    project_id, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")

    events = await _ask(authed_client, key)

    assert _stages(events) == [
        "understand",
        "search",
        "rerank",
        "retry",
        "search",
        "rerank",
        "compose",
    ]
    retry, second_search, second_rerank = events["status"][3:6]
    assert retry["round"] == 2
    assert retry["confidence"] < retry["threshold"]
    assert second_search == {
        "stage": "search",
        "query": "Captain Hana brass whistle reward",
        "round": 2,
    }
    assert second_rerank["candidates"] == 2  # round 1's passage plus the new one

    # The retry pool is scored against the visitor's question and the reformulated query.
    assert scenario.rerank_queries == [QUESTION, QUESTION, "Captain Hana brass whistle reward"]

    trace = events["trace"][0]
    assert [entry["round"] for entry in trace["rounds"]] == [1, 2]
    assert trace["rounds"][1]["new_candidates"] == 1
    assert trace["rounds"][1]["confidence"] == pytest.approx(0.9)
    assert trace["confidence_score"] == pytest.approx(0.9)
    assert trace["answered"] is True
    assert {"reformulate", "retry"} <= set(trace["timings_ms"])

    cited = [item["chunk_id"] for item in events["citations"][0]["items"]]
    assert scenario.ids["strong"][0] in cited
    assert events["done"][0]["flagged"] is False
    assert model.invocations == 1
    assert await _flag_count(project_id) == 0


async def test_better_wording_rescues_a_passage_round_one_already_found(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer was in round 1, but the visitor's wording scored it just under the gate."""
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true")
    model = ReformulatingChatModel(["brass whistle reward"])
    _use_model(monkeypatch, model)
    project_id, key = await _seed(authed_client, scenario)
    scenario.backend.lexical_for = lambda query: [scenario.hit("weak"), scenario.hit("strong", 2)]
    scenario.score = lambda query, content: (
        (0.8 if query != QUESTION else 0.3) if "whistle" in content else 0.01
    )

    events = await _ask(authed_client, key)

    assert _stages(events)[-1] == "compose"
    second = events["trace"][0]["rounds"][1]
    assert second["new_candidates"] == 0
    assert second["question_confidence"] == pytest.approx(0.3)
    assert second["query_confidence"] == pytest.approx(0.8)
    assert second["confidence"] == pytest.approx(0.8)
    assert await _flag_count(project_id) == 0


async def test_reformulated_query_cannot_pass_a_passage_unrelated_to_the_question(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drifting query scores high on its own topic, but the question floor blocks it."""
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true")
    model = ReformulatingChatModel(["red yellow kite festival"])
    _use_model(monkeypatch, model)
    project_id, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("never-matches")
    # Against the question the kite passage is irrelevant (0.05, below the 0.175 floor);
    # against the drifting query it looks perfect (0.95).
    scenario.score = lambda query, content: 0.95 if query != QUESTION else 0.05

    events = await _ask(authed_client, key)

    assert _stages(events)[-1] == "abstain"
    second = events["trace"][0]["rounds"][1]
    # Below the floor, the passage is not even scored against the drifting query.
    assert scenario.rerank_queries == [QUESTION]
    assert second["query_confidence"] == 0.0
    assert second["confidence"] == pytest.approx(0.05)
    assert await _flag_count(project_id) == 1


async def test_round_cap_is_respected_and_the_question_is_flagged_once(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true", MAX_RETRIEVAL_ROUNDS="3")
    model = ReformulatingChatModel(["kite festival", "lantern bay", "storm night"])
    _use_model(monkeypatch, model)
    project_id, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("never-matches")

    events = await _ask(authed_client, key)

    stages = _stages(events)
    assert stages.count("retry") == 2
    assert stages[-1] == "abstain"
    assert [entry["round"] for entry in events["trace"][0]["rounds"]] == [1, 2, 3]
    assert model.invocations == 2
    assert await _flag_count(project_id) == 1


@pytest.mark.parametrize("cap", ["9", "0"])
async def test_round_setting_is_clamped(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true", MAX_RETRIEVAL_ROUNDS=cap)
    model = ReformulatingChatModel(["kite festival", "lantern bay", "storm night", "pip"])
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("never-matches")

    events = await _ask(authed_client, key)

    expected_retries = 2 if cap == "9" else 0
    assert _stages(events).count("retry") == expected_retries


@pytest.mark.parametrize(
    "queries",
    [["NONE"], [QUESTION.upper()], RuntimeError("model unavailable")],
    ids=["none", "repeat", "error"],
)
async def test_retry_stops_when_there_is_no_new_query(
    authed_client: AsyncClient,
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    queries: list[str] | Exception,
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true")
    model = ReformulatingChatModel(queries)
    _use_model(monkeypatch, model)
    project_id, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")

    events = await _ask(authed_client, key)

    # The retry stage is reported before the model is asked for a query.
    assert _stages(events) == ["understand", "search", "rerank", "retry", "abstain"]
    assert events["status"][3]["round"] == 2
    assert len(events["trace"][0]["rounds"]) == 1
    assert model.invocations == 1
    assert await _flag_count(project_id) == 1


async def test_strong_first_round_does_not_retry(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true")
    model = ReformulatingChatModel(["unused"])
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.backend.lexical_for = lambda query: [scenario.hit("strong")]

    events = await _ask(authed_client, key)

    assert _stages(events) == ["understand", "search", "rerank", "compose"]
    assert len(events["trace"][0]["rounds"]) == 1
    assert model.invocations == 0


async def test_one_round_setting_behaves_like_off(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true", MAX_RETRIEVAL_ROUNDS="1")
    model = ReformulatingChatModel(["brass whistle"])
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")

    events = await _ask(authed_client, key)

    assert _stages(events) == ["understand", "search", "rerank", "abstain"]
    assert events["trace"][0]["rounds"] == []
    assert model.invocations == 0


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("brass whistle Captain Hana", "brass whistle Captain Hana"),
        ('"brass whistle"', "brass whistle"),
        ("「黃銅哨子 哈娜船長」", "黃銅哨子 哈娜船長"),
        ("\nbrass whistle\nThis query targets the reward.", "brass whistle"),
        ("NONE", None),
        ("none.", None),
        ("", None),
        ("What did Sukayo get after the storm?", None),
        ("x" * 501, None),
    ],
)
async def test_reformulate_query_parsing(reply: str, expected: str | None) -> None:
    query = await reformulate_query(FakeChatModel(reply=reply), QUESTION, [QUESTION])

    assert query == expected


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("學位考試 申請文件 口試", "學位考試 申請文件 口試"),
        ("oral defense 申請表", "oral defense 申請表"),
        ("what documents should be prepared", None),
    ],
)
async def test_reformulate_query_keeps_a_chinese_question_in_chinese(
    reply: str, expected: str | None
) -> None:
    question = "學位考試要準備哪些文件？"
    query = await reformulate_query(FakeChatModel(reply=reply), question, [question])

    assert query == expected


async def test_reformulate_query_refuses_any_query_already_tried() -> None:
    tried = [QUESTION, "brass whistle"]

    assert await reformulate_query(FakeChatModel(reply="Brass Whistle"), QUESTION, tried) is None


async def test_reformulate_query_shows_the_tried_queries_as_untrusted_data() -> None:
    model = FakeChatModel(reply="brass whistle")

    await reformulate_query(model, QUESTION, [QUESTION, "kite festival"])

    system, human = model.prompts[0]
    assert "untrusted" in system.content
    assert f"<question>\n{QUESTION}\n</question>" in human.content
    assert "- kite festival" in human.content


async def test_retry_stage_is_reported_before_the_query_is_reformulated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def stage(name: str, **detail: Any) -> None:
        events.append((name, detail))

    async def fake_reformulate(chat_model: Any, question: str, tried: list[str]) -> str | None:
        events.append(("reformulate", {"seen_stages": len(events)}))
        return None

    monkeypatch.setattr("src.rag.pipeline.reformulate_query", fake_reformulate)
    project = Project(name="p", confidence_threshold=0.35)
    trace = RetrievalTrace(original_query=QUESTION, evidence_check="reranker")

    chunks, confidence = await _retry_rounds(
        RagRuntime(search=None, embeddings=None, chat_model=None),  # type: ignore[arg-type]
        project,
        None,  # type: ignore[arg-type]
        trace,
        stage,
        rewritten=QUESTION,
        pool={},
        chunks=[],
        confidence=0.1,
        max_rounds=2,
    )

    assert [name for name, _ in events] == ["retry", "reformulate"]
    assert events[0][1] == {"round": 2, "confidence": 0.1, "threshold": 0.35}
    assert (chunks, confidence) == ([], 0.1)
    assert "reformulate" in trace.timings_ms
    assert "retry" not in trace.timings_ms  # no round ran


async def test_retry_rounds_rerank_only_new_and_eligible_passages(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Question scores are reused; only passages above the floor meet the new query."""
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true", MAX_RETRIEVAL_ROUNDS="3")
    model = ReformulatingChatModel(["kite festival", "brass whistle"])
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")
    # The kite passage stays above the question floor (0.175) but below the threshold.
    scenario.score = lambda query, content: 0.9 if "whistle" in content else 0.2

    events = await _ask(authed_client, key)

    assert scenario.rerank_calls == [
        (QUESTION, [WEAK]),  # round 1
        ("kite festival", [WEAK]),  # round 2: nothing new, the kite passage is eligible
        (QUESTION, [STRONG]),  # round 3: only the new passage against the question
        ("brass whistle", [STRONG, WEAK]),  # and both eligible passages against the query
    ]
    trace = events["trace"][0]
    assert [entry["new_candidates"] for entry in trace["rounds"]] == [1, 0, 1]
    assert [entry["confidence"] for entry in trace["rounds"]] == pytest.approx([0.2, 0.2, 0.9])
    # The trace still ranks the whole pool by its score against the question.
    assert [hit["chunk_id"] for hit in trace["reranked_hits"]] == [
        scenario.ids["strong"][0],
        scenario.ids["weak"][0],
    ]
    assert [hit["rerank_score"] for hit in trace["reranked_hits"]] == pytest.approx([0.9, 0.2])
    assert _stages(events)[-1] == "compose"


def _cited(events: dict[str, list[dict]]) -> list[str]:
    return [item["chunk_id"] for item in events["citations"][0]["items"]]


@pytest.mark.parametrize("min_score", ["0", "0.3"])
async def test_min_score_drops_weak_passages_in_the_first_round(
    authed_client: AsyncClient,
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    min_score: str,
) -> None:
    _settings(monkeypatch, RERANK_MIN_SCORE=min_score)
    model = ReformulatingChatModel(["unused"])
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.backend.lexical_for = lambda query: [scenario.hit("weak"), scenario.hit("strong", 2)]

    events = await _ask(authed_client, key)

    assert _stages(events)[-1] == "compose"
    prompt = "\n".join(str(message.content) for message in model.prompts[-1])
    assert STRONG in prompt
    assert scenario.ids["strong"][0] in _cited(events)
    kept = min_score == "0"
    assert (WEAK in prompt) is kept
    assert (scenario.ids["weak"][0] in _cited(events)) is kept


@pytest.mark.parametrize("min_score", ["0", "0.3"])
async def test_min_score_drops_weak_passages_in_a_retry_round(
    authed_client: AsyncClient,
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    min_score: str,
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true", RERANK_MIN_SCORE=min_score)
    model = ReformulatingChatModel(["brass whistle"])
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")

    events = await _ask(authed_client, key)

    # Round 1 found only the kite passage; round 2 pooled the whistle passage with it.
    assert [entry["pool"] for entry in events["trace"][0]["rounds"]] == [1, 2]
    assert _stages(events)[-1] == "compose"
    prompt = "\n".join(str(message.content) for message in model.prompts[-1])
    assert STRONG in prompt
    assert scenario.ids["strong"][0] in _cited(events)
    kept = min_score == "0"
    assert (WEAK in prompt) is kept
    assert (scenario.ids["weak"][0] in _cited(events)) is kept


async def _stored_reply(authed_client: AsyncClient, events: dict[str, list[dict]]) -> dict:
    conversation_id = events["conversation"][0]["conversation_id"]
    detail = await authed_client.get(f"/v1/conversations/{conversation_id}")
    return next(item for item in detail.json()["messages"] if item["role"] == "assistant")


async def test_refusal_after_retries_records_the_reformulation_tokens(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true", MAX_RETRIEVAL_ROUNDS="3")
    model = ReformulatingChatModel(["kite festival", "lantern bay"], invoke_usage=(40, 5))
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("never-matches")

    events = await _ask(authed_client, key)

    assert _stages(events)[-1] == "abstain"
    assert model.invocations == 2
    reply = await _stored_reply(authed_client, events)
    assert reply["refused"] is True
    # The refusal text is a template, but two reformulation calls were made and billed.
    assert (reply["prompt_tokens"], reply["completion_tokens"]) == (80, 10)
    assert reply["chat_model"] is None


async def test_answer_tokens_include_the_reformulation_calls(
    authed_client: AsyncClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, ADAPTIVE_RETRIEVAL_ENABLED="true")
    model = ReformulatingChatModel(["brass whistle"], invoke_usage=(40, 5))
    model.usage = (120, 30)  # the streamed answer
    _use_model(monkeypatch, model)
    _, key = await _seed(authed_client, scenario)
    scenario.finds_strong_passage_when("whistle")

    events = await _ask(authed_client, key)

    assert _stages(events)[-1] == "compose"
    reply = await _stored_reply(authed_client, events)
    assert (reply["prompt_tokens"], reply["completion_tokens"]) == (160, 35)
