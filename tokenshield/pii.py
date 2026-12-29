import re
from collections import Counter

_PATTERNS = (
    (
        "secret",
        re.compile(
            r"\b(?:Bearer[ \t]+[A-Za-z0-9._~+/\-=]{8,}|sk-[A-Za-z0-9_-]{12,}|"
            r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b",
            re.IGNORECASE,
        ),
    ),
    ("email", re.compile(r"[\w.!#$%&'*+/=?^_{}|~-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")),
    ("ssn", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    ("credit_card", re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")),
    (
        "phone",
        re.compile(
            r"(?<!\d)(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)[ .-]?|\d{3}[ .-]?)"
            r"\d{3}[ .-]?\d{4}(?!\d)"
        ),
    ),
)


def redact(text: str) -> tuple[str, Counter[str]]:
    counts: Counter[str] = Counter()
    for name, pattern in _PATTERNS:
        text, count = pattern.subn(f"[REDACTED_{name.upper()}]", text)
        if count:
            counts[name] = count
    return text, counts
