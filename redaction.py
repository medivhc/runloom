"""Unified secret/PII masking for prompts, reports and audit details."""

import re

RULES = (
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "[私钥已脱敏]",
    ),
    (
        re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [凭据已脱敏]",
    ),
    (
        re.compile(r"\b(?:oc_sk_|sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{8,}"),
        "[凭据已脱敏]",
    ),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|password|passwd|secret|token)\s*[:=]\s*['\"]?[^\s'\"]+"
        ),
        r"\1=[已脱敏]",
    ),
    (
        re.compile(r"(https?://)[^\s/@:]+:[^\s/@]+@"),
        r"\1[凭据已脱敏]@",
    ),
    (
        re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),
        "[邮箱已脱敏]",
    ),
)


# Match exact SHA-1/SHA-256 hex identifiers before phone-like substrings.
# The earlier credential rules still redact explicitly labelled secrets and
# recognized credential formats, even when their value looks like a digest.
PHONE_OR_DIGEST = re.compile(
    r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{40})(?![0-9a-fA-F])"
    r"|(?<!\d)1[3-9]\d{9}(?!\d)"
)


def redact(text):
    """Mask credentials and personal identifiers without changing other text."""
    if not isinstance(text, str):
        return text
    result = text
    for pattern, replacement in RULES:
        result = pattern.sub(replacement, result)
    return PHONE_OR_DIGEST.sub(
        lambda match: "[手机号已脱敏]" if len(match.group()) == 11 else match.group(),
        result,
    )
