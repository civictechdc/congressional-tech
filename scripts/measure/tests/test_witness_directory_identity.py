from scripts.measure.witness_directory_identity import lobbyist_proof


def test_review_requires_locator_and_hash_in_same_hearing_reference():
    witness = dict(
        sha="a" * 64,
        source_locator="mods:witness[5]",
        name="Jane Roe",
        organization="Office",
    )
    decision = dict(
        witness="abc",
        anchor="123",
        method_version="spicy-regs-person-identity-review@1",
    )
    event = "sha256:" + "b" * 64
    original = {
        event: dict(
            decision="accepted",
            witness_key="abc",
            external_native_id="lda_lobbyist:123",
            page_or_offset=witness["source_locator"],
            body_sha256="sha256:" + witness["sha"],
            stated_name=witness["name"],
            stated_org=witness["organization"],
        )
    }
    import json

    ref = dict(
        kind="hearing_record",
        stance="supporting",
        locator="ct:witness:abc#mods:witness[5]",
        sha256="sha256:" + witness["sha"],
    )

    def proof(refs):
        rationale = (
            "Evidence: "
            + json.dumps(refs)
            + f" (spicy-regs:person_identity_decisions#{event})"
        )
        return lobbyist_proof(
            {**decision, "rationale": rationale}, witness, {}, original
        )

    assert proof([ref])
    assert not proof([{**ref, "sha256": "other"}, {**ref, "locator": "other"}])
    assert not proof([{**ref, "stance": "opposing"}])
    original[event]["body_sha256"] = "sha256:" + "0" * 64
    assert not proof([ref])


def test_recovered_lobbyist_uses_same_original_hearing_name_hash_and_locator():
    item = dict(
        method_version="spicy-regs-person-identity-review@2",
        witness="abc",
        anchor="123",
        rationale='Evidence: {"content_digest":"receipt"} (recovered)',
    )
    witness = dict(
        sha="a" * 64,
        source_locator="house_xml:witness[1]",
        name="Jane Roe",
        organization="Office",
    )
    bundle = {
        "receipt": dict(
            witness_key="abc",
            external_native_id="lda_lobbyist:123",
            body_sha256="sha256:" + witness["sha"],
            page_or_offset=witness["source_locator"],
            stated_name="Jane Roe",
            stated_org="Office",
            content_digest="receipt",
        )
    }
    assert lobbyist_proof(item, witness, bundle, {})
    for key in ("sha", "source_locator", "name"):
        assert not lobbyist_proof(item, {**witness, key: "wrong"}, bundle, {})


def test_revocation_blocks_an_otherwise_matching_proposal():
    import pytest
    from scripts.measure.witness_directory_identity import verify_active_assignments

    accepted = dict(
        action="accepted",
        decision_id="ct-spicyentities-v41-abcdef",
        witness_key="abcdef",
    )
    revocation = dict(
        action="revoked", decision_id="withdraw", target_key=accepted["decision_id"]
    )
    verify_active_assignments([accepted], [accepted], True)
    for compare_stored in (True, False):
        with pytest.raises(ValueError, match="revoked"):
            verify_active_assignments(
                [accepted, revocation], [accepted], compare_stored
            )
    verify_active_assignments([accepted, revocation], [], True)
