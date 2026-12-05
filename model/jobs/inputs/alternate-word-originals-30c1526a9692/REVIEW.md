# Retained Word originals outside the selected archive records

Eight Word originals from archive `30c1526a9692` have independently addressable readings. Six alternate links pair different hearings. Frank Pallone’s Word file and PDF contain the same statement. Mark Begich’s Word file is held by the capture ledger without a document row. The private corpus uses each Word file’s own SHA-256 as its record key and links each quote to that file. [ct-wxn9](../../../../.tickets/ct-wxn9.md)

| Word source | Event in Word | Event on the earlier selected record | Word archive digest prefix |
| --- | --- | --- | --- |
| Charles E. Grassley | April 6, 2011, The Dangers of Synthetic Cannabinoids and Stimulants | June 15, 2011, Illegal Tunnels on the Southwest Border | `9f569476d88a` |
| Douglas Holtz-Eakin | June 15, 2016, The Need for Budget Process Reforms | September 14, 2016, Growing Risks to the Budget and Economy | `a66a740c47e4` |
| Kevin Gover | May 24, 2012, Programs and Services for Native Veterans | June 16, 2011, Smithsonian repatriation | `60c4682e8419` |
| Kevin Washburn | September 14, 2012, nomination for Assistant Secretary for Indian Affairs | February 9, 2012, legal opinion on internet gaming | `f9c101261ba4` |
| Rose Weahkee | September 22, 2011, Tribal Law and Order Act One Year Later | July 14, 2011, Native Women: Protecting, Shielding, and Safeguarding Our Sisters, Mothers, and Daughters | `c672e9c78678` |
| Yvette Roubideaux | March 8, 2012, FY 2013 Indian Health Service budget | March 15, 2011, FY 2012 Indian Health Service budget | `a72016a9a771` |
| Frank Pallone, Jr. | September 13, 2023, Keeping the Lights On | Same statement. All 739 normalized words match in order, with five extra date and page tokens in the PDF. | `692dbae887c8` |
| Mark Begich | November 10, 2011, Alaska Safe Families and Villages Act | No selected archive record | `9f1eab80ce81` |

[The reviewed source rows](review.json) name the contributor, hearing, date, exact retained file, publisher address, event evidence, and frozen capture receipt. The source check verified SHA-256 at acquisition and read the rendered first page of every Word original and its paired original where applicable. The compared text came from the frozen selected public export, or the v16 native stage for the Gover DOCX. The visual check covers the title, date, contributor, issuing body, and opening text. The byte-level comparison covers the full selected and alternate readings.

## Scope and gaps

The frozen archive detail lists ten Word-labeled alternates. Package inspection identified seven real Word files, one PPTX presentation, and two XLS spreadsheets. The exact presentations and spreadsheet receipts are tracked in [ct-ml6w](../../../../.tickets/ct-ml6w.md). All 25 Word-suffixed recovery observations resolve to already qualified primary documents. Six Word-suffixed source addresses outside the earlier primary inventory map to the retained alternates. The other, Lewellyn’s House DOCX URL, returned a 1,245-byte HTML “404 - File or directory not found” body at frozen receipt line 449. Its selected PDF remains searchable.

The native read of frozen capture snapshot `1272506179038806442` surfaced 36 additional bodies after excluding the examined primary and archive-linked bodies. Their retained bytes contained one DOCX (Begich), three PDFs, 28 HTML responses or redirects, two gzip WARC responses, one empty HTTP response, and one empty body. Decoded payloads of both WARC responses exactly match the already qualified Brown and Miller Word originals. An independent byte-verified examination enumerated all 259 retained ZIP archive containers with zero Word member names or signatures. The evidence covers the archive detail and recovery labels, source address and member suffixes, and the frozen capture URL, requested URL, member path, or format signals. It establishes no claim about undiscovered publisher copies.

## Reproduce the private corpus

Use the ordinary body-text plan and stage for the eight frozen capture receipts with SpicyDocs `0.85.0+word.20261205.2`. The export joins exactly the reviewed keys and verifies each native reading version, settled Word format, text hash, and retained source hash. It writes content-addressed Parquet and JSON manifest files. The manifest points to the archived release and records the two native stage SHA-256 values. Existing archive bookmarks and primary text continue to use the maintained publication path.

Set `word_review` to the main checkout’s `.cache/archive-release/reviews/cbwt-816w/alternates` directory, then run from this checkout.

```sh
.venv/bin/python -I -m viewer_publication.alternate_word_export \
  --review-path model/jobs/inputs/alternate-word-originals-30c1526a9692/review.json \
  --body-text "$word_review/native-complete/stage/body-text.parquet" \
  --readings "$word_review/native-complete/stage/readings.parquet" \
  --originals "$word_review/native-complete/originals" \
  --output "$word_review/candidate"
```

The private SpicyEngine definition in `dataset.json` reads the manifest’s Parquet file, with `body` as the searchable text, `source_url` as the exact archived object, and `text_sha256` as the excerpt key. The verified Parquet SHA-256 is `13472f7645ddc588aef7e4c377aaf1df15a34f43a87cd6ae6b426a6b7a3928bd`. Search and record requests retrieved all eight named originals. Each pinned passage citation returned its exact quotation and downloaded bytes that match the original SHA-256. The service refused a changed offset, text hash or edition, a fabricated page, and use of the earlier primary record ID as a shortcut to a Word source. Only the reviewed Pallone pair carries an equivalent archive key.

The main checkout retains `alternates/inputs/frozen-ledger`, `alternates/inputs/ledger-custody`, `alternates/native-complete/receipt.json`, `alternates/comparison/mechanical.json`, `alternates/visual`, and `alternates/search-proof.json` under the review directory. The independent ZIP proof is in `independent/containers/summary.json`. Public activation is tracked separately in ct-wxn9.

## Full archive replay and search verification

Private archive `1ee680f5159d` separates the six statements and admits the Begich original through its exact reviewed recovery input. The old primary keys and saved bodies for all six still resolve. The dated Pallone pair remains together. Across the archive the gate found zero lost or dangling links. The other 321,376 document records retained the same substantive fields. Reviewers accounted for all ten change groups and the release gate accepted the candidate against live `30c1526a9692`. [Change groups and evidence](../../release-causes/30c1526a9692-1ee680f5159d.json)

The ordinary archive text exporter selected all seven new primary bodies at their reviewed text checksums. A private SpicyEngine contained 515 document keys for 514 distinct primary Word originals. One original has two document keys. The equivalent Pallone Word original is separately retrievable through its source-specific citation. We verified the source, full text and checksum at all 515 ordinary document links. Seven source-specific quoted queries each ranked the correct original first in both full-text and hybrid search. The corresponding unquoted hybrid queries ranked the original between first and tenth. The native index contained 3,476 source-verified passages, including 39 from the seven new primary bodies. Each of the seven citations returned the exact quotation and rejected a shifted offset or invented physical page. [Private search results](../../release-causes/evidence/30c1526a9692-1ee680f5159d/native-search.json)

The source-keyed readings carry the dates shown in the Word originals. The ordinary archive still leaves date and meeting fields empty for these records. Four statements have confirmed printed hearing packages without numeric meeting IDs. The House Budget roster confirms Holtz-Eakin's appearance but supplies no attachment identifying this file. The Grassley caucus proceeding has no numeric meeting ID in the frozen archive. The source dates and evidence are available for a separately reviewed metadata change. [Metadata review](../split-word-hearing-metadata-66fa80fe97a6/review.json)

The complete private text export for this archive is `aeec041a1a8f`. It preserves all four fields of every one of the preceding 320,527 rows and adds seven original Word readings. The result has 320,534 rows. The verifier rejected incorrect source, archive and detail inputs. A retry of the normal reviewed-row installer added zero duplicate rows. The private search documents were checked against this exact export. All seven download links returned HTTP 200 and bytes matching the archived originals. [Text and search verification](../body-text-selection-v17/private-pair-verification.json) · [Download checks](../../release-causes/evidence/30c1526a9692-1ee680f5159d/download-checks.json)
