from datetime import date
from hashlib import sha256
import json

import pyarrow as pa
import pytest

from viewer_publication import cited_authorities as citations
from viewer_publication.archive_field_citations import FieldSource
from viewer_publication.bill_sponsors import BillSponsors


def test_archive_supplier_passes_bill_body_to_amendment_reader(tmp_path):
    text = ("Chapter 115 of title 28, United States Code, as amended by this Act, is further "
            "amended by inserting after section 1738B the following:")
    digest = sha256(text.encode()).hexdigest()
    common = dict(source_id="archive-documents", body=text, format="txt", member_path=None,
                  saved_body_sha256=digest, text_sha256=digest, page_offsets=None, pdf_url=None,
                  source_url=None, record_aliases=None, citation_versions=None)
    batch = pa.RecordBatch.from_pylist([
        common | dict(member_key=key, edition_id=key, identifiers=[package])
        for key, package in (("bill", "BILLS-117hr8404eh"), ("hearing", "CHRG-117hhrg42"))
    ])
    gen = citations.CitationGeneration(tmp_path, tmp_path / "reads.sqlite", {"coverage": {"truncated": 0}}, {},
                                      selectors=("usc_section:28-1738b",))
    try:
        bill, hearing = gen.add_batch(batch, "00", gen.schema(batch.schema)).to_pylist()
        assert [(r["matched_text"], r["cited_reference"]) for r in json.loads(bill["citation_occurrences"])] == [
            ("section 1738B", "usc_section:28-1738b")]
        assert not json.loads(hearing["citation_occurrences"])
    finally:
        gen.close()


@pytest.mark.parametrize(("day", "speaker", "description", "expected"), [
    ("2007-05-08", "Rep. Lynn Woolsey", "Rep. Lynn Woolsey discusses H. Res. 376.", True),
    ("2007-05-06", "Rep. Lynn Woolsey", "Rep. Lynn Woolsey discusses H. Res. 376.", False),
    ("2007-05-12", "Rep. Lynn Woolsey", "Rep. Lynn Woolsey discusses H. Res. 376.", False),
    ("2007-05-08", "Rep. Lynn Woolsey", "Rep. Lynn Woolsey discusses last year's H. Res. 376.", False),
    ("2007-05-08", "Rep. Lynn Woolsey", "Rep. Nancy Pelosi discusses H. Res. 376.", False),
    ("2007-05-08", "Rep. Nancy Pelosi", "Rep. Nancy Pelosi discusses H. Res. 376.", False),
    ("2007-05-08", "Rep. Lynn Woolsey", "Rep. Lynn Woolsey discusses H. Res. 378.", False),
    ("2007-05-08", "Rep. Lynn Woolsey", "The meeting discusses H. Res. 376.", False),
])
def test_video_measure_requires_corroborated_speaker_date_and_same_number(day, speaker, description, expected):
    from spicy_docs_members import MemberMentionIndex
    names = (("Lynn", "Woolsey", "W000738"), ("Nancy", "Pelosi", "P000197"))
    members = MemberMentionIndex.from_legislators([
        dict(id={"bioguide": identifier}, name={"first": first, "last": last},
             terms=[{"type": "rep", "start": "2007-01-03", "end": "2009-01-03", "state": "CA", "district": 1}])
        for first, last, identifier in names], roster_as_of="2008-01-01")
    sponsors = BillSponsors.__new__(BillSponsors)
    sponsors.members = members
    sponsors.as_of = date(2008, 1, 1)
    sponsors.by_id = {"110-hres-376": {("W000738", date(2007, 5, 7))}}
    src = FieldSource("videos", "video", "source_description", description, f"{speaker} on H. Res. 376",
                      document_date=date.fromisoformat(day))
    got = sponsors.occurrences(src)
    assert bool(got) == expected
    if expected:
        assert len(got) == 1 and got[0]["cited_reference"] == "bill_number:110-hres-376"
        assert description[got[0]["span_start"]:got[0]["span_end"]] == "H. Res. 376"
