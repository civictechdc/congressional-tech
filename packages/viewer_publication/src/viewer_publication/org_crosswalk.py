"""Deterministic witness_organizations -> organizations.anchor -> SpicyEntities org_id crosswalk.

Maps authoritative, non-conflicted CT organization anchors to SpicyEntities organization
identifier systems with zero fuzzy guessing:
  - ``fr_agency:<id>`` -> ``('federal_register_agency', '<id>')``
  - ``wikidata:<QID>`` -> ``('wikidata_org', '<QID>')``
  - ``refspec_target:urn:ref:opm-ehri-agency-subelement:<code>`` -> ``('opm_subelement', '<code>')``
  - ``refspec_target:urn:ref:federal-hierarchy-org:<id>`` -> ``('federal_hierarchy_org', '<id>')``

Conflicted anchors (``has_conflict=True``) and unanchored buckets (``bag:*``, ``decision:*``,
``witness:*``) remain ``unanchored`` (``anchor_system=None``, ``anchor_identifier=None``).
Multi-target SpicyEntities collisions abstain cleanly (``ambiguous_spicyentities``).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

ANCHOR_PREFIX_SYSTEMS: tuple[tuple[str, str], ...] = (
    ('fr_agency:', 'federal_register_agency'),
    ('wikidata:', 'wikidata_org'),
    ('refspec_target:urn:ref:opm-ehri-agency-subelement:', 'opm_subelement'),
    ('refspec_target:urn:ref:federal-hierarchy-org:', 'federal_hierarchy_org'),
)

CROSSWALK_SQL_PATH = Path(__file__).resolve().parents[4] / 'model/sql/witness-organization-crosswalk.sql'


def parse_org_anchor(anchor: str | None, *, has_conflict: bool = False) -> tuple[str | None, str | None]:
    """Deterministically parse a CT ``organizations.anchor`` into ``(anchor_system, anchor_identifier)``.

    Returns ``(None, None)`` when ``has_conflict`` is True or the anchor is not an authoritative
    external identifier prefix.
    """
    if has_conflict or not anchor:
        return (None, None)
    for prefix, system in ANCHOR_PREFIX_SYSTEMS:
        if anchor.startswith(prefix):
            ident = anchor[len(prefix):].strip()
            return (system, ident) if ident else (None, None)
    return (None, None)


def build_witness_org_crosswalk(
    *,
    organizations_parquet: str | Path,
    witness_organizations_parquet: str | Path,
    spicyentities_identifiers_parquet: str | Path | None = None,
    output_parquet: str | Path | None = None,
) -> dict[str, Any]:
    """Project deterministic ``witness_organizations -> SpicyEntities org_id`` crosswalk using DuckDB.

    Runs read-only over published CT ``organizations.parquet`` and ``witness_organizations.parquet``
    plus an optional pinned SpicyEntities ``entity_identifiers.parquet``. Always emits
    ``anchor_system`` and ``anchor_identifier`` so standalone CT consumers can join straight to
    SpicyEntities ``seed-v31`` / ``seed-v32+``.
    """
    import duckdb

    def _quote(path_str: str) -> str:
        return "'" + path_str.replace("'", "''") + "'"

    orgs_path = str(Path(organizations_parquet).resolve())
    wo_path = str(Path(witness_organizations_parquet).resolve())
    con = duckdb.connect()
    try:
        con.execute(f"CREATE VIEW organizations AS SELECT * FROM read_parquet({_quote(orgs_path)})")
        con.execute(f"CREATE VIEW witness_organizations AS SELECT * FROM read_parquet({_quote(wo_path)})")
        if spicyentities_identifiers_parquet is not None:
            se_path = str(Path(spicyentities_identifiers_parquet).resolve())
            con.execute(f"CREATE VIEW spicyentities_entity_identifiers AS SELECT * FROM read_parquet({_quote(se_path)})")
        else:
            con.execute("""
                CREATE VIEW spicyentities_entity_identifiers AS
                SELECT
                    CAST(NULL AS VARCHAR) AS entity_kind,
                    CAST(NULL AS VARCHAR) AS org_id,
                    CAST(NULL AS VARCHAR) AS source_system,
                    CAST(NULL AS VARCHAR) AS source_identifier,
                    CAST(NULL AS DATE) AS valid_through
                WHERE false
            """)

        sql = CROSSWALK_SQL_PATH.read_text(encoding='utf-8')
        if output_parquet is not None:
            out_path = Path(output_parquet).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            con.execute(
                f"COPY (SELECT * FROM ({sql}) ORDER BY witness_key, field, org_id) TO {_quote(str(out_path))} (FORMAT PARQUET, COMPRESSION ZSTD)"
            )

        summary_rows = con.execute(f"""
            WITH cw AS ({sql})
            SELECT
                anchor_system,
                crosswalk_status,
                count(*) AS witness_org_rows,
                count(DISTINCT witness_key) AS distinct_witnesses,
                count(DISTINCT org_id) AS distinct_ct_orgs,
                count(DISTINCT spicyentities_org_id) AS distinct_se_orgs
            FROM cw
            GROUP BY 1, 2
            ORDER BY witness_org_rows DESC, anchor_system NULLS LAST, crosswalk_status
        """).fetchall()

        totals = con.execute(f"""
            WITH cw AS ({sql})
            SELECT
                count(*) AS total_rows,
                count(DISTINCT witness_key) AS total_witnesses,
                count(DISTINCT org_id) AS total_ct_orgs,
                count(*) FILTER (WHERE anchor_system IS NOT NULL) AS anchored_rows,
                count(DISTINCT witness_key) FILTER (WHERE anchor_system IS NOT NULL) AS anchored_witnesses,
                count(DISTINCT org_id) FILTER (WHERE anchor_system IS NOT NULL) AS anchored_ct_orgs,
                count(*) FILTER (WHERE spicyentities_org_id IS NOT NULL) AS matched_se_rows,
                count(DISTINCT witness_key) FILTER (WHERE spicyentities_org_id IS NOT NULL) AS matched_se_witnesses,
                count(DISTINCT org_id) FILTER (WHERE spicyentities_org_id IS NOT NULL) AS matched_se_ct_orgs,
                count(DISTINCT spicyentities_org_id) AS matched_se_orgs,
                count(*) FILTER (WHERE crosswalk_status = 'ambiguous_spicyentities') AS ambiguous_rows
            FROM cw
        """).fetchone()

        total_cols = [
            'total_rows', 'total_witnesses', 'total_ct_orgs',
            'anchored_rows', 'anchored_witnesses', 'anchored_ct_orgs',
            'matched_se_rows', 'matched_se_witnesses', 'matched_se_ct_orgs',
            'matched_se_orgs', 'ambiguous_rows',
        ]
        breakdown = [
            dict(
                anchor_system=r[0],
                crosswalk_status=r[1],
                witness_org_rows=r[2],
                distinct_witnesses=r[3],
                distinct_ct_orgs=r[4],
                distinct_se_orgs=r[5],
            )
            for r in summary_rows
        ]
        return dict(
            totals=dict(zip(total_cols, totals, strict=True)),
            breakdown=breakdown,
            output_parquet=str(Path(output_parquet).resolve()) if output_parquet is not None else None,
        )
    finally:
        con.close()
