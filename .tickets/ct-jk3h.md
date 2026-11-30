---
id: ct-jk3h
status: closed
deps: []
links: []
created: 2026-11-30T17:39:21Z
type: task
priority: 1
assignee: mikewolfd
tags: [archive, meeting-release]
---
# Resolve three retired person URLs with two candidate successors

Review the prior profiles for Stephen Cambone, J. Howard Beales and Cheryl L. Mason against the candidate appearances and source records.

Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-275-integration-review-20261130/current-main.leaJvtAA/production/final/publication-46466407647/identity-readback.json

## Acceptance Criteria

Record both candidate keys and the evidence for each decision. Verify lookup of each former key returns the supported successor or presents both choices when unresolved. Check the 171 established redirects still resolve.


## Notes

**2026-11-30T17:47:04Z**

Source review supports one successor per retired URL. Original-candidate checks verified 171 new and 70 carried redirects. The reviewed decisions and E. Scott Rigell source-row repair await the rebuilt release. Evidence: .cache/archive-release/ct-jk3h-20261130/REVIEW.md.

**2026-11-30T17:49:40Z**

Source adjudication and native replay are complete. Exact three-profile patch 652a3040b58342599b3627043efc202493debc14. Lookups in 00d7c26a9293 confirmed 171 new redirects, 70 historical single-successor redirects and both choices for each of the three splits. Native replay reproduced the splits with the empty registry and produced all three reviewed successors with unioned witness membership. Awaiting full rebuilt consumer check. Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-jk3h-20261130/REVIEW.md

**2026-11-30T18:17:23Z**

Candidate 84032d7ce1cfdffc2b3ed0b859e9774986e296a2a32c5f49dea620a2aa6709ff passed site and MCP readback. All three reviewed aliases open profiles containing both candidate witness groups. All 171 working addresses were accounted for by 168 unchanged redirects and three restored direct profiles. All 34 reviewed leading-initial pairs resolved and the three excluded pairs stayed separate. All 70 earlier redirects, 27 direct cohort profiles and six Member IDs passed. Evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-jk3h-20261130/REVIEW.md. Model input custody remains in ct-mao7.
