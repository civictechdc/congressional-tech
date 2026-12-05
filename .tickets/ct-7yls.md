---
id: ct-7yls
status: open
deps: []
links: []
created: 2026-12-05T19:02:17Z
type: task
priority: 3
assignee: mikewolfd
parent: cbwt-816w
tags: [archive-release, document-metadata, body-text]
---
# Carry reviewed Word cover dates into archive metadata

Six Word originals split into independent archive records now have source-verified hearing dates, while the ordinary archive still has empty date and meeting fields. Carry exact document dates from retained evidence and use meeting keys only where publisher evidence identifies the file's occurrence.

## Design

Reuse ordinary document date precedence with an input pinned to the retained Word body and its reviewed cover. Keep the source date and its evidence separate from any meeting association. Reuse existing exact witness attribution for an independently verified publisher file-to-occurrence link.

## Acceptance Criteria

Publish the six reviewed document dates with content provenance. Preserve existing document identities, source URLs, citation text and unrelated rows. Require exact publisher evidence before adding a meeting link, and report unavailable meeting keys separately.


## Notes

**2026-12-05T19:02:38Z**

The split archive candidate has six independently identified Word bodies, each with empty `document_date` and `meeting_keys`. The source-cover dates are Grassley 2011-04-06, Weahkee 2011-09-22, Roubideaux 2012-03-08, Gover 2012-05-24, Washburn 2012-09-14, and Holtz-Eakin 2016-06-15. Independent full-body and cover evidence is linked in [ct-wxn9's Word review](../model/jobs/inputs/alternate-word-originals-30c1526a9692/REVIEW.md), and the release-bound six-row cross-check is `.cache/archive-release/reviews/word-hearing-metadata/audit.json` in the main checkout.

The ordinary archive already ranks content dates from readings, linked meetings, GovInfo MODS, and filename evidence in `model/sql/document-normalized.sql`. The current shared Word text reader populates the body text and native rendition, without generating a date fact. The existing title override registry does not hold dates. The separate hard-coded cover corrections consume specific printed hearing formats and corroborating package dates. Extending those printed package rules to Word would conflate the file's content date with the identity of the entire printed record.

The exact [Holtz-Eakin House witness XML](https://docs.house.gov/meetings/BU/BU00/20160615/105063/HHRG-114-BU00-WList-20160615.xml) matches frozen SHA-256 `7cc36146164d6abf14da019df68b5334e525d7a6dac7a617f02749c057f7e28e`. It names him as a witness at event 105063, House Budget's June 15 hearing “Congressional Budgeting: The Need for Fiscal Goals.” Neither it nor the [official House event page](https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID=105063) identifies his Word attachment. The House's separately served Word copy matches the retained DOCX checksum. Reuse `document-witness-attributions.json` when an exact source file-to-witness occurrence link has been independently documented. It joins the exact body hash and publisher URL to an explicit event, source-record hash and native witness locator.

Gover, Washburn, Weahkee and Roubideaux each have a named witness in their official printed hearing metadata. These records already carry the matching publication's held date. In the frozen archive their occurrences are keyed to GovInfo packages and have no numeric event ID. The four packages are `CHRG-112shrg76708`, `CHRG-112shrg78677`, `CHRG-112shrg73817` and `CHRG-112shrg75828`, respectively. These printed hearing identities do not make the independently retained Word statements editions of those hearing prints. [Gover print](https://www.govinfo.gov/app/details/CHRG-112shrg76708) [Washburn print](https://www.govinfo.gov/app/details/CHRG-112shrg78677) [Weahkee print](https://www.govinfo.gov/app/details/CHRG-112shrg73817) [Roubideaux print](https://www.govinfo.gov/app/details/CHRG-112shrg75828)

Grassley's Caucus hearing has an independently corroborated official date and title. The frozen event and witness tables provided no numeric meeting key for that exact proceeding. [Caucus transcript](https://www.drugcaucus.senate.gov/wp-content/uploads/2022/11/4-6-11_-_Dangers_of_Synthetic_Cannabinoids_and_Stimulants.pdf)

**2026-12-05T19:03:11Z**

Machine-readable [source-backed cover dates and hearing evidence](../model/jobs/inputs/split-word-hearing-metadata-66fa80fe97a6/review.json) bind each exact Word body and archive key to its capture and visual cover. The package links are evidence about the hearing. Every public meeting key remains unset. A separate body-keyed content-date input for the normal model, with provenance, is the scoped improvement tracked here.
