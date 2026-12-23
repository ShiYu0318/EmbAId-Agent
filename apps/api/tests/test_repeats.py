"""Near copies must not take several passage slots (#267)."""

from src.rag.repeats import drop_repeats
from src.rag.types import RetrievedChunk

NOTICE = (
    "圖書館於校慶當日照常開放，入館請出示學生證或教職員證，校外人士請至一樓服務台換證。"
    "自習室採線上預約，每人每次以四小時為限，逾時未報到者取消該次預約並停權一週。"
    "攜帶外食者請於指定區域用餐，離開前請清理桌面並關閉電源，遺留物品由值班人員保管。"
)


def _chunks(*texts: str) -> list[RetrievedChunk]:
    return [
        RetrievedChunk(str(index), f"d{index}", "T", None, text, 1.0 - index / 10)
        for index, text in enumerate(texts)
    ]


def _ids(texts: list[str], limit: int = 6) -> tuple[list[str], int]:
    kept, skipped = drop_repeats(_chunks(*texts), limit)
    return [chunk.chunk_id for chunk in kept], skipped


def test_a_copy_gives_its_slot_to_the_next_passage() -> None:
    other = "宿舍網路報修請填寫線上表單。"
    assert _ids([NOTICE, NOTICE + "\n", other], limit=2) == (["0", "2"], 1)


def test_the_better_ranked_copy_is_kept() -> None:
    assert _ids(["公告 " + NOTICE, NOTICE]) == (["0"], 1)


def test_versions_that_differ_in_a_figure_are_both_evidence() -> None:
    old, new = NOTICE + "罰款 100 元。", NOTICE + "罰款 200 元。"
    assert _ids([old, new]) == (["0", "1"], 0)


def test_versions_that_contradict_each_other_are_both_evidence() -> None:
    allowed = NOTICE + "可以攜帶寵物入館。"
    forbidden = NOTICE + "不可以攜帶寵物入館。"
    assert _ids([allowed, forbidden]) == (["0", "1"], 0)
    english = "Guests may bring pets into the reading room and the garden at any time. " * 3
    assert _ids([english, english.replace("may bring", "may not bring")])[1] == 0


def test_overlapping_neighbours_are_not_copies() -> None:
    assert _ids([NOTICE[:90], NOTICE[60:]]) == (["0", "1"], 0)


def test_nothing_is_lost_without_copies() -> None:
    assert _ids(["a", "b", "c", "d"], limit=3) == (["0", "1", "2"], 0)
    assert _ids(["！！！", "？？？"]) == (["0"], 1)
    assert drop_repeats([], 3) == ([], 0)
