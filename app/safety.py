"""Keep sensitive or dangerous text under control.

- redact(): hide secrets in code before it is sent to Gemini
- clean(): remove control characters before text is printed
- MaskingFormatter: hide known secret values in log lines
"""

import logging
import re
from typing import Set, Tuple

# Control characters (except tab and newline). PR text is written by other
# people, so we remove these to stop it from controlling the terminal.
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
REPLACEMENT = "[REDACTED]"
MASK = "***"
MIN_SECRET_LENGTH = 6  # shorter values would hide ordinary words

# Well-known secret formats. Only the BEGIN line of a private key is hidden,
# because every line of a diff is handled alone.
SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
# name = "value" where the name looks like a secret
ASSIGNMENT = re.compile(
    r"""(?ix)
    ((?:api[_-]?key|secret|token|passwd|password|private[_-]?key)\w*
     \s*[:=]\s*["'])
    ([^"'\s]{8,})
    (["'])
    """
)

_known_secrets: Set[str] = set()


def clean(text: str) -> str:
    """Make untrusted text safe to print."""
    return CONTROL_CHARS.sub("", text.replace("\r\n", "\n"))


def redact(text: str) -> Tuple[str, int]:
    """Hide secrets. Returns the safe text and how many were hidden."""
    total = 0
    for pattern in SECRET_PATTERNS:
        text, count = pattern.subn(REPLACEMENT, text)
        total += count

    def hide_value(match: "re.Match[str]") -> str:
        nonlocal total
        if match.group(2) == REPLACEMENT:
            return match.group(0)
        total += 1
        return f"{match.group(1)}{REPLACEMENT}{match.group(3)}"

    return ASSIGNMENT.sub(hide_value, text), total


def register_secrets(*values: str) -> None:
    """Remember secret values so that log lines never show them."""
    for value in values:
        if value and len(value) >= MIN_SECRET_LENGTH:
            _known_secrets.add(value)


def mask(text: str) -> str:
    for value in sorted(_known_secrets, key=len, reverse=True):
        text = text.replace(value, MASK)
    return redact(text)[0]


class MaskingFormatter(logging.Formatter):
    """A log formatter that also hides secrets inside tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return mask(super().format(record))
