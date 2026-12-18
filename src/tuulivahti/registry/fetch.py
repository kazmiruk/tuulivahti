"""HTTP fetch for registry source files (live calls only in collectors and manual runs).

Purpose: discover the current Energiavirasto register URL and download both spreadsheets.
Inputs: `RegistryConfig` URLs, shared `httpx` client.
Outputs: raw XLSX bytes for parsers in `tuulivahti.registry`.
Reference: docs/sources.md (Wind fleet registry) and docs/verification.md (V10).
"""

from __future__ import annotations

import re

import httpx

from tuulivahti.config import RegistryConfig


def discover_energiavirasto_register_url(client: httpx.Client, cfg: RegistryConfig) -> str:
    html = client.get(cfg.energiavirasto_discover_page, timeout=60).text
    match = re.search(
        r'href="(/documents/[^"]+voimalaitosrekisteri[^"]+\.xlsx/[^"?]+)',
        html,
        re.IGNORECASE,
    )
    if not match:
        raise LookupError("voimalaitosrekisteri .xlsx link not found on Energiavirasto page")
    return "https://energiavirasto.fi" + match.group(1).split("?")[0]


def fetch_register_bytes(client: httpx.Client, cfg: RegistryConfig) -> tuple[bytes, bytes, str]:
    reg_url = discover_energiavirasto_register_url(client, cfg)
    ev = client.get(reg_url, timeout=120)
    ev.raise_for_status()
    uu = client.get(cfg.suomen_uusiutuvat_operating_url, timeout=120)
    uu.raise_for_status()
    return ev.content, uu.content, reg_url
