"""Witness identity slice 2 (ct-ha10): people, person_aliases, person_key on witnesses, Gate 1 & export refusal."""
from datetime import date
import hashlib
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from docspec_client.client import NativeDatasets
from viewer_publication.archive_model import REGISTRIES

from archive_job_fixture import spicy_input
from test_witness_identity import _cg_json, _pdf_bytes, _stage_raw


def _spicy_people_fixture():
    return spicy_input(
        spicy_committees=[dict(
            system_code='hsif00', name='Energy and Commerce', chamber='house', committee_type='standing',
            parent_system_code=None, website_url='https://energycommerce.house.gov', is_current=True, history=[],
        )],
        spicy_members=[
            dict(
                bioguide_id='A000370', name_first='Alma', name_last='Adams', name_nickname=None,
                lis_id=None, opensecrets_id=None, govtrack_id=None, icpsr_id=None, wikidata_id=None, fec_ids=[],
            ),
            dict(
                bioguide_id='C001075', name_first='Bill', name_last='Cassidy', name_nickname=None,
                lis_id=None, opensecrets_id=None, govtrack_id=None, icpsr_id=None, wikidata_id=None, fec_ids=[],
            ),
        ],
        spicy_member_terms=[
            dict(
                bioguide_id='A000370', term_type='rep', term_state='NC', term_district=12,
                term_party='Democrat', term_start='2023-01-03', term_end='2025-01-03',
            ),
            dict(
                bioguide_id='C001075', term_type='sen', term_state='LA', term_district=None,
                term_party='Republican', term_start='2021-01-03', term_end='2027-01-03',
            ),
        ],
    )


def _mrow(eid, *, updated='2026-10-20T00:00:00Z', date_str='2024-05-01', title=None, jackets=()):
    t = title or f'Hearing {eid}'
    return dict(
        event_id=str(eid), chamber='house', congress=118, session=2, updated=updated, title=t,
        meeting_date=date_str, meeting_type='HHRG', status='Scheduled', sittings=[],
        committees=[dict(system_code='hsif00', name='Energy and Commerce', chamber='house', role='host')],
        subject_keys=[], transcript_jackets=list(jackets), videos=[],
        document_urls=[], document_references=[],
        collection_states=dict(
            sittings='present', committees='present', subject_keys='empty',
            transcript_jackets='present' if jackets else 'empty', videos='empty', document_urls='empty',
        ),
        access='open', access_basis='default', not_held=False, title_key=t.lower(), reschedule_candidate=False,
    )


def _expected_person_v1(name_key: str, org_key: str, mid: str = '', suf: str = '') -> str:
    payload = json.dumps(['person-v1', name_key, org_key, mid, suf], separators=(',', ':')).encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def _expected_singleton_v1(witness_key: str) -> str:
    payload = json.dumps(['person-singleton-v1', witness_key], separators=(',', ':')).encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def test_person_grouping_tiers_guards_singletons_and_superseded_inheritance(tmp_path):
    """ct-ha10: Members by Bioguide (publisher & matched_bioguide_id), non-Members by exact normalized
    name + FULL normalized organization with middle/suffix guards, singletons on empty org or unusable name,
    superseded rows inheriting target person_key, and record entries / unmatched member_appearance NULL."""
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    sha = lambda b: hashlib.sha256(b).hexdigest()

    cg_901 = _cg_json(901, '2026-10-20T00:00:00Z', 'h901')
    cg_902 = _cg_json(902, '2026-10-20T00:00:00Z', 'h902')
    cg_903 = _cg_json(903, '2026-10-20T00:00:00Z', 'h903')
    mods_903 = b'<mods><titleInfo><title>Hearing 903 Print</title></titleInfo></mods>'
    mods_111 = b'<mods><titleInfo><title>111th Print With Placeholder Date</title></titleInfo></mods>'
    doc_901 = _pdf_bytes('testimony-901')

    captures = [
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/901?format=json', data=cg_901, format='json', family='congress/meetings'),
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/902?format=json', data=cg_902, format='json', family='congress/meetings'),
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/903?format=json', data=cg_903, format='json', family='congress/meetings'),
        dict(url='https://www.govinfo.gov/metadata/pkg/CHRG-118hhrg90301/mods.xml', data=mods_903, format='xml', family='govinfo/mods'),
        dict(url='https://www.govinfo.gov/metadata/pkg/CHRG-111shrg57186/mods.xml', data=mods_111, format='xml', family='govinfo/mods'),
        dict(url='https://docs.house.gov/meetings/IF/IF00/20240501/901/HHRG-118-IF00-Wstate-OReillySmithJ-20240501.pdf', data=doc_901, format='pdf', suffix='.pdf'),
    ]

    meetings = [
        dict(record_sha=sha(cg_901), source='congress_gov', meetings=[_mrow(901, date_str='2024-05-01')]),
        dict(record_sha=sha(cg_902), source='congress_gov', meetings=[_mrow(902, date_str='2024-06-15')]),
        dict(record_sha=sha(cg_903), source='congress_gov', meetings=[_mrow(903, date_str='2024-07-10', jackets=['90301'])]),
    ]

    appearances = [
        dict(record_sha=sha(cg_901), source='congress_gov', event_id=901, collection_state='present', appearances=[
            # 1. Publisher Bioguide Member -> person_key = 'A000370'
            dict(source_locator='cg:1', bioguide_id='A000370', name_key='alma adams', name='Rep. Alma S. Adams', given='Alma', family='Adams', position='Representative', organization='U.S. House of Representatives', display_order=1),
            # 2. Matched Bioguide Member (ct-kw85: U.S. Senator Bill Cassidy, M.D.) -> person_key = 'C001075'
            dict(source_locator='cg:2', name_key='bill cassidy', name='Hon. Bill Cassidy, M.D.', given='Bill', family='Cassidy', position='U.S. Senator from Louisiana', organization='United States Senate', display_order=2),
            # 3. Exact normalized name + org with accents, apostrophe, particle, honorific, parenthetical, leading "The"
            dict(source_locator='cg:3', name_key='jose de oreilly', name="Dr. José De O'Reilly (Ret.), Ph.D.", given='Jose', family="De O'Reilly", position='Senior Fellow', organization='The Brookings Institution', display_order=3,
                 document_urls=['https://docs.house.gov/meetings/IF/IF00/20240501/901/HHRG-118-IF00-Wstate-OReillySmithJ-20240501.pdf']),
            # 4. Surname-first inversion: "Williams, James A." at RAND Corporation
            dict(source_locator='cg:4', name_key='james williams', name='Williams, James A.', given='James', family='Williams', position='Analyst', organization='RAND Corporation', display_order=4),
            # 5. Same name at sub-unit A (must NOT merge with sub-unit B on 902!)
            dict(source_locator='cg:5', name_key='john miller', name='John Miller', given='John', family='Miller', position='Director', organization='Department of Energy, Office of Science', display_order=5),
            # 6. Middle-initial guard (single stated initial 'm' merges with unstated on 902)
            dict(source_locator='cg:6', name_key='elena vance', name='Elena M. Vance', given='Elena', family='Vance', position='Lead', organization='Grid Lab', display_order=6),
            # 7. Middle-initial guard (competing initials 'a' vs 'b' vs unstated -> 3 distinct people!)
            dict(source_locator='cg:7', name_key='robert a cho', name='Robert A. Cho', given='Robert', family='Cho', position='Counsel', organization='Civic Policy Center', display_order=7),
            dict(source_locator='cg:8', name_key='robert b cho', name='Robert B. Cho', given='Robert', family='Cho', position='Counsel', organization='Civic Policy Center', display_order=8),
            # 8. Suffix guard (single stated 'jr' merges with unstated on 902)
            dict(source_locator='cg:9', name_key='henry alvarez jr', name='Henry Alvarez, Jr.', given='Henry', family='Alvarez', position='Chair', organization='Port Authority', display_order=9),
            # 9. Suffix guard (competing 'jr' vs 'sr' vs unstated -> 3 distinct people!)
            dict(source_locator='cg:10', name_key='thomas bell jr', name='Thomas Bell, Jr.', given='Thomas', family='Bell', position='Partner', organization='Harbor Group', display_order=10),
            # 10. Empty organization -> singleton (never merges even with identical name on 902!)
            dict(source_locator='cg:11', name_key='dana scully', name='Dana Scully', given='Dana', family='Scully', position='Physician', organization=None, display_order=11),
            # 11. Unusable name (trailing single-letter surname initial "John S.") -> singleton!
            dict(source_locator='cg:12', name_key='john s', name='John S.', given='John', family='S', position='Resident', organization='Neighborhood Assn', display_order=12),
            # 12. Record entry -> person_key IS NULL!
            dict(source_locator='cg:13', name_key='letter writer', name='Letter Writer', given='Letter', family='Writer', witness_type='statement_for_record', organization='Civic League', display_order=13),
            # 13. Surnames matching prefix titles ('Judge', 'Vice', 'Major') must NOT be stripped at end of name!
            dict(source_locator='cg:14', name_key='kathryn judge', name='Ms. Kathryn Judge', given='Kathryn', family='Judge', position='Professor', organization='Columbia Law School', display_order=14),
            dict(source_locator='cg:15', name_key='charles a vice', name='Vice Admiral Charles A. Vice, Jr.', given='Charles', family='Vice', position='Commissioner', organization='Kentucky Department of Financial Institutions', display_order=15),
            dict(source_locator='cg:16', name_key='matthew major', name='Dr. Matthew Major, Ph.D.', given='Matthew', family='Major', position='Researcher', organization='Northwestern University', display_order=16),
            # 14. Placeholder / bare-suffix orgs ('WITNESS', 'Inc.') stay singleton!
            dict(source_locator='cg:17', name_key='sam gregory', name='Mr. Sam Gregory', given='Sam', family='Gregory', position='Director', organization='WITNESS', display_order=17),
            dict(source_locator='cg:18', name_key='bert ely', name='Bert Ely', given='Bert', family='Ely', position='Consultant', organization='Inc.', display_order=18),
        ]),
        dict(record_sha=sha(cg_902), source='congress_gov', event_id=902, collection_state='present', appearances=[
            # Publisher Bioguide again -> same 'A000370'
            dict(source_locator='cg:1', bioguide_id='A000370', name_key='alma adams', name='Alma Adams', given='Alma', family='Adams', position='Member', organization=None, display_order=1),
            # Matches #3: surname-first with particle & folded accent + lowercase org without "The"
            dict(source_locator='cg:2', name_key='jose de oreilly', name="De O'Reilly, Jose", given='Jose', family="De O'Reilly", position='Director', organization='brookings institution.', display_order=2),
            # Matches #4: normal order "James A. Williams" at RAND Corporation
            dict(source_locator='cg:3', name_key='james williams', name='James A. Williams', given='James', family='Williams', position='Senior Analyst', organization='RAND Corporation', display_order=3),
            # Sub-unit B -> MUST STAY DISTINCT from sub-unit A!
            dict(source_locator='cg:4', name_key='john miller', name='John Miller', given='John', family='Miller', position='Director', organization='Department of Energy, Loan Programs Office', display_order=4),
            # Matches #6 (unstated middle initial joins single stated 'm')
            dict(source_locator='cg:5', name_key='elena vance', name='Elena Vance', given='Elena', family='Vance', position='Lead', organization='Grid Lab', display_order=5),
            # Competing middle initial #7: unstated Robert Cho stays apart from BOTH A and B!
            dict(source_locator='cg:6', name_key='robert cho', name='Robert Cho', given='Robert', family='Cho', position='Counsel', organization='Civic Policy Center', display_order=6),
            # Matches #8 (unstated suffix joins single stated 'jr')
            dict(source_locator='cg:7', name_key='henry alvarez', name='Henry Alvarez', given='Henry', family='Alvarez', position='Chair', organization='Port Authority', display_order=7),
            # Competing suffix #9: Sr. and unstated stay apart from Jr. and each other!
            dict(source_locator='cg:8', name_key='thomas bell sr', name='Thomas Bell, Sr.', given='Thomas', family='Bell', position='Partner', organization='Harbor Group', display_order=8),
            dict(source_locator='cg:9', name_key='thomas bell', name='Thomas Bell', given='Thomas', family='Bell', position='Partner', organization='Harbor Group', display_order=9),
            # Empty org again -> distinct singleton!
            dict(source_locator='cg:10', name_key='dana scully', name='Dana Scully', given='Dana', family='Scully', position='Physician', organization='   ', display_order=10),
            # Unusable name again -> distinct singleton!
            dict(source_locator='cg:11', name_key='john s', name='John S.', given='John', family='S', position='Resident', organization='Neighborhood Assn', display_order=11),
            # Unmatched member_appearance (publisher typo Bioguide not in spicy_members) -> person_key IS NULL!
            dict(source_locator='cg:12', name_key='unknown legislator', name='Rep. Unknown Legislator', given='Unknown', family='Legislator', witness_type='member_appearance', bioguide_id='KOOO395', position='U.S. Representative', organization='U.S. House of Representatives', display_order=12),
            # Matches #13 (surnames Judge, Vice, Major)
            dict(source_locator='cg:13', name_key='kathryn judge', name='Judge Kathryn Judge', given='Kathryn', family='Judge', position='Professor', organization='Columbia Law School', display_order=13),
            dict(source_locator='cg:14', name_key='charles a vice', name='Charles A. Vice', given='Charles', family='Vice', position='Commissioner', organization='Kentucky Department of Financial Institutions', display_order=14),
            dict(source_locator='cg:15', name_key='matthew major', name='Matthew Major', given='Matthew', family='Major', position='Researcher', organization='Northwestern University', display_order=15),
            # Placeholder / bare-suffix orgs ('WITNESS', 'Inc') stay distinct singletons!
            dict(source_locator='cg:16', name_key='sam gregory', name='Mr. Sam Gregory', given='Sam', family='Gregory', position='Director', organization='WITNESS', display_order=16),
            dict(source_locator='cg:17', name_key='bert ely', name='Bert Ely', given='Bert', family='Ely', position='Consultant', organization='Inc', display_order=17),
        ]),
        # Hearing 903: Congress.gov (priority 2) supersedes MODS print (priority 3, empty org) -> MODS row inherits CG person_key!
        dict(record_sha=sha(cg_903), source='congress_gov', event_id=903, collection_state='present', appearances=[
            dict(source_locator='cg:1', name_key='elena vance', name='Elena M. Vance', given='Elena', family='Vance', position='Lead', organization='Grid Lab', display_order=1),
        ]),
        dict(record_sha=sha(mods_903), source='mods', package_id='CHRG-118hhrg90301', held_dates=['2024-07-10'], title='Hearing 903', collection_state='present', appearances=[
            dict(source_locator='mods:1', name_key='elena vance', name='Elena Vance', given='Elena', family='Vance', position='Lead', organization=None, display_order=1),
        ]),
        # Multi-date MODS print (e.g. CHRG-111shrg57186 with upstream '1933-03-01' placeholder alongside '2009-12-09')
        # must choose the Congress-window heldDate rather than lexicographically earliest placeholder!
        dict(record_sha=sha(mods_111), source='mods', package_id='CHRG-111shrg57186', held_dates=['1933-03-01', '2009-12-09'], title='111th Print', collection_state='present', appearances=[
            dict(source_locator='mods:1', name_key='ben shelly', name='Ben Shelly', given='Ben', family='Shelly', position='Vice President', organization='Navajo Nation', display_order=1),
        ]),
    ]

    staged = _stage_raw(tmp_path / 'stage', engine, captures)
    out = tmp_path / 'rel'
    build_release(
        **staged, engine=engine, output=out, scratch=tmp_path / 'scratch',
        meeting_records=meetings, appearance_records=appearances,
        spicy_regs=_spicy_people_fixture(), include_entities=True,
    )

    assert (out / 'people.parquet').exists()
    assert (out / 'person_aliases.parquet').exists()

    witnesses = pq.read_table(out / 'witnesses.parquet').to_pylist()
    people = {r['person_key']: r for r in pq.read_table(out / 'people.parquet').to_pylist()}
    aliases = pq.read_table(out / 'person_aliases.parquet').to_pylist()
    assert aliases == []

    by_loc = {(r['occasion'], r['source'], r['source_locator']): r for r in witnesses}

    # 1 & 2. Members by publisher & matched Bioguide
    assert by_loc[('meeting:901', 'congress_gov', 'cg:1')]['person_key'] == 'A000370'
    assert by_loc[('meeting:902', 'congress_gov', 'cg:1')]['person_key'] == 'A000370'
    assert people['A000370']['grouping_basis'] == 'bioguide'
    assert people['A000370']['bioguide_id'] == 'A000370'
    assert people['A000370']['hearing_count'] == 2

    assert by_loc[('meeting:901', 'congress_gov', 'cg:2')]['matched_bioguide_id'] == 'C001075'
    assert by_loc[('meeting:901', 'congress_gov', 'cg:2')]['person_key'] == 'C001075'
    assert people['C001075']['grouping_basis'] == 'bioguide'

    # 3. José De O'Reilly at The Brookings Institution
    pk_jose = _expected_person_v1('jose de oreilly', 'brookings institution', '', '')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:3')]['person_key'] == pk_jose
    assert by_loc[('meeting:902', 'congress_gov', 'cg:2')]['person_key'] == pk_jose
    assert people[pk_jose]['grouping_basis'] == 'name_organization'
    assert people[pk_jose]['hearing_count'] == 2
    assert people[pk_jose]['first_seen_date'] == date(2024, 5, 1)
    assert people[pk_jose]['last_seen_date'] == date(2024, 6, 15)

    # 4. Williams, James A. == James A. Williams at RAND Corporation
    pk_williams = _expected_person_v1('james williams', 'rand corporation', 'a', '')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:4')]['person_key'] == pk_williams
    assert by_loc[('meeting:902', 'congress_gov', 'cg:3')]['person_key'] == pk_williams

    # 5. Full organization preserved (sub-unit A != sub-unit B)
    pk_miller_a = by_loc[('meeting:901', 'congress_gov', 'cg:5')]['person_key']
    pk_miller_b = by_loc[('meeting:902', 'congress_gov', 'cg:4')]['person_key']
    assert pk_miller_a != pk_miller_b

    # 6 & 903. Elena M. Vance + Elena Vance + superseded 903 MODS row all share pk_elena!
    pk_elena = _expected_person_v1('elena vance', 'grid lab', 'm', '')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:6')]['person_key'] == pk_elena
    assert by_loc[('meeting:902', 'congress_gov', 'cg:5')]['person_key'] == pk_elena
    assert by_loc[('meeting:903', 'congress_gov', 'cg:1')]['person_key'] == pk_elena
    assert by_loc[('meeting:903', 'mods', 'mods:1')]['superseded_by'] == by_loc[('meeting:903', 'congress_gov', 'cg:1')]['witness_key']
    assert by_loc[('meeting:903', 'mods', 'mods:1')]['person_key'] == pk_elena
    assert people[pk_elena]['hearing_count'] == 3
    assert people[pk_elena]['appearance_count'] == 3

    # 7. Competing middle initials split into 3 distinct people (a, b, '')
    pk_cho_a = by_loc[('meeting:901', 'congress_gov', 'cg:7')]['person_key']
    pk_cho_b = by_loc[('meeting:901', 'congress_gov', 'cg:8')]['person_key']
    pk_cho_u = by_loc[('meeting:902', 'congress_gov', 'cg:6')]['person_key']
    assert len({pk_cho_a, pk_cho_b, pk_cho_u}) == 3
    assert pk_cho_a == _expected_person_v1('robert cho', 'civic policy center', 'a', '')
    assert pk_cho_b == _expected_person_v1('robert cho', 'civic policy center', 'b', '')
    assert pk_cho_u == _expected_person_v1('robert cho', 'civic policy center', '', '')

    # 8. Single stated suffix 'jr' joins unstated
    pk_henry = _expected_person_v1('henry alvarez', 'port authority', '', 'jr')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:9')]['person_key'] == pk_henry
    assert by_loc[('meeting:902', 'congress_gov', 'cg:7')]['person_key'] == pk_henry

    # 9. Competing suffixes split into 3 distinct people (jr, sr, '')
    pk_bell_jr = by_loc[('meeting:901', 'congress_gov', 'cg:10')]['person_key']
    pk_bell_sr = by_loc[('meeting:902', 'congress_gov', 'cg:8')]['person_key']
    pk_bell_u = by_loc[('meeting:902', 'congress_gov', 'cg:9')]['person_key']
    assert len({pk_bell_jr, pk_bell_sr, pk_bell_u}) == 3

    # 10 & 11. Singletons never merge
    w_scully_1 = by_loc[('meeting:901', 'congress_gov', 'cg:11')]
    w_scully_2 = by_loc[('meeting:902', 'congress_gov', 'cg:10')]
    assert w_scully_1['person_key'] == _expected_singleton_v1(w_scully_1['witness_key'])
    assert w_scully_2['person_key'] == _expected_singleton_v1(w_scully_2['witness_key'])
    assert w_scully_1['person_key'] != w_scully_2['person_key']
    assert people[w_scully_1['person_key']]['grouping_basis'] == 'singleton'

    w_johns_1 = by_loc[('meeting:901', 'congress_gov', 'cg:12')]
    w_johns_2 = by_loc[('meeting:902', 'congress_gov', 'cg:11')]
    assert w_johns_1['person_key'] == _expected_singleton_v1(w_johns_1['witness_key'])
    assert w_johns_1['person_key'] != w_johns_2['person_key']

    # 12. Record entry and unmatched member_appearance have NULL person_key
    assert by_loc[('meeting:901', 'congress_gov', 'cg:13')]['person_key'] is None
    assert by_loc[('meeting:902', 'congress_gov', 'cg:12')]['witness_type'] == 'member_appearance'
    assert by_loc[('meeting:902', 'congress_gov', 'cg:12')]['person_key'] is None

    # 13. Surnames matching prefix titles ('Judge', 'Vice', 'Major') merge properly
    pk_judge = _expected_person_v1('kathryn judge', 'columbia law school', '', '')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:14')]['person_key'] == pk_judge
    assert by_loc[('meeting:902', 'congress_gov', 'cg:13')]['person_key'] == pk_judge
    assert people[pk_judge]['grouping_basis'] == 'name_organization'

    pk_vice = _expected_person_v1('charles vice', 'kentucky department of financial institutions', 'a', 'jr')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:15')]['person_key'] == pk_vice
    assert by_loc[('meeting:902', 'congress_gov', 'cg:14')]['person_key'] == pk_vice

    pk_major = _expected_person_v1('matthew major', 'northwestern university', '', '')
    assert by_loc[('meeting:901', 'congress_gov', 'cg:16')]['person_key'] == pk_major
    assert by_loc[('meeting:902', 'congress_gov', 'cg:15')]['person_key'] == pk_major

    # 14. Placeholder / bare-suffix orgs ('WITNESS', 'Inc') stay singletons
    w_greg_1 = by_loc[('meeting:901', 'congress_gov', 'cg:17')]
    w_greg_2 = by_loc[('meeting:902', 'congress_gov', 'cg:16')]
    assert w_greg_1['person_key'] == _expected_singleton_v1(w_greg_1['witness_key'])
    assert w_greg_2['person_key'] == _expected_singleton_v1(w_greg_2['witness_key'])
    assert w_greg_1['person_key'] != w_greg_2['person_key']
    assert people[w_greg_1['person_key']]['grouping_basis'] == 'singleton'

    w_ely_1 = by_loc[('meeting:901', 'congress_gov', 'cg:18')]
    w_ely_2 = by_loc[('meeting:902', 'congress_gov', 'cg:17')]
    assert w_ely_1['person_key'] == _expected_singleton_v1(w_ely_1['witness_key'])
    assert w_ely_2['person_key'] == _expected_singleton_v1(w_ely_2['witness_key'])
    assert w_ely_1['person_key'] != w_ely_2['person_key']

    # 15. Multi-date MODS print chooses Congress-consistent date ('2009-12-09'), ignoring '1933-03-01' placeholder
    pk_shelly = _expected_person_v1('ben shelly', 'navajo nation', '', '')
    assert by_loc[('package:CHRG-111shrg57186', 'mods', 'mods:1')]['person_key'] == pk_shelly
    assert people[pk_shelly]['first_seen_date'] == date(2009, 12, 9)
    assert people[pk_shelly]['last_seen_date'] == date(2009, 12, 9)


def test_person_aliases_across_releases_gate_and_lost_person_key_refusal(tmp_path):
    """ct-ha10: disappeared person_keys emit unambiguous/ambiguous/unresolved person_aliases,
    carry 1 hop, leave person_aliases if re-published, pass Gate 1 on Congress.gov updates,
    and refuse export before manifest.json when a prior person_key is lost."""
    from viewer_publication.archive_model import build_release
    from viewer_publication.release_comparison import compare
    from viewer_publication.release_gate import automatic_causes, prior_links, verdict

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    sha = lambda b: hashlib.sha256(b).hexdigest()

    cg_950_r1 = _cg_json(950, '2026-10-20T00:00:00Z', 'r1')
    cg_951_r1 = _cg_json(951, '2026-10-20T00:00:00Z', 'r1')
    cg_950_r2 = _cg_json(950, '2026-10-25T00:00:00Z', 'r2')
    cg_951_r2 = _cg_json(951, '2026-10-25T00:00:00Z', 'r2')

    doc_950 = _pdf_bytes('testimony-950')
    r1_caps = [
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/950?format=json', data=cg_950_r1, format='json', family='congress/meetings', retrieved_at='2026-10-20T12:00:00Z', receipt_key='receipts/documents/2026-10-20/r1.jsonl.gz'),
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/951?format=json', data=cg_951_r1, format='json', family='congress/meetings', retrieved_at='2026-10-20T12:00:00Z', receipt_key='receipts/documents/2026-10-20/r1.jsonl.gz'),
        dict(url='https://docs.house.gov/meetings/IF/IF00/20240501/950/HHRG-118-IF00-Wstate-OswaldC-20240501.pdf', data=doc_950, format='pdf', suffix='.pdf', retrieved_at='2026-10-20T12:00:00Z', receipt_key='receipts/documents/2026-10-20/r1.jsonl.gz'),
    ]
    m_r1 = [
        dict(record_sha=sha(cg_950_r1), source='congress_gov', meetings=[_mrow(950, date_str='2024-05-01')]),
        dict(record_sha=sha(cg_951_r1), source='congress_gov', meetings=[_mrow(951, date_str='2024-05-10')]),
    ]
    a_r1 = [
        dict(record_sha=sha(cg_950_r1), source='congress_gov', event_id=950, collection_state='present', appearances=[
            # Clara Oswald has typo org "Grid Co" on 950 -> fixed to "Grid Corp" on r2 (unambiguous regroup/merge!)
            dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Co', display_order=1),
            # Sam Carter has middle initial A on 950, unstated on 951 -> merged under mid='a' in r1!
            # On r2, 951 is updated to "Sam B. Carter" -> prior pk_sam_a keeps 950, wait: what if r1 had TWO unstated Sam Carters (merged as mid='') and on r2 950 becomes "Sam A. Carter" and 951 becomes "Sam B. Carter"?
            # YES! Then mid='' disappears completely and splits across pk_sam_a and pk_sam_b -> status='ambiguous', kind='split'!
            dict(source_locator='cg:2', name_key='sam carter', name='Sam Carter', given='Sam', family='Carter', position='Engineer', organization='Deep Space Lab', display_order=2),
        ]),
        dict(record_sha=sha(cg_951_r1), source='congress_gov', event_id=951, collection_state='present', appearances=[
            dict(source_locator='cg:1', name_key='sam carter', name='Sam Carter', given='Sam', family='Carter', position='Engineer', organization='Deep Space Lab', display_order=1),
        ]),
    ]

    staged_r1 = _stage_raw(tmp_path / 'stage-r1', engine, r1_caps)
    rel1 = tmp_path / 'rel-1'
    build_release(
        **staged_r1, engine=engine, output=rel1, scratch=tmp_path / 'scratch-1',
        meeting_records=m_r1, appearance_records=a_r1,
        spicy_regs=_spicy_people_fixture(), include_entities=True,
    )
    rel1_manifest = json.loads((rel1 / 'manifest.json').read_text())
    p_r1 = {r['name']: r for r in pq.read_table(rel1 / 'people.parquet').to_pylist()}
    old_clara_pk = p_r1['Clara Oswald']['person_key']
    old_sam_pk = p_r1['Sam Carter']['person_key']

    # Inject a pre-existing 1-hop alias row into rel1/person_aliases.parquet pointing at old_clara_pk
    # AND a historical unresolved alias row to verify 1-hop carry!
    alias_schema = pq.read_schema(rel1 / 'person_aliases.parquet')
    seed_aliases = pa.Table.from_pylist([
        dict(old_person_key='0011223344556677', person_key=old_clara_pk, status='unambiguous',
             kind='regrouped', decision_id=None, last_release_id='0' * 64, candidate_keys=[]),
        dict(old_person_key='8899aabbccddeeff', person_key=None, status='unresolved',
             kind=None, decision_id=None, last_release_id='0' * 64, candidate_keys=[]),
    ], schema=alias_schema)
    pq.write_table(seed_aliases, rel1 / 'person_aliases.parquet')
    # Re-seal rel1 manifest after seeding person_aliases
    from viewer_publication.archive_format import release_identity
    adata = (rel1 / 'person_aliases.parquet').read_bytes()
    for f in rel1_manifest['files']:
        if f['name'] == 'person_aliases.parquet':
            f['size'] = len(adata)
            f['rows'] = 2
            f['sha256'] = hashlib.sha256(adata).hexdigest()
    rel1_manifest['release_id'] = release_identity(rel1_manifest['schema_version'], rel1_manifest['files'])
    (rel1 / 'manifest.json').write_text(json.dumps(rel1_manifest, indent=2) + '\n')

    # Read 2: Clara Oswald's org updated to "Grid Corp" on 950; Sam Carter updated to Sam A. Carter (950) and Sam B. Carter (951)
    r2_caps = r1_caps + [
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/950?format=json', data=cg_950_r2, format='json', family='congress/meetings', retrieved_at='2026-10-25T12:00:00Z', receipt_key='receipts/documents/2026-10-25/r2.jsonl.gz'),
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/951?format=json', data=cg_951_r2, format='json', family='congress/meetings', retrieved_at='2026-10-25T12:00:00Z', receipt_key='receipts/documents/2026-10-25/r2.jsonl.gz'),
    ]
    m_r2 = m_r1 + [
        dict(record_sha=sha(cg_950_r2), source='congress_gov', meetings=[_mrow(950, updated='2026-10-25T00:00:00Z', date_str='2024-05-01')]),
        dict(record_sha=sha(cg_951_r2), source='congress_gov', meetings=[_mrow(951, updated='2026-10-25T00:00:00Z', date_str='2024-05-10')]),
    ]
    a_r2 = a_r1 + [
        dict(record_sha=sha(cg_950_r2), source='congress_gov', event_id=950, collection_state='present', appearances=[
            dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Corp', display_order=1),
            dict(source_locator='cg:2', name_key='sam carter', name='Sam A. Carter', given='Sam', family='Carter', position='Engineer', organization='Deep Space Lab', display_order=2),
        ]),
        dict(record_sha=sha(cg_951_r2), source='congress_gov', event_id=951, collection_state='present', appearances=[
            dict(source_locator='cg:1', name_key='sam carter', name='Sam B. Carter', given='Sam', family='Carter', position='Engineer', organization='Deep Space Lab', display_order=1),
        ]),
    ]

    staged_r2 = _stage_raw(tmp_path / 'stage-r2', engine, r2_caps)
    p12, r12 = prior_links(rel1, [], tmp_path / 'ledger-12')
    rel2 = tmp_path / 'rel-2'
    build_release(
        **staged_r2, engine=engine, output=rel2, scratch=tmp_path / 'scratch-2',
        meeting_records=m_r2, appearance_records=a_r2,
        spicy_regs=_spicy_people_fixture(), include_entities=True,
        prior_links=p12, base_retired=r12,
        base_release_id=rel1_manifest['release_id'],
    )

    people_r2 = {r['person_key']: r for r in pq.read_table(rel2 / 'people.parquet').to_pylist()}
    aliases_r2 = {r['old_person_key']: r for r in pq.read_table(rel2 / 'person_aliases.parquet').to_pylist()}

    new_clara_pk = _expected_person_v1('clara oswald', 'grid corp', '', '')
    new_sam_a = _expected_person_v1('sam carter', 'deep space lab', 'a', '')
    new_sam_b = _expected_person_v1('sam carter', 'deep space lab', 'b', '')
    assert {new_clara_pk, new_sam_a, new_sam_b} <= set(people_r2)

    # Unambiguous regrouped alias for old_clara_pk + 1-hop carry of 0011223344556677 -> new_clara_pk!
    assert aliases_r2[old_clara_pk]['status'] == 'unambiguous'
    assert aliases_r2[old_clara_pk]['person_key'] == new_clara_pk
    assert aliases_r2[old_clara_pk]['kind'] == 'regrouped'
    assert aliases_r2[old_clara_pk]['last_release_id'] == rel1_manifest['release_id']
    assert aliases_r2['0011223344556677']['status'] == 'unambiguous'
    assert aliases_r2['0011223344556677']['person_key'] == new_clara_pk
    assert aliases_r2['8899aabbccddeeff']['status'] == 'unresolved'

    # Ambiguous split alias for old_sam_pk!
    assert aliases_r2[old_sam_pk]['status'] == 'ambiguous'
    assert aliases_r2[old_sam_pk]['person_key'] is None
    assert aliases_r2[old_sam_pk]['kind'] == 'split'
    assert aliases_r2[old_sam_pk]['candidate_keys'] == sorted([new_sam_a, new_sam_b])

    # Gate 1: unambiguous regrouped person on Congress.gov update is verified; ambiguous split requires review (stops)!
    report = compare(rel1, rel2)
    failing_files = {(g['file'], g['group']) for g in report['failing'] if g['file'] != 'url_state.parquet'}
    assert ('people.parquet', 'removed keys') in failing_files  # old_sam_pk turned ambiguous -> stops for review!

    # Also verify pure unambiguous Congress.gov person org fix passes Gate 1 + automatic_causes + verdict unattended!
    cg_960_r1 = _cg_json(960, '2026-10-20T00:00:00Z', 'r1')
    cg_960_r2 = _cg_json(960, '2026-10-25T00:00:00Z', 'r2')
    doc_960 = _pdf_bytes('testimony-960')
    u1_caps = [
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/960?format=json', data=cg_960_r1, format='json', family='congress/meetings', retrieved_at='2026-10-20T12:00:00Z', receipt_key='receipts/documents/2026-10-20/u1.jsonl.gz'),
        dict(url='https://docs.house.gov/meetings/IF/IF00/20240501/960/HHRG-118-IF00-Wstate-OswaldC-20240501.pdf', data=doc_960, format='pdf', suffix='.pdf', retrieved_at='2026-10-20T12:00:00Z', receipt_key='receipts/documents/2026-10-20/u1.jsonl.gz'),
    ]
    u2_caps = u1_caps + [dict(url='https://api.congress.gov/v3/committee-meeting/118/house/960?format=json', data=cg_960_r2, format='json', family='congress/meetings', retrieved_at='2026-10-25T12:00:00Z', receipt_key='receipts/documents/2026-10-25/u2.jsonl.gz')]
    st_u1 = _stage_raw(tmp_path / 'st-u1', engine, u1_caps)
    st_u2 = _stage_raw(tmp_path / 'st-u2', engine, u2_caps)
    rel_u1, rel_u2 = tmp_path / 'rel-u1', tmp_path / 'rel-u2'
    build_release(
        **st_u1, engine=engine, output=rel_u1, scratch=tmp_path / 'sc-u1',
        meeting_records=[dict(record_sha=sha(cg_960_r1), source='congress_gov', meetings=[_mrow(960)])],
        appearance_records=[dict(record_sha=sha(cg_960_r1), source='congress_gov', event_id=960, collection_state='present', appearances=[
            dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Co', display_order=1),
        ])],
        spicy_regs=_spicy_people_fixture(), include_entities=True,
    )
    pu, ru = prior_links(rel_u1, [], tmp_path / 'ledger-u')
    u1_id = json.loads((rel_u1 / 'manifest.json').read_text())['release_id']
    build_release(
        **st_u2, engine=engine, output=rel_u2, scratch=tmp_path / 'sc-u2',
        meeting_records=[
            dict(record_sha=sha(cg_960_r1), source='congress_gov', meetings=[_mrow(960)]),
            dict(record_sha=sha(cg_960_r2), source='congress_gov', meetings=[_mrow(960, updated='2026-10-25T00:00:00Z')]),
        ],
        appearance_records=[
            dict(record_sha=sha(cg_960_r1), source='congress_gov', event_id=960, collection_state='present', appearances=[
                dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Co', display_order=1),
            ]),
            dict(record_sha=sha(cg_960_r2), source='congress_gov', event_id=960, collection_state='present', appearances=[
                dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Corp', display_order=1),
            ]),
        ],
        spicy_regs=_spicy_people_fixture(), include_entities=True,
        prior_links=pu, base_retired=ru, base_release_id=u1_id,
    )
    rep_u = compare(rel_u1, rel_u2)
    assert [g for g in rep_u['failing'] if g['file'] != 'url_state.parquet'] == []
    ag, ar = automatic_causes(
        rep_u, rel_u1, rel_u2, engine=engine,
        captures=dict(kind='parquet', path=str(st_u2['captures'])),
        live_receipt_keys=['receipts/documents/2026-10-20/u1.jsonl.gz'],
        candidate_receipt_keys=['receipts/documents/2026-10-20/u1.jsonl.gz', 'receipts/documents/2026-10-25/u2.jsonl.gz'],
        read_receipt=lambda k: (tmp_path / 'st-u2' / 'raw' / k).read_bytes(),
        work=tmp_path / 'auto-u',
    )
    assert ar == []
    assert verdict(rep_u, dict(base_release_id=rep_u['base_release'], candidate_release_id=rep_u['candidate_release'], groups=ag))[0] == []

    # Export refusal: a lost prior person_key missing from both people and person_aliases fails publication_checks
    # and refuses build_release before manifest.json is written!
    import shutil
    from viewer_publication.archive_model_profile import ROOT, _definition_hashes
    from viewer_publication.archive_schema import build_schema, publication_checks
    from congress_api.retention.provenance import run_job
    schema = build_schema()
    schema['files'] = [t for t in schema['files'] if t['name'] in ('people.parquet', 'person_aliases.parquet')]
    prior_pp = tmp_path / 'phantom_prior_people.parquet'
    pq.write_table(pa.Table.from_pylist([dict(person_key='deadbeefcafebabe')]), prior_pp)
    res_check = run_job(
        tmp_path / 'check-refusal', engine,
        inputs=[
            dict(name='people_export', kind='parquet', path=str(rel_u2 / 'people.parquet')),
            dict(name='person_aliases_export', kind='parquet', path=str(rel_u2 / 'person_aliases.parquet')),
            dict(name='prior_people', kind='parquet', path=str(prior_pp)),
            dict(name='base_person_aliases', kind='parquet', path=str(rel_u2 / 'person_aliases.parquet')),
        ],
        steps=[
            dict(name='ordered', sql='SELECT 0 AS list_row'),
            dict(name='details', sql='SELECT 0 AS list_row,cast(NULL AS VARCHAR) AS link_key'),
            dict(name='links', sql="SELECT 0 AS list_row,'present-link' AS link_key"),
        ],
        outputs=[],
        queries=publication_checks(schema, {'people', 'person_aliases'}, keyed_documents=False,
                                   input_names={'prior_people', 'base_person_aliases'}),
    )
    found_counts = res_check['relationship_invariants'][0]
    assert found_counts['lost_person_keys'] == 1

    # Also prove build_release refuses before manifest.json if person-aliases.sql drops an alias row!
    broken_root = tmp_path / 'broken-root'
    for relative in _definition_hashes(ROOT):
        target = broken_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    pa_sql = broken_root / 'model/sql/person-aliases.sql'
    pa_sql.write_text('SELECT * FROM (\n' + pa_sql.read_text().rstrip().rstrip(';') + '\n) WHERE false\n')
    bad_out = tmp_path / 'rel-bad-out'
    with pytest.raises(ValueError, match='Release key invariant failed'):
        build_release(
            **st_u2, engine=engine, output=bad_out, scratch=tmp_path / 'sc-bad',
            meeting_records=[
                dict(record_sha=sha(cg_960_r1), source='congress_gov', meetings=[_mrow(960)]),
                dict(record_sha=sha(cg_960_r2), source='congress_gov', meetings=[_mrow(960, updated='2026-10-25T00:00:00Z')]),
            ],
            appearance_records=[
                dict(record_sha=sha(cg_960_r1), source='congress_gov', event_id=960, collection_state='present', appearances=[
                    dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Co', display_order=1),
                ]),
                dict(record_sha=sha(cg_960_r2), source='congress_gov', event_id=960, collection_state='present', appearances=[
                    dict(source_locator='cg:1', name_key='clara oswald', name='Clara Oswald', given='Clara', family='Oswald', position='VP', organization='Grid Corp', display_order=1),
                ]),
            ],
            spicy_regs=_spicy_people_fixture(), include_entities=True,
            prior_links=pu, base_retired=ru, base_release_id=u1_id,
            root=broken_root,
        )
    assert not (bad_out / 'manifest.json').exists()


def test_military_rank_and_credentials_propagate_without_column_collision(tmp_path):
    """Wave 3 rank/credentials pass through occurrence_ordinal, witnesses.parquet, and people.parquet (P0-3a/b),
    and pre-Wave-3 Parquet appearance_records lacking rank/credentials still build cleanly."""
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    cg_970 = _cg_json(970, '2026-10-20T00:00:00Z', 'r1')
    cg_971 = _cg_json(971, '2026-10-22T00:00:00Z', 'r1')
    doc_970 = _pdf_bytes('testimony-970')
    sha = lambda b: hashlib.sha256(b).hexdigest()

    staged = _stage_raw(tmp_path / 'stage-rank', engine, [
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/970?format=json', data=cg_970, format='json', family='congress/meetings', retrieved_at='2026-10-20T12:00:00Z'),
        dict(url='https://api.congress.gov/v3/committee-meeting/118/house/971?format=json', data=cg_971, format='json', family='congress/meetings', retrieved_at='2026-10-22T12:00:00Z'),
        dict(url='https://docs.house.gov/meetings/IF/IF00/20240501/970/HHRG-118-IF00-Wstate-NakasoneP-20240501.pdf', data=doc_970, format='pdf', suffix='.pdf'),
    ])
    meetings = [
        dict(record_sha=sha(cg_970), source='congress_gov', meetings=[_mrow(970, date_str='2020-03-04')]),
        dict(record_sha=sha(cg_971), source='congress_gov', meetings=[_mrow(971, date_str='2023-03-08')]),
    ]
    appearances = [
        dict(record_sha=sha(cg_970), source='congress_gov', event_id=970, collection_state='present', appearances=[
            # Earlier appearance as Lieutenant General + two equal unnamed/duplicate entries checking occurrence_ordinal
            dict(source_locator='cg:1', name_key='paul m nakasone', name='Paul M. Nakasone', rank='Lieutenant General', credentials='USA', given='Paul', middle='M.', family='Nakasone', position='Commander', organization='U.S. Cyber Command', display_order=1),
            dict(source_locator='cg:2', name_key='michael l kussman', name='Michael L. Kussman', rank=None, credentials='M.D., M.S. MACP', given='Michael', middle='L.', family='Kussman', position='Under Secretary for Health', organization='Department of Veterans Affairs', display_order=2),
            dict(source_locator='cg:3', name_key='michael l kussman', name='Michael L. Kussman', rank=None, credentials='M.D., M.S. MACP', given='Michael', middle='L.', family='Kussman', position='Under Secretary for Health', organization='Department of Veterans Affairs', display_order=3),
        ]),
        dict(record_sha=sha(cg_971), source='congress_gov', event_id=971, collection_state='present', appearances=[
            # Later appearance promoted to General
            dict(source_locator='cg:1', name_key='paul m nakasone', name='Paul M. Nakasone', rank='General', credentials='USA', given='Paul', middle='M.', family='Nakasone', position='Commander', organization='U.S. Cyber Command', display_order=1),
        ]),
    ]

    rel_out = tmp_path / 'rel-rank'
    build_release(
        **staged, engine=engine, output=rel_out, scratch=tmp_path / 'sc-rank',
        meeting_records=meetings, appearance_records=appearances,
        spicy_regs=_spicy_people_fixture(), include_entities=True,
    )

    witnesses = pq.read_table(rel_out / 'witnesses.parquet').to_pylist()
    by_loc = {(w['occasion'], w['source_locator']): w for w in witnesses}
    assert by_loc[('meeting:970', 'cg:1')]['rank'] == 'Lieutenant General'
    assert by_loc[('meeting:970', 'cg:1')]['credentials'] == 'USA'
    assert by_loc[('meeting:971', 'cg:1')]['rank'] == 'General'
    assert by_loc[('meeting:970', 'cg:2')]['credentials'] == 'M.D., M.S. MACP'
    # Duplicate occurrences on 970 received distinct witness_keys via occurrence_ordinal
    assert by_loc[('meeting:970', 'cg:2')]['witness_key'] != by_loc[('meeting:970', 'cg:3')]['witness_key']

    people = {p['name']: p for p in pq.read_table(rel_out / 'people.parquet').to_pylist()}
    nakasone = people['Paul M. Nakasone']
    assert nakasone['rank'] == 'General'
    assert nakasone['ranks'] == ['General', 'Lieutenant General']
    assert nakasone['credentials'] == 'USA'
    assert nakasone['hearing_count'] == 2

    kussman = people['Michael L. Kussman']
    assert kussman['rank'] is None
    assert kussman['ranks'] == []
    assert kussman['credentials'] == 'M.D., M.S. MACP'

    # Also verify pre-Wave-3 Parquet appearance_records (without rank/credentials struct fields) builds cleanly
    cg_app_ver = staged['parser_versions']['appearance_records']['congress_gov']
    legacy_app_parquet = tmp_path / 'legacy_appearance_records.parquet'
    pq.write_table(pa.Table.from_pylist([
        dict(
            record_sha=bytes.fromhex(sha(cg_970)),
            parser_version=cg_app_ver,
            status='completed',
            error_type=None,
            source='congress_gov',
            event_id=970,
            package_id=None,
            declared_base=None,
            collection_state='present',
            appearances=[dict(
                source_locator='cg:1', name_key='jane doe', name='Jane Doe', honorific=None,
                given='Jane', middle=None, family='Doe', suffix=None, position='Director',
                organization='Civic Lab', on_behalf_of=None, location=None, panel=None,
                panel_order=1, display_order=1, witness_type=None, testified=True,
                bioguide_id=None, document_links=[],
            )],
        ),
        dict(
            record_sha=bytes.fromhex(sha(cg_971)),
            parser_version=cg_app_ver,
            status='completed',
            error_type=None,
            source='congress_gov',
            event_id=971,
            package_id=None,
            declared_base=None,
            collection_state='empty',
            appearances=[],
        ),
    ]), legacy_app_parquet)
    legacy_out = tmp_path / 'rel-legacy-parquet'
    build_release(
        **staged, engine=engine, output=legacy_out, scratch=tmp_path / 'sc-legacy-parquet',
        meeting_records=meetings, appearance_records=legacy_app_parquet,
        spicy_regs=_spicy_people_fixture(), include_entities=True,
    )
    legacy_w = pq.read_table(legacy_out / 'witnesses.parquet').to_pylist()
    assert len(legacy_w) == 1
    assert legacy_w[0]['rank'] is None and legacy_w[0]['credentials'] is None


def test_source_priority_selects_higher_ranked_publisher_on_same_hearing_date(tmp_path):
    """BLOCKER 3: Same-date appearances across house_xml (priority 1) and congress_gov (priority 2) select house_xml's
    canonical name/rank/organization even when congress_gov's witness_key sorts lexicographically before house_xml's."""
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    sha = lambda b: hashlib.sha256(b).hexdigest()

    # Pick an event_id pair where congress_gov v3_key < house_xml v3_key so tied priority=99 picks congress_gov!
    cg_eid = None
    k_hxml = hashlib.sha256(json.dumps([
        'witness-appearance-v3', 'meeting:980', 'house_xml', '',
        'dr sarah thornton', 'national energy lab', 'chief scientist', 1,
    ], separators=(',', ':')).encode()).hexdigest()[:16]
    for eid in range(981, 1050):
        k_cg = hashlib.sha256(json.dumps([
            'witness-appearance-v3', f'meeting:{eid}', 'congress_gov', '',
            'thornton sarah', 'national energy lab', 'scientist', 1,
        ], separators=(',', ':')).encode()).hexdigest()[:16]
        if k_cg < k_hxml:
            cg_eid = eid
            break
    assert cg_eid is not None

    hxml_980 = b'<committee-meeting meeting-id="980"><r>1</r></committee-meeting>'
    cg_other = _cg_json(cg_eid, '2026-10-20T00:00:00Z', 'cg')
    doc_pdf = _pdf_bytes('doc-980')
    staged = _stage_raw(tmp_path / 'st-980', engine, [
        dict(url='https://docs.house.gov/meetings/IF/IF00/20240501/980/HMTG-118-IF00-20240501-980.xml', data=hxml_980, format='xml', family='house/meeting-xml'),
        dict(url=f'https://api.congress.gov/v3/committee-meeting/118/house/{cg_eid}?format=json', data=cg_other, format='json', family='congress/meetings'),
        dict(url='https://docs.house.gov/meetings/IF/IF00/20240501/980/doc.pdf', data=doc_pdf, format='pdf', suffix='.pdf'),
    ])
    meetings = [
        dict(record_sha=sha(hxml_980), source='house_xml', meetings=[dict(
            event_id='980', chamber='house', congress=118, session=2, updated='2024-05-01T10:00:00Z',
            title='Energy Hearing 980', meeting_date='2024-05-01', meeting_type='HHRG', status='Scheduled',
            sittings=[], committees=[dict(system_code='hsif00', name='Energy and Commerce', chamber='house', role='host')],
            subject_keys=[], transcript_jackets=[], videos=[], document_urls=[], document_references=[],
            collection_states=dict(sittings='present', committees='present', subject_keys='empty', transcript_jackets='empty', videos='empty', document_urls='empty'),
            access='open', access_basis='default', not_held=False, title_key='energy hearing 980', reschedule_candidate=False,
        )]),
        dict(record_sha=sha(cg_other), source='congress_gov', meetings=[dict(
            event_id=str(cg_eid), chamber='house', congress=118, session=2, updated='2024-05-01T10:00:00Z',
            title=f'Energy Hearing {cg_eid}', meeting_date='2024-05-01', meeting_type='HHRG', status='Scheduled',
            sittings=[], committees=[dict(system_code='hsif00', name='Energy and Commerce', chamber='house', role='host')],
            subject_keys=[], transcript_jackets=[], videos=[], document_urls=[], document_references=[],
            collection_states=dict(sittings='present', committees='present', subject_keys='empty', transcript_jackets='empty', videos='empty', document_urls='empty'),
            access='open', access_basis='default', not_held=False, title_key=f'energy hearing {cg_eid}', reschedule_candidate=False,
        )]),
    ]
    appearances = [
        dict(record_sha=sha(hxml_980), source='house_xml', event_id=980, collection_state='present', appearances=[
            dict(source_locator='hxml:1', name_key='sarah thornton', name='Dr. Sarah Thornton', given='Sarah', family='Thornton', position='Chief Scientist', organization='National Energy Lab', display_order=1),
        ]),
        dict(record_sha=sha(cg_other), source='congress_gov', event_id=cg_eid, collection_state='present', appearances=[
            dict(source_locator='cg:1', name_key='sarah thornton', name='THORNTON, SARAH', given='Sarah', family='Thornton', position='Scientist', organization='NATIONAL ENERGY LAB', display_order=1),
        ]),
    ]
    out = tmp_path / 'out-980'
    build_release(
        **staged, engine=engine, output=out, scratch=tmp_path / 'sc-980',
        meeting_records=meetings, appearance_records=appearances, spicy_regs=_spicy_people_fixture(), include_entities=True,
    )
    people = pq.read_table(out / 'people.parquet').to_pylist()
    thornton = [p for p in people if 'thornton' in p['name'].lower()]
    assert len(thornton) == 1
    assert thornton[0]['name'] == 'Dr. Sarah Thornton'
    assert thornton[0]['organization'] == 'National Energy Lab'




def test_directory_references_keep_roster_and_statement_matches_separate(tmp_path):
    from congress_api.retention.provenance import query
    from viewer_publication.archive_model import ROOT

    def row(key, url, links=None, kind=None):
        return dict(witness_key=key, name_t='ada rivera', page_url=url, source='senate_page',
                    directory_urls=links, witness_type=kind)

    rows = [
        row('card', 'directory', ['matched', 'missing', 'ambiguous', 'statement', 'ambiguous-statement'], 'directory_evidence'),
        row('other-card', 'other-directory', ['matched', 'statement'], 'directory_evidence'),
        row('no-links', 'directory', [], 'directory_evidence'),
        row('one', 'matched'), row('duplicate', 'matched'),
        row('two', 'ambiguous'), row('three', 'ambiguous'),
        row('statement', 'statement', kind='member_statement'),
        row('statement-a', 'ambiguous-statement', kind='member_statement'),
        row('statement-b', 'ambiguous-statement', kind='member_statement'),
    ]
    appearances = tmp_path / 'appearances.parquet'
    precedence = tmp_path / 'precedence.parquet'
    people = tmp_path / 'people.parquet'
    pq.write_table(pa.Table.from_pylist(rows), appearances)
    pq.write_table(pa.Table.from_pylist([dict(witness_key='duplicate', superseded_by='one')]), precedence)
    pq.write_table(pa.Table.from_pylist([
        dict(witness_key=key, person_key=person, grouping_basis=basis) for key, person, basis in [
            ('card','R000001','reviewed'), ('other-card','R000002','reviewed'),
            ('statement','R000001','bioguide'), ('statement-a','R000001','bioguide'),
            ('statement-b','R000001','bioguide'),
        ]
    ]), people)
    sql = (ROOT / 'model/sql/directory-hearing-references.sql').read_text()
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        result = query(engine, sql, dict(appearance_records_resolved=appearances, witness_precedence=precedence,
                                         witness_people=people))
    refs = {r['witness_key']: {v['url']: (v['witness_key'], v['statement_witness_key']) for v in r['directory_hearings']}
            for r in result}
    assert refs == {'card': {'ambiguous': (None,None), 'ambiguous-statement': (None,None), 'matched': ('one',None),
                             'missing': (None,None), 'statement': (None,'statement')},
                    'other-card': {'matched': ('one',None), 'statement': (None,None)}}


def _held_profile_inputs(tmp_path, prior=(), overrides=()):
    from congress_api.retention.provenance import json_input
    from viewer_publication.release_gate import PRIOR_WITNESSES

    path = tmp_path / 'prior_witnesses.parquet'
    pq.write_table(pa.Table.from_pylist(list(prior), schema=PRIOR_WITNESSES), path)
    return [dict(name='prior_witnesses', kind='parquet', path=str(path)),
            json_input(tmp_path, 'appearance_overrides', list(overrides), **REGISTRIES['appearance_overrides'])]


def _person_assignments(tmp_path, facts, decisions, prior=(), overrides=()):
    from congress_api.retention.provenance import json_input, run_job

    inputs = [
        *_held_profile_inputs(tmp_path, prior, overrides),
        json_input(tmp_path, 'person_decisions', decisions, **REGISTRIES['person_decisions']),
        json_input(tmp_path, 'spicy_members', [], bioguide_id='Utf8'),
        json_input(tmp_path, 'banking_source_statements', [], author_bioguide_id='Utf8', record_sha='Utf8',
                   page_url='Utf8', source_locator='Utf8'),
        json_input(tmp_path, 'witness_person_facts', facts, **dict.fromkeys(
            'witness_key name name_key org_key middle_norm suffix_norm record_sha_hex source_locator '
            'superseded_by eff_witness_type member_bioguide_id page_url source'.split(), 'Utf8')),
    ]
    sql = (Path(__file__).parents[3] / 'model/sql/witness-people.sql').read_text()
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs,
                     steps=[], outputs=[], queries=[dict(name='people', sql=sql)])
    return {row['witness_key']: row['person_key'] for row in result['people']}


def test_inferred_initial_does_not_rekey_a_cited_review_destination(tmp_path):
    original = _expected_person_v1('alex lee', 'policy institute')
    initial = _expected_person_v1('alex lee', 'policy institute', 'j')
    facts = [dict(witness_key=k, name='Alex Lee', name_key='alex lee', org_key='policy institute',
                  middle_norm=mid, suffix_norm='', record_sha_hex='a' * 64, source_locator=k)
             for k, mid in [('cited', ''), ('new', 'j'), ('other', ''), ('stale', ''), ('revoked', '')]]
    def decision(key, sha):
        return dict(decision_id='merge-' + key, action='accepted', kind='merge', witness_key='from-' + key,
                    target_key=original, review_refs=[dict(role='target', witness_key=key, record_sha=sha * 64,
                                                         source_locator=key, prior_person_key=original)])
    decisions = [decision('cited', 'a'), decision('stale', 'b'), decision('revoked', 'a'),
                 dict(action='revoked', target_key='merge-revoked', decision_id='undo')]
    assert _person_assignments(tmp_path, facts, decisions) == {
        'cited': original, 'new': initial, 'other': initial, 'stale': initial, 'revoked': initial}


def test_identity_hold_does_not_transfer_a_profile_when_parser_output_changes(tmp_path):
    person = _expected_person_v1('alex lee', 'policy institute')
    prior = [dict(witness_key=k, source='mods', record_sha=bytes.fromhex('a' * 64), source_locator=k, person_key=p)
             for k, p in [('changed', 'prior'), ('same', person), ('pending', None), ('other', 'prior'),
                          ('different-body', 'prior'), ('active', 'prior')]]
    facts = [dict(witness_key=p['witness_key'], name='Alex Lee', name_key='alex lee', org_key='policy institute',
                  middle_norm='', suffix_norm='', source='mods', record_sha_hex='a' * 64, source_locator=p['source_locator'])
             for p in prior]
    overrides = [dict(source='mods', record_sha=('b' if k == 'different-body' else 'a') * 64, base_locator=k,
                      status='active' if k == 'active' else 'held_pending_identity_review')
                 for k in ('changed', 'same', 'pending', 'different-body', 'active')]
    assert _person_assignments(tmp_path, facts, [], prior, overrides) == {
        'same': person, 'other': person, 'different-body': person, 'active': person}


def test_identity_hold_withholds_superseded_child_inheritance_before_assignment(tmp_path):
    """When a held canonical witness is withheld, its superseded child must not inherit the
    changed person_key (even when that person still exists on another valid canonical witness)."""
    person = _expected_person_v1('alex lee', 'policy institute')
    prior = [
        dict(witness_key='held-canonical', source='mods', record_sha=bytes.fromhex('a' * 64),
             source_locator='mods:witness[1]', person_key='prior-other-person'),
    ]
    facts = [
        dict(witness_key='held-canonical', name='Alex Lee', name_key='alex lee', org_key='policy institute',
             middle_norm='', suffix_norm='', source='mods', record_sha_hex='a' * 64,
             source_locator='mods:witness[1]', superseded_by=None),
        dict(witness_key='child-of-held', name='Alex Lee', name_key='alex lee', org_key='policy institute',
             middle_norm='', suffix_norm='', source='congress_gov', record_sha_hex='b' * 64,
             source_locator='cg:witness[1]', superseded_by='held-canonical'),
        dict(witness_key='other-valid', name='Alex Lee', name_key='alex lee', org_key='policy institute',
             middle_norm='', suffix_norm='', source='house_xml', record_sha_hex='c' * 64,
             source_locator='hxml:witness[1]', superseded_by=None),
    ]
    overrides = [
        dict(source='mods', record_sha='a' * 64, base_locator='mods:witness[1]',
             status='held_pending_identity_review'),
    ]
    assert _person_assignments(tmp_path, facts, [], prior, overrides) == {'other-valid': person}


def test_reviewed_member_statements_keep_public_author_identity_and_count_only_rosters(tmp_path):
    from congress_api.retention.provenance import json_input, run_job

    # One Member appears on a roster. Another is known here only from a reviewed member statement.
    entries = [
        ('hearing', 'P000617', None), ('postponed', 'P000617', 'postponed_listing'), ('card', None, 'directory_evidence'),
        ('statement', None, 'member_statement'), ('unreviewed', None, 'member_statement'),
        ('unknown-member-id', None, 'member_statement'), ('other', None, None),
    ]
    facts = [dict(witness_key=key, member_bioguide_id=member, eff_witness_type=kind,
                  name=key, name_key=key, org_key='', occasion=key, source_priority=1)
             for key, member, kind in entries]
    facts.append(dict(witness_key='source-only',eff_witness_type='member_statement',name='Chairman Crapo',
                      source='senate_page',record_sha_hex='a'*64,source_locator='/html/body/ol/li',
                      page_url='https://www.banking.senate.gov/hearings/sample',occasion='page:sample',source_priority=1))
    for key in ('joint-one','joint-two','written-only'):
        facts.append(dict(witness_key=key,eff_witness_type='written_statement' if key=='written-only' else None,
                          name='Alex Rivera',name_key='alex rivera',org_key='agency',occasion='joint:CHRG-118jhrg1:2023-04-19'
                          if key!='written-only' else 'meeting:7',source_priority=1,member_bioguide_id='P000617'))
    targets = [('card', 'P000617'), ('statement', 'B001066'), ('unknown-member-id', 'Z999999'),
               ('other', 'reviewed-person')]
    decisions = [dict(decision_id='review-' + key, action='accepted', kind='merge',
                      witness_key=key, target_key=target) for key, target in targets]
    inputs = [
        *_held_profile_inputs(tmp_path),
        json_input(tmp_path, 'person_decisions', decisions, **REGISTRIES['person_decisions']),
        json_input(tmp_path, 'spicy_members', [dict(bioguide_id=k) for k in ('P000617', 'B001066', 'C000880')], bioguide_id='Utf8'),
        json_input(tmp_path, 'banking_source_statements', [dict(author_bioguide_id='C000880',record_sha='a'*64,
                   page_url='https://www.banking.senate.gov/hearings/sample',source_locator='/html/body/ol/li')],
                   author_bioguide_id='Utf8',record_sha='Utf8',page_url='Utf8',source_locator='Utf8'),
        json_input(tmp_path, 'witness_person_facts', facts, witness_key='Utf8', name='Utf8', occasion='Utf8',
                   display_name='Utf8', rank='Utf8', credentials='Utf8', organization='Utf8', position='Utf8', hearing_date='Date32',
                   source_priority='Int64', superseded_by='Utf8', eff_witness_type='Utf8', member_bioguide_id='Utf8',
                   record_sha_hex='Utf8',source_locator='Utf8',page_url='Utf8',source='Utf8',
                   name_key='Utf8', org_key='Utf8', middle_norm='Utf8', suffix_norm='Utf8'),
    ]
    root = Path(__file__).parents[3] / 'model/sql'
    steps = [dict(name=name, sql=(root / file).read_text(), materialize=True)
             for name, file in [('witness_people', 'witness-people.sql'), ('people', 'entity-people.sql')]]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs,
                     steps=steps, outputs=[], queries=[dict(name='people', sql='SELECT * FROM people')])
    people = {p['person_key']: p for p in result['people']}
    assert set(people) == {'P000617', 'B001066', 'C000880', 'reviewed-person'}
    assert people['P000617']['bioguide_id'] == 'P000617'
    assert people['P000617']['grouping_basis'] == 'bioguide'
    assert people['P000617']['appearance_count'] == people['P000617']['hearing_count'] == 2
    assert sorted(people['P000617']['witness_keys']) == ['card', 'hearing', 'joint-one', 'joint-two', 'postponed', 'written-only']
    assert people['B001066']['bioguide_id'] == 'B001066'
    assert people['B001066']['appearance_count'] == people['B001066']['hearing_count'] == 0
    assert people['B001066']['witness_keys'] == ['statement']
    assert people['C000880']['appearance_count'] == people['C000880']['hearing_count'] == 0
    assert people['C000880']['witness_keys'] == ['source-only']
    assert people['reviewed-person']['grouping_basis'] == 'reviewed'
    assert people['reviewed-person']['bioguide_id'] is None


def test_banking_statement_document_links_require_both_exact_bodies_and_explicit_role(tmp_path):
    from congress_api.retention.provenance import run_job
    from viewer_publication.archive_model import ROOT

    domain='https://www.banking.senate.gov'
    def urls(slug):
        return f'{domain}/download/{slug}',f'{domain}/imo/media/doc/{slug}.pdf'

    registry=[];captures=[];appearances=[];sources=[];members=[]
    for idx,slug in enumerate(('verified','changed-wrapper','changed-file','ordinary-roster','ambiguous','reused-wrapper',
                               'different-hearing','unverified-author','failed-wrapper','archive-member-wrapper'),1):
        wrapper,file=urls(slug)
        wrapper_sha=bytes([idx])*32
        file_sha=bytes([idx+16])*32
        registry.append(dict(wrapper_url=wrapper,wrapper_body_sha=wrapper_sha.hex(),file_url=file,
                             file_body_sha=file_sha.hex(),hearing_url=f'{domain}/hearings/{slug}',
                             hearing_body_sha=bytes([idx+32]).hex()*32,source_locator='senate_page:witness[1]',
                             author_label='Ada Rivera',review_status={
                                'different-hearing':'contradicted_hearing',
                                'unverified-author':'unverified_authorship',
                             }.get(slug,'corroborated'),review_reason='Fixture review evidence'))
        captures.append(dict(mode='fetch',complete=True,
                             outcome='failed' if slug=='failed-wrapper' else 'stored',
                             http_status=500 if slug=='failed-wrapper' else 200,
                             url=wrapper,sha256=bytes(32) if slug=='changed-wrapper' else wrapper_sha,
                             member_path='inner.html' if slug=='archive-member-wrapper' else None))
        appearances.append(dict(witness_key=slug,source='senate_page',document_urls=[wrapper],
                                page_url=f'{domain}/hearings/{slug}',record_sha_hex=bytes([idx+32]).hex()*32,
                                source_locator='senate_page:witness[1]',name='Ada Rivera',
                                witness_type=None if slug=='ordinary-roster' else 'member_statement'))
        sources.append(dict(source_url=file,body_sha='0'*64 if slug=='changed-file' else file_sha.hex(),
                            source_id=slug,is_real_file=True))
        members.append(dict(source_id=slug,component=slug))
    members.append(dict(source_id='ambiguous',component='other-component'))
    original=next(row for row in appearances if row['witness_key']=='reused-wrapper')
    appearances.append(dict(original,witness_key='different-hearing-same-wrapper',page_url=f'{domain}/hearings/other',
                            record_sha_hex='9'*64))
    appearances.append(dict(original,witness_key='different-author-same-wrapper',name='Another Member'))
    path_dict={}
    for name,rows in [('banking_statement_documents',registry),('captures',captures),
                      ('appearance_records_resolved',appearances),('source_files',sources),('document_members',members)]:
        table=pa.Table.from_pylist(rows)
        if name=='captures':
            table=table.cast(pa.schema([
                ('mode',pa.string()),('complete',pa.bool_()),('outcome',pa.string()),
                ('http_status',pa.int32()),('url',pa.string()),('sha256',pa.binary(32)),
                ('member_path',pa.string()),
            ]))
        path_dict[name]=tmp_path/f'{name}.parquet'
        pq.write_table(table,path_dict[name])
    files=['banking-statement-links','banking-statement-document-matches','banking-statement-document-reviews']
    steps=[dict(name=file.replace('-','_'),sql=(ROOT/'model/sql'/f'{file}.sql').read_text(),materialize=True)
           for file in files]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        result=run_job(tmp_path,engine,
                       inputs=[dict(name=name,kind='parquet',path=str(path)) for name,path in path_dict.items()],
                       steps=steps,outputs=[],queries=[
                           dict(name='matches',sql='SELECT * FROM banking_statement_document_matches'),
                           dict(name='reviews',sql='SELECT * FROM banking_statement_document_reviews'),
                       ])
    assert {r['witness_key'] for r in result['matches']}=={'verified','reused-wrapper'}
    by_key={row['witness_key']:row['statement_document_reviews'][0] for row in result['reviews']}
    assert by_key['different-hearing']['status']=='contradicted_hearing'
    assert by_key['unverified-author']['status']=='unverified_authorship'
    assert 'different-hearing-same-wrapper' not in by_key
    assert 'different-author-same-wrapper' not in by_key


def test_banking_directory_and_statement_decisions_preserve_live_author_links():
    registry = Path(__file__).parents[3] / 'model/registries/person-decisions.json'
    accepted = {row['witness_key']: row for row in json.loads(registry.read_text())
                if row['action'] == 'accepted'}

    # Separate Shelby directory observations have distinct hearing links in one retained list.
    # Their legacy public person was shared before their source observations became independent.
    for key in ('d7c5dbe3de52dc85', '2fe8d591209b7f38', '9dcedba675406230'):
        assert accepted[key]['target_key'] == 'S000320'
        assert 'Statements' in accepted[key]['evidence']
    for key, member in [('f31ca2d539a58e4a', 'A000069'), ('114759ea23d9e3b7', 'D000595')]:
        assert accepted[key]['target_key'] == member
        assert ', Retired' in accepted[key]['evidence']
    for key in ('ba70d30bc38668c7', 'f7026bcbbee03e9f'):
        assert accepted[key]['target_key'] == '8ff777a1722e0558'
        assert 'Financial Author' in accepted[key]['evidence']


def test_connected_banking_decisions_respect_signed_authors_and_superseded_decisions():
    registry = Path(__file__).parents[3] / 'model/registries/person-decisions.json'
    decisions = json.loads(registry.read_text())
    revoked = {row['target_key'] for row in decisions if row['action'] == 'revoked'}
    active = {}
    for row in decisions:
        if row['action'] == 'accepted' and row['decision_id'] not in revoked:
            assert row['witness_key'] not in active
            active[row['witness_key']] = row['target_key']

    # The linked hearing identifies retired Army captain John M. Harrison.
    # Neither the law professor nor the housing advocate occurs in this decision.
    assert {active[key] for key in ('7e7754b93d3a6795', 'd47e2a694f17f7bb')} == {'6f170487c3a097c8'}
    assert not any(row['target_key'] in ('e39e35bb323de8fd', '1a6b7e6ee076a9f1')
                   for row in decisions if row['decision_id'].startswith('ct-304-connected-'))
    assert active['14c3f8aa4c759b3c'] == 'aa0709ebddb56c48'  # GovInfo's Juanita Periman of Butte
    assert active['05bd8b9aafdaa2bd'] == 'H001073'  # TX-23 in both of Hurd's listed hearings
    assert 'ct-304-directory-3fced33dc8240f5b' in revoked
    assert active['3fced33dc8240f5b'] == 'ddedd0ed37a514ad'


def test_witness_kind_agrees_for_blank_names_and_separate_titles():
    from congress_api.lake.appearance_records import classify_witness, preserve_appearances
    from viewer_publication.archive_model import _normalize_appearance_rows

    rows = [
        dict(name='  \t ', witness_type='directory_evidence'),
        dict(name='   '),
        dict(name='Alex Example', organization='Committee on Finance', position='Chairman'),
        dict(name='Committee on Finance'),
    ]
    normalized, = _normalize_appearance_rows([dict(source='house_xml', appearances=rows)])
    for listings in (preserve_appearances(rows), normalized['appearances']):
        assert [row['witness_type'] for row in listings] == ['directory_evidence', None, None, 'record_material']
        assert listings[2]['organization'] == 'Committee on Finance'
        assert listings[2]['position'] == 'Chairman'
    assert classify_witness(None, 'written_statement') == 'written_statement'


def test_person_promotion_links_former_and_undated_members_and_filters_document_titles(tmp_path):
    """ss-szz0 Stream 2C: former/undated matched Members promote to canonical bioguide_id,
    non-person document/report titles are excluded (while real surname 'Douglas Letter' stays),
    and superseded record/statement rows never inherit a person_key."""
    from congress_api.retention.provenance import json_input, run_job

    facts = [
        # Former Member witness (stays outside witness eff_witness_type=None, promotes via bioguide_id)
        dict(witness_key='former-gramm', member_bioguide_id='G000365', eff_witness_type=None,
             name='Phil Gramm', name_key='phil gramm', org_key='us policy metrics', occasion='meeting:1', source_priority=1),
        # Undated sitting Member witness (promotes via bioguide_id)
        dict(witness_key='undated-isakson', member_bioguide_id='I000055', eff_witness_type='member_appearance',
             name='Johnny Isakson', name_key='johnny isakson', org_key='r ga', occasion='page:1', source_priority=1),
        # Real human whose surname is 'Letter' must stay promoted!
        dict(witness_key='real-douglas-letter', member_bioguide_id=None, eff_witness_type=None,
             name='Douglas Letter', name_key='douglas letter', org_key='house general counsel', occasion='meeting:2', source_priority=1),
        # Superseded ordinary witness row inherits winner's person_key, never creates its own canonical person.
        dict(witness_key='superseded-ordinary', member_bioguide_id=None, eff_witness_type=None,
             superseded_by='real-douglas-letter', name='Douglas Letter', name_key='douglas letter',
             org_key='house general counsel', occasion='meeting:2', source_priority=2),
        # Superseded record_material / statement_for_record rows must NOT inherit person_key.
        dict(witness_key='superseded-record', member_bioguide_id=None, eff_witness_type='record_material',
             superseded_by='real-douglas-letter', name='Douglas Letter', name_key='douglas letter',
             org_key='house general counsel', occasion='meeting:2', source_priority=3),
        dict(witness_key='superseded-sfr', member_bioguide_id=None, eff_witness_type='statement_for_record',
             superseded_by='real-douglas-letter', name='Douglas Letter', name_key='douglas letter',
             org_key='house general counsel', occasion='meeting:2', source_priority=3),
        dict(witness_key='superseded-ms', member_bioguide_id=None, eff_witness_type='member_statement',
             superseded_by='former-gramm', name='Phil Gramm', name_key='phil gramm',
             org_key='us policy metrics', occasion='meeting:1', source_priority=3),
        # Non-person document / report / article / prepared-statement titles must NEVER promote into people.parquet.
        dict(witness_key='doc-white-paper', member_bioguide_id=None, eff_witness_type=None,
             name='White Paper on Domestic Preparedness Report', name_key='white paper on domestic preparedness report',
             org_key='', occasion='package:1', source_priority=1),
        dict(witness_key='doc-powerplant', member_bioguide_id=None, eff_witness_type=None,
             name='E.C. Gaston PowerPlant Report', name_key='ec gaston powerplant report',
             org_key='', occasion='package:2', source_priority=1),
        dict(witness_key='doc-gao-report', member_bioguide_id=None, eff_witness_type=None,
             name='Report from the U.S. Government Accountability Office dated December 2013',
             name_key='report from the us government accountability office dated december 2013',
             org_key='', occasion='package:3', source_priority=1),
        dict(witness_key='doc-prepared', member_bioguide_id=None, eff_witness_type=None,
             name='Miller: Prepared statement of Richard T. Foltin',
             name_key='miller prepared statement of richard t foltin',
             org_key='american jewish committee', occasion='package:4', source_priority=1),
        dict(witness_key='doc-summary', member_bioguide_id=None, eff_witness_type=None,
             name='SUMMARY OF SUBJECT MATTER TO: Members', name_key='summary of subject matter to members',
             org_key='', occasion='package:5', source_priority=1),
        dict(witness_key='doc-link', member_bioguide_id=None, eff_witness_type=None,
             name='Internet address to NMA report', name_key='internet address to nma report',
             org_key='', occasion='package:6', source_priority=1),
        dict(witness_key='doc-exhibit', member_bioguide_id=None, eff_witness_type=None,
             name='Nuclear Safety Exhibit', name_key='nuclear safety exhibit',
             org_key='', occasion='package:8', source_priority=1),
        dict(witness_key='doc-record-type', member_bioguide_id=None, eff_witness_type='record_material',
             name='Jane Doe', name_key='jane doe', org_key='', occasion='package:7', source_priority=1),
    ]
    from viewer_publication.archive_model import _normalize_appearance_rows
    source, = _normalize_appearance_rows([dict(source='house_xml', appearances=[
        dict(name='Committee on Finance'), dict(name='Example, Inc.'),
        dict(name='Alex Example', witness_type='directory_evidence'),
    ])])
    for i, item in enumerate(source['appearances']):
        facts.append(dict(witness_key=f'listing-{i}', name=item['name'], name_key=item['name'].lower(),
                          eff_witness_type=item['witness_type'], org_key='', occasion='meeting:3', source_priority=1))
    inputs = [
        *_held_profile_inputs(tmp_path),
        json_input(tmp_path, 'person_decisions', [], **REGISTRIES['person_decisions']),
        json_input(tmp_path, 'spicy_members', [dict(bioguide_id=k) for k in ('G000365', 'I000055')], bioguide_id='Utf8'),
        json_input(tmp_path, 'banking_source_statements', [], author_bioguide_id='Utf8', record_sha='Utf8',
                   page_url='Utf8', source_locator='Utf8'),
        json_input(tmp_path, 'witness_person_facts', facts, witness_key='Utf8', name='Utf8', occasion='Utf8',
                   display_name='Utf8', rank='Utf8', credentials='Utf8', organization='Utf8', position='Utf8', hearing_date='Date32',
                   source_priority='Int64', superseded_by='Utf8', eff_witness_type='Utf8', member_bioguide_id='Utf8',
                   record_sha_hex='Utf8', source_locator='Utf8', page_url='Utf8', source='Utf8',
                   name_key='Utf8', org_key='Utf8', middle_norm='Utf8', suffix_norm='Utf8'),
    ]
    root = Path(__file__).parents[3] / 'model/sql'
    steps = [dict(name=name, sql=(root / file).read_text(), materialize=True)
             for name, file in [('witness_people', 'witness-people.sql'), ('people', 'entity-people.sql')]]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs,
                     steps=steps, outputs=[], queries=[
                         dict(name='wp', sql='SELECT witness_key, person_key, grouping_basis FROM witness_people'),
                         dict(name='people', sql='SELECT person_key, name, bioguide_id, grouping_basis, appearance_count FROM people'),
                     ])
    wp = {r['witness_key']: r for r in result['wp']}
    people = {p['person_key']: p for p in result['people']}

    assert 'listing-0' not in wp and 'listing-1' not in wp
    listed = people[wp['listing-2']['person_key']]
    assert listed['name'] == 'Alex Example' and listed['appearance_count'] == 0
    assert len(people) == 4
    assert people['G000365']['bioguide_id'] == 'G000365' and people['G000365']['grouping_basis'] == 'bioguide'
    assert people['I000055']['bioguide_id'] == 'I000055' and people['I000055']['grouping_basis'] == 'bioguide'
    douglas_pk = wp['real-douglas-letter']['person_key']
    assert people[douglas_pk]['name'] == 'Douglas Letter'
    assert people[douglas_pk]['appearance_count'] == 1  # superseded row does not double-count
    assert wp['superseded-ordinary']['person_key'] == douglas_pk

    # Superseded record_material / statement_for_record / member_statement and all non-person document titles are absent.
    for excluded in ('superseded-record', 'superseded-sfr', 'superseded-ms', 'doc-white-paper', 'doc-powerplant',
                     'doc-gao-report', 'doc-prepared', 'doc-summary', 'doc-link', 'doc-exhibit', 'doc-record-type'):
        assert excluded not in wp

