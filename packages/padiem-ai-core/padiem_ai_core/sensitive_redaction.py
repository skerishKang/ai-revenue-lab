"""Pure secret masking shared by the existing gateway and account skill review."""
from __future__ import annotations

import re

REDACTED = "[REDACTED]"

# The original pilot redactor's contract. Keep its callers unchanged.
_SENSITIVE_PATTERNS = (
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),
    re.compile(r"Authorization:\s*\S+"),
    re.compile(r"Bearer\s+\S+"),
)


def redact_sensitive(value: str) -> str:
    for pattern in _SENSITIVE_PATTERNS:
        value = pattern.sub(REDACTED, value)
    return value


# Skills are reusable text, not a credential/identity store. Apply the stricter
# patterns before the legacy redactor (notably full Authorization lines).
_SKILL_PATTERNS = (
    re.compile(r"(?im)\b(?:authorization|cookie|set-cookie|x-api-key)\s*:\s*[^\r\n]+"),
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"(?im)\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|token|secret|password|passwd|credential|client[_ -]?secret|session[_ -]?id)[\x22\x27]?\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"),
    re.compile(r"(?im)(?:비밀번호|암호|인증키|토큰|계좌번호|주민등록번호|성명|이름|주소|전화번호|휴대전화)\s*[:=]\s*[^\r\n]+"),
    re.compile(r"(?i)\b(?:name|full name|address|phone|account number)\s*[:=]\s*[^\r\n]+"),
    re.compile(r"(?is)-----BEGIN [^-]+PRIVATE KEY-----.*?-----END [^-]+PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:gh[pousr]_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"(?i)[\w.+-]+@[\w.-]+\.[a-z]{2,}"),
    re.compile(r"(?<!\d)(?:\+?82[- .]?)?0?1[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)"),
    re.compile(r"(?<!\d)0\d{1,2}[- .]\d{3,4}[- .]\d{4}(?!\d)"),
    re.compile(r"(?<!\d)\d{6}[- ]?[1-8]\d{6}(?!\d)"),
    re.compile(r"(?<!\d)(?:\d{4}[- ]?){3}\d{4}(?!\d)"),
    re.compile(r"(?i)[A-Z]:[\\/]+Users[\\/]+[^\\/\r\n\s]+"),
    re.compile(r"(?i)/(?:home|Users)/[^/\r\n\s]+"),
)


def redact_skill_text(value: str) -> str:
    """Mask recognized secret/PII patterns; never claim arbitrary PII detection."""
    for pattern in _SKILL_PATTERNS:
        value = pattern.sub(REDACTED, value)
    return redact_sensitive(value)