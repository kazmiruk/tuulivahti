"""Data layer: catalogue, canonical store, as-of handling, quality and attribution.

Purpose: everything between the source plugins and the analysis code.
Inputs: rows from source plugins. Outputs: the canonical long-format Parquet store.
Explained in: docs/architecture.md (data layer) and openspec/changes/m0-markets-core/explainer.md.
"""
