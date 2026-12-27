"""Everything a tool returns passes through here before it is sent to the model."""
import re

MAX_CHARS = 16000

_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "[REDACTED KEY]"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[REDACTED]"),
    (re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"), "[REDACTED JWT]"),
    (re.compile(r"\b(?:gh[pousr]_\w{20,}|xox[abprs]-[\w-]{10,}|sk-[\w-]{20,})"), "[REDACTED]"),
    (re.compile(r"(?i)(\bbearer\s+)[\w.~+/=-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(://[^\s:/@]+:)[^\s@/]+(@)"), r"\1[REDACTED]\2"),
    # {"name": "DB_PASSWORD", "value": "x"} as printed by the Kubernetes API
    (re.compile(r'(?i)("name":\s*"[^"]*(?:password|passwd|secret|token|api_?key|access_?key|credential)[^"]*",\s*"value":\s*")[^"]+'), r"\1[REDACTED]"),
    # password=x, "api_key": "x"
    (re.compile(r'(?i)((?:password|passwd|secret|token|api[_-]?key|access[_-]?key)["\']?\s*[=:]\s*["\']?)(?!\s*[\[{])[^\s"\',;}]{4,}'), r"\1[REDACTED]"),
]


def sanitize(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    if len(text) > MAX_CHARS:
        half = MAX_CHARS // 2
        text = f"{text[:half]}\n...[{len(text) - MAX_CHARS} characters omitted; narrow the query]...\n{text[-half:]}"
    return text
