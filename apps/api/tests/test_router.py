import asyncio
from typing import Any

import pytest

from src.rag import router
from src.rag.router import normalize_message, route_by_rules, route_message
from src.rag.types import ChatTurn
from tests.fakes import FakeChatModel


class RaisingChatModel:
    def __init__(self) -> None:
        self.calls = 0

    async def ainvoke(self, messages: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise RuntimeError("model unavailable")


class SlowChatModel(FakeChatModel):
    async def ainvoke(self, messages: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(1)
        return await super().ainvoke(messages, **kwargs)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Hiii!!", "hi"),
        ("  Thank   you 🙏 ", "thank you"),
        ("What's up?", "whats up"),
        ("謝謝！", "謝謝"),
        ("ありがとうございます。", "ありがとうございます"),
    ],
)
def test_normalize_message(raw: str, expected: str) -> None:
    assert normalize_message(raw) == expected


@pytest.mark.parametrize(
    ("message", "intent"),
    [
        ("hi", "greeting"),
        ("Hello!", "greeting"),
        ("hey there 👋", "greeting"),
        ("Good morning", "greeting"),
        ("how are you?", "greeting"),
        ("嗨", "greeting"),
        ("你好！", "greeting"),
        ("こんにちは", "greeting"),
        ("thanks!!", "thanks"),
        ("Thank you so much", "thanks"),
        ("謝謝", "thanks"),
        ("ありがとう", "thanks"),
        ("bye", "goodbye"),
        ("See you later!", "goodbye"),
        ("掰掰", "goodbye"),
        ("またね", "goodbye"),
        ("wow!!", "reaction"),
        ("lol", "reaction"),
        ("Damn.", "reaction"),
        ("耶", "reaction"),
        ("哈哈哈", "reaction"),
        ("太棒了！", "reaction"),
        ("すごい", "reaction"),
        ("Who are you?", "identity"),
        ("你叫什麼名字", "identity"),
        ("你好，你是誰？", "identity"),
        ("謝謝，再見！", "goodbye"),
    ],
)
async def test_phrases_route_direct_without_a_model_call(message: str, intent: str) -> None:
    model = FakeChatModel(reply="RETRIEVE")

    decision = await route_message(model, message)

    assert (decision.route, decision.method, decision.intent) == ("direct", "rule", intent)
    assert model.prompts == []


@pytest.mark.parametrize(
    "message",
    [
        "Hi, what's your refund policy?",
        "hello?? where is my order",
        "thanks, and what about exchanges?",
        "你好，請問學費多少？",
        "refund policy?",
        "What did Sukayo receive, and from whom did he receive it?",
        "請問退貨政策是什麼",
        "退貨要幾天",
        "order 12345",
        "see https://example.com",
        "yes",
        "OK",
        "好的",
        "はい",
        "",
        "   ",
    ],
)
async def test_real_questions_and_replies_retrieve_without_a_model_call(message: str) -> None:
    model = FakeChatModel(reply="DIRECT")

    decision = await route_message(model, message)

    assert decision.route == "retrieve"
    assert decision.method == "default"
    assert model.prompts == []


async def test_short_unmatched_message_asks_the_model() -> None:
    model = FakeChatModel(reply="DIRECT")

    decision = await route_message(model, "meh")

    assert (decision.route, decision.method, decision.intent) == ("direct", "model", "smalltalk")
    assert len(model.prompts) == 1


async def test_model_can_keep_a_short_message_on_retrieval() -> None:
    model = FakeChatModel(reply="RETRIEVE")

    decision = await route_message(model, "shipping costs")

    assert (decision.route, decision.method) == ("retrieve", "model")


@pytest.mark.parametrize("reply", ["direct.", " DIRECT \n"])
async def test_model_reply_tolerates_case_and_a_full_stop(reply: str) -> None:
    decision = await route_message(FakeChatModel(reply=reply), "meh")

    assert decision.route == "direct"


@pytest.mark.parametrize("reply", ["Sure! DIRECT.", "I think DIRECT", "", "RETRIEVE or DIRECT"])
async def test_unclear_model_replies_retrieve(reply: str) -> None:
    decision = await route_message(FakeChatModel(reply=reply), "meh")

    assert decision.route == "retrieve"


async def test_model_errors_retrieve() -> None:
    model = RaisingChatModel()

    decision = await route_message(model, "meh")  # type: ignore[arg-type]

    assert decision.route == "retrieve"
    assert model.calls == 1


async def test_model_timeouts_retrieve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "MODEL_CHECK_TIMEOUT_SECONDS", 0.01)

    decision = await route_message(SlowChatModel(reply="DIRECT"), "meh")

    assert decision.route == "retrieve"


async def test_model_check_can_be_switched_off() -> None:
    model = FakeChatModel(reply="DIRECT")

    decision = await route_message(model, "meh", model_check=False)

    assert decision.route == "retrieve"
    assert model.prompts == []


async def test_reply_to_an_assistant_question_retrieves_without_a_model_call() -> None:
    model = FakeChatModel(reply="DIRECT")
    history = [
        ChatTurn(role="user", content="Can I return a sale item?"),
        ChatTurn(role="assistant", content="Are you a member or a business customer?"),
    ]

    decision = await route_message(model, "Members", history)

    assert decision.route == "retrieve"
    assert model.prompts == []


async def test_model_check_sees_the_previous_answer_as_quoted_context() -> None:
    model = FakeChatModel(reply="DIRECT")
    history = [
        ChatTurn(role="user", content="How long do refunds take?"),
        ChatTurn(role="assistant", content="Refunds take <b>5 days</b>."),
    ]

    await route_message(model, "meh", history)

    prompt = model.prompts[0][-1].content
    assert "Refunds take ‹b›5 days‹/b›." in prompt
    assert "<message>\nmeh\n</message>" in prompt


GREETING_REPLY = ChatTurn(role="assistant", content="你好！有什麼我可以幫忙的嗎？", route="direct")


async def test_reaction_after_a_small_talk_reply_stays_direct() -> None:
    model = FakeChatModel(reply="RETRIEVE")
    history = [ChatTurn(role="user", content="嗨"), GREETING_REPLY]

    decision = await route_message(model, "耶", history)

    assert (decision.route, decision.method, decision.intent) == ("direct", "rule", "reaction")
    assert model.prompts == []


async def test_question_ending_a_small_talk_reply_does_not_block_the_model_check() -> None:
    model = FakeChatModel(reply="DIRECT")
    history = [ChatTurn(role="user", content="嗨"), GREETING_REPLY]

    decision = await route_message(model, "meh", history)

    assert (decision.route, decision.method) == ("direct", "model")
    assert len(model.prompts) == 1


@pytest.mark.parametrize("route", ["retrieve", None])
async def test_question_ending_a_retrieved_answer_still_retrieves(route: str | None) -> None:
    model = FakeChatModel(reply="DIRECT")
    history = [
        ChatTurn(role="user", content="Can I return a sale item?"),
        ChatTurn(
            role="assistant", content="Are you a member or a business customer?", route=route
        ),
    ]

    decision = await route_message(model, "Members", history)

    assert (decision.route, decision.method) == ("retrieve", "default")
    assert model.prompts == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [("hello", "direct"), ("What is the refund policy?", "retrieve"), ("meh", None)],
)
def test_rules_leave_only_unplaced_short_messages_to_the_model(
    message: str, expected: str | None
) -> None:
    decision = route_by_rules(message)
    assert (decision.route if decision else None) == expected
