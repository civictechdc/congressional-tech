---
id: ct-reul
status: closed
deps: []
links: []
created: 2026-12-05T04:38:51Z
type: bug
priority: 2
assignee: mikewolfd
parent: ct-3qyj
tags: [archive-release, source-review]
---
# Keep wrong-hearing Senate Banking attachments out of confirmed member statements

Some official Senate Banking statement links resolve to readable files about other hearings. Keep the original committee card, link, redirect destination and file digest as evidence. A matching senator alone does not establish that the file is a statement for the listed hearing.

## Acceptance Criteria

The model and public meeting reader identify contradicted attachments as publisher-linked evidence and withhold confirmed statement credit. Verify the Dodd cases and an independently corroborated statement through the published consumer. Keep generic, scanned and ambiguous files distinguishable from contradictions. Record any separately corroborated alternate hearing without repointing the original publisher link.


## Notes

**2026-12-05T04:42:00Z**

Independent first-page review of 236 SHA-verified Senate Banking originals found six Christopher Dodd card links that resolve to a document explicitly about a different hearing. The listed hearings are January 13 nomination, January 27 Madoff, February 5 TARP oversight, February 26 homeowner affordability, March 5 AIG and March 10 investor protection, all in 2009. The AIG link resolves to the uniquely identifiable January 13 Shaun Donovan statement. Preserve both committee cards and the original file destinations. That match alone does not authorize substituting or relabeling either publisher link.

Some files require a qualified presentation even without a contradiction. A Mark Kirk file belongs to a related executive session during the May 12, 2011 oversight proceedings, as documented by the official transcript and Digest. A generic heading, scanned page or inconsistent printed date warrants an unresolved or qualified outcome where independent evidence cannot settle it. The ledger records the raw card and byte digest, content evidence, authorship separately from the hearing relationship, and any alternate source. Public acceptance remains pending integration and a consumer check.

[Independent file coverage](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/independent-attribution-coverage.json)

**2026-12-05T04:43:54Z**

Targeted official-source cross-checks recovered six of the seven non-image opening-page exceptions. Official named prepared statements corroborate Jack Reed for July 23, 2009 and March 15, 2011, Sherrod Brown for June 16, 2009, Tim Johnson for September 23, 2010, and Michael Bennet for November 3, 2011. The October 29, 2009 committee press release explicitly names Dodd and prints matching remarks with some prepared-text variants. The Reed July and Bennet November PDFs retain their conflicting printed dates in the primary evidence. The Bennet October 29, 2009 filename and hearing card point to Bennet. The original lacks a byline on all three pages and the official Digest and press release confirm the markup without independently attributing that file's text.

Only the Shaun Donovan nomination is an alternate within this review's control set. Official lists or printed records identify the other Dodd files' 2008 subjects. The May 30 document is a planning advisory for the June 3 nominations hearing. Its nominee list matches that separate official hearing; it is still an advisory. Keep the evidence for all six original publisher links and any alternate proceeding independent.

[Official source checks](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/independent-attribution-official-checks.json) · [Per-file coverage](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/independent-attribution-coverage.json)

**2026-12-05T04:44:57Z**

The final ledger matches all 236 retained wrapper, canonical URL and SHA-256 combinations. It records 228 corroborated cases, six contradicted hearing associations, one related executive session and one unresolved authorship. Both Shelby scans are corroborated. The September 22 flood-insurance scan names Shelby and matches the date and subject. The March bank-supervision scan prints March 26, 2009, while the official March 24 hearing contains the matching named prepared statement on printed page 44. Preserve the printed date discrepancy. No scan is silently treated as an empty result.

[Final ledger](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/independent-attribution-coverage.json) · [Visual checks](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/independent-attribution-visual-checks.json) · [March 24 official hearing](https://www.govinfo.gov/content/pkg/CHRG-111shrg53085/pdf/CHRG-111shrg53085.pdf#page=48)

**2026-12-05T05:16:47Z**

Accepted locally on rebuilt archive `30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c` (model `80099ae2`, installed reader `6b83d6aa` with identical Explorer source). The normal Congress Explorer prepare and stdio MCP routes passed all nine controls. All six disputed Dodd originals, Kirk’s related executive-session document, and Bennet’s unverified statement remain findable by filename, preserve their exact committee-card review and canonical source, and open to SHA-verified original bytes and first-page text. Their exact witness document routes, witness-plus-kind searches, actual person relationships, hearing URL-plus-kind lookups, and citations confer no confirmed attribution. The Madoff-file citation reopens the exact original text and refuses a witness attribution claim. The good February 4 Dodd control has the matching statement role, witness/person relationships, and a resolving attributed citation.

The published ct-isnv global statement family still discovers the five genuine Dodd opening statements even though they were linked under the wrong hearings. The February 5 card's planning advisory is a `meeting-notice` and now appears through the notice filter and filename search. It is absent from the statement-family filter. This check was against the rebuilt local release. The unrelated broad person-documents timeout is tracked as ct-5kse.

[Final independent reader acceptance](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/ct-reul-reader-acceptance.json) · [Public MCP calls and results](/Users/mikewolfd/Work/congressional-tech/.cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/ct-reul-reader-receipts.jsonl)
