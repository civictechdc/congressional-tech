# Independent check of the 194 document title additions

The frozen committee listings establish which labels point to which documents. Three listing labels give incorrect metadata. Two give a wrong report number and one calls a markup a hearing. The original documents supply corrections.

* The fiduciary rule report cover reads H. Rept. 114-527, Part 1. The listing says 115-527. The paired reported H.J. Res. 88 confirms 114-527.
* The Infant Plan of Safe Care Improvement Act report cover reads H. Rept. 114-548. The listing says 114-543. The paired H.R. 4843 confirms 114-548.
* The Natural Resources Republican staff memo prints “Markup of 8 bills” on page 1 and schedules that markup for September 17, 2025. The link calls it “Hearing memo FCMU.”

[Original report mastheads](images/report-mastheads.jpg) · [Page-specific corrections and title alternatives](replacements.json) · [GovInfo report 114-527](https://www.govinfo.gov/app/details/CRPT-114hrpt527) · [GovInfo report 114-548](https://www.govinfo.gov/app/details/CRPT-114hrpt548)

## Scope and checks

Compared candidate and live detail rows by stable document key. All 194 changed titles fill live nulls. The frozen inputs include 194 SHA-256 verified original PDFs and 120 SHA-256 verified raw listing bodies for the 92 distinct listing URLs in the document source rows. For every changed title, at least one retained HTML anchor matches the original document URL and extracted link label together after resolving relative addresses, government-domain equivalents, and the legacy LIS-to-GPO forwarding address. This establishes attribution. The original documents allow the reviewer to identify errors in the publisher’s own labels. [Inventory](inventory.json) · [Per-document anchor results](anchor-results.json)

A negative control used two real witnesses from the same hearing. The page contains both Tom Boucher and Simone Barron. Swapping Barron's name onto Boucher's PDF fails the scoped link check, while the real Boucher pairing passes. The original PDF's first page confirms Boucher and rejects the swapped name. [Negative control data](negative-control.json)

For the 81 candidate titles naming individual witnesses or members, 79 surnames appear in extracted original PDF text or first-page optical character recognition. Surname agreement alone cannot establish identity. For the two exceptions, Louie Gohmert and H. Morgan Griffith, the frozen House Armed Services listing names each person on their respective file link. The separate frozen Congress.gov meeting JSON supplies the same names and respective member statement files with G000552 and G000568. Their PDFs contain first-person testimony and lack those surnames in extractable text. [Name checks](speaker-check.json)

All 46 “Written Testimony” links occur on a House Transportation and Infrastructure Members’ Day page, and each anchor's surrounding text identifies a member and constituency. A date-specific lookup of those constituencies in the frozen member table returned exactly one representative for each. Forty-five surname spellings agreed. The publisher wrote “Eric Sorenson” on the listing and filename for the remaining document. Its author identifies himself in the PDF as representing Illinois 17. The frozen member table identifies Eric **Sorensen**, S001225, in that seat on January 11, 2024. Retain the publisher spelling with its source. The Sorensen and Bobby Scott PDFs print January 11, 2023, conflicting with the 2024 event. [District checks](district-check.json)

## Remaining source interpretation

* Nine Ways and Means “Advisory” anchors omit distinct headlines printed atop their PDFs. Two “additional information” descriptions point to similar-looking brochures, one titled *Public Buildings Reform & Savings Act of 2015* and the other *Public Buildings Reform & Savings Act of 2016*. Replacements record the first printed page of each body. One advisory filename suggests 2022, although the PDF announces a November 2021 meeting.
* Five reported bills identify themselves on the first page. Their reported version and bill identifiers allow meaningful attributed titles. Two substitute amendments likewise print both bill number and sponsor. The Federal Lands hearing memo's printed subject is “Legislative Hearing on 6 Bills.”
* The six recorded-vote links are real roll-call sheets. One, a4828ade2bb9e39c, prints H.R. 5854 for the Garamendi amendment. The committee listing groups it beneath H.R. 4854, and the original amendment itself names H.R. 4854. A safe label names the Garamendi amendment and the vote, preserving the conflicting numbers as evidence.
* The seven GSA resolution documents range from 2 to 179 PDF pages. The first resolution may cover only one property or project within a larger file. The publisher's collection description is reasonable for those packets.
* Several legislative drafts have an unfilled bill number on page 1, while the listing supplies one. Retain that as a committee attribution where text and meeting context agree.

This review checks raw associations for the whole population and manually inspects a bounded set of printed headings, subjects, identities and number conflicts. The findings cover document identification and titles. The report makes no claim about every fact in all 194 documents.
