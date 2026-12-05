"""Witness claims, slice 1 (ct-8pbz): checkable model extraction of the ct-kt2o record.

A model proposes quoted claims from document text alone; `verify` checks every quote against the
text and recomputes UTF-8 byte offsets; `attach.sql` (engine SQL) decides which appearance, if any,
a document's claims describe. Plan: artifacts/spicyentities-phase2-20261204/plans/witnesses.md.
"""

RELEASE_ID = "0e7084cde775d0064646c56b2200a14e1f13d8b512f1a61a6fe815d597faf4d3"
PDF_TEXT_VERSION = "2980a4db41cbe1f559532557c5ad59f86691527c2569e8b3746c9d32c6f8fdfd"
SLICE_DIRNAME = "witness-claims-slice1-20261204"
