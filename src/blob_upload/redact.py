"""Masks credentials in any text before it is logged (Constitution Principle IV).

Two layers:
1. Exact secret values registered at runtime (e.g. the PFX password).
2. Patterns for credential shapes that must never appear, whoever produced them.
"""

from __future__ import annotations

import re
import threading

MASK = "***"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Complete PEM blocks (certificates, private keys).
    (re.compile(r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----", re.S), MASK),
    # A PEM block cut off before its END line: mask to the end of the text.
    (re.compile(r"-----BEGIN [A-Z0-9 ]+-----.*", re.S), MASK),
    # SAS signature values in URLs.
    (re.compile(r"(?i)(\bsig=)[^&\s\"'<>]+"), r"\1" + MASK),
    # Bearer tokens, with or without an Authorization header.
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1" + MASK),
    # Password assignments, as they would appear in an env dump or command line.
    (
        re.compile(r"((?:AZCOPY_SPA_CERT_PASSWORD|CERT_PASSWORD)[\"']?\s*[=:]\s*[\"']?)[^\s\"',;]+"),
        r"\1" + MASK,
    ),
)


class Redactor:
    def __init__(self) -> None:
        self._secrets: list[str] = []
        self._lock = threading.Lock()

    def register(self, secret: str | None) -> None:
        """Remember a secret value so every later redact() call masks it. Empty values are ignored."""
        if not secret:
            return
        with self._lock:
            if secret not in self._secrets:
                self._secrets.append(secret)
                # Longest first, so a secret that contains another is masked whole.
                self._secrets.sort(key=len, reverse=True)

    def clear(self) -> None:
        with self._lock:
            self._secrets.clear()

    def redact(self, text: object) -> str:
        out = text if isinstance(text, str) else str(text)
        for secret in self._secrets:
            if secret in out:
                out = out.replace(secret, MASK)
        for pattern, replacement in _PATTERNS:
            out = pattern.sub(replacement, out)
        return out


default = Redactor()


def register(secret: str | None) -> None:
    default.register(secret)


def redact(text: object) -> str:
    return default.redact(text)
