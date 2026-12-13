# Document archive and committee explorer

The document archive is served at `/archive/`. `src/components/explorer/archive/ArchiveExplorer.tsx`
uses the archive worker and `reader/archive.ts` to open one immutable engine release.
The release pointer contains `release_id`; the reader refuses legacy viewer pointers.

The archive reader reads Parquet columns and row groups through bounded HTTP ranges.
It uses the release schema registry, checks pinned startup bytes, and loads document
sources and saved copies only when requested. Saved bodies remain in the raw archive.

`npm run test:explorer` checks the archive helpers and the retained committee reader.
`npm run contract:archive-ci` builds hand releases through the engine and checks the
actual browser. The publisher runs the maintained archive contract and canary before
flipping the release pointer. A failure leaves the previous release selected.

`npm run measure:archive` and `npm run targets:archive` maintain the archive measurement
harness and its targets. Device and live-publication gates remain owner-run steps.

Congress Explorer at `/archive/` browses documents, hearings, committees, witnesses,
members, bills, and nominations in the same immutable engine release. It provides direct
file links, saved copies, and source evidence where available. The old `/dashboard/`
route forwards event-ID and filter bookmarks to Congress Explorer. Old record UUID
links show a removal notice and a search link; they do not load a historical ID map.
Its former Coverage and Gaps views have closed. Readers can find source evidence
on individual hearing pages.

Pages builds run the explorer checks and the native archive contract before
uploading the static site. Archive releases publish separately through the engine
publisher. The removed `/filenames/` redirect and filename worker are not public routes.

Pages builds use the workflow's application revision without staging the retired
`pipeline-data/committee-explorer/public` files. The independent
`/youtube-coverage/` report still reads `public/data/youtube/youtube_event_id_report.csv`.
Retained old publications and application revisions remain rollback evidence.

## Prepared Explorer tabs and records

Run both generators against the same verified archive release using the project's pinned Node runtime.
Choose fresh output directories outside the input release.

```sh
node apps/site/scripts/build-explorer-browse.mjs --release "$release" --output "$pages"
node apps/site/scripts/build-archive-records.mjs --release "$release" --output "$records" \
  --attribution "$audit/attribution.json" --attribution-sha256 "$attribution_sha" \
  --disclosures-sha256 "$disclosure_pointer_sha"
```

Serve the record output with compression. Keep its immutable `objects/` files while clients can still refer to them. Its `selector.json` names a complete generation. Build the site with `EXPLORER_BROWSE_DIR` set to the page output, `PUBLIC_WITNESS_PILOT_URL` set to that selector URL, and `PUBLIC_WITNESS_PILOT_KEYS='*'` to enable the full record catalog. The build copies verified tab assets into the site. The browser checks the selected archive and content digest before displaying each prepared answer. Other query shapes use the existing worker. Omitting the settings builds a site that uses the worker directly.

The Pages workflow pins the archive release, browse bundle checksum, index checksum, and record root in the **Stage verified Explorer browse pages** step. For a new generation, publish the immutable data first, then update these pins together. Pages checks both catalogs against the same release before building.

## Prepared identities, relationships and witness disclosures

Run the [witness ownership audit](../../docs/recovery/reviewed-witness-pairs.md) for the exact release before either record build. Supply the verified audit and public disclosure pointer digests to both. Keep the private evidence outside the published catalog. Both builders accept `--reuse-objects DIR` pointing to a retained objects directory and compare each copy with newly computed bytes.

Build against the full base record catalog plus verified snapshots of both external publications. The identity input directory contains the lookup manifest, publication manifest and their identity, identifier, witness-decision and relationship tables. The disclosure directory contains the public witness-profile pointer and its grants and career tables. Use the native archive for that same release to resolve saved disclosure sources by body checksum.

```sh
node apps/site/scripts/build-explorer-enrichments.mjs \
  --base "$records" --base-root "$base_root" --archive "$release" \
  --identity "$identity_inputs" --disclosures "$disclosure_inputs" --output "$delta" \
  --attribution "$audit/attribution.json" --attribution-sha256 "$attribution_sha" \
  --disclosures-sha256 "$disclosure_pointer_sha"
.venv/bin/python scripts/publication/publish-explorer-enrichments.py \
  --data "$delta" --endpoint "$r2_endpoint"
```

The default upload checks the live archive. For an already staged successor, pass `--staged-after "$live_release_id"`. The publisher checks the live and staged IDs before upload and again before publishing the immutable selector. This step leaves the archive and Pages selection unchanged.

Use standard AWS credentials for the R2 upload. The publisher reuses verified objects from the base catalog, uploads changed objects under their content hashes, then publishes an immutable selector named for the new root. Update the record root in the Pages workflow after publishing. Repeat this build whenever the selected archive, SpicyEntities release or disclosure release changes. The build receipt records the source versions and file hashes.
