"""Controls for the complete ownership screen. No registry result approves a move."""

import hashlib

import duckdb
import pytest

from scripts.measure.witness_ownership_audit import (
    attribution,
    dated_owners,
    inputs,
    routes,
)


def witness(person, **kwargs):
    return dict(
        dict(
            person_key=person,
            witness_type=None,
            superseded_by=None,
            bioguide_id=None,
            matched_bioguide_id=None,
            profile_bioguide=None,
        ),
        **kwargs,
    )


def clear(*owners):
    return dict(
        owners={k: dict(vetoes=[], protected=False, bioguide=[]) for k in owners},
        pairs=[],
        blocked_keys={},
    )


def test_late_conflict_is_not_limited_to_the_directory_or_first_five_claims():
    keys = {str(k): witness("first") for k in range(105)}
    keys["82"]["witness_type"] = "member_statement"
    keys["elsewhere"] = witness("second")
    claims = dict.fromkeys([str(k) for k in range(82)], "a")
    claims.update({"82": "b", "elsewhere": "a"})
    veto = clear("a", "b")
    veto["pairs"] = [["a", "b"]]
    result = attribution(keys, {}, claims, {}, veto)
    reversed_keys = dict(reversed(keys.items()))
    assert result == attribution(
        reversed_keys, {}, dict(reversed(claims.items())), {}, veto
    )
    data, stats, _, holds, _ = result
    assert stats["current"]["multiple"] == 1
    assert stats["directory"]["partial"] == 1
    assert stats["directory"]["complete"] == 1
    assert holds["first"] == {"multiple_owners", "negative_pair"}
    assert holds["second"] == {"related_owner_conflict"}
    assert data["profiles"]["first"]["status"] == "held"
    assert data["witnesses"]["82"]["status"] == "held"
    assert data["witnesses"]["104"]["status"] == "unmapped"
    assert all(row["entityId"] is None for row in data["witnesses"].values())


def test_same_owner_is_scoped_to_profile_and_does_not_approve_moves():
    keys = {
        "a": witness("x"),
        "b": witness("y"),
        "c": witness("y"),
        "s": witness(None),
        "m": witness(None, witness_type="member_appearance"),
    }
    veto = clear("p")
    veto["owners"]["p"]["protected"] = True
    data, stats, *_ = attribution(keys, {}, {"a": "p", "b": "p"}, {}, veto)
    assert data["profiles"]["x"] == {
        "status": "verified",
        "entityId": "p",
        "shared": True,
        "witnessKeys": ["a"],
    }
    assert data["profiles"]["y"] == {
        "status": "partial",
        "entityId": "p",
        "shared": True,
        "witnessKeys": ["b", "c"],
    }
    assert data["witnesses"]["c"]["entityId"] is None
    assert stats["current"]["overlap"] == {"ids": 1, "profiles": 2}
    assert stats["current"]["completeOverlap"] == {"ids": 0, "profiles": 0}
    assert stats["standalone"] == 1


def test_only_unambiguous_historical_then_one_supersession_allowed():
    keys = {"current": witness("x"), "prior": witness("x", superseded_by="current")}
    history = {
        "old": dict(status="unambiguous", witness_key="prior"),
        "split": dict(status="ambiguous", witness_key=None),
    }
    veto = clear("p")
    veto["blocked_keys"]["old"] = ["quarantine"]
    data, _, _, holds, unresolved = attribution(
        keys, history, {"old": "p", "split": "q"}, {}, veto
    )
    assert data["aliases"] == {"old": "current", "prior": "current"}
    assert unresolved == {"split": "q"}
    assert holds["x"] == {"blocked_key"}
    for target in ["prior", "old", "absent"]:
        keys["prior"]["superseded_by"] = target
        with pytest.raises(ValueError, match="supersession"):
            routes(keys, history)


def test_bioguide_is_corroboration_or_a_veto_never_a_silent_override():
    keys = {
        "a": witness("x", profile_bioguide="B"),
        "b": witness("y", matched_bioguide_id="BAD"),
    }
    veto = clear("p", "q")
    veto["owners"]["p"]["bioguide"] = ["B"]
    data, _, _, holds, _ = attribution(keys, {}, {"a": "q"}, {"B": "p"}, veto)
    assert "bioguide_conflict" in holds["x"] and "bioguide_conflict" in holds["y"]
    assert data["profiles"]["x"]["entityId"] is None
    data, *_ = attribution(keys, {}, {"a": "p"}, {"B": "p"}, veto)
    assert data["profiles"]["x"]["entityId"] == "p"


def test_absent_or_modified_clearance_and_incomplete_owners_refused(tmp_path):
    path = tmp_path / "veto.json"
    with pytest.raises(FileNotFoundError):
        inputs(None, None, None, path, "a" * 64)
    path.write_text("{}")
    with pytest.raises(ValueError, match="differs"):
        inputs(None, None, None, path, hashlib.sha256(b"earlier").hexdigest())
    with pytest.raises(ValueError, match="Missing eligibility"):
        attribution({"a": witness("x")}, {}, {"a": "p"}, {}, clear())
    veto = clear("p")
    veto["owners"]["p"]["vetoes"] = ["quarantine"]
    data, *_ = attribution({"a": witness("x")}, {}, {"a": "p"}, {}, veto)
    assert data["profiles"]["x"]["status"] == "held"


def test_dated_ownership_reconciles_public_lookup_and_refuses_stale_rows(tmp_path):
    with duckdb.connect() as db:
        db.execute("""CREATE TABLE ids AS SELECT 'person' entity_kind,'ct_witness_appearance' source_system,
                     'p' person_id, id source_identifier, date '2025-01-01' valid_from, through_date valid_through
                     FROM (VALUES ('expired', date '2026-01-01'),('current',null)) t(id,through_date)""")
        db.table("ids").write_parquet(str(tmp_path / "entity_identifiers.parquet"))
        db.sql("""SELECT 'p' entity_id,'person' entity_kind,'publishable' audience,
                  'p' current_entity_id,date '2026-11-22' as_of""").write_parquet(
            str(tmp_path / "entity_resolution.parquet")
        )
        lookup = tmp_path / "identifiers.parquet"
        db.sql("select *,person_id entity_id from ids").write_parquet(str(lookup))
        assert dated_owners(db, tmp_path, tmp_path, "2026-11-22") == (
            {"current": "p"},
            {},
        )
        with pytest.raises(ValueError, match="resolution date"):
            dated_owners(db, tmp_path, tmp_path, "2026-01-01")
        db.sql(
            "select * exclude(valid_through), null::date valid_through,person_id entity_id from ids"
        ).write_parquet(str(lookup))
        with pytest.raises(ValueError, match="lookup differs"):
            dated_owners(db, tmp_path, tmp_path, "2026-11-22")


def test_references_count_separately_but_still_block_conflicting_owners():
    keys = {
        "roster": witness("person"),
        "directory": witness("person", witness_type="directory_evidence"),
        "postponed": witness("person", witness_type="postponed_listing"),
        "only": witness("other", witness_type="directory_evidence"),
    }
    claims = {"roster": "a", "only": "b"}
    data, stats, *_ = attribution(keys, {}, claims, {}, clear("a", "b"))
    assert stats["references"]["directory_evidence"] == {"unassigned": 1, "assigned": 1}
    assert stats["references"]["postponed_listing"] == {"unassigned": 1}
    assert stats["directory"]["profiles"] == stats["directory"]["complete"] == 1
    assert data["profiles"]["person"]["status"] == "verified"
    assert data["profiles"]["other"]["status"] == "partial"
    assert data["witnesses"]["directory"]["status"] == "unmapped"
    claims["postponed"] = "b"
    data, _, _, holds, _ = attribution(keys, {}, claims, {}, clear("a", "b"))
    assert holds["person"] == {"multiple_owners"}
    assert data["profiles"]["other"]["status"] == "held"


def test_house_typo_requires_corroboration_and_preserves_valid_ids():
    from scripts.measure.witness_ownership_audit import register_member_ids

    with duckdb.connect() as db:
        register_member_ids(db)
        assert db.execute("""
            SELECT reviewed_member_id('house_xml','KOOO395','K000395'),
                   reviewed_member_id('house_xml','KOOO395','K000396'),
                   reviewed_member_id('house_xml','K000395','K000396'),
                   reviewed_member_id('house_xml','KOOO395',NULL),
                   reviewed_member_id('mods','KOOO395','K000395')
        """).fetchone() == ("K000395", "KOOO395", "K000395", "KOOO395", "KOOO395")


def test_policy_digest_is_semantic_version():
    from scripts.measure.witness_ownership_audit import POLICY_VERSION, policy_digest

    assert POLICY_VERSION == "ct-witness-ownership-audit/1"
    assert policy_digest() == POLICY_VERSION


@pytest.mark.parametrize("kind", ["record_material", "statement_for_record", "member_statement"])
def test_unassigned_record_can_redirect_but_cannot_supply_an_owner(kind):
    keys = {
        "canonical": witness("x"),
        "record": witness(None, witness_type=kind, superseded_by="canonical"),
    }
    history = {"old": dict(status="unambiguous", witness_key="record")}
    data, _, owners, _, _ = attribution(keys, history, {"canonical": "p"}, {}, clear("p"))
    assert data["aliases"] == {"record": "canonical", "old": "canonical"}
    assert owners == {"canonical": {"p"}}
    assert data["witnesses"]["canonical"]["entityId"] == "p"
    for source in ("record", "old"):
        with pytest.raises(ValueError, match="unassigned record"):
            attribution(keys, history, {source: "p"}, {}, clear("p"))
    veto = clear("p")
    veto["blocked_keys"]["old"] = ["quarantine"]
    _, _, _, holds, _ = attribution(keys, history, {"canonical": "p"}, {}, veto)
    assert holds["x"] == {"blocked_key"}


@pytest.mark.parametrize("kind", [None, "written_statement", "member_appearance", "directory_evidence"])
def test_other_unassigned_listings_still_require_a_matching_person(kind):
    keys = {"canonical": witness("x"), "other": witness(None, witness_type=kind, superseded_by="canonical")}
    with pytest.raises(ValueError, match="changed person"):
        routes(keys, {})


def test_legacy_equal_record_keys_still_route_but_a_conflicting_person_cannot():
    keys = {"a": witness("x"), "s": witness("x", witness_type="record_material", superseded_by="a")}
    assert routes(keys, {}) == {"s": "a"}
    keys["s"]["person_key"] = "y"
    with pytest.raises(ValueError, match="changed person"):
        routes(keys, {})
