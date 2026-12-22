---
id: hpc-q8aj
status: open
deps: []
links: []
created: 2026-12-22T04:46:53Z
type: bug
priority: 2
assignee: mikewolfd
tags: [senate-pages, meeting-links]
---
# Resolve verified same-host canonical URLs in senate-page-candidates

Prevents WordPress/CMS duplicate alias URLs on Senate committee sites from tying with their own canonical hearing page and unlinking hearings, witnesses, and recording matches. In scheduled run 50967039646, fetching banking.senate.gov/hearings/hearings-protecting-americas-ai-advantage-oversight-of-us-export-controls/ (WordPress post ?p=33902 with rel=canonical pointing to /hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/) tied the canonical URL on event 338900, unlinking document 4846a61bca97e6a9, witness ccaa5918ccbed7e4, and committee_page recording match 52c929f85664121c.

## Acceptance Criteria

Audit <link rel=canonical> values across all 20 Senate committee hosts in retained html_metadata readings to exclude generic homepage/directory canonicals, collapse verified same-host hearing canonicals into one page_key in senate-page-candidates.sql without extending selected_readings lifetime, add a regression test in test_meeting_semantics.py, and confirm event 338900 preserves its page, witness, and recording match.

