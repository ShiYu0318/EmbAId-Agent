import re
from functools import lru_cache

_WHITESPACE = re.compile(r"\s+")
_CJK = re.compile(r"[一-鿿]")


@lru_cache(maxsize=1)
def _converter() -> object | None:
    try:
        from opencc import OpenCC

        return OpenCC("s2t")
    except Exception:
        return None


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


def normalize(text: str) -> str:
    text = _WHITESPACE.sub(" ", text).strip()
    if not has_cjk(text):
        return text
    converter = _converter()
    if converter is None:
        return text
    return converter.convert(text)  # type: ignore[attr-defined]


@lru_cache(maxsize=1)
def _tokenizer() -> object | None:
    try:
        import jieba

        return jieba
    except Exception:
        return None


def tokenize(text: str) -> list[str]:
    text = normalize(text)
    if not has_cjk(text):
        return [token for token in re.split(r"\W+", text.lower()) if token]

    tokenizer = _tokenizer()
    if tokenizer is None:
        return [char for char in text if char.strip()]
    return [token.strip() for token in tokenizer.cut(text) if token.strip()]  # type: ignore[attr-defined]


def with_title(title: str | None, text: str) -> str:
    """A passage as search and the reranker read it: its page title, then the passage.

    Many pages state their topic only in the title (an announcement titled "健鼎獎學金，1月15日截止"
    whose body never names the scholarship again), so a passage cut from the middle of the page
    would otherwise never match a question about that topic.
    """
    title = (title or "").strip()
    if not title or text.startswith(title):
        return text
    return f"{title}\n{text}"


def lexical_query(text: str) -> str:
    return " ".join(tokenize(text))


def message_text(content: object) -> str:
    """The text of a chat model message, whether it arrived as a string or as content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return ""
