---
id: ct-z0zp
status: open
deps: []
links: []
created: 2026-12-05T04:52:17Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive-release, input-custody]
---
# Resolve input custody refusals when read-only archive jobs share an inode

Two read-only archive model jobs can each verify the same pinned local provenance file and then invalidate the first job by adding or removing the second job’s staging hard link. The first job may finish the model and then exit with `Verified catalog file custody changed` during the final check.

The same diagnostic happened during the archive ticket follow-up and in the ct-qvie predicate comparison. Commit e87206082ae7d624fdf29f08db0e5418bd0e5386 reproduced it using the normal `model_arguments` context in two processes and fixture-only inputs.

The first context held 2 links, the overlap briefly held 3, and the second context’s cleanup returned the count to 2 with a different ctime. Device, inode, size, mtime and SHA-256 all matched. Same-inode overlap exited 2 and 0. Two serial readers succeeded. Two simultaneous readers using independent, checksum-matched inodes succeeded.

The exact fixture and output are in the main Congressional Tech checkout at .cache/archive-release/reviews/ct-304-647d5eda6a56/repair/banking/counts/ticket-followups/input-custody-overlap/run-d6432200/evidence.json. The candidate build used independently cloned inputs as its local workaround.

## Acceptance Criteria

Choose and document the supported policy for concurrent archive jobs that consume identical pointers or shared local inodes. Exercise the same overlapping and serial `model_arguments` workflows against immutable pinned inputs. A supported overlapping run must retain valid checked bytes for both jobs, or report a shared-input conflict before expensive model work starts. Preserve refusals for actual replacement and in-place mutation and verify the workaround using independent checked files. Account for same-process and cross-process callers.
