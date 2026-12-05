# Witness claims, slice 1: the ct-kt2o record by checkable model extraction (ct-8pbz)

On December 4, 2026 the owner approved automating the reviewer's record that ct-kt2o qualified by hand
([witness-identity-next-slice-20261120.md](witness-identity-next-slice-20261120.md)): a role stated in an
archived biography or Truth-in-Testimony form, with verbatim byte spans, attached to one appearance. The plan
is `artifacts/spicyentities-phase2-20261204/plans/witnesses.md` (packages C0-C7). The output is an internal,
digest-pinned claims bundle; nothing enters a public release, and no person key, alias or redirect changes.

## How a claim is made

1. **Inputs** (`congress_docmeta.witness_claims.inputs`). Release `0e7084cde775` (tables digest-verified),
   pinned `pdf_text` 2980a4db texts re-hashed on read. A seeded stratified draw: 150 biographies (half from
   same-name groups, 30 with OCR pages, by Congress and length quartile) and 50 Truth-in-Testimony forms from
   Congresses 117-119; a held-out 50 for the one prompt revision; 11 plants (ct-kt2o's 8 biographies, the
   Cotton misfiled form, two biographies on the citation-bridge list).
2. **Extraction** (`run`). The model reads the document text only: no witness name, organisation or
   filename. Claude (claude-opus-5-5, medium) is the bundle's arm; Codex (gpt-6.2-sol, medium) runs blind for
   agreement. Completions are cached by content address in the V7 factory's `SixTupleCache`.
3. **Verification** (`verify`). A quote counts only if it occurs in the text after NFKC and whitespace
   collapse (OCR-fuzzy repair only on OCR pages, flagged). Every value must lie inside its evidence; a past
   role needs a cue word or a year in its sentence. Offsets are recomputed as UTF-8 bytes.
4. **Attachment** (`attach.sql`, pinned DocSpec engine). CT's own name steps (`person-nicknames`,
   `appearance-people`, `person-given-tokens`, `person-same-family`, `person-given-matches`) are loaded
   unchanged. A document's claims attach to a linked appearance only when it has exactly one grounded subject;
   family and given names agree and no stated middle initial or suffix clashes; the committee's organisation
   (else position) is corroborated by an agreeing verified claim or by all its words in the text, never by a
   bare acronym; and the document is dated within 45 days of the appearance. Otherwise the disposition is
   `unresolved_subject` or `unresolved_multiple_subjects` with a reason; an unverified claim is
   `rejected_ungrounded`.

## Qualification

The ledger is `<main checkout>/.cache/archive-release/witness-claims-slice1-20261204/qualification/
witness-claims-qualification.json`; the bundle and `RECEIPTS.json` are under `bundle/` beside it.
Figures there supersede any copied here. At the time of writing: every planted wrong link (15 per family,
plus the natural Hall link) was withheld; 100% of accepted spans replayed from `text_sha256` and byte
offsets; the model arm's recall exceeded the sentence-cue arm by about 49 points against a blind role list;
the independent raw check (`scripts/measure/witness_claims_raw_check.py`) flagged its planted wrong
attribution. The 100-claim read and the raw-check plant await a reviewer other than the author.

## Limits

- The recall reference is Codex at high effort, not a third family (agy needs an interactive login).
- The ct-kt2o Vallas plant was mislabelled: her biography states a seat on the National Academy of Social
  Insurance board, so extracting it is right.
- Corroboration is conservative: committee typos, acronym-only organisations and name-order differences
  withhold the document. Unresolved is the safe direction; no rule here can write an identity.
- The as-of date is the appearance date; the Truth-in-Testimony signature date is not extracted.
