"""Both clients against a stand-in for the API."""

import asyncio
import contextlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import embaid
from embaid import _client
from embaid._events import Decoder

ANSWER = (
    'event: conversation\ndata: {"conversation_id": "c1", "message_id": "m1"}\n\n'
    'event: status\ndata: {"stage": "searching", "round": 1}\n\n'
    'event: token\ndata: {"text": "三十天內\u2028"}\n\n'
    'event: token\ndata: {"text": "可退貨 [1]。"}\n\n'
    'event: citations\ndata: {"items": [{"title": "退貨政策"}]}\n\n'
    'event: trace\ndata: {"refusal_reason": null}\n\n'
    'event: follow_ups\ndata: {"items": ["運費呢？"]}\n\n'
    'event: brand_new\ndata: {"x": 1}\n\n'
)
DONE = 'event: done\ndata: {"answered": true, "confidence": 0.8, "flagged": false}\n\n'


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """Record the waits between attempts instead of waiting."""
    found = []

    async def pause(seconds):
        found.append(seconds)

    monkeypatch.setattr(_client.time, "sleep", found.append)
    monkeypatch.setattr(_client.asyncio, "sleep", pause)
    return found


class Api:
    """Answers with each reply in turn, then keeps giving the last one."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        # A response is read once, so every request gets its own.
        return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)


@pytest.fixture(params=["sync", "async"])
def call(request):
    """Run the same call with either client."""

    def run(api, use, key="sk_test", **options):
        if request.param == "sync":
            with embaid.EmbAId(key, "p1", transport=httpx.MockTransport(api), **options) as client:
                return use(client)

        async def main():
            transport = httpx.MockTransport(api)
            async with embaid.AsyncEmbAId(key, "p1", transport=transport, **options) as client:
                return await use(client)

        return asyncio.run(main())

    return run


def sse(text):
    return httpx.Response(200, content=text.encode())


def test_ask_collects_the_answer(call):
    api = Api(sse(ANSWER + DONE))
    result = call(
        api,
        lambda c: c.ask("退貨？", conversation_id="c0", locale="zh-TW", tags=("fees",)),
        "pub_x",
    )

    assert result.answer == "三十天內\u2028可退貨 [1]。"
    assert (result.conversation_id, result.message_id) == ("c1", "m1")
    assert (result.answered, result.flagged, result.confidence) == (True, False, 0.8)
    assert result.citations == [{"title": "退貨政策"}]
    assert result.follow_ups == ["運費呢？"]
    [request] = api.requests
    assert (request.method, request.url.path) == ("POST", "/v1/chat")
    assert request.headers["x-api-key"] == "pub_x"
    assert json.loads(request.content) == {
        "message": "退貨？",
        "conversation_id": "c0",
        "locale": "zh-TW",
        "tags": ["fees"],
    }


def test_an_answer_that_could_not_be_finished_is_an_error(call):
    failed = 'event: error\ndata: {"code": "model_failed", "message": "no model"}\n\n'
    with pytest.raises(embaid.StreamError, match="no model") as caught:
        call(Api(sse(ANSWER + failed)), lambda c: c.ask("q"))
    assert caught.value.code == "model_failed"

    with pytest.raises(embaid.StreamError) as caught:
        call(Api(sse(ANSWER)), lambda c: c.ask("q"))
    assert caught.value.code == "incomplete"


def test_events_do_not_depend_on_how_the_bytes_arrive():
    text = "\ufeff: hello\n\n" + ANSWER.replace("\n", "\r\n") + DONE.rstrip("\n")
    data = text.lstrip("\ufeff").encode()
    whole = [*Decoder().feed(data, final=True)]
    assert [type(e).__name__ for e in whole] == [
        "Conversation", "Status", "Token", "Token", "Citations", "Trace", "FollowUps", "Unknown",
        "Done",
    ]  # fmt: skip
    assert whole[1] == embaid.Status("searching", {"stage": "searching", "round": 1})
    assert whole[7] == embaid.Unknown("brand_new", {"x": 1})
    for size in (1, 2, 3, 7, 64):
        decoder = Decoder()
        events = []
        for start in range(0, len(data), size):
            events += decoder.feed(data[start : start + size])
        assert events + [*decoder.feed(b"", final=True)] == whole


def test_leaving_a_stream_early_closes_the_connection():
    class Body(httpx.SyncByteStream, httpx.AsyncByteStream):
        closed = 0

        def __iter__(self):
            yield ANSWER.encode()

        async def __aiter__(self):
            yield ANSWER.encode()

        def close(self):
            self.closed += 1

        async def aclose(self):
            self.closed += 1

    body = Body()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=body))
    with embaid.EmbAId("pub_x", "p1", transport=transport) as client:
        events = client.stream("q")
        assert next(events) == embaid.Conversation("c1", "m1")
        events.close()
    assert body.closed == 1

    async def main():
        async with embaid.AsyncEmbAId("pub_x", "p1", transport=transport) as client:
            async with contextlib.aclosing(client.stream("q")) as events:
                async for event in events:
                    assert event == embaid.Conversation("c1", "m1")
                    break
            assert body.closed == 2

    asyncio.run(main())


@pytest.mark.parametrize(
    ("status", "body", "code", "message"),
    [
        (404, {"detail": {"code": "not_found", "message": "gone"}}, "not_found", "gone"),
        (409, {"detail": {"code": "answered", "message": "no need"}}, "answered", "no need"),
        (
            422,
            {"detail": [{"loc": ["body", "title"], "msg": "too long"}]},
            "invalid_request",
            "body.title: too long",
        ),
        (405, {"detail": "Method Not Allowed"}, "error", "Method Not Allowed"),
        (400, None, "error", "request failed with status 400"),
    ],
)  # fmt: skip
def test_an_error_keeps_the_code_of_the_api(call, status, body, code, message):
    reply = httpx.Response(status, json=body) if body else httpx.Response(status, text="<html>")
    api = Api(reply)
    with pytest.raises(embaid.ApiError) as caught:
        call(api, lambda c: c.documents.get("d1"))
    error = caught.value
    assert (error.status, error.code, str(error)) == (status, code, message)
    assert len(api.requests) == 1


def test_a_rate_limit_is_waited_out_as_long_as_the_api_says(call, waits):
    limited = httpx.Response(429, headers={"Retry-After": "3"}, json={"detail": {"code": "slow"}})
    api = Api(limited, sse(ANSWER + DONE))
    assert call(api, lambda c: c.ask("q")).answered
    assert waits == [3.0]

    waits.clear()
    with pytest.raises(embaid.RateLimitError) as caught:
        call(Api(limited), lambda c: c.ask("q"), max_retries=1)
    assert (caught.value.retry_after, waits) == (3.0, [3.0])


def test_a_long_rate_limit_is_reported_at_once(call, waits):
    api = Api(httpx.Response(429, headers={"Retry-After": "3600"}, json={}))
    with pytest.raises(embaid.RateLimitError) as caught:
        call(api, lambda c: c.ask("q"))
    assert (caught.value.retry_after, waits, len(api.requests)) == (3600.0, [], 1)


@pytest.mark.parametrize(
    ("problem", "read_attempts", "write_attempts"),
    [
        (httpx.Response(503, json={}), 3, 1),
        (httpx.Response(500, json={}), 3, 1),
        (httpx.ReadTimeout("slow"), 3, 1),
        (httpx.ConnectError("refused"), 3, 3),
    ],
)
def test_only_what_is_safe_to_repeat_is_sent_again(call, problem, read_attempts, write_attempts):
    for use, attempts in (
        (lambda c: c.documents.list(), read_attempts),
        (lambda c: c.tags.create("fees"), write_attempts),
    ):
        api = Api(problem)
        with pytest.raises((embaid.ApiError, embaid.ConnectionFailedError)):
            call(api, use)
        assert len(api.requests) == attempts


def test_a_connection_lost_while_answering_is_reported():
    def broken():
        yield ANSWER.encode()
        raise httpx.ReadError("reset")

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=broken()))
    with embaid.EmbAId("pub_x", "p1", transport=transport) as client:
        with pytest.raises(embaid.ConnectionFailedError, match="reset"):
            client.ask("q")


@pytest.mark.parametrize("key", ["pub_x", "sbx_x"])
def test_managing_needs_a_secret_key(call, key):
    api = Api(httpx.Response(200, json=[]))
    with pytest.raises(embaid.KeyPermissionError):
        call(api, lambda c: c.documents.list(), key)
    with pytest.raises(embaid.KeyPermissionError):
        call(api, lambda c: c.trace("m1"), key)
    assert api.requests == []
    call(api, lambda c: c.feedback("m1", "down", reason="outdated"), key)
    assert json.loads(api.requests[0].content) == {"value": "down", "reason": "outdated"}


def test_a_key_of_no_known_kind_is_refused():
    with pytest.raises(embaid.EmbAIdError):
        embaid.EmbAId("abc", "p1")


def test_an_update_sends_only_what_was_given(call):
    api = Api(httpx.Response(200, json={}))
    start = datetime(2027, 1, 1, tzinfo=timezone(timedelta(hours=8)))
    call(api, lambda c: c.documents.update("d1", valid_from=start, valid_until=None))
    call(api, lambda c: c.documents.update("d1", enabled=False))
    assert [json.loads(r.content) for r in api.requests] == [
        {"valid_from": "2027-01-01T00:00:00+08:00", "valid_until": None},
        {"enabled": False},
    ]


def test_an_id_stays_one_segment_of_the_path(call):
    api = Api(httpx.Response(200, json={"conversations": 0}))
    call(api, lambda c: c.project.delete_visitor("a/b?c"))
    assert api.requests[0].url.raw_path == b"/v1/projects/p1/visitors/a%2Fb%3Fc"
    for bad in ("", ".."):
        with pytest.raises(ValueError):
            call(api, lambda c, bad=bad: c.documents.delete(bad))
    assert len(api.requests) == 1


def test_upload_sends_the_file(call, tmp_path):
    path = tmp_path / "規則.txt"
    path.write_text("Fees", encoding="utf-8")
    api = Api(httpx.Response(201, json={"document_id": "d1", "status": "queued"}))

    assert call(api, lambda c: c.documents.upload(path, title="Rules"))["document_id"] == "d1"
    with path.open("rb") as file:
        call(api, lambda c: c.documents.upload(file, filename="rules.txt"))

    first, second = (r.content for r in api.requests)
    assert "規則.txt".encode() in first and b"Fees" in first and b"Rules" in first
    assert b'filename="rules.txt"' in second and b"Fees" in second


def test_a_reply_without_content_is_none(call):
    assert call(Api(httpx.Response(204)), lambda c: c.tags.delete("t1")) is None
