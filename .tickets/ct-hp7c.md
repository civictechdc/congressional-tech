---
id: ct-hp7c
status: open
deps: []
links: []
created: 2027-01-01T08:56:00Z
type: bug
priority: 1
assignee: mikewolfd
---
# Prevent non_person_reason / classify_witness from dropping real Members and named witnesses with committee or agency prefixes

PR #445 (`6c0ecb79`) and `spicy_docs_persons 0.1.8` (PR #449, `b9bf7bb3`) introduced `classify_witness()` in `packages/congress_api/src/congress_api/lake/appearance_records.py:408-416`, which marks any witness whose raw upstream `name` triggers `spicy_docs_persons.non_person_reason(name)` as `witness_type = 'record_material'`.

## Observed Defect (Candidate `a2b5997d7310`)

Upstream Congress.gov / GPO witness strings that combine a committee, chamber, or agency title with a named individual trigger `_ORG_TIER1_PHRASES_RE` (`'organization'`) in `non_person_reason()`, causing `classify_witness()` to classify real people as `record_material` and `model/sql/witness-member-facts.sql:41` to exclude them from Member matching and `people.parquet`:

- **10 cleared Member `matched_bioguide_id` / `match_basis` rows** on real sitting Members whose raw strings include a committee or chamber title (e.g. `"Permanent Select Committee on Intelligence The Honorable Porter Goss"` [`G000336`], `"Committee on Ways and Means The Honorable William M. Thomas"` [`T000188`], `"Committee on Energy and Commerce The Honorable Joe Barton"` [`B000213`], `"Gus Bilirakis U.S. House of Representatives"` [`B001257`], `"Committee on Government Reform The Honorable Tom Davis"` [`D000136`], plus `S000244`, `Y000031`, `G000289`, `U000040`), dropping real appearances (e.g. `2004-03-24`) from `people.parquet` date bounds.
- **Named non-Member witnesses** inside `people.parquet` retired keys whose raw string prefixes an agency/organization before an honorific and person name (e.g. `person_key=01a190901fb09332`, `"U.S. Department of Veterans Affairs: Hon. Robert T. Howard"`).

Accepted as a tracked defect on release `a2b5997d7310` so Ring-0 public contact masking (PR #447), recording FK enforcement (PR #447), and impossible date/Congress bounds (PRs #443/#445) ship without delay.

## Acceptance Criteria

1. Update `spicy_docs_persons` (`non_person_reason` / witness parser) and/or `classify_witness()` so compound strings containing an explicit honorific or named person alongside a committee, chamber, or agency prefix/suffix (e.g. `"Committee on ... The Honorable <Person>"`, `"<Agency>: Hon. <Person>"`, `"<Person> U.S. House of Representatives"`) are NOT classified as `record_material`, while pure organizations/dates/headers (`"American Consulting Engineers Council"`, `"April 20"`, `"Fate Therapeutics"`) still classify as `record_material`.
2. Add regression tests in `spicy_docs_persons` and `congressional-tech` covering all 10 affected Member strings plus `"U.S. Department of Veterans Affairs: Hon. Robert T. Howard"` and negative controls for pure org/date headers.
3. Bump `SOURCE_PARSER_VERSIONS` in `appearance_records.py` and confirm Member `matched_bioguide_id` and `people.parquet` appearances are restored on the next archive build.
