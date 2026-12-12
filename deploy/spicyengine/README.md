# Install congressional search

On the private Linux search host, install the producer from its checkout or
Git archive using `sh deploy/spicyengine/install.sh <full-commit>`. Install
the SpicyEngine wheel with its Linux deployment installer. The two installers
can be run again. `install.sh` preserves any existing `/etc/spicyengine/search.env`
overrides (appending only missing default keys) and installs the read-only
`/usr/local/sbin/spicyengine-healthcheck` script plus its optional 15-minute
`spicyengine-healthcheck.timer` unit (`sudo systemctl enable --now spicyengine-healthcheck.timer`).
They use the same read-only serving mount and retain the database volume. The
host profile keeps the search runtime uncapped.

The producer installer reads the citation wheel's filename and SHA-256 from
`uv.lock`. Include the lock and vendored wheel when using a Git archive. The
installer verifies the wheel, installs it offline in `congress-prepare`, and
checks a real citation through the new producer before moving
`congress-current`.

Run `sudo spicyengine-update` to install the current release. The command reads
the archive and text pointers, requires the same release and detail-file pin,
and saves the immutable inputs in `pin.json`. It prepares visible documents
once, then publishes the complete snapshot privately. New releases include the publisher
listing and page-addressable PDF URL in each prepared row. A completed search-v1
release reuses its original shards, index and link file. A rerun skips completed
preparation and indexing. To replay an earlier release, run
`sudo spicyengine-update --pin /path/to/pin.json`. Copy that small file off
the host to reproduce the selection after an upstream pointer change.

The hosted updater uses the existing search recipe by default. Enable
`SPICYENGINE_CITED_AUTHORITIES=true` in `/etc/spicyengine/search.env` after the
Engine release can serve the cited dataset. For the pilot release, keep the
update timer stopped and prepare a private cited dataset with the producer
command in the [publisher runbook](../../docs/nightly.md#prepare-the-cited-search-pilot-from-a-publisher-run).
Qualify the document index and its passage attachment together before switching
the public service.

After the first successful publication, enable regular updates with
`sudo systemctl enable --now spicyengine-update.timer`. The timer checks every
minute with `--prefer-staged` using the same publisher and release lock, so it
prepares and indexes a staged candidate release ahead of the live
`viewer-publications/manifest.json` flip (and falls back to the live pointers
otherwise). If the archive and text pointers disagree, the current index stays
online and the next run retries. When live SpicyEngine has attached passage
embeddings, `spicyengine-update` refuses a bare publish that would drop them
unless you supply `--passages-manifest /path/to/manifest.json` (which validates
the manifest against the target release before publishing and attaches passages
with the new `config_version`) or explicitly pass `--allow-drop-passages`.
When live SpicyEngine also indexes `keyword_parquet` or uses `layout="unified"`,
`spicyengine-update` refuses to attach a vector-only manifest unless you pass
`--ensure-keywords` (which builds and verifies the sibling `keywords/` directory
before publishing, hard-linking unchanged shards from the live keyword directory
or `--previous-keywords /path/to/keywords` and writing `keyword_parquet` into
`passages-attach.json`), `--unified-passages` (which builds and verifies text,
`float16` vectors, committee keys, and document dates in sibling `unified-v2/`,
reusing unchanged shards from `--previous-unified` or the live unified
directory), or explicitly pass `--allow-drop-passage-keywords`.
To add the fields to a retained unified build, pass its attachment manifest and
`--unified-passages`. The build uses the retained `unified/manifest.json`,
the files it verifies, and the matching prepared documents. For a deliberate
rollback that reattaches the previous layout, pass its original attachment
manifest and `--allow-drop-passage-fields`.
After `attach-passages`, `spicyengine-update` inspects `/proc/meminfo` and logs
a structured stderr warning if swap usage exceeds `--swap-warn-gib` (default
`2.0` GiB); pass `--recycle-db-if-swapped` (requires root/systemctl privileges)
to restart `spicyengine-db.service` and `spicyengine.service` automatically when
swap exceeds that threshold.
The passage builder can also be run standalone via
`python -m viewer_publication.passage_keywords --serving <dir> --prepared <dir> --output <dir> --release-id <sha>`
(add `--build-unified --dimensions 512` for unified Parquet, also pass
`--from-unified` when `--serving` is a verified legacy unified directory, or
use `--stamp-manifest` to verify an existing `keywords/` directory and seed its
`manifest.json` in place).
For incremental Apple Silicon EmbeddingGemma 2 delta encoding and serving overlay
assembly, use `python -m viewer_publication.passage_delta_encode` (`source-delta`,
`encode-delta`, `prepare-serving`, `verify-parity`).
The assembler checks each document's selected passage field and any retained body
digest before it reports coverage. For unchanged unified shards that store literal
text without a source digest, the assembler verifies the selected field and
reports how many documents carried their existing passage text forward. It
compares stored text for the assembled delta and re-anchored documents. Use a
fresh output directory when changing the delta plan.

Before reusing unified passages for a text-only change outside the assembler, use
`python -m viewer_publication.passage_delta_encode verify-serving --serving <dir>
--documents <dir> --member <key>`. Repeat `--member` for every member whose selected
field or text changed between the previous and proposed prepared releases. The
check uses each selected body digest where available and compares literal spans
at their current source coordinates where the digest is absent. A member-scoped
receipt covers only the requested members. Run without `--member` for a full
source audit, which reads the literal spans needed to verify older unified shards.
Inspect the latest attempt with `journalctl -u spicyengine-update.service`.
Stop the timer before deliberately holding the host on an earlier pin.
An exact release match is required for Congress Explorer’s hosted search tools.

Search filters use the most recent formal name in the release's committee directory,
or the directory's display name where it has no name history. Earlier names are
searchable and selections keep their original committee IDs. The first update of
an existing release reads only its committee ID column and the pinned directory.

The search filters and archive viewer share the document classification vocabulary in
`packages/congress_shared/src/congress_shared/data/document-classifications.json`.
The search release publishes its display names and definitions as filter metadata.

Pass `--source-dir /absolute/path` to reuse matching local `detail.parquet`,
`sources.parquet`, `committees.parquet` or `body_text.parquet`. The producer verifies supplied files
in place. It verifies downloads while writing and releases its own download
copies after the prepared output commits. Keep the previous and current
release files while their native indexes reference them. The command changes
neither public routing nor the upstream publication.

### Browser access for Congress Explorer

The [Caddy site block](Caddyfile) belongs to the public search host. Use it
alongside the gateway's other sites. Validate the complete configuration with
`caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile` and use
`caddy reload` with the same arguments. Retain the previous configuration for
rollback. No search index or database restart is needed.

The Pages origin can submit JSON searches and read the returned section.
Check both requests from the deployed Explorer. The search preflight should
return 204 for that origin and POST. A different origin must receive no
access-control grant. Verify the release identifier, a result link and its
passage before accepting a change. Keep the hosted search link available if
the service is unavailable.
