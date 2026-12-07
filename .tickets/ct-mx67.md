---
id: ct-mx67
status: closed
deps: []
links: []
created: 2026-12-04T18:34:47Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Carry forward body-readability evidence across checker revisions

The frozen model input produced no usable qualification rows after the checker implementation changed. Five addresses then lost their known failed-body reason. The local candidate contains a new pinned replay of all 195 bodies.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/qualification-replay/trace.json.

Deferred from this candidate. The reviewed candidate has the replacement evidence. The recurring producer and resume workflow needs a durable replay policy.

## Acceptance Criteria

Exercise the normal nightly or resume path across checker revisions. Produce fresh pinned qualification evidence from retained bytes or surface the missing replay before the candidate is accepted. Verify the encrypted, corrupt and empty bodies.

## Notes

**2026-12-05T04:33:23Z**

Reproduced the original loss with the frozen qualification pins. Their 201 historical records produced zero usable rows under the current checker. The regular daily publication path now rechecks previously settled bodies from their hash- and size-verified retained bytes even on a night with no new receipts. It writes fresh qualification provenance only for settled results. A missing original or another transient checker result leaves publication blocked with the pending body digests. Completed model resumes check their evidence and checker pin before accepting the retained output. Nightly handles a changed checker through its existing fresh-candidate path. The offline archive tests cover encrypted and corrupt PDFs, empty HTML, a missing retained body, successful retry without redundant body reads, and resume both with and without settled evidence for the newly selected checker. An independent local replay produced 201 fresh facts covering all 195 frozen originals, including the encrypted PDF, corrupt stream and empty document. Evidence in the main checkout is .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/qualification-replay/ct-mx67-runtime-replay-af5d9852/result.json.
