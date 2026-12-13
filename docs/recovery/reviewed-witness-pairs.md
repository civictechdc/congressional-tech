# Review a split witness profile

Congressional Tech assigns a person key to a witness appearance. A review
can change that key while keeping the original name, role, organization,
hearing, documents, and witness key. The archive model carries the new person
key to superseded rows that already point to the approved appearance.

Use [the checked-in review](../../scripts/measure/fixtures/reviewed-witness-pairs.json)
as a starting point for a source-supported correction:

1. Select a published archive and record its release ID. Locate the exact
   hearing roster entries and the saved biographies that name the people.
   Verify the original bytes against the selected archive, record the
   hearing locators and biography pages, and state what each source
   establishes. Record every reviewed current witness key, including the
   existing destination appearance.
2. Make one review entry per independently supported set. Sets can share an
   external owner and can proceed independently when they cover disjoint
   Congressional Tech profiles. To join appearances cited by different
   biographies, record a separate finding with the specific shared facts
   that establish identity across those documents. A shared file can contain
   multiple subjects. Check the named subject of each reviewed appearance.
3. Choose an existing destination whose own appearance has direct evidence.
   Cite every appearance that will move. Other appearances can stay in their
   original profiles, including an unrelated unowned appearance already in
   the destination profile. A competing public owner, overlapping review
   without an explicit bridge, or existing protected source assignment
   requires further review.
4. Replay the reviews against the selected archive and the pinned public
   SpicyEntities seed-v41 release. Use `--review-file` for a draft. The
   replay checks the archive release ID and file digests, the saved biography
   link and complete current witness list, and the exact hearing evidence
   and public owner for each reviewed appearance.

```sh
.venv/bin/python -m scripts.measure.reviewed_witness_pairs \
  --ct "$CT_RELEASE_DIR" --entities "$SPICYENTITIES_RELEASE_DIR" \
  --out "$REVIEW_OUTPUT" --verify-registry
```

Omit `--verify-registry` while developing a draft. Compare the resulting
`person-decisions.json` against the proposed registry change. Review
`history.json` for the inherited person keys and any historical witness-key
redirects that reach a current or superseded appearance. Have an independent
reviewer reproduce the decisions and verify
the source evidence and exact archive delta before qualifying the digest for
publication. Keep previously qualified decisions and their original digests.
Record an explicit revocation if a later review retires a decision. Both
registry admission and the native archive gate check the qualified batches.

## Barlet and Allen review

The selected archive is
`878968e32f5cbfe60876143f5b6327a597f52d043ba7f68b44097a80d47fb466`.
The review pins the original hearings and biographies by full SHA-256 in the
fixture. The hearing locators identify the two roles at House event 100520
and the seven Barlet appearances, including the Senate roster's spelling
“Students Veterans of America.” The first page of each Barlet biography
records eight years in the Coast Guard, Third Class Petty Officer rank and a
1998 Persian Gulf deployment aboard USCGC *Chase* (WHEC-718). The tribal
biography lists Allen as both Tribal Chairman and CEO and a U.S./Canada
Pacific Salmon Treaty commissioner. [Student Veterans of America biography](https://civictechdc.github.io/congressional-tech/archive/?key=58c6ca615c2bdcde) · [Veterans of Foreign Wars biography](https://civictechdc.github.io/congressional-tech/archive/?key=f905472e5f970483) · [Allen biography](https://civictechdc.github.io/congressional-tech/archive/?key=9fd6e4b4385fa370)

Barlet's Veterans of Foreign Wars profile `012ef4bfddf4f8c6` keeps its prior
appearances and gains `2327dd10a7d72c9f`, `4eecd290d4a63402`,
`ed09233e921d64d1` and `f2792a104f7412b9`. Three corroborating appearances
were already there. The other three Student Veterans of America appearances
stay at `e0e691267ddd6927`. The three superseded witness rows
`017b1a4f78ca8e36`, `28f005067367c031` and `3032f6726d629b0e` inherit the
person assignments of their respective current rows. Their source records
and links stay attached.

Allen's commissioner appearance `2a0208241fb6a49d` joins the existing
Jamestown S’Klallam tribal profile `ea56fc31f49abfb6`. All nine prior
appearances there retain their person key, including the unowned occurrence
`d485123ae7a15ab8` at another hearing. Hearing 100520 keeps both role
entries, their separate statement links, and the shared biography.

The Kennedy/Breyer control has two biographies in one PDF. Page 1 belongs to
Anthony Kennedy and page 2 belongs to Stephen Breyer. The hearing roster
lists them as separate witnesses. A planted shared owner still cannot turn
that PDF into a merge. [Kennedy and Breyer PDF](https://civictechdc.github.io/congressional-tech/archive/?key=37856394035008ea)

## Whelan review and current ownership checks

The House linked the same [biography](https://civictechdc.github.io/congressional-tech/archive/?key=e20fd19659621881)
to Theresa Whelan in two named roster entries. The March listing at event
104552 joins her existing profile at event 105030. Each roster keeps its
original title. A meeting reference to 105045 on the same file has no direct
witness link there and supplies no basis for another move.

Use the historical command above for the first policy. For the second policy,
start with the archive named in
`scripts/measure/fixtures/reviewed-witness-pairs-v2.json`. Obtain the reviewed
private veto report for that precise archive and dated registry lock. Its
expected SHA-256 comes from the reviewed fixture. Keep the report, audit rows
and case files outside Git and public objects.

```sh
review=scripts/measure/fixtures/reviewed-witness-pairs-v2.json
.venv/bin/python -m scripts.measure.witness_ownership_audit \
  --ct "$CT_RELEASE_DIR" --entities "$SPICYENTITIES_RELEASE_DIR" \
  --lookup "$LOOKUP" --veto "$VETO" \
  --veto-sha256 "$(jq -er .clearance.vetoSha256 "$review")" --out "$AUDIT"
.venv/bin/python -m scripts.measure.reviewed_witness_pairs \
  --ct "$CT_RELEASE_DIR" --entities "$SPICYENTITIES_RELEASE_DIR" \
  --review-file "$review" --attribution "$AUDIT/attribution.json" \
  --veto "$VETO" --disclosures "$DISCLOSURES" \
  --out "$REVIEW_OUTPUT" --verify-registry
```

Repeat the private replay before staging and selection. A changed policy or
source requires a fresh review. The publisher checks the tracked receipt,
policy digests, decision binding and complete reviewed roster. The private
audit also covers conflicts outside that roster. For a new archive, generate
a separate veto report and ownership audit bound to its own release. Verify
that only approved memberships changed before preparing Explorer records.
Never point the new catalog at a prior audit.
