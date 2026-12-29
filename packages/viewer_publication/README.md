# Archive publication and shared write boundaries

`archive_model_job` builds the document model. `archive_release` defines the
release schema and exports the reader files. `archive_publish_job` produces and
checks a release through the engine; `archive_controller` uploads accepted files
and selects the release only after the archive contract and canary pass.
`archive_maintenance` retains the release inputs and receipt pins.

The site reads these files through `apps/site/src/components/explorer/reader/archive.ts`.
The seed and successor fixtures exercise the same reader and release registry.
The old v6 preparer, viewer CLI, upgrade attempt and resume routes are retired.

The `client` namespace firewall and shared constants stay available to kept
consumers. `require_publication_client` requires mutation retries to be disabled.
The raw continuation, durable journal, local event log and reconciliation helpers
remain unchanged, with their custody, byte limits and refusal tests.

`review_provenance` converts the pinned published review selections into raw review
records. It reads the canonical files under `data/`; `filename_review_binding`
still validates their identities. The old public review staging and viewer export
are retired. Recovery labels enter the model as raw records.

## Large release assets

`NativeArchiveStore` keeps small assets and controls on the pinned native
create-only path. Files at least 64 MiB use the existing publication boto3 client
with sequential 8 MiB multipart uploads. SDK mutation attempts remain one.
Completion always carries `If-None-Match: *`; a HEAD-before-write check never
replaces that condition. This applies to derived release assets, including
`search_index.sqlite`; raw body writers keep their existing behavior.

Before any multipart request, a bounded local pass verifies the manifest's
whole-file SHA-256, MD5 and size and computes the expected part checksums.
The upload pass verifies consumed bytes and exact file custody again, supplies
Content-MD5 for each part, and checks returned part ETags before completion.
After completion, HEAD must match the exact size and expected multipart ETag.
Multipart ETags are separate transport facts, never the manifest's whole MD5.

The version 2 asset journal retains that transport plan and exact owned upload
ID/stage. Version 1 native acknowledgements remain valid. A resumed acknowledged
asset uses custody plus HEAD without reopening the payload. Failed parts abort
only their owned upload ID; an unknown completion stays pending until HEAD
reconciles it. Resume closes any remaining owned attempt before acknowledgement
or another conditional attempt. Missing acknowledged objects and changed local
or remote identities refuse. Resume restarts parts rather than continuing them.

The fixed part inventory supports at most 10,000 parts (78.125 GiB). Memory is
bounded by part buffers and metadata; local source verification reads the asset
twice on first upload. Admission must still cover the complete candidate, the
previous release used by comparison, and reader preparation. Comparison hashes
all retained manifest assets, including the previous SQLite index. Omitting it
would remove a custody check. Hosted preparation still needs its own actual
disk, download/hash time and cold-start proof.

The storage-loopback lane tests the real adapter and SDK against a local S3
fake. Provider qualification must separately cover conditional completion,
competing writers, exact readback and owned multipart cleanup whenever that
provider or SDK behavior changes.

## Prepare cited search via shared `engine_evidence`

`python -m viewer_publication.spicyengine_release --cited-authorities` prepares
full-corpus `BULK_CITATION_KINDS` evidence (via `spicy_docs_citations.engine_evidence`)
on top of reviewed hearing editions, publishing kind-level `cited_reference_coverage`
(`"<kind>:*"`) and projecting passage-local `cited_reference` onto unified passage
shards (`unified-v3/`, declared in `passage_fields.filters`). Pass `--citation-pilot`
to narrow coverage to the Executive Order 13747 pilot (`PILOT_COVERAGE`), or pass
`--citation-reference <kind:target_key>` for exact narrow-target builds. Use
`--citation-rigor {strict,balanced,permissive}` (default `balanced`), optional
`--citation-act-names <path>` for RefSpec popular act names (`usc-popular-names.parquet`),
and opt-in `--citation-triage-report <path>` for structured miss-triage JSON
(zero miss-audit overhead when omitted).

Use the selected archive and text pin with `--pin` and reuse matching local Parquet
with `--source-dir`. Omit `--engine` when preparing a candidate for verification.
The prepared Parquet carries `cited_reference` for the exact filter and
`citation_occurrences` for the quotation links.

The command also indexes eligible titles, descriptions, link labels, actions,
and other legislative prose from the selected archive. Use
`--no-citation-archive-fields` to replay the document bodies alone.
Each value gets a searchable record with its native table, owning record,
and field path, including the position of each item in a list. The original
text, digest, and quote offsets stay together. A bare bill number in a
meeting label uses the selected meeting's Congress. In Full-text passages,
enter a typed selector such as `cited_reference:bill_number:118-hr-1505`
to open its exact quotation and source record.

Repeat `--citation-caption-body-root` for retained archive or raw stores
that hold the selected caption bytes. The reader verifies each retained
track and resource against the selected archive and preserves cue offsets
across resources. The passage reader shows a playback link when the source
establishes the recording time. The preparation's `citation-field-coverage.json`
reports records, selected fields, and unavailable or excluded inputs.

`citation-evidence.sqlite` has one row per archive member in `members` and
one row per citation observation in `occurrences`. A completed read can have zero
occurrences. Missing text, a cut rendition and a failed read have their own
statuses. `prepared.json` binds the read counts and `policy_digest` to the selected
archive and text export. Text ranges use Unicode code points. Physical PDF pages also
carry page-relative UTF-8 byte ranges computed by `engine_evidence`.

Give `--citation-xml-original` an original bill XML file to preserve its
publisher links and attributes in `native_xml_roles` and feed verified native legal
links into `engine_evidence` via `extra_occurrences` so structured href evidence and
prose evidence deduplicate cleanly without losing native XML provenance.

`--previous-citation-config` accepts a JSON file naming the previous
`config_version`, `release_id`, `export_sha256`, absolute `serving` directory
and a `sha256` map from shard names to committed serving-file checksums.
Use the manifest from the verified previous deployment of the same archive
release. A new text export may reuse earlier citations when the member, edition,
saved original, selected text, aliases and page starts match. A saved document
link also stays valid when the same title-only record remains title-only or when
its saved Word original gains unpaginated text. The source URL must match. For
records with neither a saved file nor a source URL, the title must also match.

### Include citations in edge packs

To include these citations in the edge graph, pass the prepared directory to
`scripts/publication/publish-edge-packs.py --cited-authorities PATH`. An explicit
path takes precedence and must be readable. Otherwise the publisher looks for
`cited_authorities.parquet`, `cited_authorities.jsonl`, `cited_authorities.json`,
then `cited_authorities/*.parquet` in the selected release. Downloads use only
manifest-listed files with verified digests. Releases without a sidecar still
build. The receipt reports the count in `edge_graph.citedAuthorityEdges`.

### Prepare a narrow-target U.S. Code and bill candidate

Add `--citation-pilot` for the EO 13747 pilot alone, or add one
`--citation-reference <kind:target_key>` per exact selector to
`--cited-authorities`. Narrow-target builds record their exact selector list in
`cited_reference_coverage` and keep the same single Parquet dataset.

For example, add `--citation-reference usc_section:12-5511`,
`--citation-reference 'usc_section:12-5511(c)(3)'`, and
`--citation-reference bill_number:117-hr-2438` to a preparation without
`--engine`. The shared reader checks each selector and its required base
before archive preparation, including when a valid selector has zero
matches. Include the base section when adding a pinpoint. One occurrence
keeps the base selector and exposes any covered pinpoint in
`cited_reference_aliases`. A citation for `(c)(4)` cannot inherit an alias for
`(c)(3)`.

The producer uses the shared SpicyDocs reader for bill Congress and statutory
pinpoints. The ledger keeps bare and ambiguous references with their selected
text spans and the reader's reason. Only resolved, covered references appear
in the Engine dataset. A bill's Congress comes from the shared reader's
explicit citation evidence. The containing document's Congress stays in the
archive metadata.

### Add a private Public Law selector

Use `--cited-authorities --citation-reference public_law:111-public-148`
with the selected archive and text pin. The shared reader validates the
typed selector and reads printed references from the selected bodies.
If a GovInfo law record names its own law, the ledger keeps the words, span,
and publisher identity with the `own_document` role. That reading creates
no exact citing facet. The same record can still cite a different law.

### Add a private CFR section and its paragraphs

Use `--citation-reference cfr_section:12-1070.41` for the section and add
one selector per qualified paragraph, such as
`--citation-reference 'cfr_section:12-1070.41(b)'`. The shared reader
validates the section and paragraph. Each covered paragraph opens its own
quotation. A part-only reference stays in the ledger with its refusal.

### Add private printed-page selectors

Use `--citation-reference statutes_at_large:37-736` for a Statutes at Large
page or `--citation-reference federal_register_cite:81-78701` for a
Federal Register page. The typed selector identifies the printed
coordinate. The opened source retains any chapter printed in context.
Publisher package identifiers and catalog labels stay in their source
fields. A page list or range is retained as an unresolved reading in the
ledger with the wording and span the shared reader returned.

GovInfo MODS records at trusted metadata URLs keep their readings and spans
under the `publisher_metadata` role. They retain their publisher identities
and contribute zero outgoing citations. Exact quotation links come from
the selected document body, including congressional XML and PDF renditions.

### Add private report and regulatory identifier selectors

Use `--citation-reference gao_product_id:GAO-15-527`,
`--citation-reference crs_report_id:R43895`, or
`--citation-reference rin:0945-AA10` to add specific identifiers to the
checked set. Use the shared reader's canonical case and ASCII hyphen in
each selector. The quotation keeps the publisher's printed punctuation,
along with its archive member, selected text digest, and location.
Preparing a selector with zero matches covers only the verified inputs.
It does not establish a corresponding catalog record or edition.

The shared reader identifies a report's own number from its selected
official PDF link. The ledger keeps that number, quote, and coordinates
under the `own_document` role. A report's citations to other works stay
searchable when covered. A local file path that resembles a report number
stays in the ledger with the reader's refusal.

During a guarded private batch build, `--citation-read-workers 4` can read
uncached selected bodies with four processes. The main process verifies
text digests and writes the cache, member evidence, and prepared rows in
the existing order. An interrupted preparation can resume with any
worker count. The default uses one process.

### Add private Federal Register document selectors

Use `--citation-reference federal_register_document:2023-24283` with
`--citation-register-original /path/to/FR-2023-24283.json`. Supply a
retained publisher record for each covered identifier. Its native number
and date must agree with its GovInfo PDF address. Preparation binds the
record's SHA-256 to the dataset identity.

The ledger preserves the exact printed number, the source's URL and date
spans, and the separate publisher date. A matching year-only GPO eDocket
URL has no observed publication day. A conflicting issue date or URL year
stays in the ledger as a refusal. Publisher PDFs identified by the
selected official URL keep their own identity in `register_issuer_members`.
Matching own-number observations stay in the ledger with the
`own_document` role.

Other identified Federal Register URLs stay in the `occurrences` view
under `citation_role = 'outside_coverage'`. They carry observed source
evidence and have no verified publisher record or search facet.

### Add private committee report selectors

Use `--citation-reference committee_report:117-hrpt-152` for the exact
House report. An explicitly numbered part requires its base selector and
the part selector. The shared reader checks the complete reference before
preparation and preserves source case, punctuation, and line breaks.

The retained GovInfo package identifies which committee report an archive
row represents. When that text repeats its own exact report identifier,
the ledger keeps the observation as `own_document`. Citations to other
reports remain eligible, including a report number quoted in a title.

### Check a frozen candidate before requesting approval

Run the production producer check and the archive comparison together. Use the resolved publication specification that names the completed model, its producer records and its reviewed causes. Keep the model scratch directory beside the candidate so the review can match each input to the frozen build.

```sh
.venv/bin/python -m viewer_publication.release_gate ready \
  --publish-spec /path/to/resolved-publish.json \
  --base /path/to/retained-live-release --work /path/to/fresh-review
```

The command checks the live pointer at both ends. A successful run writes `reviewed.json` with the candidate ID, live base ID, and the producer and comparison receipts. Retain the candidate browser checks with these receipts. A model-only comparison can explain data changes while a producer check still refuses publication.

## Write local member-mention evidence

The opt-in writer reads a selected local archive and the matching body export.
It uses the pinned `spicy-docs-members` reader with retained native
congress-legislators current and historical JSON. Supply the latest date the
retained roster observation establishes.

```bash
python -m viewer_publication.member_mentions \
  --archive-dir /path/to/archive \
  --body-text /path/to/body_text.parquet \
  --body-text-pin /path/to/body-text-pin.json \
  --legislators-historical /path/to/legislators-historical.json \
  --legislators-current /path/to/legislators-current.json \
  --roster-as-of 2026-10-05 \
  --output /path/to/new-local-generation
```

The writer checks the archive release, selected body export, and input file
digests. It creates a separate local Parquet file and a manifest with the source
pins and per-field coverage. Output requires a new directory. A failed read
leaves no completed generation.

The manifest also identifies the packaged nickname vocabulary and counts each
effective-date basis by field. Document fields use the accepted document date
or selected publisher publication date. Meeting metadata and standalone
committee records use the exact event's date. Video metadata uses the UTC day
of its native publication timestamp. Bill titles use the introduction date, or
the date of an explicitly stated introduction action when that date is missing.

The scanned fields include visible document bodies, titles, descriptions,
selected publisher description values, and source link labels. The writer
also scans meeting titles, document reference names and descriptions, embedded
video names, standalone video titles and descriptions, committee record
descriptions, bill titles, and nomination descriptions. A top-level meeting
description is scanned when the selected schema includes it. Captions, roster
rows, and witness/person relationship tables are outside this workflow.

Each occurrence identifies its exact source field and record, including the
nested position and source identifier where available. The output records the
field's text digest, zero-based Unicode code point span, exact quote, source
date and its basis, rule, and Bioguide ID when resolved. The end offset is
exclusive. A detected unresolved mention retains a null Bioguide ID. Use the
manifest to distinguish missing fields from values read with zero mentions.
The writer emits no changes to the archive, search index, legal citations,
or person and roster records.

The selected legislative inputs include action text, estimates, questions,
amendment purpose and action text, and measure titles recorded with votes.
Nested occurrences preserve their exact source pointer. Bill actions use
their own action day. Estimates use their own publication day. Conflicting
native roll-call dates leave the day unset. An amendment's latest action
does not date its purpose, and a bill's date does not date a related title.

Pass `--retained-manifest` to read an explicitly chosen local source set through
the same writer. A version 1 manifest contains an `inputs` array. Each input
names a `kind`, local `path`, and SHA-256 of the original response bytes.
Congress.gov meeting JSON and GovInfo hearing HTML also give the retained
`source_url`. A selected YouTube WebVTT track gives the local collector
`proof` path and digest. The four recognized kinds are
`congress_meeting_json`, `govinfo_hearing_html`, `govinfo_mods`, and
`youtube_webvtt`. The writer verifies the source shape and records holds
alongside successful reads. It retains source-version identity separately from
the selected archive records.

## Build and run archive data search

Archive data search derives a BGE Small VPack catalog from the selected archive
manifest and schema. It includes every published table, its row count, declared
keys, related tables, and query recipes. A second index covers the descriptive
tables listed as `record_search` in the output manifest. Use `get_dataset_info`
and `query_sql` for exact keys, joins, and counts across all tables. The existing
SpicyEngine connection supplies document passages and citations.

Use the Full Silicon environment with `fast-bge-small`, `fast-shared`, and the
BGE Small weights installed. Run the build from the Congressional Tech checkout.
Set `archive_source` to the directory with the retained release manifest and
files, `archive_release` to the published ID, and `search_index` to a new output
directory for that release. Use Full Silicon's `fast-worker` to schedule the
embedding job when sharing the host.

```sh
export PYTHONPATH="$PWD/packages/viewer_publication/src"
"$fast_python" -m viewer_publication.archive_vpack \
  --source "$archive_source" --release "$archive_release" --out "$search_index" --mode ane
"$fast_python" scripts/measure/verify_archive_vpack.py \
  --source "$archive_source" --index "$search_index"
"$fast_python" -m viewer_publication.archive_vpack_service \
  --index "$search_index" --allow-origin http://127.0.0.1:4328
```

Use `PUBLIC_ARCHIVE_VPACK_ORIGIN` when building the site to show **Search all
records**. Set `CONGRESS_MCP_DATA_SEARCH_ORIGIN` when running Congress Explorer
MCP to enable `search_data`. Each request binds to the client's selected
archive release. A mismatched release returns HTTP 409. Keyword and semantic ranks are combined by default.

The browser demo in Full Silicon accepts the generated `catalog.vpack` and
`catalog-labels.json` with `serve.py --bge --pack … --labels …`. Set
`PUBLIC_ARCHIVE_VPACK_BROWSER_ORIGIN` to show the on-device catalog link in
the site. The browser catalog uses the one-bit vectors and the BGE Small
WebAssembly model. The server uses the record packs and their FP16 reranking
files to compare results from different packs in the same embedding space.

`scripts/measure/benchmark_archive_vpack.py` retains live `ct_metadata` keyword
results with `--baseline`, measures the pinned local index with `--index`,
and writes timings and ranked results with `--out`. Run timed CPU search
under Full Silicon's benchmark profile.

For local site preview, build with `PUBLIC_ARCHIVE_DOCS_PROXY=1` and start
Astro with `ARCHIVE_DOCS_PROXY_ORIGIN` set to the configured SpicyEngine origin.
The preview forwards the existing document-search and section-read requests
and leaves their citation links on the source origin.

When building the next archive release, pass `--reuse-index "$previous_index"`
to retain vectors for tables whose schema, data and context files match. For a
changed input, the builder also reuses a pack when its projected texts and row
keys match exactly. It writes new release-bound pack headers and row lookups.

To prepare a transfer archive, run this from the Congressional Tech worktree
environment. The command checks the round trip for each member and prints the
raw and compressed byte counts and archive checksum.

```sh
.venv/bin/python scripts/measure/package_archive_vpack.py \
  --index "$search_index" --output "$search_index.tar.zst"
```

Unpack the archive into the serving directory before starting the native reader.
