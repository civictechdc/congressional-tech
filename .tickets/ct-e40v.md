---
id: ct-e40v
status: open
deps: []
links: []
created: 2026-12-05T18:02:10Z
type: feature
priority: 3
assignee: mikewolfd
parent: cbwt-816w
tags: [archive-release, word, hearing-metadata]
---
# Qualify hearing question attribution stored in Word section headers

In retained document d6dedc0f85d89c190f60c33e2859a7df8ff181b10075cba97c62a756259fd368 the congressional hearing staff placed question number, topic, hearing, primary member and committee in section-header tables. The searchable body contains the questions and Coast Guard answers. The labels remain visible in the original. The first rendered page identifies the aerial cocaine eradication question and Charles E. Grassley. The source records six question headers and also names Dianne Feinstein. Retained original and first-page image are in the main checkout under .cache/archive-release/reviews/cbwt-816w/inputs/originals/<sha> and independent/render/pdf/<sha>.png under the same review. First page visually inspected December 5, 2026. Frozen text v15/v16 support unpaginated body search.

## Acceptance Criteria

Recover header text with source section or header relationships, account for inherited and repeated headers, preserve links to the correct question and source document, and demonstrate attribution search for both members. Qualify independently against originals before proposing any additional public data change.


## Notes

**2026-12-05T18:11:23Z**

### Source evidence

The retained Coast Guard Word file matches SHA-256 `d6dedc0f85d89c190f60c33e2859a7df8ff181b10075cba97c62a756259fd368` and archive link key `d6dedc0f85d89c19`. Its native section table defines six main-story character-position ranges. Each has a locally defined odd-page header with its own question, topic, hearing, primary member and committee cells. The even slots contain a PAGE field with no displayed value, and the first-page slots are blank. The same odd header repeats across continuation pages 4 and 8 in the independent rendering. The page numbers below refer to that rendering. [Publisher original](https://www.drugcaucus.senate.gov/wp-content/uploads/2022/11/USCG_Ray_6_1153057_Final.doc)

| Question | Main-story character range | Topic | Primary member | Rendered pages |
|---|---|---|---|---|
| 1 | 0–956 | Aerial Cocaine Eradication Program | Charles E. Grassley | 1 |
| 2 | 956–1767 | Major Players | Charles E. Grassley | 2 |
| 3 | 1767–6887 | Interdiction Efforts | Charles E. Grassley | 3–4 |
| 4 | 6887–8835 | Plan Colombia | Dianne Feinstein | 5 |
| 5 | 8835–11000 | Increased Cocaine Seizures | Dianne Feinstein | 6 |
| 6 | 11000–14416 | Cocaine Transits | Dianne Feinstein | 7–8 |

All six header bindings match the independent eight-page render and unique anchors in the qualified v16 body. The native character ranges are half-open UTF-16 positions. The evidence stores the header-story span, source digest and separate normalized-text offsets for each question. A planted cross-member binding failed the rendered-source check. See the native section and header tables in [MS-DOC PlcfSed](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-doc/68a959a6-11e0-4f3e-9a99-76ca8cc4dddc) and [MS-DOC Headers](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-doc/8465bee7-6c79-45a9-812e-58b0c5fd6cdc).

The same five-label shape occurs in `QFR_Responses_CBP_Owen.docx` at body `40743fd1aa01431c5a48ff40a02230ffdaf42375bb6e59fb4c16df2d8cba05f1`. Its four Word sections directly select `word/header2.xml`, `header5.xml`, `header8.xml` and `header11.xml`. The first three identify Grassley and the last identifies Feinstein. The bounded inventory covered the 98 binary DOC and 407 DOCX originals in the retained Word audit. One other DOC received a header-text-only check because its stored section range ended without a section marker. Its header text contained no matching labels. The two RTF originals were outside this structural check.

### Integration decision

Use a separate, versioned question-row input to the existing search and citation pipeline. Keep the original digest and native source locator with each observation. A search row needs the archive link key, section ordinal, native section and header references, resolved header type and origin, literal question number, topic, member, hearing and committee. Apply the real Word header inheritance rules before qualifying a row. Deduplicate page repetitions by the qualified question row. Bind any final snippet to an independently matched span and hash in the approved body reading.

The present body export contains one text row per saved file. Detail facts come from filename readings, and the MODS appearance reader's `record_material` rows describe print-list occurrences without question/topic spans. The passage index currently reads body or title excerpts and supports committee and citation filters. It needs a separate question-row input to preserve the member-to-question association. [Body export](../packages/viewer_publication/src/viewer_publication/body_text_export.py) · [Display facts](../model/sql/source-annotations-facts.sql) · [Passage fields](../packages/viewer_publication/src/viewer_publication/passage_keywords.py)

The offline section-index probe found Grassley for questions 1–3 and Feinstein for 4–6. A flattened document row also matched Grassley with “Cocaine Transits,” which belongs to Feinstein. The section index returned zero matches for that false association. Evidence is under `.cache/archive-release/reviews/ct-e40v/` in the main checkout, including `question-evidence.json`, `native-sections.json`, `recurring-docx.json`, `cohort-check.json` and the render crops. The prototype establishes the required search unit. Archive integration and user-facing acceptance remain open.
