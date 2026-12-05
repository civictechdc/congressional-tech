# December 4 archive follow-up review

**Congressional Tech published `30c1526a9692` from `158b06ef941b` on December 5 at 16:21:55 UTC.** SpicyEngine, the archive, the public website and the hosted reader serve the approved release. All three Banking witness cards and the live SpicyRegs integration passed. [Previous publication decision](2026-12-04-158b06ef941b-publication.md)

## Release comparison and production readiness

All 39 change groups have pinned evidence. The gate accepted them with zero refusals or waivers. No existing document keys were removed, and all existing public link and address lookups retained their targets. Of the 39 groups, 27 reflect Parquet encoding or row-position changes with equivalent values and targets. The remaining groups cover seven sets of additions, three person fields, the new directory-to-statement link and the schema. The 255 added address keys consist of 236 canonical document addresses and 19 alternate spellings of those same addresses. [Group-by-group record](../../model/jobs/release-causes/158b06ef941b-30c1526a9692.json)

The original reviewed model used Congressional Tech commit `80099ae29a7e` and the advisory decision now retained in Git. All 38 release files matched their manifest hashes. Compared with the first complete candidate, `90c0105aa401`, only the scheduling advisory’s document type changed, in the list and detail files. The other 36 release files matched byte for byte. [Advisory decision](../../model/jobs/inputs/document-review-ct-5h04-20261205.jsonl)

The initial production check found missing originals and metadata and refused the unregistered capture and filename inputs. The appearance table already had a registered copy with the reviewed checksum and size. [Initial verification](../../model/jobs/release-causes/evidence/158b06ef941b-30c1526a9692/followup-verification.json)

## December 5 production staging

Production storage now holds all 236 committee originals, their acquisition receipt and the advisory correction. A full readback verified the content hash, size and media type of all 238 objects. A separate check opened a PDF statement, a Word statement and the corrected meeting notice through the file URLs used by the archive reader.

Congressional Tech commit `85285dc56d8657068dc57737f534ed0d6fa1419f` replayed the staged receipt against the registered inputs. The replay added 236 distinct keys to each table, with zero overlap, and reproduced both reviewed Parquet inputs byte for byte. The producer registered the following new production snapshots.

| Input | Rows before | Rows after | Registered snapshot |
|---|---:|---:|---|
| Captures | 4,225,435 | 4,225,671 | `1272506179038806442` |
| Filename readings | 2,866,740 | 2,866,976 | `616387108223762938` |

The archive rebuilt from those snapshots and the registered appearance input. The resulting release ID was `30c1526a96928bee31e93e9e6d4039efa466589e1ec64c32e88d971f82898e7c`. All 38 release files matched the reviewed files byte for byte.

The production gate passed all 39 reviewed change groups, with zero refusals and zero waivers. It checked nine producer tables. The archive origin and public manifest both served `158b06ef941b` with ETag `a8cc2a0ff7be01bb998e8aefee4413c7` before and after the gate, at 12:42:14 and 12:45:15 UTC. The verified build and gate ran on the local `codex/archive-ticket-followups` branch. At verification, remote `main` was `f623d36af2ac`. Production staging used a checkout containing the verified producer and gate commits. At 12:54 UTC the release operator rechecked the approved base and ETag. The release procedure qualifies and switches the search index before the conditional archive commit, then checks the hosted reader and live integration. [Production verification record](../../model/jobs/release-causes/evidence/158b06ef941b-30c1526a9692/production-staging-verification.json) · [Ticket](../../.tickets/ct-3qyj.md)

Archive and body-text staging finished at 13:41 UTC. The staged archive names the approved candidate and its expected predecessor. The official text export contains 320,020 rows. It includes the body text of all 217 new PDFs. The 19 Word originals have document records and downloadable files. Their body text is absent from full-text search. [Word extraction follow-up](../../.tickets/c3p-19ma.md)

### Production search capacity

The production search host had 26.12 GiB free at preflight. The candidate adds 236 documents. All 320,882 existing records retain the same titles, selected files, dates and committee filters. A private build with the current and previous indexes available needs an estimated 58 GiB free, including prepared documents and compaction space. The owner approved retiring the older `679a31123e4d` search index after verification of its recovery inputs, with the currently live `158b06ef941b` retained for immediate rollback. All 256 prepared document files and 256 passage files for the older `679a31123e4d` index have verified recovery checksums. Each older passage file shares its bytes with the corresponding `158b06ef941b` file. The operator reverified all 512 recovery files and retired the older native index. Free space increased by 38.48 GiB to 64.60 GiB. A future restore of that generation requires an index rebuild.

The December 5 scheduled publisher separately refused to release output that lost person and witness keys. The approved candidate preserved those keys. The scheduled run has its own follow-up. [Scheduled publication ticket](../../.tickets/c3p-ffq0.md)

## Publication and hosted verification

SpicyEngine preserved every incumbent document and indexed 236 additions, including 520 new passages. The private build held 321,118 documents and 10,875,159 passages. The initial hybrid query for “housing finance” exceeded 30 seconds. Compaction retained all documents and reduced the document index from 1,256 segments to one. All ten paired search comparisons then passed. Production checks reopened 11 saved citation pages, five bookmark versions and nine historical hearing URLs. The operator tested rollback and retained the previous release in the `spicyengine_previous` schema.

At 16:21 UTC, public search served `30c1526a9692`. The release operator then verified the staged archive, the staged body-text checksum and the unchanged live predecessor ETag at the origin. The conditional commit selected the approved release and promoted its text export. [Archive publication workflow](https://github.com/civictechdc/congressional-tech/actions/runs/47541516742)

The reviewed website change passed the protected merge checks and deployed at commit `95f585d418532e008065c05aaf2930652a854b6d`. The deployed JavaScript matched the locally qualified build byte for byte. [Banking website pull request](https://github.com/civictechdc/congressional-tech/pull/309) · [Pages deployment](https://github.com/civictechdc/congressional-tech/actions/runs/47540362733)

A real browser followed the public archive pointer and opened all three Dodd witness cards on the deployed website. The February 4 card opened its verified archived PDF. The Madoff card and February 5 advisory showed the committee’s original links and explained the hearing discrepancies. Both withheld a verified member-statement association. The advisory displayed “Meeting Notice.” The Madoff card was still loading at the first check. A full retry and an independent direct visit both passed. [Closed website ticket](../../.tickets/c3p-0koj.md)

The hosted Congress Explorer reader reopened the same three saved originals, resolved the verified citations and refused the incorrect Madoff hearing attribution. Both the reader and the public website confirmed hearing print `CHRG-111hhrg66029`, September 15, 2010, the House Committee on Homeland Security and Serial No. 111-79. A separate pre-existing display issue affects postponed witness listings. [Postponed listing ticket](../../.tickets/c3p-df62.md)

The live SpicyRegs integration completed at 16:33:03 UTC. Both its live tests and its catalog merge-and-rollback probe passed. [Live integration](https://github.com/mikewolfd/spicy-regs/actions/runs/47541733067) · [Production publication evidence](../../model/jobs/release-causes/evidence/158b06ef941b-30c1526a9692/publication-verification.json)

## Banking statements and identities

The committee listed 217 distinct statement addresses on named members’ cards. A separate review of 699 retained hearing pages found 19 more addresses on cards labeled “Chairman Crapo.” The 115th Congress committee roster identifies Mike Crapo as Banking chair. The original page, file address and card location identify each statement. His statements do not establish that he testified. [Chairman cards](../../.tickets/ct-epye.md) · [Directory links](../../.tickets/ct-i7av.md)

All 236 addresses led through retained Banking download pages to distinct committee files. The selected archive lacked those files. The review retained the committee’s download action, destination, HTTP receipt and SHA-256 for each new original. The local receipt writer and normal capture and filename producers processed 217 PDFs and 19 Word files. The combined model inputs added exactly 236 distinct rows to each of the capture and filename tables. Every new row matched its producer output across all columns. [File coverage](../../.tickets/ct-3qyj.md)

| Finding | Files | What readers can conclude |
|---|---:|---|
| Author and hearing corroborated | 228 | The document can be credited to the member’s statement at the reviewed hearing. |
| Different hearing | 6 | All six are Dodd cards. For example, the January 2009 Madoff link opens April 2008 mortgage-market remarks. The original link and explanation remain available. |
| Related executive session | 1 | Mark Kirk’s remarks concern the Cohen nomination taken up during a break in the oversight hearing. |
| Author unresolved | 1 | The October 29 Bennet card links to an unsigned three-page document. The official record confirms the markup. Attribution of the text remains open. |

The committee filename `DoddOpeningStatement2.pdf` led the first build to classify a May 30, 2008 scheduling advisory as an opening statement. Its first page lists nominees, the hearing room and the June 3 session. The official hearing print confirms the nominees. The reviewed document decision selects `meeting-notice` for these exact bytes. The other five Dodd documents are genuine opening statements for different hearings. Readers can find them through the archive’s general statement filter while their original, incorrect hearing links remain qualified. [Advisory review](../../.tickets/ct-5h04.md) · [Official nomination hearing](https://www.govinfo.gov/content/pkg/CHRG-110shrg50404/pdf/CHRG-110shrg50404.pdf#page=1) · [Published filter decision](../../.tickets/ct-isnv.md)

The model binds a review to the observed hearing page, page digest, author label and card location. A regression reproduced another card inheriting the first card’s review when both used the same download address. The corrected rule retains the confirmed link on the original card and leaves the reused link unreviewed on the other card.

The file screen checked first pages or opening paragraphs across the full set. For unclear cases, reviewers consulted hearing transcripts, committee releases or the rendered scan. Two Shelby PDFs required visual inspection. The March scan prints March 26. The official March 24 hearing reproduces Shelby’s named statement on printed page 44, so the hearing link is supported and the date discrepancy is retained. [Wrong-hearing ticket and evidence](../../.tickets/ct-reul.md) · [Official hearing, printed page 44](https://www.govinfo.gov/content/pkg/CHRG-111shrg53085/pdf/CHRG-111shrg53085.pdf#page=48)

All 236 canonical files appear in the candidate. Exactly 228 have a verified member-statement association, and none of the eight exceptions received one. Nineteen new records carry the member-statement role for Mike Crapo. His appearance and hearing counts both remain two. The complete before-and-after comparison preserved every previous witness identity, roster link, person attendance count and organization appearance count. Prepared testimony stays at 63,147 documents. The repaired hearing `CHRG-111hhrg66029` still has the September 15, 2010 date, House Homeland Security committee and serial number 111-79.

The 28 source occurrences of a standalone “Retired” label select 17 directory card records for four people. The reader shows the status separately from the name. It preserves the source label, the person key and the witness key. The directory adds 436 links to a member’s statement at the exact hearing. Each existing witness roster link keeps its previous target. [Retirement labels](../../.tickets/ct-f0m8.md)

## Readability and recordings

The readability checker can now replay a previous checker’s results against the retained originals. The frozen replay checked 201 earlier observations over 195 originals. It recovered 192 usable bodies and preserved the outcomes for the encrypted PDF, corrupt PDF and empty HTML. Resuming with outstanding current-checker evidence stops before publication. [Readability replay](../../.tickets/ct-mx67.md)

All 55 recording players reviewed remain in the published archive. The evidence supports nine hearing matches. For 42 players the frozen calendar had no plausible same-committee event. The other four calendar events concerned different business. Each unassigned player remains available as source evidence. [Recording reconciliation](../../.tickets/ct-z69j.md)

## Hosted reader and search

For two Georgia postal letters, the reader can now return a verified same-release prepared page when PDF extraction fails. It retains the original error. Both letters opened through a locally hosted reader against the live archive. Production acceptance requires deployment and repeating those two calls at the hosted endpoint. [Reader ticket](../../.tickets/ct-s9jm.md)

Production logs tied intermittent search failures to an unavailable query embedding. A real-socket regression showed that the retry could take a second stale connection from the same pool. SpicyEngine now opens a fresh connection within the remaining request deadline. The fix is on `codex/ct-g05y-encoder-reconnect` at `ace52a194875`. The focused suite passed 117 tests. A hosted sample passed 24 queries before deployment, which establishes a control only. The historical logs identify the failed service but cannot establish the state of the individual socket. [Search ticket](../../.tickets/ct-g05y.md)

## Ticket disposition

Banking statement staging (`ct-3qyj`) closed after the production gate passed. Five other original tickets closed after their local checks — `ct-mx67`, `ct-z69j`, `ct-epye`, `ct-i7av` and `ct-f0m8`. The two hosted repairs (`ct-s9jm` and `ct-g05y`) remain in progress. The newly discovered wrong-hearing and scheduling-advisory tickets (`ct-reul` and `ct-5h04`) closed after verification on the final candidate. The two operational issues below remain open.

## Build custody

Two simultaneous local builds opened hard links to the same verified inputs. When either build cleaned up a link, the other saw a changed inode timestamp and rejected its output. An independent reproduction failed with shared originals and passed both serially and with separate checksum-matched copies. The final build used checksum-verified copies of the pinned local inputs, including the SpicyRegs and RefSpec tables and the advisory decision. The general concurrency decision remains open because replacement or modification of a selected input must still cause refusal. [Build concurrency ticket](../../.tickets/ct-z0zp.md)

## Separate reader performance issue

Opening the documents section of Christopher Dodd’s person profile reached the ten-second query deadline at both tested result limits on the published and candidate data. A direct person lookup succeeded on both releases. Exact document lookups still allowed the review to verify the person associations. The broad profile query has a separate open performance ticket. [Person documents lookup](../../.tickets/ct-5kse.md)
