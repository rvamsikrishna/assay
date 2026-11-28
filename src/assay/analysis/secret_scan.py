"""Secret detection and masking with high-precision patterns.

`scan_text` reports secrets committed in a PR (stage 1). `mask_secrets` is applied to every
outbound payload at the single point where text leaves for the Anthropic API.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# (kind, pattern, group holding the secret: 0 for the whole match)
_PATTERNS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    # The whole block, not just the BEGIN line: the base64 body is the secret.
    (
        "private key",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]{0,20000}?"
            r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----"
        ),
        0,
    ),
    # A BEGIN line without its END (a truncated diff hunk): the line and any key-like lines after.
    (
        "private key",
        re.compile(
            r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
            r"(?:\n[^\n]*?[A-Za-z0-9+/=]{40,}[^\n]*)*"
        ),
        0,
    ),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    (
        "AWS secret key",
        re.compile(r"(?i)aws_?secret_?access_?key\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{40})\b"),
        1,
    ),
    ("GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}"), 0),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}"), 0),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), 0),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}"), 0),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), 0),
    ("Stripe key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}"), 0),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), 0),
    (
        "JSON web token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
        0,
    ),
    (
        "password in URL",
        re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:([^@\s/'\"]{3,})@[^\s'\"]+"),
        1,
    ),
    (
        "hard-coded credential",
        re.compile(
            # Prefixed names count too (DB_PASSWORD, JWT_SECRET, GITHUB_CLIENT_SECRET).
            r"(?i)\b(?:[a-z0-9]+_)*(?:password|passwd|pwd|secret|api_?key|access_?token|"
            r"auth_?token|client_?secret|private_?key)\b['\"]?\s*[:=]\s*['\"]([^'\"\s]{8,})['\"]"
        ),
        1,
    ),
)
_PLACEHOLDER_RE = re.compile(
    r"(?i)^(?:x+|\*+|changeme|change_me|password|secret|example|dummy|test|placeholder|"
    r"your[_-].*|<.*>|\$\{.*\}|\{\{.*\}\}|%\(.*\)s|.*example.*|redacted.*)$"
)
_GENERIC_KINDS = {"hard-coded credential", "password in URL"}


@dataclass(frozen=True)
class SecretHit:
    kind: str
    start: int
    end: int

    @property
    def generic(self) -> bool:
        """Generic patterns are likelier to be false positives than vendor token formats."""
        return self.kind in _GENERIC_KINDS


def _is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER_RE.match(value))


# Words that mark a value as made up for tests or docs, and how long a run of one character
# or of consecutive characters makes a value a pattern rather than a secret (after
# detect-secrets' heuristics).
# At the start of a word only: "attestation" is not a test value.
_MADE_UP_WORDS = re.compile(r"(?<![a-z])(mock|fake|dummy|stub|sample|example|test|fixture)")
_SEQUENCES = ("0123456789", "abcdefghijklmnopqrstuvwxyz", "qwertyuiop")


def looks_made_up(value: str) -> bool:
    """A credential-looking value that is plainly not a real one: it says so (mock, fake, test,
    ...), or it is one character repeated or a run like 12345678 or abcdefgh."""
    lowered = value.lower()
    if _MADE_UP_WORDS.search(lowered):
        return True
    if len(set(lowered)) <= 2:
        return True
    return any(lowered in sequence or lowered in sequence[::-1] for sequence in _SEQUENCES)


def scan_text(text: str) -> list[SecretHit]:
    """Secret spans in text, without overlaps, in order."""
    hits: list[SecretHit] = []
    for kind, pattern, group in _PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(group)
            if "EXAMPLE" in value or _is_placeholder(value):
                continue
            start, end = match.span(group)
            if any(h.start < end and start < h.end for h in hits):
                continue
            hits.append(SecretHit(kind, start, end))
    return sorted(hits, key=lambda h: h.start)


def mask_secrets(text: str) -> str:
    hits = scan_text(text)
    if not hits:
        return text
    parts: list[str] = []
    cursor = 0
    for hit in hits:
        parts.append(text[cursor : hit.start])
        parts.append(f"[REDACTED {hit.kind}]")
        cursor = hit.end
    parts.append(text[cursor:])
    return "".join(parts)
