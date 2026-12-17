from typing import Any

from langchain_core.messages import AIMessageChunk

from src.rag.follow_ups import parse_follow_ups, suggest_follow_ups


def test_strips_numbering_bullets_and_quotes() -> None:
    text = '1. 「研究所怎麼申請？」\n- "What scholarships are there?"\n'
    assert parse_follow_ups(text, "系辦在哪？") == [
        "研究所怎麼申請？",
        "What scholarships are there?",
    ]


def test_keeps_two_and_drops_blank_long_and_repeated_lines() -> None:
    text = "\n".join(
        [
            "",
            "系辦在哪裡？",  # the question just asked
            "x" * 61,
            "系辦電話是多少？",
            "系辦電話是多少？",
            "系辦週末有開嗎？",
            "系主任是誰？",
        ]
    )
    assert parse_follow_ups(text, "系辦在哪裡？") == ["系辦電話是多少？", "系辦週末有開嗎？"]


def test_none_when_the_model_declines() -> None:
    assert parse_follow_ups("NONE", "q") == []


class _Model:
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.prompts: list[Any] = []

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        self.prompts.append(messages)
        if isinstance(self.reply, Exception):
            raise self.reply
        return AIMessageChunk(content=self.reply)


async def test_writes_from_the_passages_in_the_answer_language() -> None:
    model = _Model("系辦電話是多少？\n系辦週末有開嗎？")
    items = await suggest_follow_ups(
        model,  # type: ignore[arg-type]
        question="系辦在哪裡？",
        answer="系辦在工程五館 A 棟 1 樓。",
        passages=["系辦位於工程五館。電話 03-422-7151。"],
        locale="zh-TW",
    )

    assert items == ["系辦電話是多少？", "系辦週末有開嗎？"]
    prompt = str(model.prompts[0][-1].content)
    assert "工程五館。電話" in prompt
    assert "zh-TW" in prompt


async def test_a_model_failure_yields_nothing() -> None:
    model = _Model(RuntimeError("provider down"))
    items = await suggest_follow_ups(
        model,  # type: ignore[arg-type]
        question="q",
        answer="a",
        passages=["p"],
        locale="en",
    )
    assert items == []


def test_only_questions_count_and_echoed_prompt_tags_are_dropped() -> None:
    # llama3 has answered with the prompt's own tags instead of questions.
    text = "<locale>zh-TW</locale>\n<question>\nHere are two questions:\n系辦電話是多少？\n"
    assert parse_follow_ups(text, "系辦在哪裡？") == ["系辦電話是多少？"]
