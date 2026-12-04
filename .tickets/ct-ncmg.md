---
id: ct-ncmg
status: open
deps: []
links: [ct-lgnj]
created: 2026-12-04T18:36:48Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Resolve Banking directory identities whose linked roster lacks independent confirmation

Some original Banking cards and their linked hearing rows agree on a name but supply different jobs, incomplete affiliations or an unclear panel. A shared name or common event alone does not establish the public person identity.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/identity-review/withheld-identity-promotion.json.

Deferred from this candidate. These rows retain their separate person keys and source hearing links. The verified merges are covered by the candidate fix in ct-lgnj.

## Acceptance Criteria

Review the retained card and hearing page for each remaining pair in the final disagreement ledger. Record an independently supported identity or keep the two keys separate with the specific reason. Preserve both source locators and any genuine hearing counts.


## Notes

**2026-12-04T19:02:20Z**

62 public profiles have an identified decision in the final ledger: 40 have several same-name roster profiles despite job agreement, 14 lack a second identifying field, seven include an observation missing a resolved hearing participant, and one cites competing identities. See identity-review/final/remaining-person-decisions.json. This affects two gate groups. Evidence base in the main checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review.
