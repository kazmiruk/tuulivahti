"""Source plugins: one module per data source (Fingrid, ENTSO-E, later FMI, ECMWF, EUMETSAT).

Purpose: each plugin exposes `fetch`, `snapshot` and `licence`; no source-specific code
lives in the store, settlement or benchmark.
Inputs: catalogue entries and credentials. Outputs: rows in the canonical schema.
Explained in: docs/sources.md and the "How it works" section of
openspec/changes/m0-markets-core/explainer.md.
"""
