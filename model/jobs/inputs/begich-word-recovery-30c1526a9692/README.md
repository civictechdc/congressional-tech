# Private Begich Word recovery

[The reviewed decision](decision.jsonl) admits the exact archived Word statement through the existing recovery publisher. [The source evidence](source-evidence.json) binds it to the frozen receipt and retained file, the byte-identical current Senate copy, and the November 10, 2011 Indian Affairs hearing. [ct-kwho](../../../../.tickets/ct-kwho.md)

The exact frozen capture occurs once with a publisher URL and HTTP 200, as a candidate-only retained import. The two other sightings of the same body are a retained file descriptor and a validation reference. Both lack a fetch HTTP status and final URL. The test-host capture is an empty failure. The documented recovery adds one DOCX to the private archive slice, next to both already-published hearing PDFs with their original link keys.

The private ordinary archive and text export use document link key `9e1729535945f812`. The native search consumer returned the exact quotation at its pinned character offsets and linked to the original archived Word bytes. It refused modified offsets, edition and checksum, plus a fabricated page. The archive displays the original filename with the precise current publisher URL in the recovery row. Its ordinary address lookup resolves the legacy address. The publisher address has no separate lookup alias on this slice. The date, contributor and hearing identity are present in the reviewed evidence and the separate source-keyed Word corpus. The recovery adds no inferred date or meeting key to the ordinary archive row.

## Review and release steps

1. Verify the SHA-256 in `decision.jsonl` matches `source-evidence.json`. Check the receipt and current retained object, then review the private slice and HTTP proof in the main checkout’s `.cache/archive-release/reviews/begich-word-recovery` directory.
2. Create and inspect the existing provenance stage locally. Set `review_stage` to a fresh directory outside the checkout.

   ```sh
   decision=model/jobs/inputs/begich-word-recovery-30c1526a9692/decision.jsonl
   .venv/bin/python -I -m congress_api.cli.provenance \
     --stage "$review_stage" --records "$decision" --kind recoveries \
     --decided-at 2026-12-05T19:00:00Z
   .venv/bin/python -I -m congress_api.cli.provenance --stage "$review_stage"
   ```

3. Once authorized, import the reviewed provenance stage through the same CLI’s `--apply` option. The source object and capture receipt already exist. Run the ordinary archive model with the selected recovery journal and review the exact new document, both unchanged PDF identities, and the source and recovery links on the full candidate.
4. Use the reviewed `docx_text` reading at the pinned SpicyDocs version in the next explicit text selection and reviewed rows. Keep v15 and v16 selections as issued. Run the full archive, text and search release gates before any public pointer changes.

The local evidence includes `decision-stage-inspection.log`, both native model builds under `private-model`, and `http-proof.json` with the matching record and quotation. The local stage has one recovery record and one object. Its import and any public selection remain pending.
