import pytest
from httpx import AsyncClient

from src.db.models import Document, DocumentChunk, Project
from src.db.session import session_scope
from src.rag import starters
from src.rag.types import RetrievedChunk
from tests.fakes import FakeChatModel

PAGES = {
    "研究生學位考試申請": (
        "研究生學位考試申請須於期限內繳交論文初稿、指導教授同意書與原創性比對報告。" * 4
    ),
    "健鼎獎學金申請": (
        "健鼎獎學金每學年受理申請一次，申請者需檢附成績單與推薦函，並於公告期限內送件。" * 4
    ),
    "短頁": "太短",
}


async def _project_with_pages(client: AsyncClient) -> str:
    project_id = (await client.post("/v1/projects", json={"name": "CSIE"})).json()["id"]
    async with session_scope() as session:
        for title, text in PAGES.items():
            document = Document(project_id=project_id, title=title, status="ready")
            session.add(document)
            await session.flush()
            session.add(
                DocumentChunk(
                    document_id=document.id, project_id=project_id, ordinal=0, content=text
                )
            )
    return project_id


async def _widget_config(project_id: str) -> dict:
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        return dict(project.widget_config or {})


def test_headlines_and_questions_about_the_site_are_not_suggested() -> None:
    reply = (
        '<page title="碩士班">？\n'
        "碩士班一般組招生快訊\n"
        "本站無障礙設計的主要內容區是哪一個？\n"
        "碩士班招生考試何時報名？\n"
    )

    assert starters.parse_questions(reply, cjk=True) == ["碩士班招生考試何時報名？"]


def test_replies_are_cleaned_into_questions_in_the_site_language() -> None:
    reply = (
        "1. 學位考試要準備哪些文件\n"
        "- 「獎學金怎麼申請？」\n"
        "What is the deadline?\n"
        "2) 學位考試要準備哪些文件？\n"
        "\n"
    )

    assert starters.parse_questions(reply, cjk=True) == [
        "學位考試要準備哪些文件？",
        "獎學金怎麼申請？",
    ]
    assert starters.parse_questions("1. What is the refund window", cjk=False) == [
        "What is the refund window?"
    ]


def test_stray_leading_punctuation_is_dropped() -> None:
    reply = "？什麼是「AI PC創新實驗室」的主要設備？\n?: How do I apply"

    assert starters.parse_questions(reply, cjk=True) == ["什麼是「AI PC創新實驗室」的主要設備？"]
    assert starters.parse_questions("?: How do I apply", cjk=False) == ["How do I apply?"]


async def test_a_finished_crawl_fills_an_empty_widget_and_keeps_the_drafts(
    authed_client: AsyncClient,
) -> None:
    project_id = await _project_with_pages(authed_client)
    model = FakeChatModel(reply="學位考試要準備哪些文件？\n獎學金怎麼申請？")

    stored = await starters.generate_starter_questions(project_id, chat_model=model)

    assert stored == ["學位考試要準備哪些文件？", "獎學金怎麼申請？"]
    # One call per page long enough to ask about, instructed in the site's language.
    assert len(model.prompts) == 2
    assert all("繁體中文" in str(prompt[0].content) for prompt in model.prompts)
    assert not any("短頁" in str(prompt[1].content) for prompt in model.prompts)
    config = await _widget_config(project_id)
    assert config["suggested_questions"] == stored
    assert config[starters.GENERATED_KEY]["questions"] == stored


async def test_owner_written_suggestions_are_never_replaced(authed_client: AsyncClient) -> None:
    project_id = await _project_with_pages(authed_client)
    await authed_client.put(
        f"/v1/projects/{project_id}/widget-config",
        json={"suggested_questions": ["系辦在哪裡？"]},
    )

    await starters.generate_starter_questions(
        project_id, chat_model=FakeChatModel(reply="學位考試要準備哪些文件？")
    )

    config = await _widget_config(project_id)
    assert config["suggested_questions"] == ["系辦在哪裡？"]
    assert config[starters.GENERATED_KEY]["questions"] == ["學位考試要準備哪些文件？"]


async def test_questions_the_pages_cannot_answer_are_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RERANK_ENABLED", "true")
    from src.config import get_settings

    get_settings.cache_clear()
    scores = {"學位考試要準備哪些文件？": 0.9, "宿舍費多少？": 0.05}

    async def fake_rerank(query, chunks, trace, **kwargs):
        for chunk in chunks:
            chunk.rerank_score = scores[query]
        return chunks

    monkeypatch.setattr(starters, "rerank", fake_rerank)
    passage = RetrievedChunk(
        chunk_id="c", document_id="d", document_title="t", document_url=None, content="x", score=0
    )

    kept = await starters.answerable(list(scores), [passage], threshold=0.35)

    assert kept == ["學位考試要準備哪些文件？"]


async def test_widget_studio_reads_drafts_and_saving_the_widget_keeps_them(
    authed_client: AsyncClient,
) -> None:
    project_id = await _project_with_pages(authed_client)
    await starters.generate_starter_questions(
        project_id, chat_model=FakeChatModel(reply="學位考試要準備哪些文件？")
    )
    path = f"/v1/projects/{project_id}"

    saved = await authed_client.put(
        f"{path}/widget-config", json={"suggested_questions": ["自己寫的問題？"]}
    )
    drafts = await authed_client.get(f"{path}/generated-questions")

    assert saved.status_code == 200
    assert drafts.json()["questions"] == ["學位考試要準備哪些文件？"]
    assert drafts.json()["generated_at"] is not None
    config = (await authed_client.get(f"{path}/widget-config")).json()
    assert config["suggested_questions"] == ["自己寫的問題？"]
    assert starters.GENERATED_KEY not in config


async def test_the_owner_can_write_the_drafts_again(
    authed_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id = await _project_with_pages(authed_client)
    model = FakeChatModel(reply="獎學金怎麼申請？")
    monkeypatch.setattr(starters, "build_chat_model", lambda provider, name: model)

    response = await authed_client.post(f"/v1/projects/{project_id}/generated-questions")

    assert response.status_code == 200
    assert response.json()["questions"] == ["獎學金怎麼申請？"]


@pytest.mark.parametrize(
    ("locale", "reply", "stored"),
    [
        # The pages are Chinese; the widget speaks the project's language (#296).
        ("en", "How do I apply for the scholarship?", ["How do I apply for the scholarship?"]),
        ("en", "獎學金怎麼申請？", []),
        ("zh-TW", "獎學金怎麼申請？", ["獎學金怎麼申請？"]),
        ("zh-TW", "How do I apply for the scholarship?", []),
        ("ko", "獎學金怎麼申請？", ["獎學金怎麼申請？"]),
    ],
)
async def test_questions_are_written_in_the_language_of_the_project(
    authed_client: AsyncClient, locale: str, reply: str, stored: list[str]
) -> None:
    project_id = await _project_with_pages(authed_client)
    await authed_client.patch(f"/v1/projects/{project_id}", json={"default_locale": locale})
    model = FakeChatModel(reply=reply)
    assert await starters.generate_starter_questions(project_id, chat_model=model) == stored
    written_in = "in English" if locale == "en" else "繁體中文"
    assert written_in in str(model.prompts[0][0].content)
