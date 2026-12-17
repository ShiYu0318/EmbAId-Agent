import pytest

from src.ingestion.chunking import chunk_text


def test_adaptive_keeps_short_tail_and_recursive_default_stays_compatible():
    text = "A" * 799 + "\n42"
    assert chunk_text(text) == chunk_text(text, strategy="recursive") == ["A" * 799]
    assert chunk_text(text, strategy="adaptive") == ["A" * 799, "42"]


@pytest.mark.parametrize("fence", ["~~~", "```", "````"])
def test_long_sections_repeat_real_heading_only(fence):
    text = f"# 中文\n{fence}sh\n# comment\n" + "echo 1234567\n" * 10 + f"{fence}\n## Next\n42"
    chunks = chunk_text(text, 48, 3, strategy="adaptive")
    assert chunk_text(text, 48, 3) == chunks
    assert len(chunks) > 2
    assert all(len(chunk) <= 48 for chunk in chunks)
    assert all(chunk.startswith("# 中文\n") for chunk in chunks[:-1])
    assert sum(chunk.count("echo 1234567") for chunk in chunks) == 10
    assert chunks[-1] == "## Next\n42"


def test_adaptive_groups_short_sections_and_falls_back_for_oversize_heading():
    text = "# ABC\n1\n# DEF\n2"
    assert chunk_text(text, 24, 0, strategy="adaptive") == [text]
    long = "## " + ("title" * 50) + "\nanswer"
    chunks = chunk_text(long, 50, 0, strategy="adaptive")
    assert all(len(chunk) <= 50 for chunk in chunks)
    assert "".join(chunks).replace(" ", "").replace("\n", "") == long.replace(" ", "").replace(
        "\n", ""
    )
