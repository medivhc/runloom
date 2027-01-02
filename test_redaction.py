"""Unified masking for prompts, reports and audit details."""

import redaction


def test_redacts_credentials_and_personal_data():
    raw = (
        "Authorization: Bearer abcdefghijklmnop token=secretvalue "
        "password: hunter2 oc_sk_1234567890abcdef gh p_xxx "
        "https://user:pass@example.org/a mail me at dev@example.org or 13812345678\n"
        "-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----"
    )
    out = redaction.redact(raw)
    for value in (
        "abcdefghijklmnop",
        "secretvalue",
        "hunter2",
        "oc_sk_1234567890abcdef",
        "user:pass",
        "dev@example.org",
        "13812345678",
        "MIIB",
    ):
        assert value not in out
    assert "Authorization: Bearer" in out
    assert "[邮箱已脱敏]" in out and "[手机号已脱敏]" in out
    assert "[私钥已脱敏]" in out


def test_preserves_ordinary_text_and_non_strings():
    text = "正常报告：修改 worker.py，测试通过，HTTP 200，版本 v2.6.7"
    assert redaction.redact(text) == text
    assert redaction.redact(None) is None
    assert redaction.redact(12) == 12
