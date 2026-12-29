import re

from .models import ChatRequest

_CODE = re.compile(r"```|def |class |function |#include|=>|;\s*$", re.MULTILINE)
_REASONING = re.compile(
    r"analy[sz]e|compare|prove|derive|step[- ]by[- ]step|architect|design|optimi[sz]e|debug|"
    r"refactor|trade-?offs?|evaluate|algorithm|implement|explain why",
    re.IGNORECASE,
)
_LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*\u2022])\s", re.MULTILINE)


def complexity(chat: ChatRequest) -> float:
    text = "\n".join(message.content for message in chat.messages if message.role != "assistant")
    score = 0.25 * min(len(text) / 2000, 1)
    if _CODE.search(text):
        score += 0.2
    score += min(0.1 * len({match.casefold() for match in _REASONING.findall(text)}), 0.3)
    if text.count("?") > 1 or len(_LIST_ITEM.findall(text)) >= 3:
        score += 0.1
    if len(chat.messages) > 4:
        score += 0.1
    if chat.max_tokens > 1024:
        score += 0.15
    return round(min(score, 1.0), 2)
