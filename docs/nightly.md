# The nightly, on one page

**On a normal day you do nothing.** The archive captures, builds, checks itself and publishes in
GitHub Actions. If something needs you, an issue labelled `ci-failure` opens and links here. No
issue means the night went through.

## What runs

| Step | Workflow | When (UTC) | Takes |
|---|---|---|---|
| Capture new source pages into raw storage | `capture-archive.yml` | scheduled 03:23; GitHub starts it between 10:40 and 12:10 | about 25 min |
| Ingest, build, check, publish, flip the live pointer | `archive-jobs.yml` (`publish`) | right after the capture, whatever its result | about 30 min |
| Confirm the hosted MCP serves the new release | last step of the publish job | | under 5 min |
| Open or close alert issues; flag a nightly over 30 hours old | `ci-alerts.yml` | after each run, and 14:37 | seconds |

Both production workflows check out the newest commit of main whose push validation passed, so
an untested commit never runs against production. Changes reach main through pull requests.

A stopped night publishes nothing: the live release stays exactly as it was. Raw captures are
kept either way, and the next night picks up everything that waited.

## Prepare the cited search pilot from a publisher run

When `ARCHIVE_CITED_SEARCH_HANDOFF` is enabled, the publisher records
`cited-search-pin.json` beside the run evidence after staging the archive and
body text. The file names the exact release and text export the producer can
replay. Recording it leaves the selectors alone. The normal Engine sync and
pointer promotion follow their existing gates.

Use the pin from the approved run with the existing Engine preparation command.
Reuse the retained files when their checksums match.

```sh
.venv/bin/python -I -m viewer_publication.spicyengine_release \
  --root "$CANDIDATE_ROOT" --pin "$CITED_SEARCH_PIN" \
  --source-dir "$RETAINED_ARCHIVE_INPUTS" --cited-authorities
```

The publisher exports input evidence. The Engine release owner qualifies the
prepared dataset and controls the search switch. See the
[producer instructions](../packages/viewer_publication/README.md#prepare-cited-search-for-executive-order-13747)
for retained bill XML, prior links, and the prepared read report.

## When an issue opens

Open the run the issue links, then the failed step's log. The last lines say why.

| What you see | What it means | What to do |
|---|---|---|
| **Capture archive sources** failed | A source site or storage refused a request. Receipts already saved are kept. | Nothing, usually: the publish still runs on what was saved, and tomorrow's capture closes the issue. To retry now: `gh run rerun <run id> --failed`. |
| Publish log line starts `data-only night: the candidate differs from the live release in …` | A merged change altered the model's definition (its pull request carried a "definition change" notice). The night waits for a person to say the differences are intended. | [Write a cause record](#writing-a-cause-record). |
| Publish log line starts `data-only night:` with anything else (rows removed, more change than the new receipts explain, a live link that would open another file) | The data moved in a way the publisher will not accept by itself. | Read the listed reasons. For `removed keys`, the run's `release-gate.json` names up to 20 of them under that file's `removed_keys`; each is a row of the live release, so look it up there. Right: [write a cause record](#writing-a-cause-record). Wrong: leave it stopped and file a ticket; nothing was published. |
| `link rule:` … `vanish`, `not published keys`, `not checked` | The candidate would break links the live release serves. No record can pass this. | A code or data fault. File a ticket; the live release keeps serving. |
| `producer proof:` | A lake table's history does not trace to committed code, usually because something wrote to it outside the nightly. The night stops before it appends anything, so the table is as that writer left it. | File a ticket with the line. Do not write to production tables by hand (below). |
| `ReadTimeout`, `503`, `SlowDown`, a runner that vanished | Storage or GitHub hiccup. | `gh run rerun <run id> --failed`. |
| **Confirm the hosted MCP serves the selected release** failed | The release is live and correct; the MCP has not picked it up. | Re-run that job. Still failing: `curl https://congress-explorer-mcp.mdeeb.workers.dev/ready`, and redeploy `apps/explorer_mcp/cloudflare`. |
| **Nightly archive is stale** | No capture or publish finished in 30 hours. | Check both workflows are enabled in the Actions tab and the two switches below. Start one: `gh workflow run capture-archive.yml --ref main`. |

Each issue closes itself on the next successful run.

## Writing a cause record

The one manual step. A cause record is your signed statement that a night's differences are
right; the publisher reads it on the next run and publishes. The tool copies the stopped run's
findings into the record's shape and refuses a night no record could pass.

```
gh run download <run id> -D /tmp/night
.venv/bin/python -m viewer_publication.cause_record draft --evidence /tmp/night \
    --ticket ct-xxxx --cause "why these differences are right"
```

Add `--correction "why each live link may open its new file"` if it asks. Read the record it
wrote under `model/jobs/release-causes/`; if you edit it, run `… cause_record pin`. Open a pull
request with the record, its evidence file and `model/jobs/publish.json` and merge it once green.
When a document keeps its address and loses its primary download, name the reason for the
withdrawal. The record lists each affected key or address and its prior file hash. An empty
primary requires a matching entry in `model/registries/unusable-downloads.json`.
Production only runs a commit main has validated, so wait for main's own validation of the merge
(about 20 minutes), then `gh workflow run archive-jobs.yml -f operation=publish --ref main`.

The re-run does not rebuild: the publish job keeps the built candidate and, when nothing new was
captured in between, resumes it at the checks (its log says "Resuming the kept candidate"). If new
captures arrived first, the candidate changes, the job builds fresh, and the record no longer
matches: draft it again from the newer run.

## Switches

Repository variables, under Settings → Secrets and variables → Actions:

- `ARCHIVE_CAPTURE_ENABLED`: `true` lets the capture run. Anything else pauses it.
- `ARCHIVE_NIGHTLY_DISABLED`: `true` pauses the publish. The capture keeps saving.

## Rules that keep it boring

- Merge nothing to main while a capture or publish is running (`gh run list --limit 5`).
- A pull request merges only when its **merge-gate** check is green. That check waits for the
  real validation and fails if any of it failed; it also passes pull requests that need no
  validation (tickets, docs). The rule is `.github/rulesets/main.json`. Repository admins can
  still push tickets and docs straight to main, and can override with `gh pr merge --admin`.
- A pull request that changes the model's definition says so in its checks. Expect the next
  night to stop for a cause record, and merge it when you have time to write one.
- Do not write to production lake tables from a laptop. To add data, put the receipts in raw
  storage and let the nightly ingest them (or start it: `gh workflow run archive-jobs.yml -f
  operation=publish --ref main`). The hosted jobs wait their turn behind each other; a local
  script does not, and the nightly refuses a table it left behind.
- Do not loosen a gate to get tonight's release out. Write the record; change the gate in its
  own pull request with its reason.

## Where things are

- Each run's evidence: the `archive-publish-evidence-<run>-<attempt>` artifact. `release-gate.json`
  is every difference from the live release; `data-only-night.json` is what the publisher
  accepted without a person.
- How the gates decide: [docs/releases/README.md](releases/README.md).
- The live release: the pointer the `ARCHIVE_POINTER_URL` variable names.
