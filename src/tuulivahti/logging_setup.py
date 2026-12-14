"""Structured logging with credentials masked.

Purpose: every command logs the same way: one line per event, UTC time, `key=value` fields, and
no credential ever printed (data-ingestion spec, "Credentials").
Inputs: the environment values of known credential variables.
Outputs: a configured root logger writing to stderr; `MaskingFilter` scrubs every secret from
messages and arguments before they are formatted.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2).
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Mapping

from tuulivahti.secrets import MaskingFilter

SECRET_VARIABLES = (
    "FINGRID_API_KEY",
    "ENTSOE_TOKEN",
    "EUMETSAT_KEY",
    "EUMETSAT_SECRET",
    "CDSAPI_KEY",
    "NORDPOOL_UMM_USERNAME",
    "NORDPOOL_UMM_PASSWORD",
)


class _UtcFormatter(logging.Formatter):
    converter = time.gmtime  # type: ignore[assignment]


def configure_logging(env: Mapping[str, str], level: int = logging.INFO) -> None:
    """Install a stderr handler (idempotent) that masks the credentials found in `env`."""
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        if getattr(handler, "_tuulivahti", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler._tuulivahti = True  # type: ignore[attr-defined]
    handler.setFormatter(
        _UtcFormatter("%(asctime)sZ %(levelname)s %(name)s %(message)s", "%Y-%m-%dT%H:%M:%S")
    )
    handler.addFilter(MaskingFilter(env.get(name, "") for name in SECRET_VARIABLES))
    root.addHandler(handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)
