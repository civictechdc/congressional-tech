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

