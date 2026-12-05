---
id: ct-z69j
status: closed
deps: []
links: [ct-nv3z]
created: 2026-12-04T18:35:03Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, source-review]
---
# Reconcile retained players whose hearing lacks a matching calendar event

Of the 55 originally unlinked players, nine have source-backed markup matches. For the rest, the frozen calendar lacks a same-committee match or identifies different business.

Review evidence in the main Congressional Tech checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review/recording-review/empty-dispositions.json.

Deferred from this candidate. The candidate keeps these recording sources and avoids assigning an event on date alone.

## Acceptance Criteria

Preserve the retained players. For each unresolved player, document a matching event from additional publisher evidence or retain an explicit unassigned outcome. Use the player and event identity together.


## Notes

**2026-12-04T19:02:20Z**

Of the 55 initially eventless players, nine have proven successors. Forty-two have no same-committee event on the observed date and four coincide with different proceedings. These 46 explicit unmatched outcomes have source evidence and the recording groups pass review. Evidence base in the main checkout: .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/source-review.

**2026-12-05T04:31:59Z**

Independently checked all 55 originally unassigned players against manifest-pinned release 158b06ef941b705e75fe97444e51ac0c3ec763f9b92589c5e73f64c6a4263f85. The release retains all players. Nine have one source-supported event match, 42 have no matching same-committee calendar event, and four stay unassigned because the same-day calendar entries describe different proceedings. The check hashed 97 retained publisher originals and rejected a planted same-day assignment. It used the manifest-pinned calendar rows for the four unrelated event details whose selected original bytes were outside the local review inputs. For nine player observations on one shared WordPress listing, it used each matching JSON post and the event-specific page, which corrected the listing-wide title and date used in the earlier review without changing any event assignment. The existing per-player decisions are in the release-cause evidence under recording-review/empty-dispositions.json. The independent replay, player keys, event IDs, source hashes and separate listing observations are in the main checkout at .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/connected-review/ct-z69j-verification.json.
