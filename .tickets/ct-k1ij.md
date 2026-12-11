---
id: ct-k1ij
status: closed
deps: []
links: []
created: 2026-12-11T21:30:41Z
type: bug
priority: 2
assignee: mikewolfd
---
# Unify source-confirmed Tammy Barlet and W. Ron Allen witness profiles

The witness directory groups by name and organization. Separate supported biography groups blocked each other during review, and one unrelated appearance with no public owner blocked an otherwise verified destination.

## Acceptance Criteria

Link the seven reviewed Barlet appearances and the two event 100520 Allen roles to their approved profiles. Preserve the existing Allen destination appearances, other witness assignments, role evidence, and all historical keys. Verify the exact delta against the selected archive.


## Notes

**2026-12-11T21:34:49Z**

The original files and review are documented in docs/recovery/reviewed-witness-pairs.md. The checked-in independent replay qualifies exactly four Barlet and one Allen current moves. It reports three superseded Barlet rows whose person key follows the current appearance. Archive promotion and same-release reader verification are tracked separately from the code change.

**2026-12-11T22:31:55Z**

Archive 70837f792cbea5e18c45639502ba3d4b6cc951427fea87f0b1d1888c25c0059d went live at 22:28:25 UTC. The full comparison found exactly five current person changes and three inherited assignments on superseded records. The reviewed sources, document links, and nine historical appearance redirects were checked. All seven reviewed Tammy Barlet appearances open profile 012ef4bfddf4f8c6. Both roles at House event 100520 open W. Ron Allen profile ea56fc31f49abfb6, with all nine previous appearances still linked. Published site navigation and mobile views, hosted exact appearance and document lookups, and search and body text passed on the selected release. [Identity pull request](https://github.com/civictechdc/congressional-tech/pull/343) · [Publication workflow](https://github.com/civictechdc/congressional-tech/actions/runs/48889187331)
