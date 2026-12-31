# Python development and validation

Use the root `uv.lock` for the maintained Python members. Each checkout gets
its own `.venv`; editable imports must point into that checkout. Python 3.12.13 is
pinned in `.python-version` and checked by doctor. The exact patch matters because
accepted publication receipts bind the runtime; explicit resume must recreate it.
CI and `uv sync --locked` read that pin. A future runtime update is deliberate and
old accepted attempts require their original revision and runtime. The workspace is not a distributable package.

```bash
# Poppler must be exactly the release test-suites.toml pins ([environment.poppler]).
# macOS: Homebrew poppler at that release, held with `brew pin poppler`.
# Ubuntu: build it (dependencies: see .github/actions/setup-python-project):
# .github/scripts/install-poppler.sh ~/.local/poppler && export PATH=~/.local/poppler/bin:$PATH
uv sync --locked
source .venv/bin/activate
python scripts/dev.py doctor
python scripts/dev.py prepare-baseline
python scripts/dev.py inventory
# Names the engine model/docspec-runtime-pin.json pins, from the shared store
# <main checkout>/.cache/docspec-runtime; prints the export line. The first use of
# a new engine adds it with --binary /path/to/docspec (refused unless pinned).
python scripts/dev.py write-local-runtime \
  --limits .github/docspec-local-limits.json --out .cache/local-runtime/runtime.json
export DOCSPEC_JOB_CONFIG=$PWD/.cache/local-runtime/runtime.json
python scripts/dev.py test production-offline
python scripts/dev.py test active-experiment-regression
```

`doctor` checks Python, that the interpreter is this checkout's `.venv`, every
maintained import location, the locked PyArrow version and
the Poppler commands (`pdfinfo`, `pdftotext`, `pdftoppm`) and the `ps` command used by
the PDF memory guard. Each Poppler command's `-v` first line must name the pinned
release: the sniff parser_version hashes those lines, so another release (apt's
24.02, a `brew upgrade`) makes every stored sniff reading look stale. Import and command probes have
bounded timeouts. Missing native commands fail before pytest starts.
The `production-offline` lane also requires `DOCSPEC_JOB_CONFIG`: an explicit
local DocSpec runtime configuration with executable SHA-256, source revision,
platform, build features and a limits file, for the engine this checkout's
`model/docspec-runtime-pin.json` names; the config's own digest is not trusted.
Doctor reuses the client's runtime verifier before starting pytest, and the root
`conftest.py` repeats the checkout and engine checks for direct pytest runs. Missing or invalid setup gives one actionable
error; native checks never silently become skipped. This lane refuses remote or
credential-file configuration before loading it. It neither searches for an
executable nor starts the engine during preflight. CI must supply its approved
runtime; a missing platform artifact remains a setup gate.
`prepare-baseline` may fetch exactly commit
`38f75574d217d3e4908e3f37e0c0906b1090990a` from `origin` when it is absent. It checks
that identity against `content_rule_freeze.json` and verifies the historical
parser SHA256. Test preflight only checks the local object; it never fetches or
substitutes today's parser. The active worker fixture uses development PDFs,
not the held-out sample.

`test-suites.toml` is the maintained lane declaration. `inventory` checks tracked
and untracked nonignored `test_*.py` files throughout the checkout and fails for
unassigned files or missing declared roots. Shared directory roots intentionally
cover new production tests; each experiment test file must be assigned explicitly.
A test lives next to the package, app, or command it checks. `tests/` keeps the
shared capture, catalog, and meeting-inventory suite, plus the fixtures those
tests read.

| Lane | Checks | Boundary |
| --- | --- | --- |
| `production-offline` | Production, package and workflow regressions, excluding `loopback` tests | The Python socket wrapper is an in-process tripwire. Fresh subprocesses are not network-isolated. |
| `native-loopback` | Tests marked `loopback`, including real local servers, spawned workers and Rust transport | Requires an executable `SOURCE_FETCH_BINARY`; skips are reported and do not establish qualification. CI runs every `loopback` test here, so a file with one must sit under its roots. |
| `storage-loopback` | The `loopback` tests of the S3 SDK against local HTTP fakes | No `SOURCE_FETCH_BINARY` needed. A subset of `native-loopback`; no workflow runs it. |
| `active-experiment-regression` | All fourteen experiment test files, including the historical/current PDF worker fixture | Fixtures and mocked evidence; this does not reproduce or qualify the frozen research run. |
| `frozen-reproduction` | Reserved for deliberate historical reproduction | Separate frozen requirements and reviewed experiment protocol; no tests are silently retained-only. The command refuses to run it in the shared environment. |

Run a focused file or node with repeatable `--path`. Pass additional pytest
options after `--`:

```bash
python scripts/dev.py test production-offline --path tests/test_image_tools.py
python scripts/dev.py test active-experiment-regression --path docs/experiments/filename-patterns-20261015/test_pilot_evaluate.py -- -x
```

Hosted validation splits the complete offline lane into six parallel jobs.
Reproduce one with `python scripts/dev.py test production-offline --shard 1/6`.
The index starts at one; all six partitions together cover the full lane once.
Each keeps the same offline wrapper, marker, native prerequisites and failures.
An empty partition fails before pytest, and `--shard` cannot combine with `--path`.
Omit `--shard` to run the full lane. CI installs the locked Node workspace before
the Python reader tests and requires every partition before `validate` can pass.

For fast local iteration on multi-core hosts:
- Run the **full lane** in parallel across LPT-balanced workers with isolated
  `TMPDIR`, pytest cache, and DocSpec workspaces:
  `python scripts/dev.py test production-offline --workers 8`
- Run a **fast smoke subset** (files recorded `<= 5000 ms` in
  `.github/scripts/test-shard-durations.json`, plus any unmeasured new files,
  across parallel workers; explicitly reported as not a full lane result):
  `python scripts/dev.py test production-offline --fast`
  (tune threshold with `--max-file-ms`, e.g. `--fast --max-file-ms 30000`)

The native lane uses the same source-fetch toolchain as the capture workflow:

```bash
rustup toolchain install 1.89.0 --profile minimal
cargo +1.89.0 build --locked --release --manifest-path packages/source-fetch/Cargo.toml --bin source-fetch
export SOURCE_FETCH_BINARY="$PWD/packages/source-fetch/target/release/source-fetch"
python scripts/dev.py test native-loopback
```

The validation workflow runs all three active lanes. The meetings job runs the
production and active experiment lanes before acquiring any source. Both use
`.github/actions/setup-python-project/action.yml`, which installs Poppler,
syncs the lock, prepares the historical object and runs doctor/inventory. The
devcontainer uses the same sync and checks. Native lane success still requires
reviewing pytest's reported skips.

## One engine query, no job file

`query` runs one statement through the pinned engine on the local runtime above,
so a check or a proof is written in the model's own SQL dialect, not DuckDB's:

```bash
# cited.sha holds the binary hashes: a plain key on both sides, and the small side first (it builds).
python scripts/dev.py query --table cited=cited.parquet --table captures=<candidate>/archive-model/evidence/capture_evidence.parquet \
  "SELECT k.sha, c.receipt_key FROM cited k JOIN captures c ON c.sha256 = k.sha"
python scripts/dev.py query --file model/sql/<file>.sql --table <relation>=<file>.parquet --explain
```

Each `--table NAME=PATH` binds a Parquet file, or the exact table pin a `.json`
file holds (`metadata_location`, `table_uuid`, `snapshot`, `schema_id`). Only a pin
on this machine binds: a production lake pin is on the object store and needs the
remote runtime and its credentials, which `query` refuses to open. `--explain`
prints the logical and physical plans and runs nothing; `--explain --analyze`
runs the statement and prints the plan with what each operator did. Rows print
tab-separated in the statement's column order, `NULL` for null, binary as
lowercase hex; `--json` prints the rows as JSON. Name every column once: the
engine returns each row as a map and keeps only the last of two columns of one
name (ct-pyai), so `SELECT k.sha, c.sha` or `SELECT *` over a join is refused.
The engine gets 2 GiB of memory (`--memory-gib`) and 2 GiB of scratch, never more
than the runtime allows. A result must fit the runtime's `max_metadata_bytes`,
and the engine charges it to memory at many times its JSON size (a 2 MiB result
needed over 32 MB), so ask for counts or narrow columns. The client stops a query
after the runtime's `timeout_seconds`, 120 s unless the runtime file sets it.
Nothing is written: the job has no steps or outputs, and the engine plans no DDL
or DML in a query. The job folder is temporary and removed on exit or TERM;
`--work DIR` (new or empty) keeps `job.json`, `engine.log` and, when a limit was
lowered, `limits.json`.
From Python, `congress_api.retention.provenance.query(engine, sql, tables)`,
`query_result` (column names too) and `explain(...)` do the same with any engine.
Large inputs still run under the watchdog (AGENTS.md).

An engine failure (`DocSpecFailure`) starts with the engine's refusal code, then
the statement where the engine names it, then the cause. The code alone does not
mark a memory refusal on either engine, the pinned b0342a7 or the one line ae12bbd:
their `src/error.rs` gives every DataFusion error the code `query` unless an engine
refusal is among its causes. So DataFusion's own memory pool refuses with `query`
and "Resources exhausted: Failed to allocate"; the engine's budget refuses with
`capacity` and "shared memory budget exhausted" or "allocation exceeds admission
granularity" (after "External error: capacity: " when an operator passes it on);
and `capacity` also names a limit that is not memory, "blocking I/O capacity
exhausted". Code that must tell a memory refusal apart reads the text for those
phrases, as `test_the_memory_limit_reaches_the_engine` in
`packages/congress_api/tests/test_provenance_job.py` does.

## One model-only build against a release

To prove a model or engine change on a release's exact inputs, with no publish,
pointer or upload, fetch the spicy-regs tables the model pins, bind this checkout's
model to a completed candidate (plan mode: it checks every pinned input file in
seconds and names each one missing or changed), then run the bound spec under the
watchdog (about 10 GiB and 10 minutes on the full lake):

```bash
.venv/bin/python -I -m viewer_publication.spicy_regs_inputs --model-spec model/jobs/publish-model.json
.venv/bin/python -I -m viewer_publication.archive_model_job --from-candidate <candidate> --build <fresh folder> \
  --runtime <runtime.json>
python3 scripts/archive_watchdog.py --rss-gb 14 --expect-gb 10.1 --start-available-gb 6 --interval 0.2 -- \
  .venv/bin/python -I -m viewer_publication.archive_model_job --spec <fresh folder>/model-spec.json --execute \
  --ledger <candidate>/archive-publish/ledger --expect-release-id <release id>
```

It binds the candidate's daily pins and provenance as the publisher does and
passes the retired-link ledger, so a build of unchanged code reproduces the
release id. A missing input found only after the watchdog has admitted the build
costs the admission wait (24 minutes once), so plan first. The release id does not cover the evidence files: compare those
too. The build folder is kept (about 1.6 GiB); delete it when its result is recorded.
Its result line's `engine_runtime` (also printed before the build, as a
`[docspec-runtime]` line on stderr) names the runtime file, binary and limits it ran under,
each with its sha256, and the limits' values; the publisher seals the same record
into `archive-publish/model-intent.json` and `completed-model.json`, so two arms
can be checked for the same limits. It cannot see limits a job narrows from that
runtime (`provenance.bounded_engine`, as capture staging and queries do), a later
change to the limits file (nothing re-checks it during a run), or the values the
engine actually applies.

## Reading version changes

For bounded text-quality investigations, `lake.body_text.stage` and
`lake.body_text.run` accept `retain_quality_evidence=True`. Each worker attempt
writes its own JSONL file beside the batch diagnostics; retries preserve earlier
attempts. The file records source and parser identity, page starts, extracted
text before cleanup, observation geometry and routing reasons, the existing GPO
cleanup record, retained-text hashes, and the derivation outcome. Raster bytes
are excluded. A worker returns a small file reference rather than putting this
evidence in its control response. Evidence for completed pages survives a later
page failure, and the batch receipt names those files after staged text cleanup.

Retention is opt-in until its storage cost is qualified on the intended inputs.
It changes neither the text nor the reading status. The JSONL schema has its own
identity (`ct-body-text-quality-v1`); it supplies diagnostic observations, not a
claim that a completed reading contains every visible word. A cleanup-policy
change still needs a distinct reading meaning and affected-scope proof before
old rows can be replaced or reused under that meaning.

The November 2026 diagnostic-retention change keeps the existing reading
versions. Review found that the default path changes no extraction, cleanup,
routing, limits or status decisions. All fixed reader-fixture hashes remain
unchanged. A bounded original-backed worker comparison on S017, S055 and S150
also preserves the complete reading, text hash, page offsets and OCR identity
with retention enabled; a fresh S138 OCR attempt verifies actual recognizer
evidence serialization. The 43 focused derivation/producer checks include
failed-page retention, interrupted attempts, distinct retry files and a real
committed batch. This establishes diagnostic equivalence on those cases, not
corpus-wide quality or storage capacity. The refreshed source fingerprints in
`model/reading-version-diagnostics.json` record that decision. The separate
cleanup repair deliberately changes text and needs its own reading version.

The later geometry-diagnostic correction also keeps these declarations. When
an explicitly allowed native-geometry fallback succeeds, CT now retains the
shared reader's offending line, displayed bounds, page number and page geometry
in `native_geometry_details`. These facts previously survived an unrecovered
page failure but were lost after fallback. The source-backed c848 page-one
probe uses a scripted backend and preserves the complete reading with evidence
off and on; it now retains the zero-width `TX ` line and its original coordinates.
All fixed reader-fixture hashes and declared versions remain unchanged; only
the source fingerprints move. The focused regression also excludes unrelated
opaque raw objects. Evidence and independent direct review are under
`repairs/geometry-reconciliation-20261113/` in the main recovery evidence root.
This diagnostic equivalence does not qualify the scripted text or enable OCR.

The 2026-11-15 raw-range diagnostic change also retains the reading versions.
`raw_range_ValueError` still leaves the body pending and writes no reading or
text row. Its optional `raw_read_diagnostic` records a bounded failure phase
and reason, expected and observed byte counts, HTTP status, and range/ETag
checks. Unknown values remain null; keys, URLs, ETag strings and exception text
are excluded. Other error categories, read bounds, cache admission and retry
rules remain unchanged. Native stage tests and spawned workers against a local
HTTP server cover metadata/range mismatches, short payloads and unknown
`ValueError` failures; only their successful controls are committed. A planted
secret is absent from serialized replies and retained outcomes. All fixed
reader-fixture digests match. The updated source fingerprints record this
bounded diagnostic equivalence, not the cause of any historical failure or
qualification of unread source text.

The later 2026-11-15 full-object range fix accepts HTTP 200 only when the
pinned request starts at zero and covers the complete expected object.
Content-Length and ETag must match before reading, and the bounded response
body must have exactly the expected length. A nonempty Content-Range on 200
is refused, including an apparently matching range. Every partial request
still requires 206 and an exact Content-Range. This accommodates origins
that ignore Range, as allowed by [RFC 9110 section 14.2](https://www.rfc-editor.org/rfc/rfc9110.html#section-14.2);
Content-Range has no defined response meaning for 200
([section 14.4](https://www.rfc-editor.org/rfc/rfc9110.html#section-14.4)).
The exact smallest pending object's live diagnostic confirmed a 200 response
with matching length and ETag, rejected before reading the body. That proves
this live failure path, not the causes of the other historical failures.
Tiny local HTTP checks exercise the real read-once cache, public-origin
adapter and completed-text consumer; malformed identity/length, partial-200,
and short/extra-body controls remain refusals. All ten reader declarations,
fixture digests and diagnostic snapshots are unchanged: this changes raw
transport acceptance, not text interpretation. The large repaired transfer
has a separate bounded pilot: one request retrieved all 541,845,812 stored
bytes in 14.2 seconds at 0.637 GiB peak RSS, then a bounded local decode
verified the 575,953,191-byte PDF and expected body SHA. That live response
was 206; HTTP 200 acceptance remains covered by the local consumer controls.

The 2026-11-15 optional geometry-error compatibility change also preserves
declared reading versions. Error accounting discovers `NativeGeometryError`
only when the installed shared reader exports that type. A maintained reader
that reports the general `ExtractionError` therefore keeps its original page
failure instead of losing it to an import error. Typed and untyped failure
controls pass, and all ten fixed fixture digests and declared versions remain
identical. Only the PDF/HTML/XML workspace fingerprints move. This is an
equivalence decision for the installed reader and fixed fixtures, not a claim
that every shared-reader version or historical source produces identical text.
The geometry recovery's separately versioned text remains governed by its
retained source, reader policy, page evidence and accepted selection.

The isolated cleanup integration candidate pins the reproducible vendored wheel
`spicy-docs==0.85.0+gpo.20261113`. Its receipt names the exact source commit and
both changed package members. PDF readings declare the corrected cleanup and
page-routing meaning; composed WARC readings name that new PDF rule. HTML/XML
declarations remain the same, and their fixed fixtures replay unchanged.
The PDF fixture now retains the ambiguous `LEN` and `VACREP180 with DISTILLER`
printing labels. Its changed fingerprint is intentional, as with the retained
`WILDA` and `JACKIE` controls: those labels are not recovered substantive text.

The bounded consumer qualification reads archived originals through the installed
wheel and actual CT workers, commits to a private native catalog, and reads back
text, source/version identity, hashes, offsets and OCR provenance. Its page
strings equal the independently source-reviewed candidate outputs. This proves
the consumer uses the repair; it does not prove that historical readings outside
that cohort are unchanged. Corpus exposure and selective compatibility remain
required before production cutover. No historical readings are restamped by this
candidate, and the paused recovery keeps its original source and dependency pins.

The subsequent markup candidate pins `spicy-docs==0.85.0+markup.20261113`, built
from `ce38a3db` on the retained GPO base. Its receipt verifies every wheel member
against that source and two byte-identical builds. It normalizes ordinary HTML
around local preformatted blocks and qualifies legislative XML by the native
bill DTD or GPO USLM namespace. Generic XML keeps all fields and metadata;
foreign and unknown fields keep boundaries. Raw reconstruction evidence retains
its source whitespace and byte spans.

HTML/XML and their composed WARC declarations deliberately change. PDF's
declaration stays unchanged: its extraction function is AST-identical, the GPO
cleanup module is byte-identical, and the retained native cover reproduces text,
offsets and cleanup records. The six retained markup controls include two
unchanged GovInfo preformatted bodies and four intended prose/metadata changes.
The small local sample does not establish corpus throughput or qualify the
complete non-OCR cohort. Existing readings remain retained; ct-cbkz owns that
measured reparse and selection work. OCR stays paused and refetch stays deferred.

The composed offline recovery candidate now pins
`spicy-docs==0.85.0+ctreaders.20261113.2`, source commit
`cc5baaca34e5da24d35040611da4e26bcd3a936c`. Its vendored receipt verifies the
source and reproducible wheel. HTML/XML and composed WARC declarations change
for explicit encoding evidence, empty internal DTD compatibility, qualified
House amendment cleanup and inline punctuation. Markup readings also retain the
original digest, encoding decision and cleanup record. Existing readings remain
retained; this change does not select the repaired historical cohort.

The PDF declaration stays unchanged. Exact-page overrides are opt-in and bind
source, page and replacement identity; they do not change default extraction.
Request memory samples no longer inherit a previous request's lifetime peak.
Native geometry diagnostics now distinguish `zero_area` and `outside_page`,
while persisted failures retain the established `ExtractionError` family. A
direct comparison of the retained c848 failure confirms every persisted field
matches; diagnostics retain the precise cause. Native/scripted checkpoint
fixtures prove resume mechanics, not real recognition quality. The fixed PDF
sample and existing generic page-reader samples also remain unchanged. These
bounded checks support the unchanged declarations, not whole-corpus equivalence.

The filename producer also hashes the worker source. Its fingerprint
`43a8bbff5938d1d880f5d599e0d53ce06978e57c963917c1eac83b044ed70295`
maps explicitly to the existing catalog version `e6e2699343ebae7fd149702114d58360a3bd62a7331d19db58215edc042aba70`.
The filename parser package, inputs, schema and imported dependency versions are
unchanged. RSS sampling records per-request measurements, while buffered-result,
output-limit, timeout and memory-refusal precedence remain as before. A native
three-filename replay using the original and current worker preserves the actual
worker and staged rows for the introduced/reported H.R. 535 versions and House
Print 52431. Independent direct review and focused worker/failure checks support
this exact equivalence decision. Evidence is under the feed repair directory's
`filename-compatibility/`; this does not establish new filename quality or
requalify old source content.

The new `house_floor_feed` declaration reads retained House Atom feeds as
structured discovery observations. It has its own 64 MiB decoded bound; ordinary
page readers keep their 24 MiB bound. The model preserves each entry/link
occurrence and uses successful feed readings instead of duplicate flattened
generic links. The explicit `lake.readings.stage`/`run` parser is available for
bounded offline work. It is not enabled in the daily job: that path currently
supports only the qualified HTML metadata scope. Adding an optional reader does
not invalidate the existing daily baseline. See [House feed reader](house-floor-feed.md).

An XML recovery candidate is a separate inspection artifact, never an accepted
reading. `python -m congress_api.retention.markup_repair --input ORIGINAL
--sha256 SHA256 --output-dir FRESH_DIRECTORY` preserves original and candidate
bytes, diagnostics, ordered events and text. Altered candidates remain partial
and unqualified even if their XML is well formed. A missing ending is a source
gap; closing tags cannot recover its words. See the exact per-ticket direct
reviews in the retained `coordination/ocr-offline-ticket-matrix-20261113.md`.

The shared quality backport pins `spicy-docs==0.85.0+sourcequality.20261115`,
source `c7d6ded0ff246dad7737c82fe9760e190e456e6a`. Its wheel receipt verifies
reproducible bytes and every package member: it adds shared response-role and
text-measurement modules and extends the shared PDF-byte and error-page helpers.
Existing extraction, markup, OCR and recovery members remain byte-identical to
the prior CT wheel. CT imports the shared measurements and retains its qualified
HTML/XML response policy alias; the new PDF observations have a separate version.

The maintainer retains all reading versions. Exact replay preserves the roles,
reasons and evidence of 411 retained HTML/XML bodies and the five existing
quality-consumer cases. Every reading fixture digest and declared version
matches the pre-change snapshot. Only the locked SpicyDocs identity and its
reported package version change in `model/reading-version-diagnostics.json`.
The retained receipt directory is
`<main checkout>/.cache/archive-release/ocr-recovery-20261113/repairs/shared-source-quality-20261115/`.
This bounded equivalence decision reuses earlier manual source reviews; it
does not certify unread corpus content or trigger recomputation.

The 2026-11-17 Tesseract backport pins `spicy-docs==0.85.0+cttesseract.20261117`
(wheel SHA-256 `ec4ebb122a7b8eb0075747f121a2e7c78a41260c3c35dcf129ad0b518f790e44`).
The wheel adds the upstream recognizer and appends its import to `ocr.py`; all
other existing package members match the previous wheel byte for byte. CT keeps
its model-directory default and uses the upstream import path. On one retained
PDF page the old and shared backends produced the same model and library identity,
text, detections, boxes, and confidence. The PDF, HTML, XML, and House feed fixed
fixtures also matched. The maintainer retains their existing reading versions;
this bounded decision does not establish equivalence for every OCR input or
authorize selection of new results. The wheel receipt is in `vendor/` and the
comparison is under `.cache/archive-release/ticket-fixes-20261117/pdf/`.

The 2026-12-03 pin of `spicy-docs==0.85.0+readers.20261203.5` (wheel SHA-256
`f8521e9bd57b89fcc086eac779483d818cabc141eba7ee709c9cf9098b5f6f43`) is a
deliberate `pdf_text` bump. spicy-docs#103 maps the GPO `BGsddV01` bold minus
glyph to hyphen-minus and moves body-text derivation to `007`; its
`DERIVATION_READS_AS` declares htm, xml, uslm and txt output-equivalent to
`006`, so `html_text` and `xml_text` keep their IDs while `pdf_text` and `warc`
(which names the `pdf_text` ID) are redeclared. All fixed reader-fixture sample
digests are unchanged, so the fixture PDF carries no affected glyph; the
refreshed `model/reading-version-diagnostics.json` records the new evidence.
The opt-in Tesseract and native-spacing recovery versions are not redeclared.
Re-reading PDF bodies under the new ID is part of the full-corpus rebuild.

The `spicy-docs==0.85.0+readers.20261231.4` wheel introduces derivation
`009`. It removes NUL padding and other non-layout controls from HTML and PDF
text. A control between HTML blocks can no longer create a line of its own.
For PDFs, the archive checks the native text for signs of a broken font map
before cleanup can erase them. Those pages still require optical character
recognition (OCR). The final cleanup also applies to recognized text.

New readings use new IDs for `html_text`, `pdf_text`, the `warc` reader that
dispatches to them, and the HTML and PDF selection and recovery paths that
use the same cleanup. XML rejects these controls before cleanup and Word
bypasses it. Both keep their IDs. All 14 fixed reader samples kept their
digests. Separate tests exercise the affected controls and the OCR decision.
The historical selection manifests still pin their reviewed rows.

The `spicy-docs==0.85.0+readers.20261231.5` update keeps derivation
`009` and all reading IDs. The derivation code digest and all 14 fixed
reader sample digests matched the previous release. The comparison covers
those fixtures only.

All four appearance sources use `spicy-docs-persons==0.1.8` to classify
witnesses. The reader now treats purchase-card entries and medical practices
as record material while keeping names such as `JOHN SMITH, PA` eligible as
witnesses. The House XML, Congress.gov and Senate page versions advance to
`v4` and the GovInfo MODS version advances to `v8`.

The 2026-11-16 opt-in CMS selection and PDF recovery policies also retain all
default reading versions. `markup_text` routes `select_publisher_content` to
`congressional-cms-main-content/001` only when explicitly requested, and
`pdf_opt_in` binds versioned Tesseract 5.5.4, adaptive pixel-ceiling, and
`native_inhibit_spaces` page rules only when explicitly passed as a strategy.
Default `pdf_text`, `html_text`, `xml_text` and `warc` paths, limits and all
fixed reader-fixture digests remain identical; only the source workspace
fingerprints in `model/reading-version-diagnostics.json` move. Reparsed CMS
HTML, composed WARC/ARC sibling payloads and selective PDF repairs carry their
own explicit `parser_version` identities in `accepted-set-v12/selection.json`.
Retained qualification evidence is under
`<main checkout>/.cache/archive-release/ocr-recovery-20261113/repairs/body-text-ssot-20261116/`.
This bounded equivalence decision covers the unchanged default path, not
unreviewed opt-in cohorts.

The 2026-11-18 merged-main rebuild (`ct-yy1r`) pins
`spicy-docs==0.85.0+ctmain.20261118` (wheel SHA-256
`92667256b5b20d293d834f31c9a0dbc9dc9f0f73bc28b7af270da3bef95ae4fb`, `3,746,296`
bytes), built reproducibly (`uv build --wheel` twice, byte-identical) from local
commit `3f307b7b5752fdc827e3e6e2b886f7a1915da6ab` merging local `spicy-docs`
`main` (`6e9e40f9`, M5 `ss-n8eq`/`ss-a9f9` atop PR 34 `c33121ea`) with the
five-fix CT reader port (`cff95c1b40533abc96fd08e66ba6fb73b07cdf65`, keeping
`DERIVATION_READS_AS["006"] = ("005", frozenset())`; merging onto
`mikewolfd/spicy-docs:main` and pushing awaits owner approval). Upstream
`extraction/ocr.py` already ships an AST-identical `Tesseract` backend from
`c5d5f2ba`, replacing the standalone `extraction/tesseract.py` backport
(`bfd3c539`); the wheel also brings in the shared Wayback index/replay readers
and `WaybackFallback` (`sources/web_archive.py`), the Apple Vision band-edge
retention fix (PR 31), shared `DefaultReader(native_inhibit_spaces=True)`
(PR 32, allowing CT to delete its duplicate `_OptInPDFPage.native` copy in
`parsers/pdf_opt_in.py`), non-PDF markup stream and zero-page PDF refusal
(`ss-n8eq`, also inherited by `OptInPdfReader.open`), Congress.gov upstream
limit pins (`ss-a9f9`), and the PDF/binary error-page guard (`a648e60d`). No
byte-hashed record or filename producer imports `spicy_docs`, and every
`producer_version` and `captures` mapping digest remains identical.

The maintainer redeclares `pdf_text`, `html_text`, `xml_text`, composed `warc`,
and the opt-in PDF, HTML, and XML recovery and publisher-selection declarations
for `spicy-docs` derivation `006`, while retaining `house_floor_feed`, `sniff`,
`html`, `xml`, `json`, `html_metadata`, and `readings`:
- On HTML and XML (`006`), `CRLF`/`CR` normalize to `LF` and adjacent text
  events coalesce at the reading boundary (before `_cleanup`'s
  `line_endings_normalized` counter, so `<pre>A\r\nB</pre>` still emits `A\nB`
  while reporting `line_endings_normalized = 0`), explicit non-breaking spaces
  (`U+00A0` / `&nbsp;`) preserve separation outside ASCII template whitespace
  collapse before `normalize_gpo_glyphs` converts `U+00A0` to ordinary `' '` in
  emitted text, and indented inline punctuation is removed across split XML
  events.
- On PDF (`006`), PR 31 retains unique 3-band Vision strip-edge detections when
  no neighboring strip matches the line (recovering one dropped line each on
  retained `dbaa560c` pages 600 and 1100), and `cff95c1b` refuses inverted or
  non-finite native coordinates such as `(40, 50, +inf, 80)` as
  `NativeGeometryError("invalid_box")` (mapped to `ExtractionError` and recorded
  as `error_type = "failed_pages"` with no text across ordinary native, opt-in
  spacing, and bounded Tesseract). Redeclaring `pdf_text`,
  `PDF_TESSERACT_SELECTIVE_RECOVERY_VERSION` (adaptive <=200 DPI),
  `PDF_TESSERACT_300DPI_RECOVERY_VERSION` (fixed 300 DPI), and
  `PDF_NATIVE_SPACING_SYMBOL_REPAIR_VERSION` gives changed PDF behavior
  distinct execution IDs without disturbing pinned historical IDs.
- Retired reviewed-recovery IDs (`RETIRED_MARKUP_RECOVERY_VERSIONS`) remain
  selectable in explicit manifests, while `lake.body_text.stage` and
  `parse_payload` validate planned and item `parser_version` values against the
  requested execution mode before creating a work directory.

All eleven fixed reader and WARC diagnostic fixture digests match byte for byte.
Across the 411 retained HTML/XML diagnostic bodies, `(reading_status,
fingerprint)` and `assess_response` match 411/411, all 204 `xml_text` rows match
byte for byte, and of 207 `html_text` rows, 197 change text hash from preserved
`&nbsp;` separation (normalized to `' '`) and 9 change `markup_cleanup` metadata
alone (5 event-count changes and 4 `metadata_element_chars` changes). Across the
6 `html_metadata/*.html` fixtures (18 opt-in runs: 3 CMS selections and 15
fallbacks), all 18 match byte for byte; across the 5 `*.html.gz` legislative
fixtures (15 opt-in runs), all 6 wrapper-selected runs preserve `text_sha256`
(5 match row byte for byte and `hr3916-introduced.html.gz` under
`legislative_002` changes `markup_events` `18 -> 3`), while all 9
ordinary-HTML fallback runs change text under `006` (including
`hr4307-enrolled.html.gz` ordinary `html_text`). On PDF, all 5
`native_inhibit_spaces` PDFs in `accepted-set-v12/selection.json` reproduce byte
for byte through shared `_PDFPage.native`, and `f1e2e2` page 36 reproduces byte
for byte under both `TesseractBackend` and `AppleVision`. Historical `readings`
and `accepted-set-v12/selection.json` keep their pinned versions; compare
selected rows, active refusals, and pending keys in both directions on the
retained tables before changing publication selection. Evidence and receipts are
in `vendor/` and `<main checkout>/.cache/archive-release/ct-yy1r-20261118/`.

The lake keys reading rows by body digest, parser, and the declared version in
`congress_api.lake.reading_versions`. The combined unreadable-decision version
also depends on the four leaf versions and the combined worker limits.
`html_metadata` has its own version and runs separately.

`doctor` and the shared CI setup compare source, locked package, tool, and
worker policy evidence with `model/reading-version-diagnostics.json`.
A warning reports the result of a fixed fixture and leaves saved rows eligible.
Source evidence covers only the code a reader runs to turn a body into text
(`READERS` in `congress_api.lake.reading_version_diagnostics`, ct-r91j):
- each entry's reader modules are walked through their static imports,
  function-local ones included;
- the dispatcher and producer files it runs are hashed by their bytes only:
  `readings.py`, `parser_worker.py` and `process_resources.py` for every entry,
  `lake/body_text.py` for body text, and `compatible_versions.py` for the bundle;
- the walk stops at `retention/weekly_tables.py`, plumbing that the `retention`
  package re-exports, and does not hash it.

A test runs each reader's worker callable over its fixture bodies and fails when
a file whose functions ran is missing from that entry's evidence. That guards
the helpers the bytes-only files call. Outside both the evidence and that test:
- the remote read path;
- a helper called only off the fixture paths;
- a page rule loaded by name from another module;
- the bundle's version naming (`lake/versions.py`; the IDs are pinned in
  `publish-daily.json`);
- locked packages that only unwalked code imports. Locked-package evidence
  covers the walked modules' imports only, so pyarrow, botocore and other
  table-I/O and transport packages no longer move it. Producer identities
  already exclude them;
- `compatible_versions.py`'s inputs. `model/registries/compatible-versions.json`
  has each entry validated with its proof when it is loaded; hashing it would warn
  on every new record. `provenance.json_input` is generic job I/O.

Review those, and any externally supplied input, by hand.

On drift, inspect the change and run the relevant bounded reading fixtures. For
an original-backed comparison, fix the body keys and local copies in advance.
Use `compatible_proof.recompute` for the combined producer or the derived
readings pass for HTML metadata, then compare the selected rows with
`compatible_proof.prove_unchanged`.
Inspect both changed values and missing rows. An unchanged sample covers only
its chosen bodies. Record the maintainer's equivalence or version bump decision
in the change review, with the sample and any limitations. Then use
`.venv/bin/python -m congress_api.lake.reading_version_diagnostics --snapshot`
to print updated evidence for review and commit it with the decision.

On 2026-12-05, c3p-19ma added `docx_text` for the main Word document part
in a bounded Office Open XML package. A completed reading keeps the original
body digest and has empty page offsets. The shared ZIP opener and body-text
dispatcher changed source fingerprints. The fixed fixtures for `sniff`,
`readings`, `pdf_text`, `html_text` and `xml_text` kept their existing sample
digests, so those parser identities stay in use. The new DOCX fixture checks a
named main part, split text runs, a table and a recorded pagination marker.
These fixtures cover the cases named here. The selection qualification binds
the reviewed Banking files and text digests.
[Open XML Word document structure](https://learn.microsoft.com/en-us/office/open-xml/word/structure-of-a-wordprocessingml-document)

The cbwt-816w follow-up uses the shared SpicyDocs reader for all Word formats.
The archived `doc` sniff also represents Rich Text Format and some other
compound files. The worker routes Rich Text Format by signature and requires
root Word streams for binary DOC. The DOCX reader verifies the package's
declared main Word part. Other Office families receive an explicit finished
refusal, so a retry does not reopen them. Public archive labels and source
links still come from the frozen archive.

The v16 selection pins only the reviewed additional body digests. It carries
the v15 Word choices with their original reading versions and uses producer
text from the current Word versions for the additions. The publisher installs
the pinned rows and verifies any prior copies by their selected keys and text
digests. New binary Word readings preserve visible field results, notes and
body text boxes. Running headers, footers and reviewer annotations remain in
the downloadable Word files. Fixed fixtures for the existing PDF, markup and
other readers produced the same digests under the updated SpicyDocs wheel.
[v16 qualification](../model/jobs/inputs/body-text-selection-v16/qualification.md)

For a deliberate semantic bump, update the affected declaration and the model's
leaf pin in `model/jobs/publish-model.json` when applicable. Refresh the model
specification hash and size in `model/jobs/publish.json`. Qualify compatible
rows outside an exact recompute set and reconcile the selected reading and
unreadable inputs with the release owner before publication. Keep the existing
sniff compatibility entry and predicate entries until retained-table
comparisons establish that their selected rows, refusals, and pending work
are preserved.

The Congress.gov embedded-bill selector (ct-g4yz) is a separate opt-in candidate:
`markup_text(body, 'html_text', select_publisher_content=True)`. It selects the
exact original USLM bill bytes only when the page has one canonical Congress.gov
bill URL and one explicit `xml#billTextUslm.generated-html-container`. SpicyDocs
reads that fragment as USLM, retaining the complete bill and any in-bill form
text. Missing or unqualified wrappers use the ordinary complete HTML reader;
empty or unreadable selected fragments also fall back. Selection evidence gives
the policy, byte span, fragment digest and outcome, or a fallback reason when
the marker was present. An ordinary-reader failure remains an error.

The candidate uses `HTML_CONTENT_SELECTION_VERSION`, distinct from ordinary
`READING_VERSIONS['html_text']`. Default HTML, WARC and reviewed encoding
recovery keep their existing versions and behavior. No worker, scheduled job or
selection is activated by this opt-in. Qualify exact affected keys and review
source, selected fragment and final text before selective adoption; retain the
previous actual rows. The initial source-backed fixture establishes one complete
bill. It does not establish corpus-wide eligibility, general article selection,
or preservation of substantive content outside other publishers' wrappers.

The 2026-11-15 ct-g4yz equivalence decision retains ordinary reader versions:
selection defaults off, the three ordinary body-text fixture digests match,
the authentic Congress.gov default reproduces its retained prior text digest,
and focused HTML, XML, WARC and reviewed-recovery checks pass. The refreshed
diagnostic changes only the shared source fingerprint. Changed opt-in semantics
have their own declaration and version; this is not equivalence for selected
candidate output or a corpus-wide review.

The additional ct-g4yz policy is explicitly requested with
`select_publisher_content='congress-gov-legislative-wrappers/002'` and uses
`HTML_LEGISLATIVE_SELECTION_VERSION`. `True` still requests the original policy.
The new policy recognizes the observed Congress.gov House bill/resolution,
House joint/concurrent resolution and Senate concurrent resolution canonical
text paths. It selects one complete visible USLM `bill`/`pLaw`,
`div.generated-html-container`, or `pre#billTextContainer`. SpicyDocs' index
reader qualifies the canonical head; its shared events provide exact wrapper
coordinates without requiring the publisher's generated HTML to close every
paragraph. The shared XML reader validates the complete USLM root. The existing
USLM/HTML consumers render these source slices without a new normalizer or
generic form deletion.

All selected fragments retain source coordinates and hashes. Unqualified,
ambiguous, incomplete or empty selections use the original full HTML reader;
candidate staging preserves their existing actual keys. An embedded PDF or
challenge page does not become recovered legislative text through selection.
The retained 226-source URL cohort bounds the candidate run; it does not cover
HTML bodies without source-URL metadata or other publishers. The four complete
short legislative fixtures and declared contexts from the large preformatted
bill provide source review, not a manual review of every candidate. Root review
and explicit selective adoption remain separate from extraction.

The additional 2026-11-15 equivalence decision preserves ordinary HTML, XML,
PDF, WARC and encoding-recovery versions. Default selection remains off, the
original embedded-bill meaning remains unchanged, and focused derivation,
recovery and both selector tests cover those consumers. Only the shared source
fingerprints change in diagnostics; the new opt-in meaning has its own declared
version. No active worker, model pin or accepted selection is changed here.

The historical `--old-lock` attestation reconstructs a byte-derived version.
Run it from the pre-declaration source revision that owns that proof. The
committed compatibility entries retain their evidence and selection behavior.

## Scoped daily HTML metadata

Enabling `derived_parsers: ["html_metadata"]` (the checked-in nightly job does)
requires an explicit `derived_scopes.html_metadata` object with three fields:

- `captures`: the exact immutable native captures pin of a qualified baseline.
- `versions`: all reading pins from `compatible_versions.current_pins()` at
  qualification, including the derived and combined versions.
- `max_stored_bytes`: a positive limit for the pending derived work's stored
  body bytes, separate from the existing `max_work_items` count limit.

Admitted work fits both limits, so the pass reads it in one parser batch and
appends it in one catalog commit. Keep `2 × max_stored_bytes` plus the per-item
range reserve within the ranged cache (`readings.RAW_CACHE_BYTES`).

Before selecting a baseline, prove every applicable HTML pair in that captures
snapshot has a selected reading or an active qualified unreadable decision.
Keep that proof and its captures, readings and decision bindings with the job's
qualification evidence. An empty captures snapshot is a valid starting point
for a new catalog. A baseline excludes its bodies; it is not an assertion that
older unfinished work has been completed. Use the explicit scoped producer to
settle that work before adopting the baseline.

Each opted-in daily attempt considers body hashes admitted after the same
baseline, plus current captured bodies named by superseded HTML metadata
refusals. The maintained selection reopens a superseded pair only when no
selected reading or replacement active refusal settles it. Completed and
replacement-active pairs stay settled. It scopes captures and readings before the maintained
missing-pair selection. Native reading rows and unreadable decisions settle the
pairs already attempted; missing reads remain eligible even after their receipts
were committed. A fresh attempt therefore recovers interrupted work without a
second local journal, and an unchanged rerun does not reopen settled bodies.
Changing any reading version requires a newly qualified baseline.

Both budgets select the work before raw custody lookups and body reads. Work
past either budget is carried, not refused (ct-hiec): the attempt reads the
bodies of the oldest receipts up to the budget (always at least one) and reports
the rest as `carried` (bodies, known stored bytes, unknown sizes and the oldest
receipt day), in the daily report, `daily-summary.json` and the nightly
`summary.json` (`daily_carried`). The status stays `completed`, so the nightly
publishes; a carried page shows `unread` main content until a later night reads
it, since the next attempt's selection still finds it missing. A body whose
stored size is unknown before custody is admitted only alone. After any
exact-key custody HEADs, a second byte gate returns `derived_budget_required`
for a still-unknown size or for more than one admitted body past the byte
budget; this does not invoke the scheduler's generic archive backfill. Leaf
classification retains its own existing admission and can precede this derived
gate.

Qualification must measure the current-versus-baseline narrow SHA scan, parser
work, bytes, elapsed time, memory and scratch space on the intended daily scope
before changing scheduled configuration. The baseline can be advanced only after
its complete eligible scope is settled. This opt-in does not enable a
whole-archive HTML pass or alter extraction versions.

The general and selective backfill entrypoints reject derived opt-ins during
load, plan and execution, before runtime or storage work. A private rebuilt
captures table cannot inherit the identity and qualification of a daily
baseline. Use the explicit scoped HTML producer, or the qualified daily scope,
for derived work. Backfill without a derived opt-in retains its existing behavior.

## Lock migration and preserved research

The root lock replaces `packages/congress_api/uv.lock` and
`packages/youtube_api/uv.lock`. Internal dependencies use workspace sources;
member-level `uv sync` now uses the root workspace. Pip-based legacy callers do
not consume those locks or uv source mappings and still install every local
package explicitly.

The migration retains every registry version in the prior congress-api lock and
all nonconflicting versions in the prior youtube-api lock. Two shared entries
resolve to the already-used congress-api versions: `google-auth` 2.43.0 → 2.58.1
and `pyasn1` 0.6.1 → 0.6.4. Previously unlocked `PyYAML` 6.0.3, `setuptools` 84.0.0,
`surt` 0.3.1, `tldextract` 5.4.0, `requests-file` 3.0.1 and `filelock` 4.2.0 use the
existing development environment's versions. No package requirement range was
widened. PyArrow stays at 25.0.1, Pillow at 12.3.0 and pypdf at 6.19.0.

The historical experiment's `requirements.lock` remains separate, including its
original versions and local source reference. Reproduction requires its original
protocol and an isolated runtime; the shared workspace is not a replacement.
The frozen capture workflow, parser hashes and 3.1.0 catalog-applicability rule
remain intact. The capture workflow's old package-lock path filter is preserved
as part of that freeze; it still installs with pip. Moving capture to this shared
setup requires a deliberate future freeze decision.

See uv's [workspace documentation](https://docs.astral.sh/uv/concepts/projects/workspaces/)
for member selection and the shared lock behavior.
