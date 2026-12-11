---
id: ct-hhhs
status: closed
deps: []
links: []
created: 2026-12-11T18:11:42Z
type: feature
priority: 1
assignee: mikewolfd
tags: [witnesses, identity, archive, site]
---
# Publish a person-grouped Witnesses directory with verified SpicyEntities appearance matches

Readers see one directory search result per resolved Congressional Tech person. Include source-verified SpicyEntities cross-ID matches and keep the original evidence on hearing and document pages.

## Acceptance Criteria

Reconcile every eligible appearance and every cross-ID candidate against pinned releases, preserve ambiguous and individual routes, check the built directory and document counts, and verify the selected archive and Pages deployment.


## Notes

**2026-12-11T20:13:16Z**

Shipped in #338 and #339. The selected archive 878968e32f5cbfe60876143f5b6327a597f52d043ba7f68b44097a80d47fb466 reconciles every one of 136,491 eligible records to 100,305 directory results. The independent comparison preserved all 183,906 original witness rows. Production Chromium confirmed one Bill/William Browder profile and opened his original hearing and signed testimony. Historical bookmarks were outside release acceptance. [Published directory](https://civictechdc.github.io/congressional-tech/archive/?tab=witnesses&q=Bill+Browder) · [Archive promotion](https://github.com/civictechdc/congressional-tech/actions/runs/48865360358) · [Site deployment](https://github.com/civictechdc/congressional-tech/actions/runs/48865799016).
