"""Masking of credentials in logs and messages.

Purpose: credentials come from `.env` and must never appear in logs, URLs or error messages
(data-ingestion spec, "Credentials"). Request logs show a masked form such as `****c3f1`.
Inputs: a secret string, or a set of secrets to scrub from log records.
Outputs: masked strings; `MaskingFilter`, a `logging.Filter` that replaces every known secret in
a record's message and arguments.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

_MIN_SECRET_LENGTH = 6  # shorter values are not treated as secrets to avoid mangling normal text


def mask(secret: str, *, visible: int = 4) -> str:
    """`'abcdef123456'` -> `'****3456'`; short or empty values become `'****'`."""
    secret = secret.strip()
    if len(secret) <= visible * 2:
        return "****"
    return "****" + secret[-visible:]


def scrub(text: str, secrets: Iterable[str]) -> str:
    """Replace every occurrence of every secret in `text` by its masked form."""
    for secret in sorted({s.strip() for s in secrets if s and s.strip()}, key=len, reverse=True):
        if len(secret) >= _MIN_SECRET_LENGTH:
            text = text.replace(secret, mask(secret))
    return text


class MaskingFilter(logging.Filter):
    """Logging filter that scrubs known secrets from the formatted message."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        scrubbed = scrub(message, self._secrets)
        if scrubbed != message:
            record.msg, record.args = scrubbed, None
        return True
