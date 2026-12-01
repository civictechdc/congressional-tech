---
id: ct-f3j3
status: closed
deps: []
links: []
created: 2026-12-01T02:13:22Z
type: feature
priority: 2
assignee: mikewolfd
tags: [public-search, archive, citations, spicyengine]
---
# Publish cited authorities with exact locations in congressional documents

Give search the evidence to show which congressional document mentions an authority and where the reader can verify it. Use the selected archive text and retain the publisher’s own identity for each document and edition.

**Lead** Congressional Tech archive publication.

## Design

Apply the shared reader from [ss-ixpo](../../spicy-stack/.tickets/ss-ixpo.md) to the selected archive generation. Bind every occurrence to the source member and text rendition, including native XML roles. Reuse completed reads, including valid zero-finding reads, and rerun affected reads when text or rule versions change.

[Original amendment and page review](../../spicy-stack/output/archive-identifier-survey/pre-ticket-research/RESEARCH.md#how-to-prove-a-result) · [Retained original PDF](../../spicy-stack/output/archive-identifier-survey/pre-ticket-research/amendment.pdf) · [Publisher XML roles](../../spicy-stack/output/archive-identifier-survey/pre-ticket-research/xml-roles.json) · [Agreed ticket inventory](../../spicy-stack/docs/notes/public-search-ticket-inventory-2026-11-30.md#find-documents-that-cite-an-authority)

## Acceptance Criteria

- Publish one row per occurrence with document and member identity, target or unresolved reading, quoted text, range, text checksum, reader version and physical page when available.
- Reproduce both EO 13747 mentions on pages 2 and 8 of the retained House amendment. Reopen a non-PDF span against the selected text and retain the original XML evidence.
- Test a mention after character 400,000, a changed rendition and a changed rule. Keep missing input, failed reads, truncated reads and successful zero findings distinguishable.


## Notes

**2026-12-01T02:13:53Z**

The Engine consumer uses this prepared output in [ss-hqgx](../../spicy-stack/.tickets/ss-hqgx.md). The input reader is tracked in [ss-ixpo](../../spicy-stack/.tickets/ss-ixpo.md).

**2026-12-01T03:03:44Z**

The private producer candidate is qualified for archive release `60e9781e` and text export `a36e219e`. It retained all 320,663 archive members and found 71 exact EO 13747 mentions across 35 PDF members. The full comparison checked every previous document field and text digest and retained the previous citation versions. The previous public revision is admitted on 319,997 members with matching edition, source, text and page coordinates.

The retained House amendment opens on physical pages 2 and 8 at UTF-8 byte offsets 679 and 607. The first report occurrence is beyond character 2,207,535. The original GovInfo bill XML preserves its publisher reference and maps the exact quotation to selected-text characters 5,639–5,657. The focused production-offline checks cover valid zero, missing, partial and failed reads, changed text and rule versions, and the prior-page mismatch. The clean installer test exercised the locked reader after reproducing the missing-reader condition.

[CT producer and installer PR](https://github.com/civictechdc/congressional-tech/pull/284) has head `da2869c6`. [Private candidate receipt](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-f3j3-citation-evidence-20261201/full-receipt.json) and [full serving comparison](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-f3j3-citation-evidence-20261201/full-serving-parity.json) identify the M5 files. Public Engine qualification and cutover are coordinated under `ss-caej`.

**2026-12-01T04:38:31Z**

[PR #284](https://github.com/civictechdc/congressional-tech/pull/284) passed all hosted regression partitions, aggregate validation and merge-gate. It merged as `7e9f4e9099a6c91bd1b10110ac09d64c043a113e`. The merged source, reader artifacts and lock match the producer that sealed the M5 candidate. The VPS now selects that producer and verified the exact EO 13747 reader before and after the producer switch. The update timer is disabled and cited preparation remains off pending the paired Engine activation.

The scheduled archive publisher refused candidate `679a31123e4d` because reviewed causes named `a9dac55f606e`. It skipped text export and selector promotion. The post-install public check retained archive `60e9781e` and text `a36e219e`. The ordinary cited refresh selected a newer disposable archive for preparation, then refused after Engine status with its prior passage attachment. A supplied old-release attachment was rejected before any Engine call. A matching explicit attachment exercised the separate publish and attach calls in the recording test.

[Merge and runtime receipt](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-f3j3-citation-evidence-20261201/ct-producer-release-ready.json) records the installed producer, protected rollback and live readback. Public activation remains tracked in `ss-caej`.

**2026-12-01T04:49:59Z**

Public search selected archive `60e9781e`, saved text `a36e219e`, and search configuration `1273f56e` on December 1. All 71 published Executive Order 13747 quotations across 35 documents matched the retained source over public HTTPS. “ANS to H.R. 2166” opened at the exact wording on physical pages 2 and 8. The original GovInfo XML passage opened, a request for the wrong rendition returned HTTP 409, and all nine historical hearing links opened. [Public source openings](/Users/mikewolfd/Work/corpora/spicyengine-deployments/benchmarks/citation-pilot-20261130/interpreted/public-full-source-openings.json) · [Engine release checks](../../spicy-stack/.tickets/ss-caej.md)

The host selects the merged CT producer `7e9f4e90` with `SPICYENGINE_CITED_AUTHORITIES=true`. The scheduled update timer remains disabled and inactive. [Production runtime receipt](/Users/mikewolfd/Work/corpora/spicyengine-deployments/benchmarks/citation-pilot-20261130/interpreted/linux-web/coordinated-public-runtime.json)
