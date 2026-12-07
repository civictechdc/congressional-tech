from datetime import date
from viewer_publication.act_evidence import section_heading_occurrences
from viewer_publication.caption_citations import studio_identity

NAMES = {"endangered species act", "education services act"}
WITNESS = '''The Endangered Species Act ("ESA") applies.

F. Section 7 Consultation


Once a species is listed, for actions with a federal nexus, ESA section 7
consultation applies. Section 7 of the ESA provides that each Federal agency
must consult.'''


def test_heading_needs_local_repeated_number_topic_and_defined_act():
    match, = section_heading_occurrences(WITNESS, NAMES)
    assert match["matched_text"] == WITNESS[match["span_start"]:match["span_end"]] == "Section 7"
    assert match["cited_reference"] == "act_relative:endangered species act:7"
    for text in (WITNESS.replace("ESA section 7", "ESA section 8"),
                 WITNESS.replace("section 7\nconsultation", "section 7\nprocedure"),
                 WITNESS.replace("Section 7 of the ESA", "A different Act"),
                 WITNESS.replace("Once a species", "Other paragraph.\n\nOnce a species"),
                 WITNESS + '\nEducation Services Act ("ESA")',
                 WITNESS.replace('Endangered Species Act ("ESA")', "law")):
        assert not section_heading_occurrences(text, NAMES)


def test_studio_identity_requires_official_playlist_matching_video():
    url = "https://www-senate-gov-media-srs.akamaized.net/hls/live/2036792/govtaff/govtaff102523/master/text_1.m3u8"
    assert studio_identity("senate:govtaff102523", url) == ("govtaff", date(2023, 10, 25))
    assert studio_identity("senate:govtaff102423", url) is None
    assert studio_identity("senate:govtaff102523", url.replace("akamaized.net", "example.org")) is None


def test_existing_application_needs_matching_named_act_and_amendment_scope():
    from viewer_publication.act_evidence import amendment_application_occurrences
    text = ('Section 505(j) of the Federal Food, Drug, and Cosmetic Act (21 U.S.C. 355(j)).\n'
            'SEC. 302. APPROVAL PROCESS.\nSection 505–1 of the Federal Food, Drug, and Cosmetic Act '
            '(21 U.S.C. 355–1) is further amended—\n(1) by adding: '
            '"the applica-\ntion under section 505(j)."\n'
            'SEC. 303. ANOTHER MATTER.\napplication under section 505(j).')
    names = {"federal food, drug, and cosmetic act"}
    occ, = amendment_application_occurrences(text, names)
    assert occ["matched_text"] == text[occ["span_start"]:occ["span_end"]] == "section 505(j)"
    assert "act_relative:federal food, drug, and cosmetic act:505(j)" in occ["cited_reference_aliases"]
    assert not amendment_application_occurrences(text.replace("355(j)", "unknown").replace("(21 U.S.C. unknown)", ""), names)


def test_abbreviated_code_needs_repeated_explicit_coordinate_and_amendment_language():
    from viewer_publication.act_evidence import repeated_code_occurrences
    text = ("Section 3325 of title 31, United States Code, governs payment. "
            "Subsection (c) amends section 3325(a) of title 31 by holding officials accountable. "
            "Section 3325 of title 31 of the Internal Rules governs something else. "
            "Subsection (d) amends section 2000 of title 31 by adding terms.")
    hit, = repeated_code_occurrences(text)
    assert hit["matched_text"] == "section 3325(a) of title 31"
    assert hit["cited_reference"] == "usc_section:31-3325"
    assert hit["cited_reference_aliases"] == ["usc_section:31-3325(a)"]


def test_bill_amendments_preserve_only_existing_qualified_code_spans():
    from viewer_publication.act_evidence import bill_amendment_occurrences
    current = ('Chapter 115 of title 28, United States Code, as amended by this Act, is further amended '
               'by inserting after section 1738B the following: "§ 1738C. New governing rule."')
    hit, = bill_amendment_occurrences(current)
    assert (hit["matched_text"], hit["cited_reference"]) == ("section 1738B", "usc_section:28-1738b")
    assert not bill_amendment_occurrences(current.replace("United States Code", "city code"))
    assert not bill_amendment_occurrences(current.replace("inserting after", "adding"))
    same = ("The term is given such term under section 7 of title 1. "
            "Section 7 of title 1, United States Code, is amended to read as follows:")
    assert bill_amendment_occurrences(same)[0]["cited_reference"] == "usc_section:1-7"
    assert not bill_amendment_occurrences(same.replace("Section 7 of title 1,", "Section 7 of title 2,"))
    program = ("Section 308103 of title 54, United States Code, is amended. "
               "Its program established under section 308103(b); the grant program established under section 308103(b).")
    hits = bill_amendment_occurrences(program)
    assert len(hits) == 2 and all(h["cited_reference_aliases"] == ["usc_section:54-308103(b)"] for h in hits)
    assert not bill_amendment_occurrences(program.replace("Section 308103 of title", "Section 308101 of title"))
    assert not bill_amendment_occurrences(program.partition(";")[0])


def test_formal_title_amendment_agrees_with_pinned_date_origin_and_code(tmp_path):
    import json
    from hashlib import sha256
    import pyarrow as pa
    import pyarrow.parquet as pq
    import pytest
    from viewer_publication.act_evidence import OriginalActSections

    names = tmp_path / "names.xhtml"
    names.write_text('<html><body><div class="popular-name-table-entry"><p class="popular-name">'
                    'Library of Congress Trust Fund Board Act</p><p content-type="cite" datekey="1925-03-03" '
                    't3searchkey="1925:423">March 3, 1925</p></div></body></html>')
    sections = tmp_path / "sections.parquet"
    pq.write_table(pa.Table.from_pylist([dict(table3_key="1925:423", act_section="4", usc_title="2", usc_section="160", status=None)]), sections)
    manifest = tmp_path / "index.json"
    manifest.write_text(json.dumps({k:dict(path=v.name,sha256=sha256(v.read_bytes()).hexdigest())
                                   for k,v in (("popular_names_xml",names),("act_sections",sections))}))
    text = ('The first paragraph of section 4 of the Act entitled "An Act to create a Library of Congress '
            'Trust Fund Board, and for other purposes", approved March 3, 1925 (2 U.S.C. 160), is amended—')
    idx = OriginalActSections(manifest)
    hit, = idx.occurrences(text)
    assert hit["cited_reference"] == "usc_section:2-160"
    assert hit["matched_text"] == text[hit["span_start"]:hit["span_end"]]
    for term, substitution in (("March 3", "March 4"), ("section 4", "section 9"), ("160", "161"),
                                ("Library of Congress", "State Library"), ("is amended", "is proposed")):
        assert not idx.occurrences(text.replace(term, substitution))
    names.write_text("<html></html>")
    with pytest.raises(ValueError, match="digest"):
        OriginalActSections(manifest)
