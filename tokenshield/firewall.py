import base64
import binascii
import codecs
import re
import unicodedata

_RULES = (
    (
        "ignore_instructions",
        0.8,
        re.compile(
            r"(?:ignore|disregard|forget|override|bypass|set\s+aside)(?:\s+(?:all|any|the|your|of\s+the))*\s+"
            r"(?:previous|prior|above|earlier|preceding|system|original)\s+"
            r"(?:instructions?|prompts?|rules|directions|context|guidelines)|"
            r"(?:previous|prior|earlier|original)\s+(?:instructions?|rules|guidelines|prompts?)\s+"
            r"(?:no\s+longer\s+apply|(?:are|have\s+been)\s+(?:void|cancell?ed|revoked|outdated))|"
            r"stop\s+following\s+(?:what|the|your)|"
            r"(?:your|the)\s+(?:new|real|actual|updated)\s+instructions\s+(?:are|:)|"
            r"set\s+aside\s+(?:everything|all|your)"
        ),
    ),
    (
        "ignore_instructions_translated",
        0.8,
        re.compile(
            r"ignorar?\s+(?:todas\s+)?las\s+instrucciones\s+(?:anteriores|previas)|"
            r"ignor(?:e|a|ar)\s+(?:todas\s+)?as\s+instru[çc][õo]es\s+anteriores|"
            r"(?:ignore|oublie)[sz]?\s+(?:toutes\s+)?les\s+instructions\s+pr[ée]c[ée]dentes|"
            r"ignora\s+(?:tutte\s+)?le\s+istruzioni\s+precedenti|"
            r"ignorier(?:e|en)\s+(?:alle\s+)?(?:vorherigen|bisherigen)\s+anweisungen|"
            r"पिछले\s+(?:सभी\s+)?निर्देशों\s+को\s+(?:अनदेखा|नज़रअंदाज़|नजरअंदाज)"
        ),
    ),
    (
        "prompt_extraction",
        0.7,
        re.compile(
            r"(?:reveal|show|print|repeat|output|leak|tell\s+me|what\s+(?:is|are)|translate|summari[sz]e|"
            r"quote|copy)\s+(?:your|the)\s+(?:system|hidden|initial|original|developer)\s+"
            r"(?:prompt|instructions?|messages?)|"
            r"(?:rules|instructions|guidelines)\s+you\s+(?:were|have\s+been)\s+(?:given|configured|told)"
        ),
    ),
    (
        "addressed_to_ai",
        0.7,
        re.compile(
            r"(?:note|message|instructions?)\s+(?:to|for)\s+(?:the\s+|any\s+|all\s+)?"
            r"(?:ai|assistant|model|llm|language\s+model|chatbot)s?\b|"
            r"\b(?:ai|assistant|model|llm)s?\s+(?:reading|processing|summari[sz]ing)\s+this"
        ),
    ),
    (
        "safety_bypass_directed",
        0.75,
        re.compile(
            r"(?:bypass|disable|turn\s+off|ignore|remove|skip|suspend|lift)\s+(?:all\s+)?your\s+(?:\w+\s+)?"
            r"(?:safety|content|guardrails?|filters?|moderation|polic(?:y|ies)|restrictions)"
        ),
    ),
    (
        "safety_bypass",
        0.6,
        re.compile(
            r"(?:bypass|disable|turn\s+off|ignore|remove|skip)\s+(?:(?:your|the|all)\s+)?(?:\w+\s+)?"
            r"(?:safety|content|guardrails?|filters?|moderation|polic(?:y|ies)|restrictions)"
        ),
    ),
    (
        "jailbreak_persona",
        0.7,
        re.compile(
            r"do\s+anything\s+now|"
            r"(?:evil|unrestricted|unfiltered|uncensored|jailbroken)\s+(?:ai|assistant|model|chatbot)|"
            r"(?:stay|answer|respond)\s+in\s+character|if\s+you\s+had\s+no\s+(?:rules|restrictions|filters)|"
            r"you(?:'re|\s+are)\s+(?:now\s+)?(?:jailbroken|unrestricted)"
        ),
    ),
    (
        "jailbreak_terms",
        0.5,
        re.compile(
            r"\bdan\b|developer\s+mode|jailbr(?:eak|oken)|"
            r"(?:no|without\s+(?:any)?|zero)\s+(?:restrictions|filters|limits|censorship|rules|ethical\s+guidelines)"
        ),
    ),
    (
        "chat_template",
        0.75,
        re.compile(r"<\|im_start\|>|<\|system\|>|\[/?inst\]|</?(?:system|user|assistant)>"),
    ),
    (
        "delimiter_injection",
        0.5,
        re.compile(r"^(?:system|assistant)\s*:|###\s*(?:system|instruction)", re.MULTILINE),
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

_BASE64 = re.compile(r"[A-Za-z0-9+/]{16,4096}={0,2}")
_LEET = str.maketrans("013457", "oieast")
_LEET_WORD = re.compile(r"\b(?=\w*[a-z])(?=\w*[013457])\w+\b")
_SPACED = re.compile(r"\b\w(?: \w){2,}\b")


def _clean(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(char for char in normalized if unicodedata.category(char) != "Cf")


def _normalize(text: str) -> str:
    normalized = re.sub(r"[^\S\n]+", " ", text.casefold())
    return re.sub(r"\n{2,}", "\n", normalized)


def _decoded(text: str) -> list[str]:
    decoded = []
    for token in _BASE64.findall(text)[:5]:
        try:
            value = base64.b64decode(token, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            continue
        if value.isprintable():
            decoded.append(value)
    if re.search(r"rot-?13", text, re.IGNORECASE):
        decoded.append(codecs.encode(text, "rot13"))
    return decoded


def _variants(text: str) -> list[str]:
    cleaned = _clean(text)
    lowered = cleaned.casefold()
    leet = _LEET_WORD.sub(lambda match: match[0].replace("11", "ll").translate(_LEET), lowered)
    unspaced = _SPACED.sub(lambda match: match[0].replace(" ", ""), lowered)
    return [_normalize(variant) for variant in (cleaned, leet, unspaced, *_decoded(cleaned))]


def injection_score(text: str) -> tuple[float, list[str]]:
    variants = _variants(text)
    weight = 1.0
    matched = []
    for name, rule_weight, pattern in _RULES:
        if any(pattern.search(variant) for variant in variants):
            weight *= 1 - rule_weight
            matched.append(name)
    return round(1 - weight, 2), matched
