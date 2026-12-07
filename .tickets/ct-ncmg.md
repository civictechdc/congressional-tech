---
id: ct-ncmg
status: closed
deps: []
links: [ct-lgnj, ct-kwz6]
created: 2026-12-04T18:36:48Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Resolve Banking directory identities whose linked roster lacks independent confirmation

Some original Banking cards and their linked hearing rows agree on a name but supply different jobs, incomplete affiliations or an unclear panel. A shared name or common event alone does not establish the public person identity.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/withheld-identity-promotion.json.

The previous candidate kept separate keys pending source review. The December 4 resolution and release verification are recorded below. The earlier verified merges are in ct-lgnj.

## Acceptance Criteria

Review the retained card and hearing page for each remaining pair in the final disagreement ledger. Record an independently supported identity or keep the two keys separate with the specific reason. Preserve both source locators and any genuine hearing counts.


## Notes

**2026-12-04T19:02:20Z**

62 public profiles have an identified decision in the final ledger: 40 have several same-name roster profiles despite job agreement, 14 lack a second identifying field, seven include an observation missing a resolved hearing participant, and one cites competing identities. See identity-review/final/remaining-person-decisions.json. This affects two gate groups. Evidence base in the main checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review.

**2026-12-04T19:18:16Z**

Connected-source preflight matched all 62 starting directory profiles to 22 people. The review traces 125 distinct card and roster observations, dated Bioguide identities, signed statements, and the competing same-name profiles. Final release checks will verify the seven source-case person IDs already published and the full Banking continuity check. The separate postponed-roster count defect is tracked in ct-kwz6.

**2026-12-04T19:31:28Z**

Verified in local candidate 158b06ef941b705e75fe97444e51ac0c3ec763f9b92589c5e73f64c6a4263f85 from commit 51173ec19b211015ec5633ba5097be58864cc61a. All 62 directory profiles have independently supported destinations among 22 people. Seven formerly live case-person URLs and all 506 prior Banking card witness and person associations were verified. Alternative same-name profiles remain separate. Evidence in the main checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/resolution/case-ledger.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/resolution/final-cases.json, .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/connected-review/public-case-check.json. Publication awaits owner approval.
