"""Shared report contract for workers, server, and learning signals."""

import re

from ledger import verdicts

ACCEPTED = frozenset(("APPROVED", "APPROVED_WITH_NOTES", "PASS"))
TRIAGE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?TRIAGE[ \t]*[:：]?[ \t]*(?:\r?\n[ \t]*)?"
    r"(?:OPEN|开放项)[ \t]*[=:：][ \t]*([0-9]{1,8})[ \t]*\r?$",
    re.MULTILINE | re.IGNORECASE,
)


def valid(value: object) -> bool:
    return isinstance(value, str) and value in verdicts


def triage_open(report: str) -> int | None:
    """Accept exactly one machine-readable TRIAGE count."""
    matches = TRIAGE.findall(report)
    return int(matches[0]) if len(matches) == 1 else None
