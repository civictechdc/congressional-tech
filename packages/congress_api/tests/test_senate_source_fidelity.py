"""Real retained HTML keeps witness-card ownership through state and adaptation."""
import json
from pathlib import Path

import pytest
from congress_api.matching.senate_pages import retained_matches
from congress_api.parsers.senate import parsed
from test_explorer_senate_adapter import adapt, of_kind, retained_page

FIXTURES = Path(__file__).parent / "fixtures" / "meeting_inventory"
URL = "https://www.aging.senate.gov/hearings/-21st-century-caregiving-supporting-workers-family-caregivers-seniors-and-people-with-disabilities"
FILE = "https://www.aging.senate.gov/download/sca_ai-jen_poo_6_17_21"


@pytest.mark.parametrize("number,people,owned", [(1, 3, 0), (2, 1, 1), (3, 3, 0), (4, 2, 2), (5, 1, 0), (6, 7, 7), (7, 3, 3)])
def test_all_seven_real_card_layouts(number, people, owned):
    result = parsed((FIXTURES / f"senate-{number}.html").read_text(), URL)
    assert len(result["witness_metadata"]) == people
    assert sum(bool(file["witness_indexes"]) for file in result["document_metadata"].values()) == owned
    for file in result["document_metadata"].values():
        assert all(0 <= index < len(result["witnesses"]) for index in file["witness_indexes"])


def test_real_page_preserves_content_order_and_player_attributes_in_source():
    saved = json.loads(json.dumps(parsed((FIXTURES / "senate-aging-page-content.html").read_text(), URL)))
    saved["events"] = ["12"]
    content = saved["page_metadata"]
    assert content["text"].index("Member Statements") < content["text"].index("Witnesses") < content["text"].index("Related Transcripts")
    player, = content["media"]
    assert player == {"tag": "iframe", "attributes": {
        "title": " 21st Century Caregiving: Supporting Workers, Family Caregivers, Seniors and People with Disabilities",
        "src": "https://www.senate.gov/isvp/?auto_play=false&comm=aging&filename=aging061721&poster=https://www.aging.senate.gov/assets/images/video-poster.png"}}
    assert content["links"] == [{"text": "Back To Hearings", "attributes": {
        "class": "Breadcrumbs__button h-100 mt-5 mt-lg-0 mb-3", "href": "https://www.aging.senate.gov/hearings"}}]
    retained_page(adapt(saved), saved)


def test_real_panel_heading_is_preserved_on_each_explicit_member_card():
    saved = parsed((FIXTURES / "senate-4.html").read_text(), URL)
    assert {card["panel"] for card in saved["witness_metadata"].values()} == {"Witness Panel 1"}
    words = saved["page_metadata"]["text"]
    assert words.index("Witness Panel 1") < words.index("Shannon Estenoz") < words.index("Chris French")


def test_source_content_keeps_repeated_prose_meta_and_data_but_not_scripts():
    raw = '<meta name="description" content="A hearing summary"><p>Repeated fact</p><p>Repeated fact</p><script>Executable boilerplate</script><style>Layout boilerplate</style><script type="application/ld+json">{"description":"Source fact"}</script>'
    saved = parsed(raw, URL)["page_metadata"]
    assert saved["text"] == "Repeated fact\nRepeated fact"
    assert saved["meta"] == [{"name": "description", "content": "A hearing summary"}]
    assert saved["structured_data"] == ['{"description":"Source fact"}']


def test_non_file_source_links_keep_literal_text_destination_and_attributes():
    raw = '<p>Legislative hearing on <a href="https://www.congress.gov/bill/119th-congress/senate-bill/10" data-bill="s10" title="Source bill">S. 10</a></p><p>Witness organization: <a href="/about" rel="external">Institute</a></p><a href="/document.pdf" type="application/pdf">Testimony</a>'
    saved = json.loads(json.dumps(parsed(raw, URL)))
    saved["events"] = ["12"]
    assert saved["page_metadata"]["links"] == [
        {"text": "S. 10", "attributes": {"href": "https://www.congress.gov/bill/119th-congress/senate-bill/10", "data-bill": "s10", "title": "Source bill"}},
        {"text": "Institute", "attributes": {"href": "/about", "rel": "external"}}]
    assert saved["document_metadata"]["https://www.aging.senate.gov/document.pdf"]["attributes"] == [{"href": "/document.pdf", "type": "application/pdf"}]
    retained_page(adapt(saved), saved)


def test_real_inline_player_configuration_survives_without_executing_javascript():
    from lxml import html
    raw = (FIXTURES / "senate-hsgac-player-config.html").read_text()
    saved = json.loads(json.dumps(parsed(raw, "https://www.hsgac.senate.gov/hearings/whistleblower-testimony-on-the-covid-coverup/")))
    scripts = saved["page_metadata"]["media_scripts"]
    assert scripts == [{"attributes": dict(node.attrib), "text": node.text or ""} for node in html.fromstring(raw).xpath(".//script")]
    assert len(scripts) == 4
    assert 'archive_stream = "govtaff051326"' in scripts[0]["text"]
    assert 'archive_offset = "910"' in scripts[1]["text"]
    assert 'originalTimestamp = 1778665620' in scripts[2]["text"]
    assert 'iframeSrc.replace("STREAM", encodeURIComponent(archive_stream))' in scripts[3]["text"]
    assert not saved["page_metadata"].get("media")
    saved["events"] = ["12"]
    rows = adapt(saved)
    source = retained_page(rows, saved)
    readback = json.loads(source.model_dump_json())
    assert readback["payload"] == source.payload
    assert readback["payload"]["page_metadata"]["media_scripts"][1]["text"] == scripts[1]["text"]
    assert not of_kind(rows, "material")


def test_generic_player_library_options_are_not_hearing_configuration():
    raw = '<script>const app={player:"jwplayer",youtube:true};</script><script src="/player.js"></script>'
    assert "media_scripts" not in parsed(raw, URL)["page_metadata"]


def test_aging_card_retains_ownership_location_and_source_words_to_output():
    saved = json.loads(json.dumps(parsed((FIXTURES / "senate-aging-witness-card.html").read_text(), URL)))
    saved["events"] = ["12"]
    assert saved["witnesses"][0]["name"] == "Ai-jen Poo"
    assert saved["witness_metadata"]["0"]["location"] == "Chicago, IL"
    assert saved["document_metadata"][FILE]["witness_indexes"] == [0]
    assert saved["document_metadata"][FILE]["labels"] == ["SCA_Ai-jen_Poo_6_17_21"]
    legacy = {key: value for key, value in saved.items() if key not in ("document_metadata", "witness_metadata")}
    rows = adapt(saved)
    appearance, = of_kind(rows, "appearance")
    assert appearance.affiliation.location == "Chicago, IL"
    links = of_kind(rows, "material_link")
    assert {link.subject.kind for link in links} == {"meeting", "appearance"}
    assert next(link for link in links if link.subject.kind == "appearance").subject.id == appearance.id
    assert of_kind(adapt(legacy), "appearance")[0].id == appearance.id
    assert of_kind(adapt(legacy), "material")[0].id == of_kind(rows, "material")[0].id
    retained_page(rows, saved)
    _, witnesses, documents = retained_matches({"aging.senate.gov": {"pages": {URL: saved}, "workflow": {URL: {"events": ["12"]}}}})
    assert witnesses[0]["location"] == "Chicago, IL"
    assert documents[0]["witness_names"] == '["Ai-jen Poo"]'


def test_unsupported_name_only_proximity_does_not_create_ownership():
    raw = (FIXTURES / "senate-aging-witness-card.html").read_text()
    raw += "<p>Ai-jen Poo</p><a href='/download/unowned' type='application/pdf'>Other evidence</a>"
    saved = json.loads(json.dumps(parsed(raw, URL)))
    saved["events"] = ["12"]
    file = "https://www.aging.senate.gov/download/unowned"
    assert saved["document_metadata"][file]["witness_indexes"] == []
    rows = adapt(saved)
    representation = next(row for row in of_kind(rows, "representation") if row.locations[0].url == file)
    assert representation.media_type == "application/pdf"
    assert not any(link.subject.kind == "appearance" and link.version == representation.version for link in of_kind(rows, "material_link"))


def test_actual_drug_caucus_attachment_aliases_keep_direct_identity_and_both_sources():
    saved = json.loads((FIXTURES.parent / "senate_official" / "drug-duplicate-attachments.json").read_text())
    rows = adapt(saved)
    direct = {**saved, "documents": [document for document in saved["documents"] if "/media-center/files/" not in document[2]]}
    assert len(of_kind(rows, "material")) == 3
    assert {row.id for row in of_kind(rows, "material")} == {row.id for row in of_kind(adapt(direct), "material")}
    assert {row.title for row in of_kind(rows, "material")} == {"Regina LaBelle", "Tom Coderre", "Nora Volkow"}
    assert {location.url for row in of_kind(rows, "representation") for location in row.locations} == {document[2] for document in saved["documents"]}
    assert all(location.role == "landing" for row in of_kind(rows, "representation") for location in row.locations if "/media-center/files/" in location.url)
    assert all(sum(citation.selector.startswith("/documents/") for citation in row.provenance.citations) == 2 for row in of_kind(rows, "material"))


def test_attachment_identity_rejects_different_owners_and_types():
    saved = json.loads((FIXTURES.parent / "senate_official" / "drug-duplicate-attachments.json").read_text())
    landing = saved["documents"][0][2]
    saved["document_metadata"] = {landing: {"witness_indexes": [0]}}
    assert len(of_kind(adapt(saved), "material")) == 4
    saved.pop("document_metadata")
    saved["documents"][0][0] = "witness statement"
    assert len(of_kind(adapt(saved), "material")) == 4
    saved.pop("attachments")
    assert len(of_kind(adapt(saved), "material")) == 6


@pytest.mark.parametrize("number,people,owned", [(1, 3, 0), (2, 1, 1), (3, 3, 0), (4, 2, 2), (5, 1, 0), (6, 7, 7), (7, 3, 3)])
def test_witness_occurrences_matches_all_seven_real_card_layouts(number, people, owned):
    from congress_api.parsers.senate_page import witness_occurrences

    html_text = (FIXTURES / f"senate-{number}.html").read_text()
    rows = witness_occurrences(html_text)
    assert len(rows) == people
    assert sum(bool(r["document_links"]) for r in rows) == owned
    assert all(r["name"] != "Download File" for r in rows)
    if number == 6:
        assert [r["organization"] for r in rows] == [
            "Veterans Health Administration, U.S. Department of Veterans Affairs",
            "Louisiana Department of Veterans Affairs",
            "Hope Center, Inc.",
            "Longbranch Recovery and Wellness",
            "Bastion Community of Resilience",
            "Crescent City Surgical Centre",
            "Department of Louisiana",
        ]


def test_witness_occurrences_scopes_cards_after_witnesses_heading_and_honors_base_and_senate_routes():
    from congress_api.parsers.senate_page import witness_occurrences

    pre_heading_collision_html = """
    <html>
      <head><base href="https://www.energy.senate.gov/hearings/2025/"/></head>
      <body>
        <div class="Summary">
          <li class="vcard"><span class="fn">Jane Doe</span><div class="org">Pre-Heading Summary</div></li>
        </div>
        <h2>Witnesses</h2>
        <li class="vcard">
          <span class="fn">Jane Doe</span>
          <div class="title">Director</div>
          <div class="org">Energy Institute</div>
          <a href="files/doe-statement.pdf">Download Testimony</a>
          <a href="/witness-testimony/jane-doe">Written Testimony</a>
          <a href="testimony?download=1">Supplement</a>
        </li>
      </body>
    </html>
    """
    rows = witness_occurrences(pre_heading_collision_html)
    assert len(rows) == 1
    assert rows[0]["name"] == "Jane Doe"
    assert rows[0]["organization"] == "Energy Institute"
    assert rows[0]["document_links"] == [
        "files/doe-statement.pdf",
        "/witness-testimony/jane-doe",
        "testimony?download=1",
    ]




def test_plain_testimony_buttons_do_not_turn_jec_address_lines_into_people():
    from congress_api.parsers.senate_page import witness_occurrences

    page = '''
        <p><strong>Witnesses:</strong></p>
        <p>Washington, DC</p><p><a href="/address-one.pdf">(Testimony here)</a></p>
        <p>Stanford, California</p><p><a href="/address-two.pdf">(Testimony here)</a></p>
        <p>Ms. Ada Rivera</p><p><a href="/rivera.pdf">(Testimony here)</a></p>
    '''
    assert [row['name'] for row in witness_occurrences(page)] == [
        'DC Washington', 'California Stanford', 'Ada Rivera',
    ]
    rows = witness_occurrences(page, exclude_address_fallback=True)
    assert [(row['name'], row['document_links']) for row in rows] == [
        ('Ada Rivera', ['/rivera.pdf'])
    ]

    from congress_api.lake.appearance_records import extract_senate_page_observation

    addresses_only = page.split('<p>Ms. Ada Rivera</p>')[0]
    observation = extract_senate_page_observation(addresses_only)
    assert observation['collection_state'] == 'unrecognized'
    assert observation['appearances'] == []


BANKING_DIRECTORY = """<html><h1>Witness List</h1><div class="witnesses">
      <div class="header"><span class="witness-name">Name</span></div>
      <div class="panel-group"><div class="panel">
        <h3><a class="accordion-toggle" href="#collapse3">
          <span class="witness-name">O’Hanley, Ronald</span>
          <span class="witness-title">CEO</span>
          <span class="witness-agency">State Street</span></a></h3>
        <span class="hearing-title"><a href="/hearings/example">Ending Veterans’ Homelessness</a></span></div>
        <h3><a class="accordion-toggle" href="#collapse4">
          <span class="witness-name">de la Cruz, Maia</span>
          <span class="witness-location">Ohio</span></a></h3>
        <h3><a class="accordion-toggle" href="#collapse5">
          <span class="witness-name">Faulkender, PhD, Michael</span></a></h3>
      </div></div></html>"""


def test_banking_directory_hearing_links_are_never_witnesses_or_testimony():
    from congress_api.lake.appearance_records import extract_senate_page_observation

    rows = extract_senate_page_observation(BANKING_DIRECTORY)['appearances']
    assert [row['source_locator'] for row in rows] == [
        'senate_page:witness[1]', 'senate_page:witness[2]', 'senate_page:directory[collapse5]']
    assert [row['document_links'] for row in rows] == [['/hearings/example'], [], []]
    assert all(row['witness_type'] == 'directory_evidence' for row in rows)
    assert all('Homelessness' not in row['name'] for row in rows)


def test_banking_directory_separates_names_from_employers_and_jobs():
    from congress_api.lake.appearance_records import extract_senate_page_observation

    rows = extract_senate_page_observation(BANKING_DIRECTORY)['appearances']
    assert (rows[0]['name'], rows[0]['position'], rows[0]['organization']) == (
        'Ronald O’Hanley', 'CEO', 'State Street')
    assert rows[1]['location'] == 'Ohio'


def test_banking_directory_reads_surname_first_names_and_credentials():
    from congress_api.parsers.senate_page import witnesses

    rows = witnesses(BANKING_DIRECTORY, 'https://www.banking.senate.gov/hearings/witness-list',
                     include_qualifications=True)
    assert [row['name'] for row in rows] == ['Ronald O’Hanley', 'Maia de la Cruz', 'Michael Faulkender']
    assert rows[2]['credentials'] == 'PhD'


def test_banking_hearing_preserves_member_statements_and_specific_witness_documents():
    from congress_api.lake.appearance_records import extract_senate_page_appearances

    def panel(heading, given, family, document):
        return f"""<h2 class="sectionhead small">{heading}</h2>
          <ol class="ppeople"><li class="vcard"><span class="fn"><span>Senator</span> {given} {family}</span>
          <ul class="files"><li><a href="/download/{document}">Download Statement</a></li></ul>
          </li></ol>"""

    body = (
        '<meta property="og:url" content="https://www.banking.senate.gov/hearings/nominations"><section>'
        + panel('Majority Statements', 'Tim', 'Johnson', 'johnson-statement')
        + panel('Minority Statements', 'Richard', 'Shelby', 'shelby-statement')
        + panel('Witness Panel 1', 'Tim', 'Johnson', 'johnson-testimony')
        + '</section>'
    )
    rows = extract_senate_page_appearances(body)
    assert [(r['source_locator'], r['name'], r['witness_type'], r['panel'], r['document_links']) for r in rows] == [
        ('senate_page:witness[1]', 'Tim Johnson', 'member_statement', 'Majority Statements', ['/download/johnson-statement']),
        ('senate_page:witness[2]', 'Richard Shelby', 'member_statement', 'Minority Statements', ['/download/shelby-statement']),
        ('senate_page:witness[3]', 'Tim Johnson', None, None, ['/download/johnson-testimony']),
    ]
    other = extract_senate_page_appearances(body.replace('www.banking.senate.gov', 'www.example.senate.gov'))
    assert all(r['witness_type'] is None for r in other)
