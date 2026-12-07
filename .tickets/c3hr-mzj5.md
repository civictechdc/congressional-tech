---
id: c3hr-mzj5
status: closed
deps: []
links: []
created: 2026-12-04T19:50:48Z
type: bug
priority: 1
assignee: mikewolfd
---
# Verify repaired appearance inputs with the production publisher before recommending an archive release

The December 4 review accepted all 93 data-change groups for 158b06ef941b. At publication, the registered appearance_records producer named an older Iceberg snapshot. The reviewed 23,687,616-byte Parquet was written by a local Senate appearance replay. Its SHA-256 starts 56f203ee268ec5aa. The production provenance check rejects that selector. Track the supported repair and the missing release-readiness check here.

## Acceptance Criteria

Run the registered producer on the frozen appearance inputs and retain the record that binds its output to the producing job and commit. Run the production producer proof as part of candidate readiness. Recheck the data gates and reader checks and compare the resulting release ID with the approved 158b06ef941b before selecting a release. Obtain separate approval if the ID changes.


## Notes

**2026-12-04T19:51:42Z**

The full production require_producers check returned one refusal: appearance_records names another selector. The review replay produced SHA-256 56f203ee268ec5aae22747c5b51f5de5d41825ba602551b3235ba6ade6867943. The existing registered producer record binds Iceberg snapshot 7505565958227071448. Reusing that record for the replay would give the wrong producer history. The owner approved only candidate 158b06ef941b conditional on base 679a31123e4d. The public reader and origin still agree on the base.

**2026-12-04T19:52:53Z**

For the repair, see the registered daily.activate_appearance_generations path in packages/congress_api/src/congress_api/lake/daily.py and the previous activation in ct-x78c. This operation appends a qualified generation to a shared appearance table under its writer locks and emits its own producer record. An archive pointer approval alone does not select a new upstream lake generation. Verify the exact frozen predecessor and the generation produced before comparing the rebuilt release.

**2026-12-04T20:00:00Z**

The origin and hosted reader still served 679a31123e4d at final verification. The live integration workflow passed including the catalog rollback probe. Owner decision and run link are recorded in docs/reviews/2026-12-04-158b06ef941b-publication.md.

**2026-12-04T20:41:39Z**

Fixed on codex/ct-304-hearing-repair. The registered record-only backfill replayed the complete frozen Senate cohort, including 16 prior refusals, from verified snapshot 4253257705452812356. Producer record 500ba10c binds the exact local Parquet output to the backfill job. The review command reproduced the original refusal and passed the repaired candidate. All 86,594 selected input rows and all 38 archive files match the approved candidate. The live gate accepted 93 groups without refusal and 164 public profile lookups matched. Browser checks passed at four viewport sizes. The nightly template now pins the current Senate parser. See docs/reviews/2026-12-04-158b06ef941b-publication.md.
