import sys
import types

import pytest

from src.rag import rerank as rerank_module
from src.rag.types import RetrievalTrace, RetrievedChunk


class FakeEncoder:
    def __init__(self, scores: list[float]) -> None:
        self.scores = scores

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        return self.scores[: len(pairs)]


def chunk(chunk_id: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        document_id="doc",
        document_title="Doc",
        document_url=None,
        content=f"content of {chunk_id}",
        score=0.1,
    )


async def run(monkeypatch: pytest.MonkeyPatch, scores: list[float]) -> list[RetrievedChunk]:
    monkeypatch.setattr(rerank_module, "_ENCODER_CACHE", {"model": FakeEncoder(scores)})
    chunks = [chunk(f"c{index}") for index in range(len(scores))]
    trace = RetrievalTrace(original_query="question")
    return await rerank_module.rerank("question", chunks, trace, model_name="model")


async def test_probabilities_from_the_encoder_are_kept_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ranked = await run(monkeypatch, [0.0, 0.7767, 0.02])

    assert [item.chunk_id for item in ranked] == ["c1", "c2", "c0"]
    assert [item.rerank_score for item in ranked] == [0.7767, 0.02, 0.0]


async def test_irrelevant_passages_score_below_a_default_confidence_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ranked = await run(monkeypatch, [0.01, 0.03])

    assert max(item.score for item in ranked) < 0.35


async def test_raw_logits_are_converted_to_probabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ranked = await run(monkeypatch, [-6.0, 4.0, 0.0])

    assert [item.chunk_id for item in ranked] == ["c1", "c2", "c0"]
    assert ranked[0].rerank_score == pytest.approx(0.982, abs=1e-3)
    assert ranked[1].rerank_score == pytest.approx(0.5)
    assert ranked[2].rerank_score == pytest.approx(0.0025, abs=1e-4)


async def test_the_encoder_reads_each_passage_under_its_page_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[tuple[str, str]]] = []

    class Recording(FakeEncoder):
        def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
            seen.append(pairs)
            return super().predict(pairs)

    monkeypatch.setattr(rerank_module, "_ENCODER_CACHE", {"model": Recording([0.5])})
    await rerank_module.rerank(
        "question", [chunk("c0")], RetrievalTrace(original_query="question"), model_name="model"
    )

    assert seen == [[("question", "Doc\ncontent of c0")]]


def scored(chunk_id: str, rerank_score: float | None) -> RetrievedChunk:
    item = chunk(chunk_id)
    item.rerank_score = rerank_score
    return item


def test_weak_passages_are_dropped_after_the_best_one() -> None:
    chunks = [scored("a", 0.95), scored("b", 0.14), scored("c", 0.01), scored("d", 0.0)]

    kept = rerank_module.drop_weak_passages(chunks, 0.1)

    assert [c.chunk_id for c in kept] == ["a", "b"]


def test_the_best_passage_is_kept_even_below_the_cutoff() -> None:
    chunks = [scored("a", 0.02), scored("b", 0.01)]

    kept = rerank_module.drop_weak_passages(chunks, 0.1)

    assert [c.chunk_id for c in kept] == ["a"]


def test_a_zero_cutoff_keeps_every_passage() -> None:
    chunks = [scored("a", 0.9), scored("b", 0.0)]

    assert rerank_module.drop_weak_passages(chunks, 0.0) == chunks


def test_passages_without_rerank_scores_are_left_alone() -> None:
    chunks = [scored("a", None), scored("b", None), scored("c", None)]

    assert rerank_module.drop_weak_passages(chunks, 0.5) == chunks


@pytest.mark.parametrize(("platform", "expected"), [("darwin", "TRUE"), ("linux", None)])
def test_importing_the_encoder_allows_a_second_openmp_runtime_on_macos(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: str | None
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv("KMP_DUPLICATE_LIB_OK", raising=False)
    fake = types.ModuleType("sentence_transformers")
    fake.CrossEncoder = FakeEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake)

    assert rerank_module._import_cross_encoder() is FakeEncoder
    assert rerank_module.os.environ.get("KMP_DUPLICATE_LIB_OK") == expected


def test_importing_the_encoder_keeps_an_explicit_openmp_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("KMP_DUPLICATE_LIB_OK", "FALSE")
    fake = types.ModuleType("sentence_transformers")
    fake.CrossEncoder = FakeEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake)

    rerank_module._import_cross_encoder()

    assert rerank_module.os.environ["KMP_DUPLICATE_LIB_OK"] == "FALSE"


def _fake_torch(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    torch = types.ModuleType("torch")
    torch.mps = types.SimpleNamespace(  # type: ignore[attr-defined]
        empty_cache=lambda: calls.append("emptied")
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    return calls


class LoadedEncoder:
    # Only these arguments: a dtype here would convert the weights on the CPU, where torch's
    # OpenMP threads crash next to faiss on macOS.
    def __init__(self, model_name: str, *, max_length: int, device: str) -> None:
        self.model_name = model_name
        self.max_length = max_length
        self.device = types.SimpleNamespace(type=device)
        self.model = types.SimpleNamespace(halved=False)
        self.model.half = lambda: setattr(self.model, "halved", True)


@pytest.mark.parametrize(
    ("device", "halved", "calls"),
    [("mps", True, ["emptied"]), ("cuda", True, []), ("cpu", False, [])],
)
def test_the_encoder_is_capped_and_halved_only_on_a_gpu(
    monkeypatch: pytest.MonkeyPatch, device: str, halved: bool, calls: list[str]
) -> None:
    def factory(model_name: str, *, max_length: int) -> LoadedEncoder:
        return LoadedEncoder(model_name, max_length=max_length, device=device)

    emptied = _fake_torch(monkeypatch)
    monkeypatch.setattr(rerank_module, "_ENCODER_CACHE", {})
    monkeypatch.setattr(rerank_module, "_import_cross_encoder", lambda: factory)

    encoder = rerank_module._load_encoder("model")

    assert encoder.max_length == rerank_module.RERANK_MAX_TOKENS
    assert encoder.model.halved is halved
    assert emptied == calls


@pytest.mark.parametrize(("device", "calls"), [("mps", ["emptied"]), ("cuda", []), ("cpu", [])])
async def test_working_memory_is_returned_after_reranking_on_a_mac(
    monkeypatch: pytest.MonkeyPatch, device: str, calls: list[str]
) -> None:
    class Encoder:
        def __init__(self) -> None:
            self.device = types.SimpleNamespace(type=device)

        def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
            return [0.5] * len(pairs)

    emptied = _fake_torch(monkeypatch)
    monkeypatch.setattr(rerank_module, "_load_encoder", lambda name: Encoder())
    ranked = await rerank_module.rerank(
        "q", [scored("a", None)], RetrievalTrace(original_query="q"), model_name="m"
    )
    assert ranked[0].rerank_score == 0.5
    assert emptied == calls


async def test_warm_up_loads_the_local_encoder_and_scores_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.config import get_settings

    monkeypatch.setenv("RERANK_ENABLED", "true")
    monkeypatch.setenv("RERANK_PROVIDER", "local")
    get_settings.cache_clear()
    seen: list[list[tuple[str, str]]] = []

    class WarmEncoder:
        def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
            seen.append(pairs)
            return [0.0]

    monkeypatch.setattr(rerank_module, "_load_encoder", lambda name: WarmEncoder())

    await rerank_module.warm_up()

    assert len(seen) == 1


@pytest.mark.parametrize(("enabled", "provider"), [("false", "local"), ("true", "cohere")])
async def test_warm_up_skips_a_disabled_or_hosted_reranker(
    monkeypatch: pytest.MonkeyPatch, enabled: str, provider: str
) -> None:
    from src.config import get_settings

    monkeypatch.setenv("RERANK_ENABLED", enabled)
    monkeypatch.setenv("RERANK_PROVIDER", provider)
    get_settings.cache_clear()

    def fail(name: str) -> None:
        raise AssertionError("should not load")

    monkeypatch.setattr(rerank_module, "_load_encoder", fail)

    await rerank_module.warm_up()
