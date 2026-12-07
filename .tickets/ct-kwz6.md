---
id: ct-kwz6
status: closed
deps: []
links: [ct-ncmg]
created: 2026-12-04T19:12:48Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Keep verified postponed hearing rosters out of attendance counts

Two Senate Banking notices contribute seven canonical roster rows to hearing and appearance totals even though the source confirms postponement. The committee legislative calendar S. Prt. 114-32 reports that the April 7, 2016 nominations session reconvened May 19. The other retained notice explicitly postpones the Paulson hearing. The source rows have no affirmative testimony assertion.

## Acceptance Criteria

Keep every named source row and stable witness key, distinguish the postponed roster, count zero appearances for that notice, keep its committee links as evidence, and do not suppress a replacement hearing with new source bytes. Verify all seven rows in the release as well as both positive and negative controls.


## Notes

**2026-12-04T19:31:28Z**

Verified in local candidate 158b06ef941b705e75fe97444e51ac0c3ec763f9b92589c5e73f64c6a4263f85 from commit 51173ec19b211015ec5633ba5097be58864cc61a. The rebuilt archive marks the seven named source witnesses on the two verified postponed notices as postponed listings. All source witness keys survive, testimony assertions are preserved, and the person and organization counts reconcile. The separate October 2012 Fester notice retains its source classification. Evidence in the main checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/connected-review/postponed-originals.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/connected-review/postponed-release-check.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/connected-review/continuity.json. Publication awaits owner approval.
