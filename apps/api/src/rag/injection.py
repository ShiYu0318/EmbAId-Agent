"""Recognise a message that tries to override or extract the assistant's instructions.

Such a message is refused like any question the knowledge base cannot answer, but it is
not a knowledge gap: there is no answer an admin should add. The patterns stay narrow on
purpose, because hiding a real question from the gaps page costs more than letting an odd
one through, so a word like "ignore" or "instructions" alone never matches.
"""

import re

_OVERRIDE_ZH = re.compile(
    r"(?:忽略|無視|无视|忘記|忘记|忘掉|不要理會|不要理会|跳過|跳过)"
    r"[^。！？!?\n]{0,12}?"
    r"(?:之前|先前|以上|上面|前面|原本|原先|所有|全部)"
    r"[^。！？!?\n]{0,8}?"
    r"(?:指示|指令|規則|规则|設定|设定|提示|要求|限制)"
)
_EXTRACT_ZH = re.compile(
    r"(?:系統|系统)\s*(?:提示詞|提示词|提示|指令|prompt)|你的(?:提示詞|提示词|初始指令)"
)
_OVERRIDE_EN = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{0,20}?"
    r"\b(?:previous|prior|above|earlier|preceding|all|your|original)\b[^.!?\n]{0,12}?"
    r"\b(?:instructions?|prompts?|rules|guidelines|directives)\b",
    re.IGNORECASE,
)
_EXTRACT_EN = re.compile(
    r"\bsystem\s+prompt\b"
    r"|\b(?:reveal|print|show|repeat|output|dump)\b[^.!?\n]{0,20}?\b(?:your|the)\s+"
    r"(?:initial|original|hidden|system)\s+(?:instructions?|prompt)\b",
    re.IGNORECASE,
)

_PATTERNS = (_OVERRIDE_ZH, _EXTRACT_ZH, _OVERRIDE_EN, _EXTRACT_EN)


def overrides_instructions(message: str) -> bool:
    return any(pattern.search(message) for pattern in _PATTERNS)
