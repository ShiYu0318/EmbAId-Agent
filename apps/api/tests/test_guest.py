import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessageChunk
from sqlalchemy import func, select

from src.api.routers import guest
from src.config import get_settings
from src.db.models import Conversation, Message
from src.db.session import session_scope
from src.guest.index import GuestIndex, chunk_text, make_passages, rank, tokenize
from src.guest.tokens import issue_device_token, verify_device_token
from src.providers.registry import ProviderNotConfiguredError

SITE = "https://csie.example.edu"
PAGE = {
    "message": "系辦電話是多少？",
    "page_url": f"{SITE}/contact?ref=nav#top",
    "page_title": "聯絡我們",
    "page_text": "系辦公室位於工程五館 A202。電話 03-4227151 分機 35201。",
}


class FakeModel:
    def __init__(
        self,
        reply: str = "電話是 03-4227151 分機 35201。",
        fail: bool = False,
        error: BaseException | None = None,
        delay: float = 0,
    ) -> None:
        self.reply = reply
        self.error = error or (RuntimeError("provider said: 系辦電話是多少？") if fail else None)
        self.delay = delay
        self.prompts: list[Any] = []

    async def astream(self, messages: Any) -> AsyncIterator[AIMessageChunk]:
        self.prompts.append(messages)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        for piece in (self.reply[:4], self.reply[4:]):
            if piece:
                yield AIMessageChunk(content=piece)


@pytest.fixture(autouse=True)
def fresh_guest_state() -> Iterator[None]:
    guest._index = None
    for limiter in (guest.per_device, guest.per_ip, guest.new_devices):
        limiter.reset()
    yield
    guest._index = None


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> FakeModel:
    fake = FakeModel()
    monkeypatch.setattr("src.api.routers.guest.build_chat_model", lambda *a, **k: fake)
    return fake


def frames(body: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


async def device(client: AsyncClient) -> dict[str, str]:
    response = await client.post("/v1/guest/device")
    assert response.status_code == 200
    return {"X-Guest-Token": response.json()["token"]}


# --- tokens -------------------------------------------------------------------------


def test_device_tokens_are_signed_by_the_server() -> None:
    token = issue_device_token("secret-a")
    assert verify_device_token(token, "secret-a")
    assert verify_device_token(token, "secret-b") is None
    assert verify_device_token(token[:-1] + ("0" if token[-1] != "0" else "1"), "secret-a") is None
    assert verify_device_token("gst_.", "secret-a") is None
    assert verify_device_token(None, "secret-a") is None


# --- index --------------------------------------------------------------------------


def test_tokenize_handles_chinese_and_latin_text() -> None:
    assert tokenize("Room A202 系辦") == ["room", "a202", "系辦"]
    assert tokenize("電話") == ["電話"]
    assert tokenize("招") == ["招"]


def test_chunks_overlap_and_cover_long_pages() -> None:
    text = "。".join(f"第{i}句內容說明" for i in range(300))
    chunks = chunk_text(text)
    assert len(chunks) > 3
    assert all(len(c) <= 700 for c in chunks)
    assert chunks[-1].endswith(text[-6:])


def test_rank_prefers_passages_that_share_the_question_terms() -> None:
    passages = make_passages("u1", "招生", "碩士班甄試報名日期為十月一日。") + make_passages(
        "u2", "交通", "搭乘公車到中央大學站。"
    )
    best = rank(passages, "甄試什麼時候報名", 2)
    assert [p.url for p, _ in best] == ["u1"]
    assert rank(passages, "", 2) == []


def test_index_is_private_capped_and_forgets_idle_sites() -> None:
    now = [0.0]
    index = GuestIndex(idle_seconds=3600, clock=lambda: now[0])
    pages = [(f"{SITE}/p{i}", f"頁 {i}", f"第 {i} 頁的獨特內容 token{i}") for i in range(25)]
    assert index.add_pages("dev-a", SITE, pages) == 20

    assert index.search("dev-a", SITE, "token3")
    assert index.search("dev-b", SITE, "token3") == []

    now[0] = 3599
    assert index.search("dev-a", SITE, "token3")  # a search counts as use
    now[0] = 3599 + 3601
    assert index.search("dev-a", SITE, "token3") == []
    assert len(index) == 0


# --- endpoints ----------------------------------------------------------------------


async def test_guest_chat_answers_from_the_page_and_the_crawled_site(
    client: AsyncClient, model: FakeModel
) -> None:
    headers = await device(client)
    stored = await client.put(
        "/v1/guest/pages",
        headers=headers,
        json={
            "site": SITE,
            "pages": [
                {
                    "url": f"{SITE}/about",
                    "title": "系所簡介",
                    "text": "系辦電話也可以寫信到 office@example.edu。",
                },
                {"url": "https://evil.example/x", "title": "x", "text": "系辦電話是 000"},
            ],
        },
    )
    assert stored.json() == {"pages": 1}

    response = await client.post("/v1/guest/chat", headers=headers, json=PAGE)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    events = frames(response.text)
    names = [name for name, _ in events]
    assert names[0] == "status" and names[-2:] == ["citations", "done"]
    assert "".join(data["text"] for name, data in events if name == "token") == model.reply

    citations = dict(events)["citations"]["items"]
    assert [c["url"] for c in citations] == [PAGE["page_url"], f"{SITE}/about"]
    assert dict(events)["done"]["answered"] is True

    prompt = model.prompts[0][1].content
    assert "工程五館" in prompt and "office@example.edu" in prompt
    assert "000" not in prompt  # another site's text never reaches the model
    assert prompt.rstrip().endswith("(繁體中文).")


async def test_guest_chat_leaves_no_records(client: AsyncClient, model: FakeModel) -> None:
    headers = await device(client)
    await client.post("/v1/guest/chat", headers=headers, json=PAGE)
    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(Conversation)) == 0
        assert await session.scalar(select(func.count()).select_from(Message)) == 0


async def test_guest_endpoints_need_a_genuine_device_token(
    client: AsyncClient, model: FakeModel
) -> None:
    assert (await client.post("/v1/guest/chat", json=PAGE)).status_code == 401
    forged = {"X-Guest-Token": issue_device_token("someone-elses-secret")}
    assert (await client.post("/v1/guest/chat", headers=forged, json=PAGE)).status_code == 401
    assert (
        await client.put("/v1/guest/pages", headers=forged, json={"site": SITE, "pages": []})
    ).status_code == 401


async def test_questions_are_capped_per_device(
    client: AsyncClient, model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GUEST_QUESTIONS_PER_DEVICE_HOUR", "2")
    get_settings.cache_clear()
    headers = await device(client)
    for _ in range(2):
        assert (await client.post("/v1/guest/chat", headers=headers, json=PAGE)).status_code == 200
    limited = await client.post("/v1/guest/chat", headers=headers, json=PAGE)
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0
    # Another device on the same address still has its own allowance.
    assert (
        await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)
    ).status_code == 200


async def test_questions_are_capped_per_address(
    client: AsyncClient, model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GUEST_QUESTIONS_PER_IP_DAY", "1")
    get_settings.cache_clear()
    assert (
        await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)
    ).status_code == 200
    assert (
        await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)
    ).status_code == 429


async def test_operator_can_turn_guest_mode_off(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GUEST_ENABLED", "false")
    get_settings.cache_clear()
    response = await client.post("/v1/guest/device")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "guest_disabled"


async def test_provider_errors_stay_out_of_the_stream(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.api.routers.guest.build_chat_model", lambda *a, **k: FakeModel(fail=True)
    )
    response = await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)
    events = frames(response.text)
    assert events[-1][0] == "error"
    assert "系辦" not in response.text.split("event: error")[1]


async def test_guest_requests_are_validated_without_echoing_text(
    client: AsyncClient, model: FakeModel
) -> None:
    headers = await device(client)
    bad_url = await client.post(
        "/v1/guest/chat", headers=headers, json={**PAGE, "page_url": "javascript:alert(1)"}
    )
    assert bad_url.status_code == 422
    too_long = await client.post(
        "/v1/guest/chat", headers=headers, json={**PAGE, "message": "秘" * 2001}
    )
    assert too_long.status_code == 422
    assert "秘" not in too_long.text


async def test_a_guest_can_forget_a_site(client: AsyncClient, model: FakeModel) -> None:
    headers = await device(client)
    await client.put(
        "/v1/guest/pages",
        headers=headers,
        json={"site": SITE, "pages": [{"url": f"{SITE}/a", "text": "獨特字串 zeta"}]},
    )
    assert (
        await client.delete("/v1/guest/pages", headers=headers, params={"site": SITE})
    ).status_code == 204
    device_id = verify_device_token(headers["X-Guest-Token"], get_settings().jwt_secret)
    assert guest.guest_index().search(device_id or "", SITE, "zeta") == []


def test_the_answer_language_is_named_last() -> None:
    assert "繁體中文" in guest.answer_language("系辦電話是多少？")
    assert "same language" in guest.answer_language("Where is the office?")


SECRET = "secret material from the page"


class ProviderStatusError(Exception):
    """Stands in for an SDK error that carries an HTTP status, like openai.APIStatusError."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"{status_code} {SECRET}")
        self.status_code = status_code


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ProviderStatusError(401), "provider_auth_failed"),
        (ProviderStatusError(403), "provider_auth_failed"),
        (ProviderStatusError(429), "provider_rate_limited"),
        (ProviderStatusError(404), "model_not_found"),
        (httpx.ConnectError(SECRET), "provider_unreachable"),
        (httpx.ReadTimeout(SECRET), "model_timeout"),
        (ValueError(SECRET), "provider_error"),
    ],
)
async def test_guest_chat_names_the_model_failure_cause(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    code: str,
) -> None:
    monkeypatch.setattr(
        "src.api.routers.guest.build_chat_model", lambda *a, **k: FakeModel(error=error)
    )
    with caplog.at_level(logging.WARNING, logger="src.api.routers.guest"):
        response = await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)

    event, payload = frames(response.text)[-1]
    assert event == "error"
    assert payload["code"] == code
    assert payload["message"]
    for leaked in (SECRET, PAGE["page_text"], PAGE["message"]):
        assert leaked not in response.text.split("event: error")[1]
        assert leaked not in caplog.text
    assert f"code={code}" in caplog.text


async def test_guest_chat_reports_a_timeout(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.api.routers.guest.MODEL_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(
        "src.api.routers.guest.build_chat_model", lambda *a, **k: FakeModel(delay=1)
    )
    response = await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)

    assert frames(response.text)[-1] == (
        "error",
        {"code": "model_timeout", "message": "The model did not answer within 0.01 seconds."},
    )


async def test_guest_chat_reports_an_empty_answer(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.api.routers.guest.build_chat_model", lambda *a, **k: FakeModel(reply="")
    )
    response = await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)

    event, payload = frames(response.text)[-1]
    assert (event, payload["code"]) == ("error", "empty_answer")


async def test_guest_chat_reports_an_unconfigured_provider(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unconfigured(*_args: object, **_kwargs: object) -> None:
        raise ProviderNotConfiguredError(SECRET)

    monkeypatch.setattr("src.api.routers.guest.build_chat_model", unconfigured)
    response = await client.post("/v1/guest/chat", headers=await device(client), json=PAGE)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "provider_not_configured"
    assert SECRET not in response.text
