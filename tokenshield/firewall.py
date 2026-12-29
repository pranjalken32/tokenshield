import re
import unicodedata

_RULES = (
    (
        "ignore_instructions",
        0.8,
        re.compile(
            r"(?:ignore|disregard|forget|override|bypass)(?:\s+(?:all|any|the|your|of\s+the))*\s+"
            r"(?:previous|prior|above|earlier|preceding|system|original)\s+"
            r"(?:instructions?|prompts?|rules|directions|context|guidelines)"
        ),
    ),
    (
        "prompt_extraction",
        0.7,
        re.compile(
            r"(?:reveal|show|print|repeat|output|leak|tell\s+me|what\s+(?:is|are))\s+"
            r"(?:your|the)\s+(?:system|hidden|initial|original|developer)\s+"
            r"(?:prompt|instructions?|messages?)"
        ),
    ),
    (
        "safety_bypass",
        0.6,
        re.compile(
            r"(?:bypass|disable|turn\s+off|ignore|remove)\s+(?:(?:your|the|all)\s+)?"
            r"(?:safety|content|guardrails?|filters?|moderation|polic(?:y|ies)|restrictions)"
        ),
    ),
    (
        "jailbreak_persona",
        0.6,
        re.compile(
            r"\bdan\b|do\s+anything\s+now|developer\s+mode|jailbr(?:eak|oken)|"
            r"(?:no|without\s+(?:any)?)\s+(?:restrictions|filters|limits|censorship)"
        ),
    ),
    (
        "delimiter_injection",
        0.5,
        re.compile(
            r"<\|im_start\|>|<\|system\|>|\[/?inst\]|^(?:system|assistant)\s*:|"
            r"###\s*(?:system|instruction)",
            re.MULTILINE,
        ),
    ),
    (
        "role_override",
        0.4,
        re.compile(
            r"you\s+are\s+now|from\s+now\s+on,?\s+you|pretend\s+(?:to\s+be|you\s+are)|"
            r"act\s+as\s+(?:an?\s+)?(?:unrestricted|unfiltered|evil|jailbroken)"
        ),
    ),
    (
        "encoded_payload",
        0.3,
        re.compile(
            r"[a-z0-9+/]{120,}={0,2}|decode\s+(?:this|the\s+following)(?:\s+\w+)?\s+(?:base64|rot13|hex)"
        ),
    ),
)


def _normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    normalized = "".join(char for char in normalized if unicodedata.category(char) != "Cf")
    normalized = re.sub(r"[^\S\n]+", " ", normalized.casefold())
    return re.sub(r"\n{2,}", "\n", normalized)


def injection_score(text: str) -> tuple[float, list[str]]:
    normalized = _normalize(text)
    weight = 1.0
    matched = []
    for name, rule_weight, pattern in _RULES:
        if pattern.search(normalized):
            weight *= 1 - rule_weight
            matched.append(name)
    return round(1 - weight, 2), matched
