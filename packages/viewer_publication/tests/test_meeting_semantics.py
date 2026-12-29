"""Meeting status, reschedule and witness attachment, run from the maintained SQL over hand rows.

The parser's own stated_facts and title_key build the meeting rows, so the parser feeds the SQL.
"""
import hashlib
import os
import random
import re
from pathlib import Path

import duckdb
import pytest

from congress_api.parsers.meeting_facts import stated_facts
from congress_api.retention.provenance import json_input, list_of, parquet_output, run_job, struct
from docspec_client.client import NativeDatasets
from viewer_publication.archive_model import REGISTRIES, senate_page_components_step, witness_key_steps
from viewer_publication.meeting_detail_observations import EMPTY_OBSERVATIONS

ROOT = Path(__file__).parents[3]
EMPTY_SITTINGS = ("array_slice(make_array(named_struct('start',arrow_cast(NULL,'Timestamp(Microsecond, Some(\"UTC\"))'),"
                  "'end',arrow_cast(NULL,'Timestamp(Microsecond, Some(\"UTC\"))'),'place',cast(NULL AS VARCHAR),"
                  "'room',cast(NULL AS VARCHAR),'building',cast(NULL AS VARCHAR),'address',cast(NULL AS VARCHAR))),1,0)")
NO_VIDEOS = "array_slice(make_array(named_struct('name',cast(NULL AS VARCHAR),'url',cast(NULL AS VARCHAR),'video_key',cast(NULL AS VARCHAR))),1,0)"
VIDEO = "make_array(named_struct('name','Stream','url','https://youtu.be/{0}','video_key','youtube:{0}'))"


def sql(name):
    return (ROOT / 'model/sql' / (name + '.sql')).read_text()


def text(value):
    return 'NULL' if value is None else "'" + str(value).replace("'", "''") + "'"


def meeting(event_id, date, title, status=None, video=False, kind='Hearing', chamber='house'):
    facts = stated_facts(kind, title, status)
    return (f"SELECT cast({event_id} AS BIGINT) AS event_id,cast({text(chamber)} AS VARCHAR) AS chamber,{text(title)} AS title,"
            f"cast('{date}' AS DATE) AS meeting_date,'{kind}' AS meeting_type,cast(NULL AS SMALLINT) AS session,"
            f"cast({text(status)} AS VARCHAR) AS status,{EMPTY_SITTINGS} AS sittings,"
            "array_slice(make_array(named_struct('system_code',cast(NULL AS VARCHAR),'role',cast(NULL AS VARCHAR))),1,0) AS committees,"
            "arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)') AS subject_keys,"
            f"{VIDEO.format(event_id) if video else NO_VIDEOS} AS videos,cast(118 AS INT) AS congress,"
            f"{UTC} AS congress_gov_updated,cast(NULL AS VARCHAR) AS house_xml_updated,'Hearing' AS congress_gov_meeting_type,"
            f"{text(facts['access'])} AS access,cast(NULL AS VARCHAR) AS access_basis,{str(facts['not_held']).lower()} AS not_held,"
            f"cast({text(facts['title_key'])} AS VARCHAR) AS title_key,{str(facts['reschedule_candidate']).lower()} AS reschedule_candidate,"
            "'hsif00' AS committee_key,arrow_cast(array_slice(make_array(cast(NULL AS BIGINT)),1,0),'List(Int64)') AS transcript_jackets")


UTC = "arrow_cast(NULL,'Timestamp(Microsecond, Some(\"UTC\"))')"
POWER = 'Powering America: Defining Reliability in a Transforming Electricity Industry'
INSURRECTION = 'The Capitol Insurrection: Unexplained Delays and Unanswered Questions'
FTC = 'The FTC at 100: Where Do We Go From Here regulatory'
POSTPONED = 'Challenges to Democracy in the Western Hemisphere'
NEVER = 'Wildfire funding and forest management practices review'
BILLS = 'H.R. 1753 Jax Act; H.R. 3790 Justice for ALS Veterans Act of 2023; H.R. 4016 Veteran Fraud Reimbursement Act'
MEETINGS = [
    # 106383 shape: Rescheduled, its own video, a later twin: it sat.
    meeting(1, '2017-09-14', POWER, 'Rescheduled', video=True),
    meeting(2, '2017-10-03', POWER, 'Scheduled', video=True),
    # 112524 shape: Rescheduled with no video; the twin is Part II, a different meeting.
    meeting(3, '2021-05-12', INSURRECTION, 'Rescheduled'),
    meeting(4, '2021-06-15', INSURRECTION + ' (Part II)', 'Scheduled', video=True),
    # 101422 shape: Rescheduled, no video, a same-title twin.
    meeting(5, '2013-10-24', FTC, 'Rescheduled'),
    meeting(6, '2013-12-03', FTC, 'Scheduled'),
    # Postponed with a video of its own still moves.
    meeting(7, '2013-07-24', POSTPONED, 'Postponed', video=True),
    meeting(8, '2013-09-10', POSTPONED, 'Scheduled'),
    # The only later twin is itself not held.
    meeting(9, '2014-03-01', NEVER, 'Postponed'),
    meeting(10, '2014-03-20', NEVER, 'Canceled'),
    # 116450 shape: Rescheduled, no video, but its record lists its own transcript; the twin is a markup.
    meeting(11, '2023-11-08', BILLS, 'Rescheduled'),
    meeting(12, '2023-11-29', BILLS, 'Rescheduled', kind='HMKP'),
    # A hearing never moves to a markup of the same bills, whatever its status.
    meeting(13, '2023-11-08', BILLS + ' oversight', 'Postponed'),
    meeting(14, '2023-11-29', BILLS + ' oversight', 'Scheduled', kind='HMKP'),
    # Its own witness list (House XML or Congress.gov) shows it sat.
    meeting(15, '2013-10-24', FTC + ' second', 'Rescheduled'),
    meeting(16, '2013-12-03', FTC + ' second', 'Scheduled'),
    # 101422 shape: witnesses attached from another hearing's print are not its own; it still moves.
    meeting(17, '2013-10-24', FTC + ' third', 'Rescheduled'),
    meeting(18, '2013-12-03', FTC + ' third', 'Scheduled'),
    # 101498 shape: Canceled on Congress.gov, but its own print was held that day under its title.
    meeting(19, '2013-11-14', POSTPONED + ' printed', 'Canceled'),
    meeting(20, '2013-12-12', POSTPONED + ' printed', 'Scheduled'),
    # Its own transcript file alone shows a Rescheduled meeting sat (same-kind twin, nothing else).
    meeting(21, '2023-11-09', BILLS + ' transcript', 'Rescheduled'),
    meeting(22, '2023-11-30', BILLS + ' transcript', 'Scheduled'),
    # ct-1i4q transcript sources: committee file only, captions only, segment-only recording.
    meeting(23, '2023-11-08', NEVER + ' committee file', 'Scheduled'),
    meeting(24, '2023-11-15', NEVER + ' captions', 'Scheduled'),
    meeting(25, '2023-11-16', NEVER + ' segments', 'Scheduled'),
    meeting(26, '2023-11-17', NEVER + ' unarchived m3u8', 'Scheduled'),
    meeting(104064, '2015-11-17', 'Examining Ongoing Challenges at the U.S. Secret Service', chamber=None),
    meeting(335901, '2024-06-12', 'Source-stated joint hearing control', chamber='joint'),
]
TRACK = "named_struct('body',{body},'suffix','.gz','format','{format}','language','en','production','{production}')"
SHA = "arrow_cast(decode(repeat('ab',32),'hex'),'FixedSizeBinary(32)')"
SHA2 = "arrow_cast(decode(repeat('cd',32),'hex'),'FixedSizeBinary(32)')"
RECORDINGS = (f"SELECT 'youtube:abc' AS video_key,arrow_cast(make_array(cast(24 AS BIGINT)),'List(Int64)') AS event_ids,"
              f"make_array({TRACK.format(body=SHA, format='vtt', production='asr')},"
              f"{TRACK.format(body="arrow_cast(decode('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855','hex'),'FixedSizeBinary(32)')", format='vtt', production='caption')}) AS tracks "
              # Selected tracks exclude declared segments upstream; a null body is still not held.
              f"UNION ALL SELECT 'senate:x',arrow_cast(make_array(cast(25 AS BIGINT)),'List(Int64)'),"
              f"make_array({TRACK.format(body=SHA, format='m3u8', production='caption')},"
              f"{TRACK.format(body="arrow_cast(NULL,'FixedSizeBinary(32)')", format='vtt', production='live')}) "
              f"UNION ALL SELECT 'senate:unarchived',arrow_cast(make_array(cast(26 AS BIGINT)),'List(Int64)'),"
              f"make_array({TRACK.format(body=SHA2, format='m3u8', production='caption')})")
ORDERED_DEFAULTS = ("arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)') AS chambers,"
                    "arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)') AS committee_keys,"
                    "cast(NULL AS SMALLINT) AS congress,cast(NULL AS DATE) AS document_date,"
                    "cast(NULL AS VARCHAR) AS document_date_status,false AS hidden")
ORDERED = (f"SELECT arrow_cast(make_array('23'),'List(Utf8)') AS meeting_keys,arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)') AS measure_keys,'HHRG-118-VR09-Transcript-20231108.pdf' AS filename,'pdf' AS format,cast(3 AS INT) AS list_row,{ORDERED_DEFAULTS} "
           f"UNION ALL SELECT arrow_cast(make_array('23'),'List(Utf8)'),arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)'),'HMKP-118-VR09-Transcript-20231108.pdf','pdf',cast(6 AS INT),{ORDERED_DEFAULTS} "
           f"UNION ALL SELECT arrow_cast(make_array('23'),'List(Utf8)'),arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)'),'Hearing-transcript-request-letter.pdf','pdf',cast(4 AS INT),{ORDERED_DEFAULTS} "
           f"UNION ALL SELECT arrow_cast(make_array('23'),'List(Utf8)'),arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)'),'HHRG-118-VR09-Transcript-20231109.pdf','pdf',cast(5 AS INT),{ORDERED_DEFAULTS} "
           f"UNION ALL SELECT arrow_cast(make_array('119583'),'List(Utf8)'),arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)'),'HHRG-119-ED00-20261023-SD001.pdf','pdf',cast(8 AS INT),{ORDERED_DEFAULTS}")


@pytest.fixture(scope='module')
def meetings(tmp_path_factory):
    work = tmp_path_factory.mktemp('meeting-semantics')
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    steps = [
        dict(name='meetings_resolved', sql="SELECT *,CASE WHEN false THEN make_array(named_struct('url',cast(NULL AS VARCHAR))) END AS document_references,array_slice(make_array(named_struct('subject_key',cast(NULL AS VARCHAR),'last_listed_on',cast(NULL AS DATE),'unlisted_since',cast(NULL AS DATE),'unlisted_by_record_sha',cast(NULL AS VARCHAR))),1,0) AS unlisted_subjects FROM ("+' UNION ALL '.join(MEETINGS)+")", materialize=True),
        dict(name='ordered', sql=ORDERED, materialize=True),
        dict(name='recordings_export', sql=RECORDINGS, materialize=True),
        dict(name='retained_caption_tracks', sql=f"SELECT 'senate:x' AS video_key,{SHA} AS track_body", materialize=True),
        dict(name='meeting_transcript_links', sql="SELECT cast(NULL AS VARCHAR) AS package_id,cast(NULL AS BIGINT) AS event_id WHERE false", materialize=True),
        dict(name='details', sql="""SELECT 'CHRG-own' AS package_id,cast(7 AS INT) AS list_row,'pdf' AS format,
            array_slice(make_array(named_struct('format',cast(NULL AS VARCHAR))),1,0) AS alternates,
            arrow_cast(decode('0000000000000007','hex'),'FixedSizeBinary(8)') AS link_key
            UNION ALL SELECT cast(NULL AS VARCHAR),cast(3 AS INT),'pdf',
            array_slice(make_array(named_struct('format',cast(NULL AS VARCHAR))),1,0),
            arrow_cast(decode('0000000000000023','hex'),'FixedSizeBinary(8)')""", materialize=True),
        dict(name='formats', sql="SELECT 'preference' AS kind,'pdf' AS value,cast(1 AS INT) AS rank", materialize=True),
        dict(name='meeting_document_urls', sql="SELECT cast(11 AS BIGINT) AS event_id,'https://www.congress.gov/118/meeting/house/116450/documents/HHRG-118-VR09-Transcript-20231108.pdf' AS url UNION ALL SELECT 21,'https://www.congress.gov/118/meeting/house/9/documents/HHRG-118-XX00-Transcript-20231109.pdf' "
             # 23's record lists its transcript; the other dated file is held and linked but not listed by the record.
             "UNION ALL SELECT 23,'http://docs.house.gov/meetings/VR/VR09/20231108/23/HHRG-118-VR09-Transcript-20231108.pdf'", materialize=True),
        dict(name='appearance_records_resolved', sql="SELECT cast(15 AS BIGINT) AS event_id,'Jane Witness' AS name,'congress_gov' AS source,'listed' AS listing_status UNION ALL SELECT 17,'PPACA Witness','mods','listed'", materialize=True),
        dict(name='package_meeting_links', sql="SELECT 'CHRG-own' AS package_id,cast(19 AS BIGINT) AS event_id", materialize=True),
        dict(name='package_mods_facts', sql="SELECT 'CHRG-own' AS package_id", materialize=True),
        dict(name='spicy_nominations', sql="SELECT cast(NULL AS VARCHAR) AS nomination_id,cast(NULL AS INT) AS congress,cast(NULL AS VARCHAR) AS number,cast(NULL AS VARCHAR) AS part_number,cast(NULL AS VARCHAR) AS hearings_json WHERE false", materialize=True),
        dict(name='meeting_detail_observations', sql=EMPTY_OBSERVATIONS, materialize=True),
        dict(name='meeting_records_observed', sql=f"SELECT cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS source,cast(NULL AS VARCHAR) AS status,cast(NULL AS DATE) AS meeting_date,cast(NULL AS VARCHAR) AS record_sha_hex,{UTC} AS retrieved_at WHERE false", materialize=True),
        dict(name='meeting_records_current', sql="SELECT *,cast(1 AS INT) AS priority,cast(NULL AS VARCHAR) AS title FROM meeting_records_observed WHERE false", materialize=True),
        dict(name='meeting_status_conflicts', sql="SELECT cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS held_date,cast(NULL AS VARCHAR) AS evidence WHERE false", materialize=True),
        dict(name='meetings_export', sql=sql('entity-meetings'), materialize=True),
    ]
    run_job(work, engine, inputs=[], steps=steps,
            outputs=[parquet_output(work, 'meetings', 'SELECT * FROM meetings_export', ['event_id'])])
    with duckdb.connect() as db:
        found = db.execute(f"""SELECT event_id,rescheduled_to,rescheduled_basis,not_held,
            [concat(t.source,':',coalesce(t.package_id,cast(t.list_row AS VARCHAR),t.video_key||'/'||t.production)) FOR t IN transcripts]
            , chamber, chamber_basis FROM read_parquet('{work / 'meetings.parquet'}')""").fetchall()
    return {row[0]: row[1:] for row in found}


def test_chamber_basis_distinguishes_missing_detail_unknown_chamber_and_joint(meetings):
    assert meetings[119583][4:] == (None, 'meeting_detail_missing')
    assert meetings[104064][4:] == (None, 'source_chamber_unknown')
    assert meetings[335901][4:] == ('joint', 'source')


def test_a_meeting_with_only_a_print_lists_the_print(meetings):
    assert meetings[19][3] == ['printed_hearing:CHRG-own']


def test_a_meeting_with_only_its_committee_transcript_lists_it(meetings):
    # Only the file in the House transcript form dated the meeting's day; a letter that says "transcript" is not one.
    assert meetings[23][3] == ['committee_transcript:3']


def test_a_meeting_with_only_captions_lists_the_track(meetings):
    assert meetings[24][3] == ['captions:youtube:abc/asr']


def test_a_recording_with_a_subtitle_playlist_lists_it_only_when_retained(meetings):
    assert meetings[25][3] == ['captions:senate:x/caption']
    assert meetings[26][3] == []


def test_rescheduled_with_its_own_recording_sat(meetings):
    assert meetings[1][0] is None


def test_a_later_part_is_not_the_same_meeting(meetings):
    assert meetings[3][0] is None


def test_rescheduled_without_a_recording_moves_by_publisher_status(meetings):
    assert meetings[5][:2] == (6, 'publisher_status')


def test_postponed_moves_even_with_a_recording_of_its_own(meetings):
    assert meetings[7][:3] == (8, 'publisher_status', True)


def test_a_meeting_with_its_own_transcript_or_witnesses_sat(meetings):
    assert meetings[11][0] is None and meetings[15][0] is None


def test_its_own_transcript_file_alone_shows_it_sat(meetings):
    assert meetings[21][0] is None


def test_witnesses_attached_from_a_print_are_not_its_own(meetings):
    assert meetings[17][:2] == (18, 'publisher_status')


def test_a_canceled_meeting_whose_own_print_was_held_sat(meetings):
    assert meetings[19][0] is None and meetings[19][2] is False


def test_a_hearing_never_moves_to_a_markup(meetings):
    assert meetings[13][0] is None


def test_a_twin_that_is_itself_not_held_is_never_chosen(meetings):
    assert meetings[9][0] is None and meetings[10][2] is True


# Witness attachment (ct-dx22, ct-x78c): appearance-records-resolved over hand appearance records.
APPEARANCE = dict(source_locator='Utf8', name_key='Utf8', name='Utf8', rank='Utf8', credentials='Utf8',
                  honorific='Utf8', given='Utf8', middle='Utf8',
                  family='Utf8', suffix='Utf8', position='Utf8', organization='Utf8', on_behalf_of='Utf8', location='Utf8',
                  panel='Utf8', panel_order='Int32', display_order='Int32', witness_type='Utf8', testified='Boolean',
                  bioguide_id='Utf8', document_links=list_of('Utf8'))
CAPTURES = ("SELECT cast(NULL AS VARCHAR) AS mode,cast(NULL AS BOOLEAN) AS complete,cast(NULL AS VARCHAR) AS outcome,"
            "cast(NULL AS INT) AS http_status,arrow_cast(NULL,'FixedSizeBinary(32)') AS sha256,cast(NULL AS VARCHAR) AS family,"
            "cast(NULL AS VARCHAR) AS url,cast(NULL AS VARCHAR) AS requested_url,cast(NULL AS VARCHAR) AS context_url,"
            "cast(NULL AS VARCHAR) AS member_path,cast(NULL AS VARCHAR) AS sniffed_format,cast(NULL AS VARCHAR) AS media_type,"
            "cast(NULL AS VARCHAR) AS retrieved_at,cast(NULL AS VARCHAR) AS original_path,"
            "cast(NULL AS VARCHAR) AS receipt_key,cast(NULL AS BIGINT) AS receipt_line,"
            "cast(NULL AS BIGINT) AS capture_index,cast(NULL AS VARCHAR) AS run_id,cast(NULL AS VARCHAR) AS fidelity,"
            "cast(NULL AS VARCHAR) AS expansion WHERE false")


def witness(name, links=(), kind=None):
    key = ' '.join(re.sub(r'[^a-z ]+', '', name.lower()).split())
    return {**{k: None for k in APPEARANCE}, 'source_locator': f'w:{name}', 'name': name, 'name_key': key,
            'witness_type': kind, 'document_links': list(links)}


def record(tag, source, appearances, event_id=None, package_id=None, created=None, context_url=None, collection_state=None):
    return dict(record_sha_hex=hashlib.sha256(tag.encode()).hexdigest(), parser_version='v', status='completed', error_type=None,
                source=source, event_id=event_id, package_id=package_id, declared_base=None,
                collection_state=collection_state or ('present' if appearances else 'empty'),
                context_url=context_url, appearances=appearances, created=created)


LIST = 'https://docs.house.gov/meetings/HM/HM00/20130718/{}/HHRG-113-HM00-Wstate-X-20130718.pdf'


DAY, TITLE = '2021-04-28', 'Student loan debt relief and the borrower defense rule'


def facts(named=(), held=(DAY,), title=TITLE):
    return dict(named_meetings=list(named), held_dates=list(held), title=title)


def resolve(tmp_path, records, links, prints, paths=(), meetings=((9001, DAY, TITLE),), pages=(), full=False, rows=False, keys=False, print_links=False, capture_contexts=(), capture_rows=(), details=False, observation_exclusions=None, prior_witnesses=(), base_map=(), historical_keys=(), jackets=None, canonicals=()):
    """Witness rows per name, from the maintained package-link and appearance SQL; with keys, the
    published rows and witness_key_map."""
    import json
    import pyarrow as pa
    import pyarrow.parquet as pq
    from viewer_publication.release_gate import BASE_WITNESS_KEY_MAP, PRIOR_WITNESSES
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    ms_rows = [r for r in json.loads((ROOT / 'model/registries/meeting-sources.json').read_text()) if r['kind'] == 'appearance']
    tmp_path.mkdir(parents=True, exist_ok=True)
    pw_path = tmp_path / 'prior-witnesses.parquet'
    pw_rows = [{
        **{f.name: None for f in PRIOR_WITNESSES},
        **{k: v for k, v in r.items() if k in PRIOR_WITNESSES.names},
        'record_sha': bytes.fromhex(r['record_sha_hex']) if r.get('record_sha') is None and r.get('record_sha_hex') else r.get('record_sha'),
        'listing_status': r.get('listing_status', 'listed'),
    } for r in prior_witnesses]
    pq.write_table(pa.Table.from_pylist(pw_rows, schema=PRIOR_WITNESSES), pw_path)
    bm_path = tmp_path / 'base-witness-key-map.parquet'
    pq.write_table(pa.Table.from_pylist(list(base_map), schema=BASE_WITNESS_KEY_MAP), bm_path)
    if jackets is None:
        transcript_inputs = [
            json_input(tmp_path, 'meeting_transcript_links', [dict(package_id=p, event_id=e) for p, e in links],
                       package_id='Utf8', event_id='Int64')]
        transcript_steps = []
    else:
        # In this mode links enter as document metadata proposals, not resolved transcript links.
        transcript_inputs = [
            json_input(tmp_path, 'document_packages', [dict(package_id=p, component=p) for p in prints],
                       package_id='Utf8', component='Utf8'),
            json_input(tmp_path, 'document_metadata', [dict(component=p, meeting_keys=[str(e)]) for p, e in links],
                       component='Utf8', meeting_keys=list_of('Utf8'))]
        transcript_steps = [
            dict(name='source_annotations', sql="SELECT cast(NULL AS VARCHAR) AS package_id WHERE false", materialize=True),
            *[dict(name=n.replace('-', '_'), sql=sql(n), materialize=True)
              for n in ('meeting-mods-links', 'meeting-transcript-links')]]
    inputs = [
        dict(name='prior_witnesses', kind='parquet', path=str(pw_path)),
        dict(name='base_witness_key_map', kind='parquet', path=str(bm_path)),
        json_input(tmp_path, 'historical_witness_keys', list(historical_keys), **REGISTRIES['historical_witness_keys']),
        json_input(tmp_path, 'document_witness_attributions', json.loads((ROOT / 'model/registries/document-witness-attributions.json').read_text()), **REGISTRIES['document_witness_attributions']),
        json_input(tmp_path, 'postponed_hearing_pages', json.loads((ROOT / 'model/registries/postponed-hearing-pages.json').read_text()), **REGISTRIES['postponed_hearing_pages']),
        json_input(tmp_path, 'witness_affiliation_corrections', [], **REGISTRIES['witness_affiliation_corrections']),
        json_input(tmp_path, 'banking_source_statements', [], **REGISTRIES['banking_source_statements']),
        json_input(tmp_path, 'appearance_observation_exclusions',
                   json.loads((ROOT / 'model/registries/appearance-observation-exclusions.json').read_text()) if observation_exclusions is None else observation_exclusions,
                   **REGISTRIES['appearance_observation_exclusions']),
        json_input(tmp_path, 'capture_inputs', list(capture_rows), mode='Utf8',complete='Boolean',outcome='Utf8',
                   http_status='Int32',sha_hex='Utf8',family='Utf8',url='Utf8',requested_url='Utf8',context_url='Utf8',
                   member_path='Utf8',sniffed_format='Utf8',media_type='Utf8',retrieved_at='Utf8',original_path='Utf8',
                   receipt_key='Utf8',receipt_line='Int64',capture_index='Int64',run_id='Utf8',fidelity='Utf8',expansion='Utf8'),
        json_input(tmp_path, 'appearance_records_input', records, record_sha_hex='Utf8', parser_version='Utf8', status='Utf8',
                   error_type='Utf8', source='Utf8', event_id='Int64', package_id='Utf8', declared_base='Utf8',
                   collection_state='Utf8', context_url='Utf8', appearances=list_of(struct(**APPEARANCE)), created='Utf8'),
        *transcript_inputs,
        json_input(tmp_path, 'package_mods_facts', [dict(package_id=p, **f) for p, f in prints.items()],
                   package_id='Utf8', named_meetings=list_of('Int64'), held_dates=list_of('Utf8'), title='Utf8'),
        json_input(tmp_path, 'meetings_input', [dict(event_id=m[0], meeting_date=m[1], title=m[2],
                                                     not_held=(m[3] if len(m) > 3 else False),
                                                     chamber=(m[4] if len(m) > 4 else 'house'),
                                                     committee_key=(m[5] if len(m) > 5 else 'hsif00'),
                                                     congress=(m[6] if len(m) > 6 else 118),
                                                     transcript_jackets=(jackets or {}).get(m[0], []))
                                                for m in meetings],
                   event_id='Int64', meeting_date='Utf8', title='Utf8', not_held='Boolean', chamber='Utf8',
                   committee_key='Utf8', congress='Int32', transcript_jackets=list_of('Int64')),
        json_input(tmp_path, 'meeting_sources', ms_rows, id='Utf8', kind='Utf8', source='Utf8', priority='Int32'),
        json_input(tmp_path, 'witness_precedence_decisions', [], event_id='Int64',
                   witness_key='Utf8', canonical_witness_key='Utf8', record_sha='Utf8',
                   canonical_record_sha='Utf8', evidence='Utf8'),
        json_input(tmp_path, 'appearance_url_keys',
                   [dict(url=r['context_url'], url_key=r['context_url'], error=None) for r in records if r.get('context_url')],
                   url='Utf8', url_key='Utf8', error='Utf8'),
        json_input(tmp_path, 'selected_meeting_records', [], record_sha_hex='Utf8', status='Utf8', meetings=list_of(struct(updated='Utf8'))),
        json_input(tmp_path, 'page_inputs', list(pages), body_hex='Utf8', status='Utf8', title='Utf8', heading='Utf8', text_head='Utf8', content_date='Utf8'),
        json_input(tmp_path, 'senate_page_canonicals_input',
                   [{'base_href': None, **c} for c in canonicals],
                   record_sha_hex='Utf8', canonical_url='Utf8', base_href='Utf8'),
    ]
    from viewer_publication.archive_model import senate_page_prelim_links_sql
    senate_links_path = ROOT / 'model/sql/senate-page-meeting-links.sql'
    senate_step = [dict(name='senate_page_meeting_links', sql=senate_links_path.read_text(), materialize=True)] if senate_links_path.exists() else []
    steps = [dict(name='selected_appearance_records', sql='SELECT * FROM appearance_records_input', materialize=True),
             dict(name='page_facts', sql="SELECT arrow_cast(decode(body_hex,'hex'),'FixedSizeBinary(32)') AS body_sha,status,title,heading,text_head,cast(content_date AS DATE) AS content_date FROM page_inputs", materialize=True),
             dict(name='spicy_committees', sql="SELECT 'ssbk00' AS system_code,cast(NULL AS VARCHAR) AS parent_system_code,'https://www.banking.senate.gov/' AS website_url", materialize=True),
             dict(name='spicy_members', sql="SELECT cast(NULL AS VARCHAR) AS bioguide_id,cast(NULL AS VARCHAR) AS name_first,cast(NULL AS VARCHAR) AS name_nickname,cast(NULL AS VARCHAR) AS name_middle,cast(NULL AS VARCHAR) AS name_official_full WHERE false", materialize=True),
             dict(name='meetings_resolved', sql="""SELECT event_id,chamber,cast(meeting_date AS DATE) AS meeting_date,title,not_held,committee_key,
                 congress,transcript_jackets,
                 make_array(named_struct('system_code',committee_key,'role','primary')) AS committees FROM meetings_input""", materialize=True),
             dict(name='person_nicknames', sql=sql('person-nicknames'), materialize=True),
             dict(name='appearance_people', sql=sql('appearance-people'), materialize=True),
             dict(name='person_same_family', sql=sql('person-same-family'), materialize=True),
             dict(name='person_given_tokens', sql=sql('person-given-tokens'), materialize=True),
             dict(name='person_given_matches', sql=sql('person-given-matches'), materialize=True),
             dict(name='captures', sql=CAPTURES + ''.join(
                 f" UNION ALL SELECT 'fetch' AS mode,cast(NULL AS BOOLEAN) AS complete,'failed' AS outcome,cast(NULL AS INT) AS http_status,"
                 f"arrow_cast(decode('{sha}','hex'),'FixedSizeBinary(32)') AS sha256,'house/witness-xml' AS family,cast(NULL AS VARCHAR) AS url,"
                 f"cast(NULL AS VARCHAR) AS requested_url,cast(NULL AS VARCHAR) AS context_url,cast(NULL AS VARCHAR) AS member_path,"
                 f"cast(NULL AS VARCHAR) AS sniffed_format,cast(NULL AS VARCHAR) AS media_type,cast(NULL AS VARCHAR) AS retrieved_at,"
                 f"'{path}' AS original_path,cast(NULL AS VARCHAR) AS receipt_key,cast(NULL AS BIGINT) AS receipt_line,"
                 f"cast(NULL AS BIGINT) AS capture_index,cast(NULL AS VARCHAR) AS run_id,cast(NULL AS VARCHAR) AS fidelity,"
                 f"cast(NULL AS VARCHAR) AS expansion" for sha, path in paths) + ''.join(
                 f" UNION ALL SELECT 'fetch' AS mode,true AS complete,'stored' AS outcome,cast(200 AS INT) AS http_status,"
                 f"{sha} AS sha256,'govinfo/mods' AS family,{text(url)} AS url,{text(url)} AS requested_url,"
                 f"cast(NULL AS VARCHAR) AS context_url,{text(member_path)} AS member_path,'xml' AS sniffed_format,"
                 f"'application/xml' AS media_type,'2026-10-31' AS retrieved_at,cast(NULL AS VARCHAR) AS original_path,"
                 "cast(NULL AS VARCHAR) AS receipt_key,cast(NULL AS BIGINT) AS receipt_line,"
                 "cast(NULL AS BIGINT) AS capture_index,cast(NULL AS VARCHAR) AS run_id,cast(NULL AS VARCHAR) AS fidelity,"
                 "cast(NULL AS VARCHAR) AS expansion"
                 for sha, url, member_path in capture_contexts) + " UNION ALL SELECT mode,complete,outcome,http_status,"
                 "arrow_cast(decode(sha_hex,'hex'),'FixedSizeBinary(32)'),family,url,requested_url,context_url,member_path,"
                 "sniffed_format,media_type,retrieved_at,original_path,receipt_key,receipt_line,capture_index,run_id,fidelity,expansion FROM capture_inputs", materialize=True),
             dict(name='capture_evidence', sql='SELECT * FROM captures', materialize=True),
             dict(name='good_archive_containers', sql=sql('good-archive-containers'), materialize=True),
             dict(name='senate_page_records', sql=sql('senate-page-records'), materialize=True),
             dict(name='senate_page_canonicals', sql='SELECT record_sha_hex,canonical_url,base_href FROM senate_page_canonicals_input', materialize=True),
             dict(name='senate_page_pages', sql=sql('senate-page-pages'), materialize=True),
             senate_page_components_step(),
             dict(name='senate_page_candidates', sql=sql('senate-page-candidates'), materialize=True),
             dict(name='senate_page_prelim_links', sql=senate_page_prelim_links_sql(), materialize=True),
             dict(name='print_meeting_agreement', sql=sql('print-meeting-agreement'), materialize=True),
             *transcript_steps,
             dict(name='package_meeting_links', sql=sql('package-meeting-links'), materialize=True),
             *senate_step,
             dict(name='appearance_capture_contexts', sql=sql('appearance-capture-contexts'), materialize=True),
             dict(name='appearance_observations', sql=sql('appearance-observations'), materialize=True),
             dict(name='appearance_ranked_sources', sql=sql('appearance-ranked-sources'), materialize=True),
             dict(name='congress_gov_witness_history', sql=sql('congress-gov-witness-history'), materialize=True),
             dict(name='congress_gov_witness_items', sql=sql('congress-gov-witness-items'), materialize=True),
             dict(name='congress_gov_retained_witnesses', sql=sql('congress-gov-retained-witnesses'), materialize=True),
             dict(name='appearance_occurrences', sql=sql('appearance-occurrences'), materialize=True),
             dict(name='witness_locator_carry', sql=sql('witness-locator-carry'), materialize=True),
             dict(name='appearance_records_resolved', sql=sql('appearance-records-resolved'), materialize=True),
             dict(name='witness_precedence', sql=sql('witness-precedence'), materialize=True)]
    if keys:
        steps.append(dict(name='witness_key_map_fresh', sql=sql('witness-key-map-fresh'), materialize=True))
        steps.append(dict(name='witness_key_map', sql=sql('witness-key-map'), materialize=True))
        return run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[], queries=[
            dict(name='witnesses', sql='SELECT witness_key,name,occasion,source,package_id,position,organization,on_behalf_of,location,panel,panel_order,display_order,bioguide_id,source_locator,record_sha_hex,listing_status FROM appearance_records_resolved ORDER BY witness_key'),
            dict(name='map', sql='SELECT * FROM witness_key_map ORDER BY old_key')])
    queries = [dict(name='rows', sql='''SELECT r.name,r.occasion,r.event_id,r.witness_type,r.source,r.source_locator,s.name AS superseded_by FROM appearance_records_resolved r
            LEFT JOIN witness_precedence p ON p.witness_key=r.witness_key
            LEFT JOIN appearance_records_resolved s ON s.witness_key=p.superseded_by ORDER BY r.name''')]
    if details:
        queries += [dict(name='resolved', sql='SELECT * FROM appearance_records_resolved ORDER BY ordinal'),
                    dict(name='observations', sql='SELECT * FROM appearance_observations ORDER BY record_sha_hex'),
                    dict(name='capture_contexts', sql='SELECT * FROM appearance_capture_contexts ORDER BY receipt_key,receipt_line,capture_index'),
                    dict(name='senate_links', sql='SELECT * FROM senate_page_meeting_links ORDER BY record_sha_hex')]
    if print_links:
        queries.append(dict(name='print_links', sql='SELECT package_id,event_id FROM package_meeting_links ORDER BY package_id,event_id'))
    if jackets is not None and details:
        queries.append(dict(name='transcript_links', sql='SELECT package_id,event_id FROM meeting_transcript_links ORDER BY package_id,event_id'))
        queries.append(dict(name='agreements', sql='SELECT package_id,event_id,basis FROM print_meeting_agreement ORDER BY package_id,event_id'))
    result = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[], queries=queries)
    if details:
        return result
    found = result['rows']
    if print_links:
        return found, result['print_links']
    if rows:
        return found
    if full:
        return {r['name']: (r['occasion'], r['superseded_by']) for r in found}
    return {r['name']: (r['occasion'], r['event_id']) for r in found}


def two(tmp_path, prints, links=(('CHRG-a', 9001), ('CHRG-b', 9001)), **kw):
    return resolve(tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a'), record('b', 'mods', [witness('B')], package_id='CHRG-b')],
                   list(links), prints, **kw)


def test_of_two_same_day_prints_only_the_one_whose_title_agrees_attaches(tmp_path):
    got = two(tmp_path, {'CHRG-a': facts(), 'CHRG-b': facts(title='Nuclear waste storage and the Yucca Mountain license')})
    assert got == {'A': ('meeting:9001', 9001), 'B': ('package:CHRG-b', None)}


def test_a_one_to_one_link_to_another_hearings_print_stays_a_package(tmp_path):
    # ct-dx22: a jacket link alone is not evidence; the print's title is another hearing's.
    got = resolve(tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a')], [('CHRG-a', 9001)],
                  {'CHRG-a': facts(title='Nuclear waste storage and the Yucca Mountain license')})
    assert got == {'A': ('package:CHRG-a', None)}


def test_letters_left_from_abbreviations_do_not_make_titles_agree(tmp_path):
    # 106328 "U.S. Cyber Diplomacy" and the same-day print "Assessing the U.S.-Qatar Relationship".
    got = resolve(tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a')], [('CHRG-a', 9001)],
                  {'CHRG-a': facts(title='ASSESSING THE U.S.-QATAR RELATIONSHIP')}, meetings=((9001, DAY, 'U.S. Cyber Diplomacy'),))
    assert got == {'A': ('package:CHRG-a', None)}


def test_house_print_accepts_recorded_initial_and_rank_only_for_agreeing_rosters(tmp_path):
    package = 'CHRG-118hhrg00001'
    records = [
        record('print', 'mods', [witness('J. Russell George'), witness('Master Chief Heath B. Jones')], package_id=package),
        record('right', 'congress_gov', [witness('J. George'), witness('Master Chief Heath Jones')], event_id=9001),
        record('wrong_title', 'congress_gov', [witness('J. George'), witness('Master Chief Heath Jones')], event_id=9002),
        record('wrong_roster', 'congress_gov', [witness('J. Sandra George'), witness('Master Chief Heath Jones')], event_id=9003),
        record('wrong_date', 'congress_gov', [witness('J. George'), witness('Master Chief Heath Jones')], event_id=9004),
    ]
    result = resolve(
        tmp_path, records, [(package, event) for event in (9001, 9002, 9003, 9004)], {package: facts()},
        meetings=((9001, DAY, TITLE), (9002, DAY, 'Nuclear waste storage and licensing'),
                  (9003, DAY, TITLE), (9004, '2021-04-29', TITLE)),
        jackets={}, details=True, print_links=True,
    )
    assert result['agreements'] == [dict(package_id=package, event_id=9001, basis='witnesses')]
    assert result['print_links'] == [dict(package_id=package, event_id=9001)]
    assert result['transcript_links'] == [dict(package_id=package, event_id=9001)]


def test_house_print_prefers_primary_roster_agreement_to_a_duplicate_with_initials(tmp_path):
    package = 'CHRG-118hhrg00002'
    records = [
        record('print', 'mods', [witness('J. David Cox Sr.'), witness('Nina E. Brooks')], package_id=package),
        record('duplicate', 'congress_gov', [witness('J. Cox'), witness('Nina Brooks')], event_id=9001),
        record('right', 'congress_gov', [witness('J. David Cox'), witness('Nina Brooks')], event_id=9002),
    ]
    result = resolve(
        tmp_path, records, [(package, 9001), (package, 9002)], {package: facts(named=[9001])},
        meetings=((9001, DAY, TITLE), (9002, DAY, TITLE)), jackets={}, details=True, print_links=True,
    )
    assert result['agreements'] == [dict(package_id=package, event_id=9002, basis='witnesses')]
    assert result['print_links'] == [dict(package_id=package, event_id=9002)]
    assert result['transcript_links'] == [dict(package_id=package, event_id=9002)]


def test_house_print_keeps_reviewed_committee_transcript_occurrence(tmp_path):
    package = 'CHRG-115hhrg29369'
    day = '2017-02-16'
    title = 'The Use of Official Time for Union Activities at the Department of Veterans Affairs'
    panel = ['J. David Cox Sr.', 'Cindy Brown Barnes', 'Kimberly Perkins McLeod', 'Trey Kovacs']
    abbreviated = ['J. Cox, Sr.', 'Cindy Barnes', 'Kimberly McLeod', 'Trey Kovacs']
    records = [
        record('print', 'mods', [witness(name) for name in panel], package_id=package),
        record('clerk_pdf', 'congress_gov', [witness(name) for name in abbreviated], event_id=105539),
        record('same_sitting', 'congress_gov', [witness(name) for name in panel], event_id=105583),
        record('unreviewed', 'congress_gov', [witness(name) for name in abbreviated], event_id=105584),
    ]
    result = resolve(
        tmp_path, records, [(package, 105583), (package, 105584)],
        {package: facts(named=[105539, 105584], held=[day], title=title)},
        meetings=((105539, day, title), (105583, day, title), (105584, day, title)),
        jackets={}, details=True, print_links=True,
    )
    assert result['print_links'] == [dict(package_id=package, event_id=105539),
                                     dict(package_id=package, event_id=105583)]


def test_an_eventid_on_a_print_held_another_day_is_not_accepted(tmp_path):
    # 330128: GPO put the meeting's eventId on another day's print.
    got = resolve(tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a')], [('CHRG-a', 9001)],
                  {'CHRG-a': facts(named=[9001], held=['2021-05-05'])})
    assert got == {'A': ('package:CHRG-a', None)}


def test_a_print_and_its_errata_both_keep_their_witnesses(tmp_path):
    # CHRG-117shrg45636 and its errata CHRG-117shrg49900 both state <eventId>321961</eventId>.
    got = two(tmp_path, {'CHRG-a': facts(named=[9001]), 'CHRG-b': facts(named=[9001], title='[ERRATA] ' + TITLE)})
    assert len(got) == 2 and set(got.values()) == {('meeting:9001', 9001)}


def test_a_print_naming_two_meetings_attaches_only_where_it_was_held(tmp_path):
    # A multi-meeting eventId list is accepted per meeting, by that meeting's own date and title.
    got = resolve(tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a')], [('CHRG-a', 9001), ('CHRG-a', 9002)],
                  {'CHRG-a': facts(named=[9001, 9002])}, meetings=((9001, DAY, TITLE), (9002, '2021-06-10', TITLE)))
    assert got == {'A': ('meeting:9001', 9001)}


@pytest.mark.parametrize('jacket_events', [(100098,), (100098, 100099)])
def test_two_day_print_links_do_not_assign_individual_witness_dates(tmp_path, jacket_events):
    # Printed contents III of CHRG-112hhrg72238 puts Pistole on June 2 and
    # Farmer and Reese on July 12. Its flat MODS list gives no individual dates.
    package = 'CHRG-112hhrg72238'
    days = ('2011-06-02', '2011-07-12')
    pistole = 'John S. Pistole'
    names = [pistole, 'Thomas L. Farmer', 'Raymond J. Reese']
    records = [
        record('two-day-print', 'mods', [witness(name) for name in names], package_id=package),
        record('june-list', 'congress_gov', [witness(pistole)], event_id=100098),
    ]
    rows, links = resolve(
        tmp_path, records, [(package, event) for event in jacket_events],
        {package: facts(held=days)},
        meetings=((100098, days[0], TITLE), (100099, days[1], TITLE)),
        print_links=True,
    )
    assert [(r['package_id'], r['event_id']) for r in links] == [(package, event) for event in jacket_events]
    assert sorted((r['name'], r['occasion'], r['event_id'], r['source_locator']) for r in rows) == sorted([
        *((name, f'package:{package}', None, f'w:{name}') for name in names),
        (pistole, 'meeting:100098', 100098, f'w:{pistole}'),
    ])


PANEL = ['Jane Doe', 'John Roe', 'Mary Major']
OWN_LIST = record('cg', 'congress_gov', [witness(n) for n in PANEL], event_id=9001)


def test_witnesses_decide_before_titles(tmp_path):
    # A boilerplate title fits the meeting, but print B's people are another hearing's; print A's generic
    # title ("PENDING LEGISLATION") does not, but its people are the meeting's own.
    got = resolve(tmp_path, [OWN_LIST, record('a', 'mods', [witness(n) for n in PANEL], package_id='CHRG-a'),
                             record('b', 'mods', [witness('Carl Other'), witness('Dana Else')], package_id='CHRG-b')],
                  [('CHRG-a', 9001), ('CHRG-b', 9001)], {'CHRG-a': facts(title='PENDING LEGISLATION'), 'CHRG-b': facts()}, full=True)
    assert got['Carl Other'] == ('package:CHRG-b', None) and got['Jane Doe'][0] == 'meeting:9001'


def test_ranks_and_surname_particles_do_not_hide_the_same_people(tmp_path):
    # 114750 lists "The Honorable Carlos Del Toro", "Admiral Michael Gilday"; its print lists "Del Toro", "Michael M. Gilday".
    own = record('cg', 'congress_gov', [witness('The Honorable Carlos Del Toro'), witness('Admiral Michael Gilday'), witness('General David Berger')], event_id=9001)
    got = resolve(tmp_path, [own, record('a', 'mods', [witness('Del Toro'), witness('Michael M. Gilday'), witness('David H. Berger')], package_id='CHRG-a')],
                  [('CHRG-a', 9001)], {'CHRG-a': facts(title='Missile defense budget request')}, full=True)
    assert got['Del Toro'] == ('meeting:9001', 'The Honorable Carlos Del Toro')


PRECEDENCE = [
    # red-f3 constructed cases: never hide a different person.
    ('nickname_one_way', ['Robert Smith', 'Mary Major', 'Carl Other'], {'Barbara Smith': None, 'Bob Smith': 'Robert Smith'}),
    ('same_initial', ['John Smith', 'Mary Major', 'Carl Other'], {'Joan Smith': None, 'John Smith': 'John Smith'}),
    ('credentials', ['Dr. Henry Walke, M.D., M.P.H.', 'Dr. Hilary Marston, M.D., M.P.H.', 'Carl Other'],
     {'Henry Walke, M.D., M.P.H.': 'Dr. Henry Walke, M.D., M.P.H.', 'Hilary Marston': 'Dr. Hilary Marston, M.D., M.P.H.'}),
    ('district', ['The Honorable Michael Cloud (TX-27)', 'Mary Major', 'Carl Other'],
     {'Michael McCaul (TX-10)': None, 'Michael Cloud': 'The Honorable Michael Cloud (TX-27)'}),
    ('van_given', ['Karl D. Jackson, Ph.D.', 'Mary Major', 'Carl Other'], {'Van Jackson': None, 'Karl D. Jackson': 'Karl D. Jackson, Ph.D.'}),
    # Real near-collisions: 106046 (Chris and Connie Stewart), 114121 (bill numbers in parentheses).
    ('stewarts', ['The Honorable Chris Stewart', 'Ms. Connie Stewart', 'Mr. Victor Iverson'],
     {'The Honorable Chris Stewart': 'The Honorable Chris Stewart', 'Ms. Connie Stewart': 'Ms. Connie Stewart'}),
    ('bills_in_parens', ['The Honorable Al Green (HR 4454)', 'The Honorable Eleanor Holmes Norton (HR 3531 and HR 4009)', 'Mr. Albert Hernandez (HR 4380)'],
     {'Al Green': 'The Honorable Al Green (HR 4454)', 'Eleanor Norton': 'The Honorable Eleanor Holmes Norton (HR 3531 and HR 4009)',
      'Albert Hernandez': 'Mr. Albert Hernandez (HR 4380)'}),
]


@pytest.mark.parametrize('case,top,expected', PRECEDENCE, ids=[c[0] for c in PRECEDENCE])
def test_precedence_matches_only_the_same_person(tmp_path, case, top, expected):
    # The print also carries the rest of the meeting's list, so it stands for the meeting.
    own = record('cg', 'congress_gov', [witness(n) for n in top + ['Pat Panel', 'Quinn Panel']], event_id=9001)
    printed = record('a', 'mods', [witness(n) for n in [*expected, 'Pat Panel', 'Quinn Panel']], package_id='CHRG-a')
    got = resolve(tmp_path, [own, printed], [('CHRG-a', 9001)], {'CHRG-a': facts()}, rows=True)
    assert {r['name']: r['superseded_by'] for r in got if r['source'] == 'mods' and r['name'] in expected} == expected


def test_a_witness_listed_twice_in_one_print_is_shown_once(tmp_path):
    # D4 gate: a print lists a witness and then their answers to submitted questions ("Answers to submitted
    # questions \\1\\ Lynn Goldman, ..."). The later line of the same person in the same record is superseded by the
    # first, on a package occasion as on a meeting; two distinct letters with one heading stay two.
    printed = record('a', 'mods', [dict(witness('Lynn Goldman'), source_locator='mods:witness[1]'),
                                   dict(witness('Lynn Goldman'), source_locator='mods:witness[2]'),
                                   dict(witness('Letter dated October 7', kind='statement_for_record'), source_locator='mods:witness[3]'),
                                   dict(witness('Letter dated October 7', kind='statement_for_record'), source_locator='mods:witness[4]')],
                     package_id='CHRG-a')
    got = resolve(tmp_path, [printed], [], {}, rows=True)
    assert sorted((r['source_locator'], r['superseded_by'] is not None) for r in got) == [
        ('mods:witness[1]', False), ('mods:witness[2]', True), ('mods:witness[3]', False), ('mods:witness[4]', False)]


def test_one_list_distinguishes_close_names_and_collapses_a_normalized_repeat(tmp_path):
    entries = [dict(witness(name), source_locator=f'house_xml:witness[{ordinal}]')
               for ordinal, name in enumerate(('Jane Miller', 'Janet Miller', 'JANE MILLER'), 1)]
    house = record('close-names', 'house_xml', entries, event_id=9001)
    got = resolve(tmp_path, [house], [], {}, rows=True)
    assert {r['source_locator']: r['superseded_by'] for r in got} == {
        'house_xml:witness[1]': None, 'house_xml:witness[2]': None, 'house_xml:witness[3]': 'Jane Miller',
    }


def test_one_house_list_keeps_distinct_roles_panels_and_documents(tmp_path):
    # Event 100520 lists W. Ron Allen in two roles with separate biographies and statements.
    base = 'http://docs.house.gov/meetings/AP/AP06/20130424/100520/HHRG-113-AP06-'
    first_links = [base + kind + '-AllenW32499-20130424.pdf' for kind in ('Bio', 'Wstate')]
    second_links = [base + kind + '-AllenW32500-20130424.pdf' for kind in ('Bio', 'Wstate')]
    first = dict(witness('W. Ron Allen', first_links), position='Tribal Council Chairman and CEO',
                 organization="Jamestown S'Klallam Tribe", panel_order=1)
    second = dict(first, position='United States Commissioner', organization='Pacific Salmon Commissioner',
                  document_links=second_links)
    entries = [first, second, dict(first, document_links=second_links), dict(first, panel_order=2),
               dict(first, document_links=first_links[::-1])]
    house = record('100520', 'house_xml', [
        dict(entry, source_locator=f'house_xml:witness[{ordinal}]', display_order=ordinal)
        for ordinal, entry in enumerate(entries, 1)
    ], event_id=100520)
    got = resolve(tmp_path, [house], [], {}, rows=True)
    assert [(r['source_locator'], r['superseded_by']) for r in sorted(got, key=lambda r: r['source_locator'])] == [
        ('house_xml:witness[1]', None), ('house_xml:witness[2]', None), ('house_xml:witness[3]', None),
        ('house_xml:witness[4]', None), ('house_xml:witness[5]', 'W. Ron Allen'),
    ]


@pytest.mark.parametrize("reviewed", [True, False])
def test_postponed_roster_keeps_named_row_and_checks_original_body(tmp_path, reviewed):
    import json
    notice = json.loads((ROOT / 'model/registries/postponed-hearing-pages.json').read_text())[0]
    listing = record('later-hearing', 'senate_page', [witness('Lisa Fairfax')], context_url=notice['page_url'])
    if reviewed:
        listing['record_sha_hex'] = notice['record_sha']
    found = resolve(tmp_path, [listing], [], {}, rows=True)
    assert [(r['name'], r['witness_type']) for r in found] == [
        ('Lisa Fairfax', 'postponed_listing' if reviewed else None)]


def test_directory_cards_with_distinct_hearing_references_remain_canonical(tmp_path):
    base = 'https://www.banking.senate.gov/hearings/'
    references = [[base + 'coronavirus-crisis'], [base + 'mortgage-finance'], [base + 'mortgage-finance']]
    cards = [
        dict(witness('Douglas Holtz-Eakin', links=links, kind='directory_evidence'),
             position='President', organization='American Action Forum',
             source_locator=f'senate_page:directory[collapse{i}]', display_order=i)
        for i, links in enumerate(references, 1)
    ]
    directory = record('banking-directory', 'senate_page', cards, context_url=base + 'witness-list')
    found = resolve(tmp_path, [directory], [], {}, rows=True)
    assert [(row['source_locator'], row['superseded_by']) for row in sorted(found, key=lambda r: r['source_locator'])] == [
        ('senate_page:directory[collapse1]', None),
        ('senate_page:directory[collapse2]', None),
        ('senate_page:directory[collapse3]', 'Douglas Holtz-Eakin'),
    ]


# Witness key map (ct-kb4w): a re-fetched body gives every witness at its occasion a new key; the map
# carries each key the earlier body published to the current witness, or states it ambiguous or unresolved.
def listed(entries):
    return [{**witness(name), 'source_locator': f'congress_gov:witness[{i}]', **attrs} for i, (name, attrs) in enumerate(entries, 1)]


REFETCHED_BEFORE = listed([
    ('Jane Doe', dict(position='Professor')),
    ('John Roe', dict(organization='ACME')),
    ('Mr. Jennifer Manner', dict(position='Chief Executive')),
    ('Sam Lee', dict(position='Professor, MIT')),
    ('John Smith', dict(position='Director')),
    ('Pat Smith', {}),
    ('Lynn Goldman', dict(position='Dean')),
    ('Lynn Goldman', dict(position='Dean')),
    ('Lynn Goldman', dict(position='Dean')),
    ('Carl Other', dict(organization='Other Co')),
])
REFETCHED_AFTER = listed([
    ('John Roe', dict(organization='ACME')),
    ('Jane Doe', dict(position='Professor')),
    ('Ms. Jennifer Manner', dict(position='Chief Executive')),
    ('Sam Lee', dict(position='Mayor of Springfield')),
    ('Joan Smith', dict(position='Director')),
    ('Lynn Goldman', dict(position='Dean')),
    ('Lynn Goldman', dict(position='Dean')),
    ('Pat Smith', {}),
])


@pytest.mark.parametrize('source', ['mods', 'congress_gov'])
def test_identical_refetched_rosters_keep_prior_keys_after_a_parser_correction(tmp_path, source):
    # The retained and refreshed editions parse alike today. The last publication had
    # a different split of the same source line, so normalized content cannot carry it.
    newer, older = sorted(['fresh', 'original'], key=lambda t: hashlib.sha256(t.encode()).hexdigest())
    package = 'CHRG-118shrg12345' if source == 'mods' else None
    scope = dict(package_id=package, event_id=None if package else 9001)
    people = [dict(witness('Alex Lee'), source_locator='entry:1', position='to be Director'),
              dict(witness('Blair Fox'), source_locator='entry:2')]
    before = record(older, source, people, **scope)
    prior = dict(source=source, package_id=package, witness_key='1234567890abcdef',
                 record_sha_hex=before['record_sha_hex'], name='Alex Lee to be Director',
                 source_locator='entry:1', occasion='package:' + package if package else 'meeting:9001')
    for label, rows in [('unchanged', people), ('changed', [people[0], dict(people[1], organization='New')])]:
        work = tmp_path / label
        work.mkdir()
        result = resolve(work, [before, record(newer, source, rows, **scope)], [], {},
                         keys=True, prior_witnesses=[prior])
        row, = [w for w in result['witnesses'] if w['source_locator'] == 'entry:1']
        assert row['record_sha_hex'] != before['record_sha_hex']
        assert (row['witness_key'] == prior['witness_key']) == (label == 'unchanged')


@pytest.fixture(scope='module')
def refetched(tmp_path_factory):
    """Carried keys, retained no_longer_listed rows, and witness_key_map rows across a Congress.gov re-fetch."""
    # With no update date or capture time, the lower record SHA is the current body.
    newer, older = sorted(['body-1', 'body-2'], key=lambda tag: hashlib.sha256(tag.encode()).hexdigest())
    before = record(older, 'congress_gov', REFETCHED_BEFORE, event_id=9001)
    base = resolve(tmp_path_factory.mktemp('base'), [before], [], {}, keys=True)['witnesses']
    found = resolve(tmp_path_factory.mktemp('candidate'), [before, record(newer, 'congress_gov', REFETCHED_AFTER, event_id=9001)],
                    [], {}, keys=True, prior_witnesses=base)
    current = {w['witness_key']: (w['name'], w['source_locator'], w['listing_status']) for w in found['witnesses']}
    mapped = {row['old_key']: row for row in found['map']}
    by_old = {}
    for w in base:
        row = mapped.get(w['witness_key'])
        by_old[(w['name'], w['source_locator'])] = dict(
            old_key=w['witness_key'],
            carried=current.get(w['witness_key']),
            map_row=row and dict(
                row,
                successor=current.get(row['witness_key']),
                candidates=sorted((current[k][0], current[k][1]) for k in row['candidate_keys']),
            ),
        )
    return by_old, current, found['map']


def test_a_refetched_body_carries_or_maps_every_earlier_key(refetched):
    by_old, current, rows = refetched
    assert not set(current) & {row['old_key'] for row in rows}
    assert all((v['carried'] is not None) ^ (v['map_row'] is not None) for v in by_old.values())


@pytest.mark.parametrize('old,expected', [
    (('Jane Doe', 'congress_gov:witness[1]'), ('Jane Doe', 'congress_gov:witness[2]', 'listed')),
    (('John Roe', 'congress_gov:witness[2]'), ('John Roe', 'congress_gov:witness[1]', 'listed')),
    (('Pat Smith', 'congress_gov:witness[6]'), ('Pat Smith', 'congress_gov:witness[8]', 'listed')),
    (('Lynn Goldman', 'congress_gov:witness[7]'), ('Lynn Goldman', 'congress_gov:witness[6]', 'listed')),
    (('Lynn Goldman', 'congress_gov:witness[8]'), ('Lynn Goldman', 'congress_gov:witness[7]', 'listed')),
    (('Lynn Goldman', 'congress_gov:witness[9]'), ('Lynn Goldman', 'congress_gov:witness[9]', 'no_longer_listed')),
    (('Carl Other', 'congress_gov:witness[10]'), ('Carl Other', 'congress_gov:witness[10]', 'no_longer_listed')),
    (('Sam Lee', 'congress_gov:witness[4]'), ('Sam Lee', 'congress_gov:witness[4]', 'no_longer_listed')),
    (('John Smith', 'congress_gov:witness[5]'), ('John Smith', 'congress_gov:witness[5]', 'no_longer_listed')),
])
def test_carried_and_retained_congress_gov_witnesses_keep_their_keys(refetched, old, expected):
    entry = refetched[0][old]
    assert entry['carried'] == expected and entry['map_row'] is None


def test_an_edited_honorific_at_the_same_place_maps_via_locator(refetched):
    row = refetched[0][('Mr. Jennifer Manner', 'congress_gov:witness[3]')]['map_row']
    assert (row['status'], row['successor'], row['basis'], row['candidate_keys']) == (
        'unambiguous', ('Ms. Jennifer Manner', 'congress_gov:witness[3]', 'listed'), 'locator', [])


@pytest.mark.parametrize('before_count,after_count', [(3, 2), (2, 1)])
def test_a_repeat_whose_count_changed_on_unretained_source_is_ambiguous(tmp_path, before_count, after_count):
    newer, older = sorted(['body-1', 'body-2'], key=lambda tag: hashlib.sha256(tag.encode()).hexdigest())
    entries = [('Lynn Goldman', dict(position='Dean'))]
    before = record(older, 'house_xml', [
        {**witness(name), 'source_locator': f'house_xml:witness[{i}]', **attrs}
        for i, (name, attrs) in enumerate(entries * before_count, 1)
    ], event_id=9001)
    after = record(newer, 'house_xml', [
        {**witness(name), 'source_locator': f'house_xml:witness[{i}]', **attrs}
        for i, (name, attrs) in enumerate(entries * after_count, 1)
    ], event_id=9001)
    (tmp_path / 'base').mkdir(), (tmp_path / 'cand').mkdir()
    base = resolve(tmp_path / 'base', [before], [], {}, keys=True)['witnesses']
    found = resolve(tmp_path / 'cand', [before, after], [], {}, keys=True, prior_witnesses=base)
    assert len(found['witnesses']) == after_count
    survivors = sorted(w['witness_key'] for w in found['witnesses'])
    assert len(found['map']) == before_count
    expected = ('ambiguous', None, 'content', survivors) if after_count > 1 else ('unresolved', None, None, [])
    for row in found['map']:
        assert (row['status'], row['witness_key'], row['basis'], sorted(row['candidate_keys'])) == expected


def test_a_print_key_from_before_its_meeting_link_carries_directly_to_the_linked_row(tmp_path):
    printed = record('a', 'mods', [witness('A')], package_id='CHRG-a')
    (tmp_path / 'base').mkdir(), (tmp_path / 'candidate').mkdir()
    base = resolve(tmp_path / 'base', [printed], [], {}, keys=True)['witnesses']
    found = resolve(tmp_path / 'candidate', [printed], [('CHRG-a', 9001)], {'CHRG-a': facts()},
                    keys=True, prior_witnesses=base)
    assert [w['occasion'] for w in base] == ['package:CHRG-a'] and [w['occasion'] for w in found['witnesses']] == ['meeting:9001']
    assert found['witnesses'][0]['witness_key'] == base[0]['witness_key']
    assert found['map'] == []


def test_demoted_print_meeting_keys_carry_forward_across_bound_and_free_contexts(tmp_path):
    package = 'CHRG-117hhrg00001'
    printed = record('demoted-print', 'mods', [witness('Jane Doe')], package_id=package,
                     context_url=f'https://www.govinfo.gov/content/pkg/{package}/mods.xml')
    bound = f'https://www.govinfo.gov/metadata/pkg/{package}/mods.xml'
    digest = "arrow_cast(decode('" + printed['record_sha_hex'] + "','hex'),'FixedSizeBinary(32)')"
    results = {}
    for name, held, contexts in [('bound', (DAY,), [(digest, bound, 'mods.xml')]),
                                 ('free', (DAY,), [])]:
        directory = tmp_path / name
        directory.mkdir()
        results[name] = resolve(directory, [printed], [(package, 9001)],
                                {package: facts(held=held)}, capture_contexts=contexts, keys=True)
    # Under witness-appearance-v3, context_key is not hashed and Tier 1 carries the prior key across demotion:
    assert results['bound']['witnesses'][0]['witness_key'] == results['free']['witnesses'][0]['witness_key']
    for context in ('bound', 'free'):
        demoted_dir = tmp_path / f'demoted-{context}'
        demoted_dir.mkdir()
        found = resolve(demoted_dir, [printed], [(package, 9001)],
                        {package: facts(held=(DAY, '2021-06-10'))},
                        capture_contexts=[(digest, bound, 'mods.xml')],
                        keys=True, prior_witnesses=results[context]['witnesses'])
        assert [w['occasion'] for w in found['witnesses']] == [f'package:{package}']
        assert found['witnesses'][0]['witness_key'] == results[context]['witnesses'][0]['witness_key']
        assert found['map'] == []


def test_demoted_repeated_print_occurrences_carry_unique_keys_directly(tmp_path):
    package = 'CHRG-repeat'
    printed = record('demoted-repeats', 'mods', listed([('Lynn Goldman', dict(position='Dean'))] * 2), package_id=package)
    (tmp_path / 'base').mkdir(), (tmp_path / 'demoted').mkdir()
    before = resolve(tmp_path / 'base', [printed], [(package, 9001)], {package: facts(held=(DAY,))}, keys=True)
    after = resolve(tmp_path / 'demoted', [printed], [(package, 9001)], {package: facts(held=(DAY, '2021-06-10'))},
                    keys=True, prior_witnesses=before['witnesses'])
    assert len(after['witnesses']) == 2
    current = {w['source_locator']: w['witness_key'] for w in after['witnesses']}
    for old in before['witnesses']:
        assert current[old['source_locator']] == old['witness_key']
    assert after['map'] == []


def test_demoted_print_with_ambiguous_refetched_repeat_does_not_guess(tmp_path):
    newer, older = sorted(['body-1', 'body-2'], key=lambda tag: hashlib.sha256(tag.encode()).hexdigest())
    package = 'CHRG-ambiguous'
    entries = [('Lynn Goldman', dict(position='Dean'))]
    before = record(older, 'mods', listed(entries * 3), package_id=package)
    after = record(newer, 'mods', listed(entries * 2), package_id=package)
    (tmp_path / 'base').mkdir()
    (tmp_path / 'candidate').mkdir()
    base = resolve(tmp_path / 'base', [before], [(package, 9001)], {package: facts()}, keys=True)
    found = resolve(tmp_path / 'candidate', [before, after], [(package, 9001)],
                    {package: facts(held=(DAY, '2021-06-10'))}, keys=True, prior_witnesses=base['witnesses'])
    old = next(w for w in base['witnesses'] if w['source_locator'] == 'congress_gov:witness[3]')
    row = next(r for r in found['map'] if r['old_key'] == old['witness_key'])
    assert (row['status'], row['witness_key'], row['basis']) == ('ambiguous', None, 'content')
    assert sorted(row['candidate_keys']) == sorted(w['witness_key'] for w in found['witnesses'])


@pytest.mark.parametrize('created,shown', [('2021-04-07T11:07:59.340', True), ('2021-05-01T09:00:00', False)])
def test_an_empty_house_list_made_before_its_hearing_does_not_hide_other_lists(tmp_path, created, shown):
    # 111420: the House list was created 2021-04-07, empty, for a 2021-04-28 hearing.
    house = record('hx', 'house_xml', [], event_id=9001, created=created)
    own = record('cg', 'congress_gov', [witness('Jane Doe')], event_id=9001)
    got = resolve(tmp_path, [house, own], [], {}, rows=True)
    assert bool([r for r in got if r['name'] == 'Jane Doe']) is shown


def test_one_shared_family_name_is_chance_not_agreement(tmp_path):
    own = record('cg', 'congress_gov', [witness('Jane Doe'), witness('John Roe')], event_id=9001)
    got = resolve(tmp_path, [own, record('a', 'mods', [witness('Joan Roe'), witness('Carl Other'), witness('Dana Else')], package_id='CHRG-a')],
                  [('CHRG-a', 9001)], {'CHRG-a': facts()}, full=True)
    assert got['Carl Other'] == ('package:CHRG-a', None)


def test_of_two_agreeing_same_day_meetings_the_better_match_keeps_the_print(tmp_path):
    # 100692 and 100693 share part of a panel; the print is the one whose list matches it fully.
    lists = [OWN_LIST, record('cg2', 'congress_gov', [witness('Jane Doe'), witness('John Roe'), witness('Zed Last'), witness('Yan Next')], event_id=9002)]
    got = resolve(tmp_path, lists + [record('a', 'mods', [witness(n) for n in PANEL], package_id='CHRG-a')],
                  [('CHRG-a', 9001), ('CHRG-a', 9002)], {'CHRG-a': facts()}, meetings=((9001, DAY, TITLE), (9002, DAY, TITLE)), rows=True)
    assert {r['occasion'] for r in got if r['name'] == 'Mary Major'} == {'meeting:9001'}


def test_a_same_day_print_tie_keeps_both_print_links_and_one_package_witness(tmp_path):
    printed = record('tied-print', 'mods', [witness('Jane Witness')], package_id='CHRG-a')
    rows, links = resolve(tmp_path, [printed], [('CHRG-a', 9001), ('CHRG-a', 9002)], {'CHRG-a': facts()},
                          meetings=((9001, DAY, TITLE), (9002, DAY, TITLE)), print_links=True)
    assert [(r['name'], r['occasion'], r['event_id']) for r in rows] == [('Jane Witness', 'package:CHRG-a', None)]
    assert links == [dict(package_id='CHRG-a', event_id=9001), dict(package_id='CHRG-a', event_id=9002)]


def test_a_wrong_eventid_never_vetoes_the_same_witnesses(tmp_path):
    # A GovInfo eventId may name a different event and must never veto an otherwise proven match.
    got = resolve(tmp_path, [OWN_LIST, record('a', 'mods', [witness(n) for n in PANEL], package_id='CHRG-a')],
                  [('CHRG-a', 9001)], {'CHRG-a': facts(named=[9555], title='PENDING LEGISLATION')}, full=True)
    assert {occasion for occasion, _ in got.values()} == {'meeting:9001'}


def test_a_print_yields_a_superseded_duplicate_to_the_meeting_that_sat(tmp_path):
    # 105066 (Postponed) was re-entered as 105084 the same day under a new title.
    got = resolve(tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a')], [('CHRG-a', 9001), ('CHRG-a', 9002)],
                  {'CHRG-a': facts()}, meetings=((9001, DAY, TITLE, True), (9002, DAY, TITLE + ' oversight')))
    assert got == {'A': ('meeting:9002', 9002)}


def test_a_print_stands_for_the_meeting_on_its_second_held_day(tmp_path):
    rows, links = resolve(
        tmp_path, [record('a', 'mods', [witness('A')], package_id='CHRG-a')],
        [('CHRG-a', 9002)], {'CHRG-a': facts(held=['2021-02-23', '2021-02-24'])},
        meetings=((9002, '2021-02-24', TITLE),), print_links=True,
    )
    assert links == [{'package_id': 'CHRG-a', 'event_id': 9002}]
    assert [(r['name'], r['occasion'], r['event_id']) for r in rows] == [('A', 'package:CHRG-a', None)]


@pytest.mark.parametrize(('package', 'event', 'raw_name', 'official_name', 'second_name'), [
    ('CHRG-119hhrg64287', 119212, 'Master Chief Phillip N. Waldron', 'Phillip Waldron', 'Kevin Lunday'),
    ('CHRG-118hhrg56740', 116178, 'Page Ms. Elizabeth Horst', 'Elizabeth Horst', 'Michael Schiffer'),
    ('CHRG-118hhrg57457', 116761, 'Sison Hon. Michele', 'Michele Sison', 'Jonathan Pratt'),
    ('CHRG-118hhrg56821', 117538, 'Änjali Kaur', 'Anjali Kaur', 'Donald Lu'),
    ('CHRG-118hhrg55529', 117238, 'Associate Administrator Kathryn Frost', 'Kathryn Frost', 'Mark Ritter'),
    ('CHRG-119hhrg63811', 118514, 'Gregory Logerfo Acting Coordinator For Counterterrorism', 'Gregory Logerfo', 'Alex Miller'),
    ('CHRG-119hhrg59600', 117880, 'H. Jerome Powell', 'Jerome Powell', 'Alex Miller'),
    ('CHRG-118hhrg55270', 117006, 'J. Thomas Manger', 'Thomas Manger', 'Alex Miller'),
    ('CHRG-119hhrg60782', 118403, 'J. Scott Wiedmann', 'Scott Wiedmann', 'Alex Miller'),
    ('CHRG-118hhrg52180', 115721, 'Kahleen Hogan', 'Kathleen Hogan', 'Alex Miller'),
])
def test_print_roster_ignores_explicit_mods_name_layout(tmp_path, package, event, raw_name, official_name, second_name):
    # Matching two witnesses is still required, even when the wrong sitting shares the title and day.
    wrong = event + 1
    _, links = resolve(
        tmp_path,
        [record('print', 'mods', [witness(raw_name), witness(second_name)], package_id=package),
         record('own', 'congress_gov', [witness(official_name), witness(second_name)], event_id=event),
         record('wrong', 'congress_gov', [witness('Unrelated Person'), witness(second_name)], event_id=wrong)],
        [(package, event), (package, wrong)], {package: facts(named=[wrong])},
        meetings=((event, DAY, TITLE), (wrong, DAY, TITLE)), print_links=True,
    )
    assert links == [dict(package_id=package, event_id=event)]


def test_print_roster_ignores_bare_redaction_when_counting_official_witnesses(tmp_path):
    package = 'CHRG-118hhrg53006'
    _, links = resolve(tmp_path, [
        record('print', 'mods', [witness('Gary Shapley'), witness('Joseph Ziegler')], package_id=package),
        record('official', 'congress_gov', [witness('Gary Shapley'), witness('. X')], event_id=9001),
    ], [(package, 9001)], {package: facts()}, print_links=True)
    assert links == [dict(package_id=package, event_id=9001)]


def test_person_name_keys_and_non_strict_given_edits(tmp_path):
    mods = {
        'Acting Administrator Leslie Monroe': ('leslie', 'monroe'),
        'Deputy Administrator Leslie Hunt': ('leslie', 'hunt'),
        'Assistant Secretary Ada Fields': ('ada', 'fields'),
        'Under Secretary Ada Jones': ('ada', 'jones'),
        'Deputy Secretary Sam Charles': ('sam', 'charles'),
        'Paul Cinquemani Director of Member Services': ('paul', 'cinquemani'),
        'Robert Associate Director of Water Hirsch': ('robert', 'hirsch'),
        'Kevin A. Director of Economic Policy Studies Hassett': ('kevin', 'hassett'),
        'Rosa Director': ('rosa', 'director'),
        'J. Carlos Del Toro': ('carlos', 'del toro'),
        'J. Del Toro': ('j', 'del toro'),
        'J. Powell': ('j', 'powell'),
        '. X': (None, None),
        'Powell': (None, 'powell'),
    }
    cg = {'Deputy Administrator Leslie Monroe': ('deputy', 'monroe')}
    others = ['Kahleen Hogan', 'Kathleen Hogan', 'Kethleen Hogan', 'Kxathleen Hogan', 'Mia Park', 'Mya Park', 'K. Hogan',
              'Alyce Park', 'Alyice Park', 'Ailyce Park']
    inputs = [
        json_input(tmp_path, 'selected_appearance_records',
                   [record(src, src, [witness(n) for n in names]) for src, names in
                    [('mods', mods), ('congress_gov', [*cg, *others])]],
                   record_sha_hex='Utf8', source='Utf8', status='Utf8', event_id='Int64', package_id='Utf8',
                   appearances=list_of(struct(**APPEARANCE))),
    ]
    steps = [dict(name='spicy_members', sql="SELECT cast(NULL AS VARCHAR) AS bioguide_id,cast(NULL AS VARCHAR) AS name_first,cast(NULL AS VARCHAR) AS name_nickname,cast(NULL AS VARCHAR) AS name_middle,cast(NULL AS VARCHAR) AS name_official_full WHERE false", materialize=True)]
    steps += [dict(name=n.replace('-', '_'), sql=sql(n), materialize=True)
              for n in ('person-nicknames', 'appearance-people', 'person-given-tokens', 'person-given-matches')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=steps,
                     outputs=[], queries=[
                         dict(name='keys', sql='SELECT source,ordinal,given,family FROM appearance_people ORDER BY source,ordinal'),
                         dict(name='pairs', sql="SELECT * FROM person_given_matches WHERE left_given IN ('kahleen','kathleen','mia','k','alyce','ailyce')"),
                     ])
    keys = {src: [(r['given'], r['family']) for r in result['keys'] if r['source'] == src][:len(names)]
            for src, names in [('mods', mods), ('congress_gov', cg)]}
    assert keys == {'mods': list(mods.values()), 'congress_gov': list(cg.values())}
    pairs = {(r['left_given'], r['right_given']): (r['strict'], r['full_match'], r['initial_match']) for r in result['pairs']}
    assert pairs['kahleen', 'kathleen'] == pairs['kathleen', 'kahleen'] == (False, True, False)
    assert pairs['kathleen', 'kxathleen'] == (False, True, False)
    assert pairs['kathleen', 'kathleen'] == (True, True, False)
    assert pairs['k', 'kathleen'] == (False, False, True)
    assert ('kahleen', 'kethleen') not in pairs
    assert ('mia', 'mya') not in pairs
    assert ('alyce', 'alyice') in pairs  # Existing shared-prefix agreement is unchanged.
    assert ('ailyce', 'alyce') not in pairs


def test_joint_print_links_preserve_cohosts_but_require_independent_agreement(tmp_path):
    joint, s_print, h_print = 'CHRG-118jhrg101', 'CHRG-118shrg102', 'CHRG-118hhrg103'
    joint_title, s_title, h_title = 'Capitol Police Oversight', 'Veterans Legislative Presentation', 'Keeping Business Taxes Low'
    panel = ['Jane Doe', 'John Roe', 'Mary Major', 'Bob Minor']
    records = [record(p, 'mods', [witness(n) for n in panel], package_id=p) for p in (joint, s_print, h_print)]
    for e, names in [(1, panel), (2, panel), (5, panel[:2] + ['David Wrong', 'Carlos Stranger']),
                     (6, panel), (7, panel), (8, panel)]:
        records.append(record(str(e), 'congress_gov', [witness(n) for n in names], event_id=e))
    meetings = [
        (1, DAY, joint_title), (2, DAY, joint_title), (3, DAY, 'Joint ' + joint_title, False, 'senate'),
        (4, DAY, joint_title, False, 'joint'), (5, DAY, joint_title), (6, DAY, joint_title, True),
        (7, DAY, s_title), (8, DAY, h_title), (9, DAY, s_title, False, 'senate'),
        (10, DAY, 'A joint hearing with the House on ' + h_title, False, 'senate'),
        (11, DAY, 'Full Committee Markup'),
    ]
    prints = {joint: facts(named=[1], title=joint_title), s_print: facts(title=s_title), h_print: facts(title=h_title),
              'CHRG-118hhrg104': facts(title='FULL COMMITTEE MARKUP', named=[11])}
    jackets = {e: [101] for e in (1, 2, 3, 4, 5, 6)} | {7: [102], 8: [103], 9: [102], 11: [104]}
    # An exact document link must use the same chamber guard as jacket and named proposals.
    expected = {(joint, e) for e in (1, 2, 3, 4)} | {(s_print, 7), (s_print, 9), (h_print, 8), (h_print, 10)}
    found = resolve(tmp_path, records, [(h_print, 10)], prints, meetings=meetings,
                    jackets=jackets, print_links=True, details=True)
    assert {(r['package_id'], r['event_id']) for r in found['print_links']} == expected
    assert {r['event_id'] for r in found['transcript_links'] if r['package_id'] == joint} == {1, 2, 3, 4}


def test_jacket_keeps_a_same_chamber_print_named_only_in_a_capture(tmp_path):
    house_print = 'CHRG-118hhrg105'
    joint_print = 'CHRG-118jhrg105'
    captures = [dict(mode='fetch', family='govinfo/hearings', complete=True, outcome='stored',
                     http_status=200, url=f'https://www.govinfo.gov/content/pkg/{p}/pdf/{p}.pdf')
                for p in (house_print, joint_print)]
    found = resolve(tmp_path, [], [], {}, capture_rows=captures, jackets={9001: [105]},
                    print_links=True, details=True)
    expected = [dict(package_id=house_print, event_id=9001)]
    assert found['agreements'] == []
    assert found['transcript_links'] == expected
    assert found['print_links'] == []


def test_bicameral_title_evidence_preserves_both_cohosts(tmp_path):
    cases = [
        ('CHRG-119hhrg60081', 119, 60081, '2025-04-08', 'Prosperity on Main Street: Keeping Taxes Low for Small Businesses',
         (118110, 'Joint Hearing before the House and Senate: Prosperity on Main Street: Keeping Taxes Low for Small Businesses'),
         (336804, 'A joint hearing with the House Committee on Small Business to examine prosperity on Main Street, focusing on keeping taxes low for small businesses.')),
        ('CHRG-118shrg56303', 118, 56303, '2024-03-07', 'Legislative Presentation of Disabled American Veterans',
         (116900, 'Legislative Presentation of Disabled American Veterans before the House and Senate VSO Joint Hearing'),
         (335485, "A joint hearing with the House Committee on Veterans' Affairs to examine the legislative presentation of Disabled American Veterans.")),
        ('CHRG-119shrg60494', 119, 60494, '2025-04-09', 'Financial Aggression: How the Chinese Communist Party Exploits American Retirees and Undermines National Security',
         (118132, 'Joint Hearing with U.S. Senate Special Committee on Aging: Financial Aggression: How the Chinese Communist Party Exploits American Retirees and Undermines National Security'),
         (336818, 'Joint hearings with the House Select Committee on the Strategic Competition to examine financial aggression, focusing on how the Chinese Communist Party exploits American retirees and undermines national security.')),
        ('CHRG-118shrg99998', 118, 99998, DAY, 'Veterans Legislative Presentation',
         (110098, 'HVAC / SVAC Joint Hearing: Veterans Legislative Presentation'),
         (330098, 'Veterans Legislative Presentation')),
    ]
    meetings, prints, jackets, expected = [], {}, {}, set()
    for package, congress, jacket, day, title, house, senate in cases:
        prints[package] = facts(held=[day], title=title)
        for chamber, committee, (event, event_title) in (('house', 'hsvr00', house), ('senate', 'ssva00', senate)):
            meetings.append((event, day, event_title, False, chamber, committee, congress))
            jackets[event] = [jacket]
            expected.add((package, event))
    found = resolve(tmp_path, [], [], prints, meetings=meetings, jackets=jackets, print_links=True, details=True)
    assert {(r['package_id'], r['event_id'], r['basis']) for r in found['agreements']} == {
        (p, e, 'title') for p, e in expected}
    for name in ('transcript_links', 'print_links'):
        assert {(r['package_id'], r['event_id']) for r in found[name]} == expected


@pytest.mark.parametrize('proposal', ['jacket', 'metadata'])
def test_joint_word_is_not_bicameral_title_evidence(tmp_path, proposal):
    house_print = 'CHRG-118hhrg52399'
    senate_print = 'CHRG-118shrg99999'
    subcommittee = 'Joint Subcommittee field hearing on rural broadband'
    meetings = [
        (333920, '2023-03-29', 'Business meeting on accountability and assistance, and to provide for joint reports',
         False, 'senate', 'ssga00'),
        (116298, DAY, subcommittee, False, 'house'),
    ]
    prints = {
        house_print: facts(held=['2023-03-29'], title='Oversight, Transparency, and Accountability of Ukraine Assistance'),
        senate_print: facts(title=subcommittee),
    }
    proposed = [(house_print, 333920), (senate_print, 116298)]
    found = resolve(tmp_path, [], proposed if proposal == 'metadata' else [], prints, meetings=meetings,
                    jackets={333920: [52399], 116298: [99999]} if proposal == 'jacket' else {},
                    print_links=True, details=True)
    # Without an agreeing title these controls would never exercise the cross-chamber exception.
    assert found['agreements'] == [dict(package_id=p, event_id=e, basis='title') for p, e in proposed]
    assert found['transcript_links'] == found['print_links'] == []


@pytest.mark.parametrize('proposal', ['jacket', 'metadata'])
def test_same_chamber_joint_title_does_not_link_opposite_print(tmp_path, proposal):
    house_print, senate_print = 'CHRG-114hhrg99997', 'CHRG-114shrg99996'
    headline = 'Stopping the Money Flow: The War on Terror Finance'
    house_title = (f'"{headline}:" A Joint Hearing with the House Committee on Foreign Affairs, '
                   'Subcommittee on Terrorism, Nonproliferation, and Trade')
    senate_title = 'A Joint Hearing with the U.S. Senate Committee on Veterans’ Affairs'
    meetings = [
        (105030, '2016-06-09', house_title, False, 'house', 'hsas26', 114),
        (399996, '2016-06-10', senate_title, False, 'senate', 'ssva00', 114),
    ]
    prints = {
        house_print: facts(held=['2016-06-10'], title=senate_title),
        senate_print: facts(held=['2016-06-09'], title=headline),
    }
    proposed = [(house_print, 399996), (senate_print, 105030)]
    found = resolve(tmp_path, [], proposed if proposal == 'metadata' else [], prints, meetings=meetings,
                    jackets={105030: [99996], 399996: [99997]} if proposal == 'jacket' else {},
                    print_links=True, details=True)
    assert found['agreements'] == [dict(package_id=p, event_id=e, basis='title') for p, e in proposed]
    assert found['transcript_links'] == found['print_links'] == []


def test_wrong_chamber_title_only_proposals_do_not_link(tmp_path):
    meetings, links, prints, jackets = [], [], {}, {}
    for e in range(1, 24):
        room = 'house' if e % 2 else 'senate'
        letter = 's' if room == 'house' else 'h'
        title = f'Independent{e} Agenda{e}'
        p = f'CHRG-118{letter}hrg{900 + e}'
        meetings.append((e, DAY, title, False, room))
        # Exact titles agree; both jacket and doc proposals plus a raw eventId
        # are still insufficient for a cross-chamber link absent co-hosting or witnesses.
        prints[p] = facts(named=[e], title=title)
        links.append((p, e))
        jackets[e] = [900 + e]
    found = resolve(tmp_path, [], links, prints, meetings=meetings, jackets=jackets, print_links=True, details=True)
    assert found['transcript_links'] == found['print_links'] == []


def test_precedence_is_per_person_and_statements_stay_statements(tmp_path):
    # The meeting's own list outranks the print, person by person (nickname Bob for Robert); the print's
    # second-day witness and its letter for the record are published, the letter as a statement.
    own = record('cg', 'congress_gov', [witness('Jane Doe'), witness('Robert Guy')], event_id=9001)
    printed = record('a', 'mods', [witness('Jane Doe'), witness('Bob Guy'), witness('Chris Harrison'),
                                   witness('Florida Fish and Wildlife Commission', kind='statement_for_record')], package_id='CHRG-a')
    got = resolve(tmp_path, [own, printed], [('CHRG-a', 9001)], {'CHRG-a': facts()}, full=True)
    assert len(got) == 5  # Two Jane Does collapse in this name-keyed view; the print's row is superseded.
    assert got['Bob Guy'] == ('meeting:9001', 'Robert Guy')
    assert got['Chris Harrison'] == ('meeting:9001', None)
    assert got['Florida Fish and Wildlife Commission'] == ('meeting:9001', None)


def test_a_house_list_without_meeting_id_takes_the_event_its_links_state(tmp_path):
    got = resolve(tmp_path, [record('h', 'house_xml', [witness('H', [LIST.format(101160)])]),
                             record('two', 'house_xml', [witness('T1', [LIST.format(101160)]), witness('T2', [LIST.format(101161)])])], [], {})
    assert got == {'H': ('meeting:101160', 101160)}  # Links naming two events give no occasion.


def test_a_package_mods_names_its_meeting_as_a_transcript_link(tmp_path):
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    inputs = [json_input(tmp_path, 'package_mods_facts', [dict(package_id='CHRG-m', **facts(named=[5, 6, 404], held=['2013-10-24'], title=FTC))],
                         package_id='Utf8', named_meetings=list_of('Int64'), held_dates=list_of('Utf8'), title='Utf8')]
    empty = "SELECT cast(NULL AS VARCHAR) AS package_id WHERE false"
    steps = [dict(name='meetings_resolved', sql=' UNION ALL '.join(MEETINGS), materialize=True),
             dict(name='source_annotations', sql=empty, materialize=True),
             dict(name='document_packages', sql="SELECT cast(NULL AS VARCHAR) AS component,cast(NULL AS VARCHAR) AS package_id WHERE false", materialize=True),
             dict(name='document_metadata', sql="SELECT cast(NULL AS VARCHAR) AS component,arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)') AS meeting_keys WHERE false", materialize=True),
             dict(name='selected_appearance_records', sql="SELECT cast(NULL AS VARCHAR) AS package_id,cast(NULL AS VARCHAR) AS status,array_slice(make_array(named_struct('name',cast(NULL AS VARCHAR),'name_key',cast(NULL AS VARCHAR))),1,0) AS appearances WHERE false", materialize=True),
             dict(name='spicy_members', sql="SELECT cast(NULL AS VARCHAR) AS bioguide_id,cast(NULL AS VARCHAR) AS name_first,cast(NULL AS VARCHAR) AS name_nickname,cast(NULL AS VARCHAR) AS name_middle,cast(NULL AS VARCHAR) AS name_official_full WHERE false", materialize=True),
             dict(name='captures', sql=CAPTURES, materialize=True),
             dict(name='person_nicknames', sql=sql('person-nicknames'), materialize=True),
             dict(name='appearance_people', sql="SELECT cast(NULL AS VARCHAR) AS record_sha_hex,cast(NULL AS VARCHAR) AS package_id,cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS source,"
                  "false AS statement,cast(NULL AS VARCHAR) AS family,cast(NULL AS VARCHAR) AS given,cast(NULL AS VARCHAR) AS given_canon,cast(NULL AS VARCHAR) AS roster_given WHERE false", materialize=True),
             dict(name='person_same_family', sql=sql('person-same-family'), materialize=True),
             dict(name='person_given_tokens', sql=sql('person-given-tokens'), materialize=True),
             dict(name='person_given_matches', sql=sql('person-given-matches'), materialize=True),
             dict(name='senate_page_prelim_links', sql="SELECT cast(NULL AS VARCHAR) AS record_sha_hex,cast(NULL AS BIGINT) AS event_id,cast(NULL AS VARCHAR) AS banking_hearing_url WHERE false", materialize=True),
             dict(name='print_meeting_agreement', sql=sql('print-meeting-agreement'), materialize=True),
             dict(name='meeting_mods_links', sql=sql('meeting-mods-links'), materialize=True),
             dict(name='meeting_transcript_links', sql=sql('meeting-transcript-links'), materialize=True)]
    found = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[], queries=[
        dict(name='links', sql='SELECT package_id,event_id FROM meeting_transcript_links')])['links']
    # No jacket names it. 6 was held another day under the same title and 404 is no meeting held here,
    # so the print's eventIds stand only where it was held (red-f: GPO eventIds alone are not evidence).
    assert found == [dict(package_id='CHRG-m', event_id=5)]


def test_a_retained_house_list_takes_the_event_its_file_name_states(tmp_path):
    house = record('wl', 'house_xml', [witness('W')])
    got = resolve(tmp_path, [house], [], {}, paths=[(house['record_sha_hex'], 'external-sources/hearing-text/docs_house_xml/wlist/108265.xml')])
    assert got == {'W': ('meeting:108265', 108265)}


def test_senate_page_links_to_meeting_and_outranks_mods_while_preserving_statements(tmp_path):
    # ct-j2yo & User Decision A3: senate_page (priority 3) links to Senate meeting 9001 via committee + date
    # and supersedes the matching mods witness (priority 4), while mods-only witnesses and statements stay.
    sp = record('sp1', 'senate_page', [witness('The Honorable Jane Doe')],
                context_url='https://www.banking.senate.gov/hearings/04/28/2021/student-loan-debt-relief')
    printed = record('m1', 'mods', [witness('Jane Doe'), witness('Chris Harrison'),
                                    witness('American Bankers Association', kind='statement_for_record')],
                     package_id='CHRG-s1')
    got = resolve(tmp_path, [sp, printed], [('CHRG-s1', 9001)], {'CHRG-s1': facts()},
                  meetings=((9001, DAY, TITLE, False, 'senate', 'ssbk00'),),
                  pages=[dict(body_hex=sp['record_sha_hex'], status='completed', title=TITLE, heading=TITLE, text_head='', content_date=DAY)],
                  rows=True)
    by_src_name = {(r['source'], r['name']): (r['occasion'], r['superseded_by']) for r in got}
    assert by_src_name[('senate_page', 'The Honorable Jane Doe')] == ('meeting:9001', None)
    assert by_src_name[('mods', 'Jane Doe')] == ('meeting:9001', 'The Honorable Jane Doe')
    assert by_src_name[('mods', 'Chris Harrison')] == ('meeting:9001', None)
    assert by_src_name[('mods', 'American Bankers Association')] == ('meeting:9001', None)


def test_senate_print_with_short_bill_title_agrees_by_senate_page_witnesses(tmp_path):
    # ct-uul8: Congress.gov lists no witnesses for Senate hearings and uses long statutory bill titles,
    # while GPO prints short titles ("LEGISLATIVE HEARING TO REVIEW S. 1462, FIX OUR FORESTS ACT").
    # Resolved senate_page witnesses corroborate CHRG-119shrg60341 -> 336927, keep wrong <eventId>
    # CHRG-117shrg52109 off 330128, and do not veto title agreement on nomination prints whose MODS
    # lists only introducers (CHRG-118shrg61980 -> 335048).
    forest_panel = ['Christopher French', 'Bill Imbergamo', 'Mark Lance',
                    'Tyson Bertone-Riggs', 'Bill Tripp', 'Luke Russell']
    sp_forest = record('sp_forest', 'senate_page', [witness(w) for w in forest_panel],
                       context_url='https://www.agriculture.senate.gov/hearings/legislative-hearing-to-review-s1462-fix-our-forests-act')
    print_forest = record('m_forest', 'mods', [witness(w) for w in forest_panel], package_id='CHRG-119shrg60341')

    sp_bank = record('sp_bank', 'senate_page', [witness('Alice Borrower'), witness('Bob Saver'), witness('Carol Lender')],
                     context_url='https://www.banking.senate.gov/hearings/04/28/2021/student-loan-debt-relief')
    print_wrong = record('m_wrong', 'mods', [witness('Dan Other'), witness('Eve Stranger'), witness('Frank Different')],
                         package_id='CHRG-117shrg52109')

    sp_nom = record('sp_nom', 'senate_page', [witness("Martin O'Malley")],
                    context_url='https://www.finance.senate.gov/hearings/nomination-of-martin-omalley')
    print_nom = record('m_nom', 'mods', [witness('Barbara Mikulski')], package_id='CHRG-118shrg61980')

    meetings = (
        (336927, '2025-05-06',
         'Hearings to examine S.1462, to improve forest management activities on National Forest System land, '
         'public land under the jurisdiction of the Bureau of Land Management, and Tribal land to reduce the risk of wildfire.',
         False, 'senate', 'ssaf00'),
        (330128, '2021-04-28', TITLE, False, 'senate', 'ssbk00'),
        (335048, '2023-11-02',
         "Hearings to examine the nomination of Martin O'Malley, of Maryland, to be Commissioner of Social Security.",
         False, 'senate', 'ssfi00'),
    )
    prints = {
        'CHRG-119shrg60341': facts(named=[336927], held=['2025-05-06'],
                                   title='LEGISLATIVE HEARING TO REVIEW S. 1462, FIX OUR FORESTS ACT'),
        'CHRG-117shrg52109': facts(named=[330128], held=['2021-04-28'],
                                   title='NOMINATIONS OF SEC COMMISSIONERS'),
        'CHRG-118shrg61980': facts(held=['2023-11-02'],
                                   title="NOMINATION OF MARTIN O'MALLEY, OF MARYLAND, TO BE COMMISSIONER OF SOCIAL SECURITY"),
    }
    pages = [
        dict(body_hex=sp_forest['record_sha_hex'], status='completed',
             title='Legislative Hearing to Review S. 1462, Fix Our Forests Act',
             heading='Legislative Hearing to Review S. 1462, Fix Our Forests Act', text_head='', content_date='2025-05-06'),
        dict(body_hex=sp_bank['record_sha_hex'], status='completed',
             title=TITLE, heading=TITLE, text_head='', content_date='2021-04-28'),
        dict(body_hex=sp_nom['record_sha_hex'], status='completed',
             title="Nomination of Martin O'Malley", heading="Nomination of Martin O'Malley", text_head='', content_date='2023-11-02'),
    ]
    # Note: CHRG-119shrg60341 and CHRG-117shrg52109 propose links via meeting_mods_links (named_meetings),
    # while CHRG-118shrg61980 has a jacket link. Run meeting_mods_links + meeting_transcript_links via print_links:
    rows, links = resolve(
        tmp_path,
        [sp_forest, print_forest, sp_bank, print_wrong, sp_nom, print_nom],
        [('CHRG-119shrg60341', 336927), ('CHRG-117shrg52109', 330128), ('CHRG-118shrg61980', 335048)],
        prints, meetings=meetings, pages=pages, print_links=True,
    )
    assert links == [
        dict(package_id='CHRG-118shrg61980', event_id=335048),
        dict(package_id='CHRG-119shrg60341', event_id=336927),
    ]
    by_src_name = {(r['source'], r['name']): (r['occasion'], r['superseded_by']) for r in rows}
    assert by_src_name[('mods', 'Christopher French')] == ('meeting:336927', 'Christopher French')
    assert by_src_name[('mods', 'Dan Other')] == ('package:CHRG-117shrg52109', None)
    assert by_src_name[('mods', 'Barbara Mikulski')] == ('meeting:335048', None)


@pytest.mark.parametrize('text_head,date_in_url,with_alias,expected', [
    ('Date: Wednesday, February 12, 2020 Time: 09:30 AM', True, True, 327161),
    ('Notice dated February 13, 2020. Date: February 30, 2020 Time: 09:30 AM', False, False, 327102),
    ('Notice dated February 13, 2020.', True, True, 327100),
], ids=['valid-label-with-alias', 'invalid-label-keeps-text-date', 'no-label-keeps-url-date'])
def test_banking_hearing_date_survives_same_body_aliases(tmp_path, text_head, date_in_url, with_alias, expected):
    title = 'The Semiannual Monetary Policy Report to the Congress'
    origin = 'https://www.banking.senate.gov'
    path = ('/02/03/2020' if date_in_url else '') + '/the-semiannual-monetary-policy-report-to-the-congress'
    url = origin + '/hearings' + path
    alias = origin + path
    page = record('powell', 'senate_page', [witness('Jerome H. Powell')], context_url=url)
    captures = [
        dict(mode='fetch', complete=True, outcome='stored', http_status=200, sha_hex=page['record_sha_hex'],
             family='senate/pages', url=address, requested_url=address, sniffed_format='html',
             media_type='text/html', retrieved_at=f'2020-02-12T15:0{index}:00Z')
        for index, address in enumerate([url, alias] if with_alias else [url])
    ]
    result = resolve(tmp_path, [page], [], {}, details=True, capture_rows=captures,
        meetings=((327100, '2020-02-03', title, False, 'senate', 'ssbk00'),
                  (327161, '2020-02-12', title, False, 'senate', 'ssbk00'),
                  (327102, '2020-02-13', title, False, 'senate', 'ssbk00')),
        pages=[dict(body_hex=page['record_sha_hex'], status='completed', title='hearing | Hearings',
                    heading=title, text_head=text_head, content_date=None)])
    assert [(row['name'], row['event_id'], row['page_url']) for row in result['resolved']] == [
        ('Jerome H. Powell', expected, alias if with_alias else url)
    ]
    assert result['senate_links'] == [
        dict(record_sha_hex=page['record_sha_hex'], event_id=expected, banking_hearing_url=url)
    ]


def test_banking_default_port_mirror_uses_displayed_date(tmp_path):
    urls = [f'https://www.banking.senate.gov{port}/hearings/02/03/2020/monetary-policy'
            for port in ('', ':443')]
    records = [record(url, 'senate_page', [witness('Jerome Powell')], context_url=url) for url in urls]
    pages = [dict(body_hex=r['record_sha_hex'], status='completed', title='Monetary Policy',
                  text_head='Date: Wednesday, February 12, 2020 Time: 09:30 AM') for r in records]
    result = resolve(tmp_path, records, [], {}, pages=pages, details=True, meetings=(
        (327100, '2020-02-03', 'Monetary Policy', False, 'senate', 'ssbk00'),
        (327161, '2020-02-12', 'Monetary Policy', False, 'senate', 'ssbk00'),
    ))
    assert {(r['record_sha_hex'], r['event_id'], r['banking_hearing_url']) for r in result['senate_links']} == {
        (r['record_sha_hex'], 327161, r['context_url']) for r in records}


@pytest.mark.parametrize('second_title,expected', [
    ('Unrelated testimony concerning tax revenue', 335901),
    ('Made in America: The Boom in U.S. Manufacturing Investment', None),
])
def test_jec_page_matches_both_committee_codes_without_asserting_chamber(tmp_path, second_title, expected):
    title = 'Made in America: The Boom in U.S. Manufacturing Investment'
    day = '2024-06-12'
    sp = record('jec-page', 'senate_page', [witness('Scott Lincicome')],
                context_url='https://www.jec.senate.gov/public/index.cfm/2024/6/made-in-america')
    page = dict(body_hex=sp['record_sha_hex'], status='completed', title=title, heading=title, text_head='', content_date=day)
    got = resolve(tmp_path, [sp], [], {}, pages=[page], meetings=(
        (335901, day, title, False, None, 'jjec00'),
        (335902, day, second_title, False, 'joint', 'jsec00'),
    ))
    assert got['Scott Lincicome'][1] == expected


def test_jec_unknown_chamber_requires_title_or_witness_evidence(tmp_path):
    day = '2024-06-12'
    sp = record('jec-page', 'senate_page', [witness('Scott Lincicome')],
                context_url='https://www.jec.senate.gov/public/index.cfm/2024/6/made-in-america')
    page = dict(body_hex=sp['record_sha_hex'], status='completed', title='Manufacturing investments',
                heading=None, text_head='', content_date=day)
    got = resolve(tmp_path, [sp], [], {}, pages=[page], meetings=(
        (335901, day, 'Unrelated testimony concerning tax revenue', False, None, 'jjec00'),
    ))
    assert got['Scott Lincicome'][1] is None


@pytest.mark.parametrize('held,link_events,expected', [
    (('2024-06-12',), (335901,), 335901),
    (('2024-06-11', '2024-06-12'), (335901,), None),
    (('2024-06-12',), (335901, 335902), None),
], ids=['single-event', 'two-held-days', 'two-vetted-events'])
def test_jec_surname_evidence_requires_a_print_witness_eligible_for_the_event(tmp_path, held, link_events, expected):
    day, title, package = '2024-06-12', 'Rural Credit Access', 'CHRG-a'
    page_url = 'https://www.jec.senate.gov/public/index.cfm/2024/6/marine-habitats'
    sp = record('jec-page', 'senate_page', [witness('Jane Witness')], context_url=page_url)
    printed = record('print', 'mods', [witness('Jane Witness')], package_id=package)
    page = dict(body_hex=sp['record_sha_hex'], status='completed', title='State of Marine Habitats',
                heading=None, text_head='', content_date=day)
    rows, links = resolve(tmp_path, [sp, printed], [(package, event) for event in link_events],
                          {package: facts(held=held, title=title)}, pages=[page], print_links=True,
                          meetings=((335901, day, title, False, None, 'jjec00'),
                                    (335902, day, title, False, 'house', 'hsag00')))
    assert [r['event_id'] for r in rows if r['source'] == 'senate_page'] == [expected]
    assert [r['event_id'] for r in rows if r['source'] == 'mods'] == [expected]
    assert links == [dict(package_id=package, event_id=event) for event in link_events]


def test_empty_senate_page_does_not_suppress_mods_witnesses(tmp_path):
    # ct-j2yo guard: an empty/absent senate_page container never attaches as 'empty' to suppress mods witnesses.
    empty_sp = record('sp_empty', 'senate_page', [], collection_state='empty',
                      context_url='https://www.banking.senate.gov/hearings/04/28/2021/student-loan-debt-relief')
    printed = record('m1', 'mods', [witness('Jane Doe')], package_id='CHRG-s1')
    got = resolve(tmp_path, [empty_sp, printed], [('CHRG-s1', 9001)], {'CHRG-s1': facts()},
                  meetings=((9001, DAY, TITLE, False, 'senate', 'ssbk00'),),
                  pages=[dict(body_hex=empty_sp['record_sha_hex'], status='completed', title=TITLE, heading=TITLE, text_head='', content_date=DAY)],
                  full=True)
    assert got == {'Jane Doe': ('meeting:9001', None)}


def test_same_day_senate_pages_disambiguate_by_title_and_witness_overlap(tmp_path):
    # ct-j2yo disambiguation: two same-day Senate hearings on ssbk00 disambiguate via title/heading word overlap.
    sp_a = record('spa', 'senate_page', [witness('Alice Borrower')],
                  context_url='https://www.banking.senate.gov/hearings/04/28/2021/student-loan-debt-relief')
    sp_b = record('spb', 'senate_page', [witness('Bob Reactor')],
                  context_url='https://www.banking.senate.gov/hearings/04/28/2021/nuclear-waste-storage')
    sp_ambig = record('spc', 'senate_page', [witness('Carol Unmatched')],
                      context_url='https://www.banking.senate.gov/hearings/04/28/2021/hearing')
    meetings = (
        (9001, DAY, TITLE, False, 'senate', 'ssbk00'),
        (9002, DAY, 'Nuclear waste storage and the Yucca Mountain license', False, 'senate', 'ssbk00'),
    )
    pages = [
        dict(body_hex=sp_a['record_sha_hex'], status='completed', title=TITLE, heading=TITLE, text_head='', content_date=DAY),
        dict(body_hex=sp_b['record_sha_hex'], status='completed', title='Nuclear waste storage and the Yucca Mountain license',
             heading='Nuclear waste storage', text_head='', content_date=DAY),
        dict(body_hex=sp_ambig['record_sha_hex'], status='completed', title='Hearing', heading='Hearing', text_head='', content_date=DAY),
    ]
    got = resolve(tmp_path, [sp_a, sp_b, sp_ambig], [], {}, meetings=meetings, pages=pages)
    assert got['Alice Borrower'] == ('meeting:9001', 9001)
    assert got['Bob Reactor'] == ('meeting:9002', 9002)
    assert got['Carol Unmatched'][0].startswith('page:') and got['Carol Unmatched'][1] is None


@pytest.mark.parametrize('mirror_title', ['Hearing', 'Rural Credit'], ids=['equal-score', 'higher-score'])
def test_senate_mirror_preserves_the_meeting_and_existing_witness_key(tmp_path, mirror_title):
    # The original has zero overlap. The mirror contributes either zero or two title words.
    first = 'https://www.agriculture.senate.gov/hearings/session?ID=2'
    mirror = 'http://ag.senate.gov:80/hearings/session/?ID=2&'
    meetings = ((9001, DAY, 'Rural Credit', False, 'senate', 'ssaf00'),)

    def run(case, urls, *, keys=False, prior=()):
        path = tmp_path / case
        path.mkdir()
        records = [record(url, 'senate_page', [witness('Jane Doe')], context_url=url) for url in urls]
        pages = [dict(body_hex=r['record_sha_hex'], status='completed', content_date=DAY,
                      title=mirror_title if r['context_url'] == mirror else 'Hearing') for r in records]
        return resolve(path, records, [], {}, meetings=meetings, pages=pages,
                       prior_witnesses=prior, keys=keys, details=not keys)

    base = run('original', [first], keys=True)
    before = base['witnesses'][0]
    assert before['occasion'] == 'meeting:9001'
    both = run('mirrored', [first, mirror], prior=base['witnesses'])
    assert {(r['record_sha_hex'], r['event_id']) for r in both['senate_links']} == {
        (hashlib.sha256(url.encode()).hexdigest(), 9001) for url in (first, mirror)}
    assert {r['occasion'] for r in both['observations'] if r['record_sha_hex'] == before['record_sha_hex']} == {
        before['occasion']}
    assert [(r['witness_key'], r['occasion']) for r in both['resolved'] if r['name'] == 'Jane Doe'] == [
        (before['witness_key'], before['occasion'])]

    other = run('different', [first, mirror.replace('ID=2', 'ID=3')])
    assert other['senate_links'] == []


@pytest.mark.parametrize('mirror_title,other_title,tie', [
    ('Rural Credit', 'Hearing', False),
    ('Rural Credit', 'Rural Credit', True),
    ('Rural Credit Policy', 'Rural Credit', False),
], ids=['two-vs-zero', 'two-vs-two', 'both-qualify-three-vs-two'])
def test_competing_senate_pages_use_the_best_score_per_page(tmp_path, mirror_title, other_title, tie):
    origin = 'https://ag.senate.gov/hearings/'
    cases = [('a', 'Hearing'), ('a/', mirror_title), ('b', other_title)]
    records = [record(path, 'senate_page', [witness('Jane Doe')], context_url=origin + path) for path, _ in cases]
    pages = [dict(body_hex=r['record_sha_hex'], status='completed', title=title, content_date=DAY)
             for r, (_, title) in zip(records, cases)]
    result = resolve(tmp_path, records, [], {}, pages=pages, details=True,
                     meetings=((9001, DAY, 'Rural Credit Policy', False, 'senate', 'ssaf00'),))
    assert {(r['record_sha_hex'], r['event_id']) for r in result['senate_links']} == (
        set() if tie else {(r['record_sha_hex'], 9001) for r in records[:2]})


@pytest.mark.parametrize('competitor', [False, True], ids=['reused-url', 'higher-scoring-distinct-page'])
def test_reused_senate_page_keeps_independent_event_matches(tmp_path, competitor):
    # Two rosters at one URL establish different events. A generic copy stays
    # ambiguous even when another page wins the second event on title overlap.
    url = 'https://ag.senate.gov/hearings/session'
    cases = [(url, 'Rural Credit', 'Jane Lender'), (url, 'Wetland Habitat Restoration', 'Alice Bird'),
             (url, 'Hearing', 'Carol Unmatched')]
    if competitor:
        cases.append((url + '-policy', 'Wetland Habitat Restoration Policy', 'Bob Waters'))
    records = [record(title, 'senate_page', [witness(name)], context_url=address)
               for address, title, name in cases]
    pages = [dict(body_hex=r['record_sha_hex'], status='completed', title=title, content_date=DAY)
             for r, (_, title, _) in zip(records, cases)]
    result = resolve(tmp_path, records, [], {}, pages=pages, details=True, meetings=(
        (9001, DAY, 'Rural Credit', False, 'senate', 'ssaf00'),
        (9002, DAY, 'Wetland Habitat Restoration Policy', False, 'senate', 'ssaf00')))
    wetland_winner = records[3] if competitor else records[1]
    assert {(r['record_sha_hex'], r['event_id']) for r in result['senate_links']} == {
        (records[0]['record_sha_hex'], 9001), (wetland_winner['record_sha_hex'], 9002)}
    generic, = [r for r in result['resolved'] if r['name'] == 'Carol Unmatched']
    assert generic['event_id'] is None and generic['occasion'].startswith('page:')


def test_banking_witness_directory_cannot_supply_a_date_for_all_its_witnesses(tmp_path):
    urls = ['https://www.banking.senate.gov/hearings/witness-list?PageNum_rs=2' + tail
            for tail in ('', '&')]
    records = [record(url, 'senate_page', [witness('Jane Doe')], context_url=url) for url in urls]
    pages = [dict(body_hex=r['record_sha_hex'], status='completed', title=TITLE, heading=TITLE,
                  content_date=DAY, text_head='') for r in records]
    got = resolve(tmp_path, records, [], {}, meetings=((9001, DAY, TITLE, False, 'senate', 'ssbk00'),),
                  pages=pages, details=True)
    assert got['senate_links'] == []
    assert len(got['resolved']) == 2 and all(r['occasion'].startswith('page:') for r in got['resolved'])


@pytest.mark.parametrize('alias_path', ['/witness-list', '/archive/people'])
def test_banking_directory_capture_excludes_the_body_at_other_addresses(tmp_path, alias_path):
    origin = 'https://www.banking.senate.gov'
    urls = [origin + path + '?PageNum_rs=2' for path in ('/hearings/witness-list', alias_path)]
    body = record('directory', 'senate_page', [witness('Jane Doe')], context_url=urls[1])
    captures = [dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200, url=url,
                     sha_hex=body['record_sha_hex']) for url in urls]
    pages = [dict(body_hex=body['record_sha_hex'], status='completed', title=TITLE, content_date=DAY)]
    result = resolve(tmp_path, [body], [], {}, pages=pages, capture_rows=captures, details=True,
                     meetings=((9001, DAY, TITLE, False, 'senate', 'ssbk00'),))
    assert result['senate_links'] == []
    assert len(result['resolved']) == 1 and result['resolved'][0]['occasion'].startswith('page:')


def test_banking_witness_directory_redirect_excludes_the_body(tmp_path):
    origin = 'https://www.banking.senate.gov'
    requested = origin + '/hearings/witness-list?PageNum_rs=2'
    final = origin + '/archive/people'
    body = record('redirected-directory', 'senate_page', [witness('Jane Doe')], context_url=final)
    capture = dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
                   requested_url=requested, url=final, sha_hex=body['record_sha_hex'])
    result = resolve(tmp_path, [body], [], {}, details=True, capture_rows=[capture],
                     pages=[dict(body_hex=body['record_sha_hex'], status='completed', title=TITLE, content_date=DAY)],
                     meetings=((9001, DAY, TITLE, False, 'senate', 'ssbk00'),))
    assert result['senate_links'] == []
    resolved, = result['resolved']
    assert resolved['event_id'] is None and resolved['occasion'].startswith('page:')


def test_senate_special_and_joint_hosts_link_to_canonical_committee_codes(tmp_path):
    # F7: aging -> spag00, ethics -> slet00, jec -> jsec00, drugcaucus -> scnc00, ag -> ssaf00.
    cases = [
        ('sp_aging', 'https://www.aging.senate.gov/hearings/senior-care', 9101, 'spag00', 'Alice Senior'),
        ('sp_ethics', 'https://www.ethics.senate.gov/hearings/ethics-review', 9102, 'slet00', 'Bob Ethics'),
        ('sp_jec', 'https://www.jec.senate.gov/hearings/economic-outlook', 9103, 'jsec00', 'Carol Econ'),
        ('sp_drug', 'https://www.drugcaucus.senate.gov/hearings/narcotics-control', 9104, 'scnc00', 'Dan Narcotics'),
        ('sp_ag', 'https://www.ag.senate.gov/hearings/farm-bill', 9105, 'ssaf00', 'Eve Farmer'),
    ]
    records = [record(rid, 'senate_page', [witness(wname)], context_url=url) for rid, url, _, _, wname in cases]
    meetings = tuple((ev, DAY, TITLE, False, 'senate', code) for _, _, ev, code, _ in cases)
    pages = [dict(body_hex=r['record_sha_hex'], status='completed', title=TITLE, heading=TITLE, text_head='', content_date=DAY)
             for r in records]
    got = resolve(tmp_path, records, [], {}, meetings=meetings, pages=pages)
    for _, _, ev, _, wname in cases:
        assert got[wname] == (f'meeting:{ev}', ev)


def test_witness_precedence_picks_highest_priority_root_and_handles_multi_source_open_given(tmp_path):
    # F4: when house_xml (priority 1), congress_gov (priority 2), and mods (priority 4) all list the same
    # person, mods.superseded_by must point directly to the house_xml root winner (not congress_gov even if
    # congress_gov has a lexicographically smaller witness_key). Also, a surname-only mods row ('Smith') is
    # superseded when 'John Smith' is listed in both house_xml and congress_gov.
    house = record('hx_root', 'house_xml', [witness('Dr. Jane Doe'), witness('Mr. John Smith')], event_id=9001)
    congress = record('cg_mid', 'congress_gov', [witness('Jane Doe'), witness('John Smith')], event_id=9001)
    printed = record('mods_leaf', 'mods', [witness('Ms. Jane Doe'), witness('Mr. Smith')], package_id='CHRG-root')
    got = resolve(tmp_path, [house, congress, printed], [('CHRG-root', 9001)], {'CHRG-root': facts()}, rows=True)
    by_src_name = {(r['source'], r['name']): r for r in got}
    # Both congress_gov and mods must point directly to house_xml's 'Dr. Jane Doe', never forming a 2-hop chain.
    assert by_src_name[('house_xml', 'Dr. Jane Doe')]['superseded_by'] is None
    assert by_src_name[('congress_gov', 'Jane Doe')]['superseded_by'] == 'Dr. Jane Doe'
    assert by_src_name[('mods', 'Ms. Jane Doe')]['superseded_by'] == 'Dr. Jane Doe'
    # Surname-only 'Mr. Smith' in mods is superseded by 'Mr. John Smith' even though both house_xml and congress_gov list John Smith.
    assert by_src_name[('mods', 'Mr. Smith')]['superseded_by'] == 'Mr. John Smith'


def test_two_way_witness_precedence_and_hmtg_sha_prefixed_slugs_in_document_witness_keys(tmp_path):
    # F4 & F9: document-witness-keys expands witness_precedence in both directions (so matching a canonical
    # house_xml witness also attaches superseded congress_gov/mods keys, while witness_name stays canonical)
    # and matches HMTG- and <sha256>.hhrg- witness filenames.
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    sha_prefix = 'a' * 64
    banking = 'https://www.banking.senate.gov/hearings/02/03/2020/monetary-policy'
    inputs = [
        json_input(tmp_path, 'appearance_records_resolved', [
            dict(witness_key='wk_house_smith', occasion='meeting:9001', source='house_xml',
                 record_sha_hex='11' * 32, ordinal=0, event_id=9001, name='Dr. Jane Smith', document_urls=[]),
            dict(witness_key='wk_cgov_smith', occasion='meeting:9001', source='congress_gov',
                 record_sha_hex='22' * 32, ordinal=0, event_id=9001, name='Jane Smith', document_urls=[]),
            dict(witness_key='wk_mods_smith', occasion='meeting:9001', source='mods',
                 record_sha_hex='33' * 32, ordinal=0, event_id=9001, name='Smith, Jane', document_urls=[]),
            dict(witness_key='wk_house_doe', occasion='meeting:9001', source='house_xml',
                 record_sha_hex='11' * 32, ordinal=1, event_id=9001, name='Hon. Robert Doe', document_urls=[]),
            dict(witness_key='wk_powell', occasion='meeting:327161', source='senate_page',
                 record_sha_hex='44' * 32, ordinal=0, event_id=327161, name='Jerome H. Powell',
                 page_url=banking.replace('/hearings/', '/'), document_urls=[banking + '/testimony']),
            dict(witness_key='wk_hoeg', occasion='meeting:9001', source='house_xml',
                 record_sha_hex='11' * 32, source_locator='house_xml:witness[3]', ordinal=2, event_id=9001,
                 name='Tracy Beth Høeg', document_urls=[]),
            dict(witness_key='wk_vernuccio', occasion='meeting:9001', source='house_xml',
                 record_sha_hex='11' * 32, ordinal=3, event_id=9001, name='F. Vincent Vernuccio', document_urls=[]),
            dict(witness_key='wk_heg', occasion='meeting:9002', source='house_xml',
                 record_sha_hex='66' * 32, ordinal=0, event_id=9002, name='Tracy Heg', document_urls=[]),
            dict(witness_key='wk_hoeg_other', occasion='meeting:9002', source='house_xml',
                 record_sha_hex='66' * 32, ordinal=1, event_id=9002, name='Tracy Høeg', document_urls=[]),
            *(dict(witness_key=f'wk_{event}_{ordinal}', occasion=f'meeting:{event}', source='house_xml',
                   record_sha_hex=digest * 32, ordinal=ordinal, event_id=event, name=name, document_urls=[])
              for event, digest, names in [
                  (9003, '77', ['Tracy Høeg', 'Thomas Hoeg']),
                  (9004, '88', ['Tracy Høeg', 'Thomas Häeg']),
              ] for ordinal, name in enumerate(names)),
            dict(witness_key='wk_direct', occasion='meeting:9001', source='house_xml',
                 record_sha_hex='11' * 32, ordinal=4, event_id=9001, name='Jen Doe',
                 document_urls=['https://docs.house.gov/direct.pdf']),
            dict(witness_key='wk_x', occasion='meeting:9001', source='house_xml',
                 record_sha_hex='11' * 32, source_locator='house_xml:witness[6]', ordinal=5, event_id=9001,
                 name='. X', document_urls=[]),
        ], witness_key='Utf8', occasion='Utf8', source='Utf8', record_sha_hex='Utf8',
           source_locator='Utf8', ordinal='Int64', event_id='Int64', package_id='Utf8', name='Utf8', name_key='Utf8', page_url='Utf8',
           witness_type='Utf8', document_urls=list_of('Utf8')),
        json_input(tmp_path, 'senate_page_meeting_links', [
            dict(record_sha_hex='44' * 32, event_id=327161, banking_hearing_url=banking),
        ], record_sha_hex='Utf8', event_id='Int64', banking_hearing_url='Utf8'),
        json_input(tmp_path, 'witness_precedence', [
            dict(witness_key='wk_cgov_smith', superseded_by='wk_house_smith'),
            dict(witness_key='wk_mods_smith', superseded_by='wk_house_smith'),
        ], witness_key='Utf8', superseded_by='Utf8'),
        json_input(tmp_path, 'appearance_people', [
            dict(record_sha_hex='11' * 32, source='house_xml', ordinal=0, statement=False, family='smith', given='jane'),
            dict(record_sha_hex='22' * 32, source='congress_gov', ordinal=0, statement=False, family='smith', given='jane'),
            dict(record_sha_hex='33' * 32, source='mods', ordinal=0, statement=False, family='smith', given='jane'),
            dict(record_sha_hex='11' * 32, source='house_xml', ordinal=1, statement=False, family='doe', given='robert'),
            dict(record_sha_hex='11' * 32, source='house_xml', ordinal=2, statement=False, family='hoeg', given='tracy'),
            dict(record_sha_hex='11' * 32, source='house_xml', ordinal=3, statement=False, family='vernuccio', given='vincent'),
            dict(record_sha_hex='11' * 32, source='house_xml', ordinal=4, statement=False, family='doe', given='jen'),
            dict(record_sha_hex='11' * 32, source='house_xml', ordinal=5, statement=False),
            dict(record_sha_hex='66' * 32, source='house_xml', ordinal=0, statement=False, family='heg', given='tracy'),
            dict(record_sha_hex='66' * 32, source='house_xml', ordinal=1, statement=False, family='hoeg', given='tracy'),
            *(dict(record_sha_hex=digest * 32, source='house_xml', ordinal=ordinal, statement=False,
                   family=family, given=given)
              for digest, family, given, ordinal in [
                  ('77', 'hoeg', 'tracy', 0), ('77', 'hoeg', 'thomas', 1),
                  ('88', 'hoeg', 'tracy', 0), ('88', 'haeg', 'thomas', 1),
              ]),
        ], record_sha_hex='Utf8', source='Utf8', ordinal='Int64', statement='Boolean', family='Utf8', given='Utf8'),
        json_input(tmp_path, 'appearance_url_keys', [
            dict(url='https://docs.house.gov/direct.pdf', url_key='direct'),
        ], url='Utf8', url_key='Utf8', error='Utf8'),
        json_input(tmp_path, 'document_witness_attributions', [
            dict(event_id=9001, url='https://docs.house.gov/direct.pdf', body_sha='55' * 32, source='house_xml',
                 record_sha='11' * 32, source_locator='house_xml:witness[3]', evidence='Reviewed copy with same address'),
            dict(event_id=9001, url='https://docs.house.gov/reviewed.pdf', body_sha='66' * 32, source='house_xml',
                 record_sha='11' * 32, source_locator='house_xml:witness[6]', evidence='House witness roster'),
        ], **REGISTRIES['document_witness_attributions']),
        json_input(tmp_path, 'document_packages', [], component='Utf8', package_id='Utf8'),
        json_input(tmp_path, 'source_annotations', [], source_id='Utf8', package_id='Utf8', meeting_keys=list_of('Utf8')),
        json_input(tmp_path, 'source_filename_readings', [], source_id='Utf8', status='Utf8', package_id='Utf8'),
        json_input(tmp_path, 'copy_url_keys', [dict(source_id='src_direct', url_key='direct')],
                   source_id='Utf8', url_key='Utf8'),
        json_input(tmp_path, 'saved_recoveries', [], id='Utf8', component='Utf8', original_url='Utf8'),
        json_input(tmp_path, 'recovery_original_keys', [], recovery_id='Utf8', url_key='Utf8'),
        json_input(tmp_path, 'effective_filenames', [], input_id='Utf8', filename='Utf8'),
        json_input(tmp_path, 'document_metadata', [
            dict(component='comp_hmtg', meeting_keys=['9001']),
            dict(component='comp_sha_hhrg', meeting_keys=['9001']),
            *(dict(component='comp_' + case, meeting_keys=[event]) for case, event in [
                ('accents_omitted', '9001'), ('accents_folded', '9001'), ('initial', '9001'),
                ('collision', '9002'), ('direct', '9001'), ('x', '9001'), ('reviewed', '9001'),
                ('wrong_bytes', '9001'), ('modern_collision', '9003'), ('historic_collision', '9004'),
                ('modern_and_historic', '9001'),
            ]),
        ], component='Utf8', meeting_keys=list_of('Utf8')),
        json_input(tmp_path, 'document_members', [
            dict(component='comp_hmtg', source_id='src_hmtg'),
            dict(component='comp_sha_hhrg', source_id='src_sha_hhrg'),
            dict(component='comp_banking', source_id='src_banking'),
            dict(component='comp_changed_body', source_id='src_changed_body'),
            dict(component='comp_changed_url', source_id='src_changed_url'),
            *(dict(component='comp_' + case, source_id='src_' + case) for case in [
                'accents_omitted', 'accents_folded', 'initial', 'collision', 'x', 'direct', 'reviewed', 'wrong_bytes',
                'modern_collision', 'historic_collision',
            ]),
            dict(component='comp_modern_and_historic', source_id='src_accents_folded'),
            dict(component='comp_modern_and_historic', source_id='src_initial'),
        ], component='Utf8', source_id='Utf8'),
        json_input(tmp_path, 'source_files', [
            dict(source_id='src_hmtg', body_sha='aa' * 32, source_url='https://docs.house.gov/1.pdf',
                 filename='HMTG-118-AG00-Wstate-SmithJ-20230510.pdf'),
            dict(source_id='src_sha_hhrg', body_sha='bb' * 32, source_url='https://docs.house.gov/2.pdf',
                 filename=f'{sha_prefix}.hhrg-118-ag00-bio-doer-20230510.pdf'),
            dict(source_id='src_banking', body_sha='44' * 32, source_url=banking, filename='hearing.htm'),
            dict(source_id='src_changed_body', body_sha='55' * 32, source_url=banking, filename='hearing.htm'),
            dict(source_id='src_changed_url', body_sha='44' * 32, source_url=banking + '/other', filename='hearing.htm'),
            dict(source_id='src_direct', body_sha='55' * 32, source_url='https://docs.house.gov/direct.pdf',
                 filename='HMTG-118-AG00-Bio-HegT-20230510.pdf'),
            dict(source_id='src_reviewed', body_sha='66' * 32, source_url='https://docs.house.gov/reviewed.pdf',
                 filename='HMTG-118-AG00-Wstate-X-20230510.pdf'),
            dict(source_id='src_wrong_bytes', body_sha='67' * 32, source_url='https://docs.house.gov/reviewed.pdf',
                 filename='HMTG-118-AG00-Wstate-X-20230510.pdf'),
            *(dict(source_id='src_' + case, source_url=f'https://docs.house.gov/{case}.pdf',
                   filename=f'HMTG-118-AG00-Bio-{slug}-20230510.pdf')
              for case, slug in [
                  ('accents_omitted', 'HegT'), ('accents_folded', 'HoegT'), ('initial', 'VernuccioF'),
                  ('collision', 'HegT'), ('x', 'X'), ('modern_collision', 'HoegT'), ('historic_collision', 'HegT'),
              ]),
        ], source_id='Utf8', body_sha='Utf8', source_url='Utf8', filename='Utf8', is_real_file='Boolean'),
        json_input(tmp_path, 'banking_statement_documents', [], **REGISTRIES['banking_statement_documents']),
    ]
    steps = [
        dict(name='captures',
             sql=("SELECT cast(NULL AS VARCHAR) AS mode,cast(NULL AS BOOLEAN) AS complete,"
                  "cast(NULL AS VARCHAR) AS outcome,cast(NULL AS INT) AS http_status,"
                  "cast(NULL AS VARCHAR) AS url,arrow_cast(NULL,'FixedSizeBinary(32)') AS sha256,"
                  "cast(NULL AS VARCHAR) AS member_path WHERE false"),
             materialize=True),
        dict(name='name_fold', sql=sql('name-fold'), materialize=True),
        *witness_key_steps(root=ROOT),
    ]
    res = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[], queries=[
        dict(name='dwk', sql='SELECT component, witness_keys, witness_name FROM document_witness_keys ORDER BY component')
    ])['dwk']
    assert res == [
        dict(component='comp_accents_folded', witness_keys=['wk_hoeg'], witness_name='Tracy Beth Høeg'),
        dict(component='comp_accents_omitted', witness_keys=['wk_hoeg'], witness_name='Tracy Beth Høeg'),
        dict(component='comp_banking', witness_keys=['wk_powell'], witness_name='Jerome H. Powell'),
        dict(component='comp_collision', witness_keys=['wk_heg'], witness_name='Tracy Heg'),
        dict(component='comp_direct', witness_keys=['wk_direct'], witness_name='Jen Doe'),
        dict(component='comp_hmtg',
             witness_keys=['wk_house_smith'],
             witness_name='Dr. Jane Smith'),
        dict(component='comp_initial', witness_keys=['wk_vernuccio'], witness_name='F. Vincent Vernuccio'),
        dict(component='comp_modern_and_historic', witness_keys=['wk_hoeg', 'wk_vernuccio'], witness_name=None),
        dict(component='comp_reviewed', witness_keys=['wk_x'], witness_name='. X'),
        dict(component='comp_sha_hhrg',
             witness_keys=['wk_house_doe'],
             witness_name='Hon. Robert Doe'),
    ]


@pytest.fixture(scope='module')
def clerk_documents(tmp_path_factory):
    # Run the real name parser: a hyphen or a third surname word can disappear from its family key.
    tmp_path = tmp_path_factory.mktemp('clerk-documents')
    rosters = {
        119201: dict(cruz='Ana De La Cruz', berg='Jan Van Der Berg', connor="Mia O'Connor",
                     castro='Dr. Alma Castro, Ph.D., M.P.H.', smith='Paul Smith', jones='Rosa Jones', lee='Mary Lee',
                     oba='Koji Oba', ada='John Ada', thom='David Thom', bat='Leo Bat', diaz='Luis Díaz Soto',
                     ah='Aria Ah', drummo='Dean Drummo', re='Irene Re', humphr='Eli Humphr', bo='Yara Bo',
                     fo='Ray Fo', jose='Paul Jose', crawford='Mitchell Crawford, D.O.', member='Sue Green'),
        119202: dict(john='John Smith', jane='Jane Smith', first='Ian De La Cruz', second='Iris De La Cruz',
                     smith_jones='Nina Smith-Jones'),
        119203: dict(obama='Barack Obama', adams='Amy Adams', thomas='Lisa Thomas', bates='Sam Bates',
                     ahmed='Omar Ahmed', drummond='David Drummond', reid='Ava Reid', humphrey='Sam Humphrey',
                     boyd='Amy Boyd', ford='Rosa Ford', joseph='Pat Joseph'),
        119204: dict(alma='Alma Castro, M.S.W.', william='William Castro', ian='Ian De', sam='Sam Smith',
                     john='John Smith', mary='Mary Smith', ella='Ella Smith', david='David Smith',
                     tina='Tina Smith', iris='Iris Smith', louis='Louis Smith'),
        119205: dict(barack='Barack Obama', michelle='Michelle Obama', koji='Koji Oba'),
    }
    records = [record(str(event), 'house_xml', [
                   witness(name, kind='member_statement' if key == 'member' else None) for key, name in roster.items()
               ], event_id=event)
               for event, roster in rosters.items()]
    resolved = [dict(record_sha_hex=r['record_sha_hex'], source=r['source'], ordinal=i, event_id=r['event_id'],
                     occasion=f"meeting:{r['event_id']}", witness_key=key, name=name)
                for r in records for i, (key, name) in enumerate(rosters[r['event_id']].items())]
    members, files, metadata, expected = [], [], [], {}

    def document(component, *filenames, key=None, events=(119201,)):
        metadata.append(dict(component=component, meeting_keys=list(map(str, events))))
        for i, filename in enumerate(filenames):
            source = f'{component}-{i}'
            members.append(dict(component=component, source_id=source))
            files.append(dict(source_id=source, filename=filename))
        if key:
            expected[component] = ([key], rosters[events[0]][key])

    def pdf(token, kind='Bio', extra=''):
        return f'HHRG-119-IF14-{kind}-{token}-20250114{extra}.pdf'

    document('three_words', pdf('DeLaCruz'), key='cruz')
    document('three_words_initial', pdf('VanDerBergJ', 'TTF'), key='berg')
    document('apostrophe', pdf('OConnor'), key='connor')
    document('curly_apostrophe', pdf('O’ConnorM'), key='connor')
    document('spaces', pdf('De La CruzA'), key='cruz')
    document('transliterated', pdf('DiazSotoL'), key='diaz')
    document('omitted', pdf('DazSotoL'), key='diaz')
    document('hyphen', pdf('SmithJonesN', 'Wstate'), key='smith_jones', events=(119202,))
    document('stacked', pdf('CastroPhDMPHA'), key='castro')
    document('degrees', pdf('JonesJDMBA', 'TTF'), key='jones')
    document('medical', pdf('SmithMD'), key='smith')
    document('nurse', pdf('LeeRN'), key='lee')
    document('updated', pdf('CrawfordDOM', 'Wstate', '-U1'), key='crawford')
    document('member_exact', pdf('GreenS'))
    document('member_credential', pdf('GreenPhDS'))
    for suffix in ('BA', 'BS', 'CPA', 'DDS', 'DNP', 'DO', 'DVM', 'DrPH', 'EDD', 'ESQ', 'EdD', 'Esq',
                   'FAAP', 'FACP', 'FACS', 'II', 'III', 'IV', 'JD', 'JR', 'Jr', 'LCSW', 'MA', 'MBA',
                   'MD', 'MEd', 'MPA', 'MPH', 'MPP', 'MS', 'MSN', 'MSW', 'MSc', 'PE', 'PHD', 'PhD',
                   'PharmD', 'PsyD', 'RN', 'SR', 'ScD', 'Sr'):
        document('suffix_' + suffix, pdf('Castro' + suffix), key='castro')
        document('initial_' + suffix, pdf('Castro' + suffix + 'A'), key='castro')
    # A shorter credential must not turn the W of MSW into William's initial.
    document('shared_msw', pdf('CastroMSW'), events=(119204,))
    document('alma_msw', pdf('CastroMSWA'), key='alma', events=(119204,))
    document('william_msw', pdf('CastroMSWW'), key='william', events=(119204,))
    for slug in ('SmithMDs', 'SmithPhDs', 'DeSri', 'SmithDOJ', 'SmithDOE', 'SmithDOD', 'SmithDOT',
                 'SmithDOI', 'SmithDOL', 'SmithDOS'):
        document(slug, pdf(slug), events=(119204,))
    document('uppercase_initial', pdf('SmithMDS'), key='sam', events=(119204,))
    document('uppercase_sr', pdf('DeSrI'), key='ian', events=(119204,))
    # An ambiguous exact surname blocks even a unique credential match.
    document('oba_alone', pdf('ObaMA'), key='oba')
    document('two_obamas', pdf('ObaMA'), events=(119205,))
    document('wrong_initial', pdf('CastroPhDMPHZ'))
    document('other_hearing', pdf('CastroPhDA'), events=(119202,))
    document('two_hearings', pdf('CastroPhDA'), events=(119201, 119202))
    document('shared', pdf('Smith'), events=(119202,))
    document('shared_surname', pdf('SmithMD'), events=(119202,))
    document('shared_credential', pdf('SmithMDJ'), events=(119202,))
    document('shared_compound', pdf('DeLaCruzI'), events=(119202,))
    # Test the intact surname separately from a roster containing only shorter names.
    for key, name in rosters[119203].items():
        filename = pdf(name.split()[-1])
        document('short_tail_' + key, filename)
        document('all_caps_' + key, pdf(key.upper()))
        document('intact_' + key, filename, key=key, events=(119203,))
    document('support', pdf('CastroPhD', 'Wstate', '-SD001'))
    document('agenda', pdf('CastroPhD', 'Agenda'))
    document('conflicting_copies', pdf('CastroPhD'), pdf('SmithMD'))
    document('exact_first', pdf('LeeM'), pdf('CastroPhD'), key='lee')
    document('url_first', pdf('CastroPhD'), key='lee')
    document('recovered', key='castro')
    document('conflicting_hearings', pdf('CastroPhD'))
    document('existing_exact', pdf('CastroA'), key='castro')
    document('invalid_only', pdf('CastroPhD'), events=('invalid',))
    document('mixed_keys', pdf('CastroPhD'))
    document('mixed_arrays', pdf('CastroPhD'))
    metadata.append(dict(component='mixed_keys', meeting_keys=['invalid']))
    metadata.append(dict(component='mixed_arrays', meeting_keys=['119201', 'invalid']))
    files.append(dict(source_id='lost', source_url='https://docs.house.gov/lost', filename=pdf('CastroPhD')))
    inputs = [
        json_input(tmp_path, 'selected_appearance_records', records, record_sha_hex='Utf8', source='Utf8',
                   event_id='Int64', package_id='Utf8', status='Utf8', appearances=list_of(struct(**APPEARANCE))),
        json_input(tmp_path, 'appearance_records_resolved', resolved, record_sha_hex='Utf8', source='Utf8',
                   ordinal='Int64', event_id='Int64', occasion='Utf8', witness_key='Utf8', name='Utf8',
                   name_key='Utf8', package_id='Utf8'),
        json_input(tmp_path, 'witness_precedence', [], witness_key='Utf8', superseded_by='Utf8'),
        json_input(tmp_path, 'document_metadata', metadata, component='Utf8', meeting_keys=list_of('Utf8')),
        json_input(tmp_path, 'document_members', members, component='Utf8', source_id='Utf8'),
        json_input(tmp_path, 'source_files', files, source_id='Utf8', filename='Utf8', source_url='Utf8', body_sha='Utf8'),
        json_input(tmp_path, 'source_annotations', [dict(source_id='lost', meeting_keys=['119202'])],
                   source_id='Utf8', package_id='Utf8', meeting_keys=list_of('Utf8')),
        json_input(tmp_path, 'document_packages', [], component='Utf8', package_id='Utf8'),
        json_input(tmp_path, 'document_witness_chrg_components', [], component='Utf8'),
        json_input(tmp_path, 'document_witness_url_matches', [dict(component='url_first', witness_key='lee')],
                   component='Utf8', witness_key='Utf8'),
        json_input(tmp_path, 'saved_recoveries', [
            dict(id='r', component='recovered'),
            dict(id='other', component='conflicting_hearings', original_url='https://docs.house.gov/lost'),
            dict(id='prior', component='existing_exact', original_url='https://docs.house.gov/lost'),
        ], id='Utf8', component='Utf8', original_url='Utf8'),
        json_input(tmp_path, 'effective_filenames', [
            dict(input_id='recovery:r', filename='a' * 64 + '.' + pdf('CastroPhD')),
            dict(input_id='recovery:other', filename=pdf('CastroPhD')),
            dict(input_id='recovery:prior', filename=pdf('CastroPhD')),
        ], input_id='Utf8', filename='Utf8'),
    ]
    steps = [dict(name=name.replace('-', '_'), sql=sql(name), materialize=True) for name in (
        'person-nicknames', 'appearance-people', 'name-fold', 'document-witness-meeting-witnesses',
        'document-witness-single-meeting-components', 'document-witness-raw-matches', 'document-witness-keys')]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        result = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[], queries=[
            dict(name='links', sql='SELECT component,witness_keys,witness_name FROM document_witness_keys'),
            dict(name='meetings', sql='SELECT component,event_id,single_meeting FROM document_witness_single_meeting_components'),
        ])
    return result, expected


def test_document_witness_filenames_need_one_roster_match_and_preserve_existing_links(clerk_documents):
    result, expected = clerk_documents
    assert {r['component']: (r['witness_keys'], r['witness_name']) for r in result['links']} == expected


def test_document_witness_single_meeting_components_count_bad_keys_but_never_emit_null_ids(clerk_documents):
    result, _ = clerk_documents
    assert all(row['event_id'] is not None for row in result['meetings'])
    assert sorted((row['component'], row['event_id'], row['single_meeting']) for row in result['meetings']
                  if row['component'] in ('invalid_only', 'mixed_keys', 'mixed_arrays', 'stacked')) == [
        ('mixed_arrays', 119201, False),
        ('mixed_keys', 119201, False),
        ('stacked', 119201, True),
    ]


def witness_key_inputs(directory, matches, names, precedence):
    """document_witness_keys' three inputs from (component, key), (key, name) and (key, superseded_by) pairs."""
    return [
        json_input(directory, 'document_witness_raw_matches', [dict(component=c, witness_key=k) for c, k in matches],
                   component='Utf8', witness_key='Utf8'),
        json_input(directory, 'appearance_records_resolved', [dict(witness_key=k, name=n) for k, n in names],
                   witness_key='Utf8', name='Utf8'),
        json_input(directory, 'witness_precedence', [dict(witness_key=k, superseded_by=s) for k, s in precedence],
                   witness_key='Utf8', superseded_by='Utf8'),
    ]


def test_document_witness_keys_counts_each_witness_once_per_document(tmp_path):
    # witness_name: the one current witness's name, else the one witness's name, else NULL. Name rows
    # and precedence rows fan the join out; neither may count a witness twice, and a NULL key is no witness.
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    matches = [('c_superseded', 'k_old'), ('c_two_current', 'k_a'), ('c_two_current', 'k_b'),
               ('c_name_rows', 'k_two'), ('c_precedence_rows', 'k_dup'), ('c_self', 'k_self'),
               ('c_null', None), ('c_null', 'k_named'), ('c_nameless', 'k_noname')]
    names = [('k_cur', 'Current Name'), ('k_old', 'Aardvark Old'), ('k_a', 'Bea'), ('k_b', 'Al'),
             ('k_two', 'Zed'), ('k_two', 'Abe'), ('k_dup', 'Zz Dup'), ('k_dup2', 'Dup Two'),
             ('k_self', 'Self'), ('k_named', 'Named')]
    precedence = [('k_old', 'k_cur'), ('k_dup', None), ('k_dup', 'k_dup2'), ('k_dup2', 'k_dup'), ('k_self', 'k_self')]
    inputs = witness_key_inputs(tmp_path, matches, names, precedence)
    steps = [step for step in witness_key_steps(root=ROOT) if step['name'] == 'document_witness_keys']
    res = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[], queries=[
        dict(name='dwk', sql='SELECT component, witness_keys, witness_name FROM document_witness_keys ORDER BY component')
    ])['dwk']
    assert res == [
        dict(component='c_name_rows', witness_keys=['k_two'], witness_name='Abe'),
        dict(component='c_nameless', witness_keys=['k_noname'], witness_name=None),
        dict(component='c_null', witness_keys=[None, 'k_named'], witness_name='Named'),
        dict(component='c_precedence_rows', witness_keys=['k_dup'], witness_name='Zz Dup'),
        dict(component='c_self', witness_keys=['k_self'], witness_name='Self'),
        dict(component='c_superseded', witness_keys=['k_cur'], witness_name='Current Name'),
        dict(component='c_two_current', witness_keys=['k_a', 'k_b'], witness_name=None),
    ]


# The reference oracle: canonical witness keys (omitting superseded keys when a current key stands) via
# count(DISTINCT) over the fanned-out name and precedence join.
PRE_2D76D689_WITNESS_KEYS_SQL = """WITH canonical_expanded AS (
 SELECT component,witness_key FROM document_witness_raw_matches
 UNION
 SELECT m.component,wp.superseded_by AS witness_key
 FROM document_witness_raw_matches m
 JOIN witness_precedence wp ON wp.witness_key=m.witness_key
 WHERE wp.superseded_by IS NOT NULL
)
SELECT
 m.component,
 CASE
  WHEN count(DISTINCT m.witness_key) FILTER (WHERE wp.superseded_by IS NULL)>0
   THEN array_sort(array_distinct(array_agg(m.witness_key) FILTER (WHERE wp.superseded_by IS NULL)))
  ELSE array_sort(array_distinct(array_agg(m.witness_key)))
 END AS witness_keys,
 CASE
  WHEN count(DISTINCT m.witness_key) FILTER (WHERE wp.superseded_by IS NULL)=1
   THEN min(w.name) FILTER (WHERE wp.superseded_by IS NULL)
  WHEN count(DISTINCT m.witness_key)=1
   THEN min(w.name)
 END AS witness_name
FROM canonical_expanded m
LEFT JOIN appearance_records_resolved w ON w.witness_key=m.witness_key
LEFT JOIN witness_precedence wp ON wp.witness_key=m.witness_key
GROUP BY m.component"""

# Wrong rewrites the seeded rows must tell apart from the oracle: (base SQL, text replaced, replacement).
WITNESS_KEY_PLANTS = {
    'oracle_without_distinct': ('oracle', 'count(DISTINCT m.witness_key)', 'count(m.witness_key)'),
    'committed_count_star': ('committed', 'count(witness_key)', 'count(*)'),
    'committed_bool_and': ('committed', 'bool_or(', 'bool_and('),
}


def seeded_witness_rows(seed=20261104, components=2500, keys=400, matches=4000):
    """Raw matches, names and precedence with NULL keys and components, NULL names, duplicate rows,
    precedence chains and self-supersession, and keys with both a current and a superseded row."""
    rng = random.Random(seed)
    key = lambda: f'k{rng.randrange(keys)}'
    names, precedence = [], []
    for k in range(keys):
        for _ in range(rng.choice([0, 1, 1, 2, 3])):
            names.append((f'k{k}', None if rng.random() < 0.12 else f'n{rng.randrange(300)}'))
        for _ in range(rng.choice([0, 1, 1, 2])):
            precedence.append((f'k{k}', None if rng.random() < 0.45 else key()))
    rows = [(None if rng.random() < 0.01 else f'c{rng.randrange(components)}', None if rng.random() < 0.04 else key())
            for _ in range(matches)]
    rows += rng.sample(rows, matches // 20)
    return rows, names, precedence


@pytest.fixture(scope='module')
def witness_key_variants(tmp_path_factory):
    """Committed SQL, oracle and every plant over the seeded rows and over no matches, in one engine job each."""
    committed = next(step['sql'] for step in witness_key_steps(root=ROOT) if step['name'] == 'document_witness_keys')
    variants = dict(committed=committed, oracle=PRE_2D76D689_WITNESS_KEYS_SQL)
    variants.update({plant: variants[base].replace(old, new) for plant, (base, old, new) in WITNESS_KEY_PLANTS.items()
                     if old in variants[base]})
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    seeded = seeded_witness_rows()
    cases = dict(seeded=seeded, no_matches=([], seeded[1], seeded[2]))
    results = {}
    for case, rows in cases.items():
        directory = tmp_path_factory.mktemp(case)
        results[case] = run_job(directory, engine, inputs=witness_key_inputs(directory, *rows),
            steps=[dict(name=name, sql=sql, materialize=True) for name, sql in variants.items()], outputs=[],
            queries=[dict(name=name, sql=f'SELECT component, witness_keys, witness_name FROM {name} ORDER BY component')
                     for name in variants])
    return results


def test_document_witness_keys_with_no_matches_is_empty(witness_key_variants):
    assert witness_key_variants['no_matches']['committed'] == []
    assert witness_key_variants['no_matches']['oracle'] == []


def test_document_witness_keys_equals_the_pre_2d76d689_aggregate_on_seeded_rows(witness_key_variants):
    seeded = witness_key_variants['seeded']
    named = [row for row in seeded['oracle'] if row['witness_name'] is not None]
    # The seed reaches every branch: named and unnamed groups, several keys, a NULL key, a NULL component.
    assert len(named) > 100 and len(seeded['oracle']) - len(named) > 100
    assert any(len(row['witness_keys']) > 1 for row in named)
    assert any(None in row['witness_keys'] for row in named)
    assert any(row['component'] is None for row in seeded['oracle'])
    assert seeded['committed'] == seeded['oracle']


@pytest.mark.parametrize('plant', WITNESS_KEY_PLANTS)
def test_seeded_rows_tell_each_wrong_witness_key_rewrite_from_the_oracle(witness_key_variants, plant):
    assert plant in witness_key_variants['seeded'], f'{plant}: its replaced text is no longer in the SQL'
    assert witness_key_variants['seeded'][plant] != witness_key_variants['seeded']['oracle']


def test_senate_page_plan_is_linear_and_coverage_codes_and_generic_titles_hold(tmp_path):
    # F1, F7, F9:
    # 1. the page matcher reads materialized Senate records,
    #    no Decimal128 coercion, and no unbounded WindowAggExec.
    # 2. source-annotations-codes.sql maps ag/aging/ethics/jec/drugcaucus .senate.gov aliases even when
    #    spicy_committees.website_url differs or is NULL.
    # 3. document-recovery-normalized.sql prefers a non-generic annotation title over a generic reading
    #    title on a witness document, and enriches when all titles are generic.
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    sp = record('sp_plan', 'senate_page', [witness('Alice Senior')],
                context_url='https://www.aging.senate.gov/hearings/senior-care')
    inputs = [
        json_input(tmp_path, 'appearance_records_input', [sp], record_sha_hex='Utf8', parser_version='Utf8', status='Utf8',
                   error_type='Utf8', source='Utf8', event_id='Int64', package_id='Utf8', declared_base='Utf8',
                   collection_state='Utf8', context_url='Utf8', appearances=list_of(struct(**APPEARANCE)), created='Utf8'),
        json_input(tmp_path, 'meetings_input', [dict(event_id=9101, meeting_date=DAY, title=TITLE, not_held=False, chamber='senate', committee_key='spag00')],
                   event_id='Int64', meeting_date='Utf8', title='Utf8', not_held='Boolean', chamber='Utf8', committee_key='Utf8'),
        json_input(tmp_path, 'page_inputs', [dict(body_hex=sp['record_sha_hex'], status='completed', title=TITLE, heading=TITLE, text_head='', content_date=DAY)],
                   body_hex='Utf8', status='Utf8', title='Utf8', heading='Utf8', text_head='Utf8', content_date='Utf8'),
    ]
    steps = [
        dict(name='selected_appearance_records', sql='SELECT * FROM appearance_records_input', materialize=True),
        dict(name='captures', sql=CAPTURES, materialize=True),
        dict(name='meetings_resolved', sql="SELECT event_id,cast(meeting_date AS DATE) AS meeting_date,title,not_held,chamber,committee_key,"
             "make_array(named_struct('system_code',committee_key,'role','host')) AS committees FROM meetings_input", materialize=True),
        dict(name='page_facts', sql="SELECT arrow_cast(decode(body_hex,'hex'),'FixedSizeBinary(32)') AS body_sha,status,title,heading,text_head,content_date FROM page_inputs", materialize=True),
        dict(name='spicy_committees', sql="SELECT cast(NULL AS VARCHAR) AS system_code,cast(NULL AS VARCHAR) AS parent_system_code,cast(NULL AS VARCHAR) AS website_url WHERE false", materialize=True),
        dict(name='spicy_members', sql="SELECT cast(NULL AS VARCHAR) AS bioguide_id,cast(NULL AS VARCHAR) AS name_first,cast(NULL AS VARCHAR) AS name_nickname,cast(NULL AS VARCHAR) AS name_middle,cast(NULL AS VARCHAR) AS name_official_full WHERE false", materialize=True),
        dict(name='person_nicknames', sql=sql('person-nicknames'), materialize=True),
        dict(name='appearance_people', sql=sql('appearance-people'), materialize=True),
        dict(name='person_same_family', sql=sql('person-same-family'), materialize=True),
        dict(name='person_given_tokens', sql=sql('person-given-tokens'), materialize=True),
        dict(name='person_given_matches', sql=sql('person-given-matches'), materialize=True),
        dict(name='senate_page_records', sql=sql('senate-page-records'), materialize=True),
        dict(name='selected_readings', sql="SELECT arrow_cast(NULL,'FixedSizeBinary(32)') AS body_sha,cast(NULL AS VARCHAR) AS parser,cast(NULL AS VARCHAR) AS status,cast(NULL AS VARCHAR) AS base_href,make_array(named_struct('field',cast(NULL AS VARCHAR),'value',cast(NULL AS VARCHAR))) AS fields WHERE false", materialize=True),
        dict(name='senate_page_canonicals', sql=sql('senate-page-canonicals'), materialize=True),
        dict(name='senate_page_pages', sql=sql('senate-page-pages'), materialize=True),
        senate_page_components_step(),
        dict(name='senate_page_candidates', sql=sql('senate-page-candidates'), materialize=True),
        dict(name='package_meeting_links', sql='SELECT cast(NULL AS VARCHAR) AS package_id,cast(NULL AS BIGINT) AS event_id,false AS witness_eligible WHERE false', materialize=True),
    ]
    from viewer_publication.archive_model import senate_page_prelim_links_sql
    explained = run_job(tmp_path / 'plan', engine, inputs=inputs + [
                            json_input(tmp_path, 'package_mods_facts', [], package_id='Utf8', named_meetings=list_of('Int64'), held_dates=list_of('Utf8'), title='Utf8'),
                        ], steps=steps + [
                            dict(name='senate_page_prelim_links', sql=senate_page_prelim_links_sql(root=ROOT), materialize=True),
                        ], outputs=[],
                        queries=[dict(name='canonicals_plan', sql='EXPLAIN ' + sql('senate-page-canonicals')),
                                 dict(name='pages_plan', sql='EXPLAIN ' + sql('senate-page-pages')),
                                 dict(name='components_plan', sql='EXPLAIN ' + senate_page_components_step()['components']['sql']),
                                 dict(name='candidates_plan', sql='EXPLAIN ' + sql('senate-page-candidates')),
                                 dict(name='plan', sql='EXPLAIN ' + sql('senate-page-meeting-links')),
                                 dict(name='print_agreement_plan', sql='EXPLAIN ' + sql('print-meeting-agreement'))])
    for key in ('canonicals_plan', 'pages_plan', 'components_plan', 'candidates_plan', 'plan', 'print_agreement_plan'):
        phys = next(r['plan'] for r in explained[key] if r['plan_type'] == 'physical_plan')
        assert 'Decimal128' not in phys
        assert not any(line.lstrip().startswith('WindowAggExec:') for line in phys.splitlines())
    canon_logic = next(r['plan'] for r in explained['canonicals_plan'] if r['plan_type'] == 'logical_plan')
    canon_scans = [l.strip() for l in canon_logic.splitlines() if 'TableScan:' in l]
    assert len(canon_scans) >= 2 and canon_scans[0].startswith('TableScan: senate_page_records') and canon_scans[1].startswith('TableScan: selected_readings'), canon_logic
    pages_logic = next(r['plan'] for r in explained['pages_plan'] if r['plan_type'] == 'logical_plan')
    assert 'TableScan: selected_appearance_records' not in pages_logic
    assert 'TableScan: senate_page_records' in pages_logic
    # P1-2 (ct-uul8): captures must never be the left (build) input of its join with senate_page_records,
    # and page_facts must join the candidate records before unmatched records are restored.
    for idx, line in enumerate(pages_logic.splitlines()):
        if 'Inner Join:' in line and 'sha256' in line:
            # First TableScan beneath the join is its left (build) side; captures must come after the materialized candidate records.
            sub_scans = [l.strip() for l in pages_logic.splitlines()[idx + 1:idx + 18] if 'TableScan:' in l]
            assert sub_scans and not sub_scans[0].startswith('TableScan: captures'), pages_logic
    assert 'Left Join: pf.body_sha' not in pages_logic and 'Left Join: sc.sha256 = pf.body_sha' not in pages_logic, pages_logic
    cand_logic = next(r['plan'] for r in explained['candidates_plan'] if r['plan_type'] == 'logical_plan')
    assert 'TableScan: selected_appearance_records' not in cand_logic
    cand_scans = [l.strip() for l in cand_logic.splitlines() if 'TableScan:' in l]
    comp_idx = next(i for i, s in enumerate(cand_scans) if s.startswith('TableScan: senate_page_components'))
    pages_idx = next(i for i, s in enumerate(cand_scans) if s.startswith('TableScan: senate_page_pages'))
    assert comp_idx < pages_idx, cand_logic

    print_logic = next(r['plan'] for r in explained['print_agreement_plan'] if r['plan_type'] == 'logical_plan')
    assert print_logic.count('TableScan: appearance_people') <= 4, print_logic
    assert print_logic.count('TableScan: meetings_resolved') <= 2, print_logic

    # Check source-annotations-codes.sql with host aliases:
    code_inputs = [
        json_input(tmp_path, 'source_filename_readings', [], source_id='Utf8', status='Utf8',
                   committee_code_status='Utf8', committee_code=list_of('Utf8')),
        json_input(tmp_path, 'capture_source_contexts', [
            dict(source_id='s_ag', context_url='https://www.ag.senate.gov/hearings/farm'),
            dict(source_id='s_aging', context_url='https://www.aging.senate.gov/hearings/care'),
            dict(source_id='s_ethics', context_url='https://www.ethics.senate.gov/hearings/ethics'),
            dict(source_id='s_jec', context_url='https://www.jec.senate.gov/hearings/econ'),
            dict(source_id='s_drug', context_url='https://www.drugcaucus.senate.gov/hearings/drug'),
        ], source_id='Utf8', context_url='Utf8'),
        json_input(tmp_path, 'spicy_committees', [
            dict(system_code='SSAF00', parent_system_code=None, website_url='https://www.agriculture.senate.gov/'),
            dict(system_code='SPAG00', parent_system_code=None, website_url=None),
            dict(system_code='SLET00', parent_system_code=None, website_url=None),
            dict(system_code='JSEC00', parent_system_code=None, website_url=None),
            dict(system_code='SCNC00', parent_system_code=None, website_url=None),
        ], system_code='Utf8', parent_system_code='Utf8', website_url='Utf8'),
    ]
    codes = run_job(tmp_path / 'codes', engine, inputs=code_inputs, steps=[], outputs=[],
                    queries=[dict(name='codes', sql=sql('source-annotations-codes') + ' ORDER BY source_id')])['codes']
    assert codes == [
        dict(source_id='s_ag', code='SSAF00'),
        dict(source_id='s_aging', code='SPAG00'),
        dict(source_id='s_drug', code='SCNC00'),
        dict(source_id='s_ethics', code='SLET00'),
        dict(source_id='s_jec', code='JSEC00'),
    ]





def test_compilation_recovers_missing_panel_but_not_ambiguous_or_undated_people(tmp_path):
    package = 'CHRG-118hhrg901'
    days = ('2023-01-12', '2023-05-12')
    panel1 = ['Abby Leibman', 'Eric Schneidewind', 'Lou Smith']
    panel2 = ['Carl Martincich', 'Jimmy Wright', 'Lou Smith']
    records = [
        record('publication', 'mods', [witness(n) for n in panel1 + panel2[:2] + ['Unknown Day']], package_id=package),
        record('jan', 'house_xml', [witness(n) for n in panel1], event_id=100101),
        record('may', 'congress_gov', [witness(n) for n in panel2], event_id=100102),
    ]
    result = resolve(tmp_path, records, [], {package: facts(named=[100101], held=days)},
                     meetings=[(100101, days[0], TITLE), (100102, days[1], 'Retailer perspective')],
                     jackets={}, print_links=True, details=True)
    assert [row['event_id'] for row in result['print_links']] == [100101, 100102]
    assert [row['event_id'] for row in result['transcript_links']] == [100101]
    assert {r['name']: (r['event_id'], r['superseded_by']) for r in result['rows'] if r['source'] == 'mods'} == {
        'Abby Leibman': (100101, 'Abby Leibman'), 'Eric Schneidewind': (100101, 'Eric Schneidewind'),
        'Carl Martincich': (100102, 'Carl Martincich'), 'Jimmy Wright': (100102, 'Jimmy Wright'),
        'Lou Smith': (None, None), 'Unknown Day': (None, None),
    }


@pytest.mark.parametrize('changed', [False, True])
def test_statement_author_and_substitute_speaker_require_both_records(tmp_path, changed):
    import json
    reviewed = next(row for row in json.loads((ROOT / 'model/registries/document-witness-attributions.json').read_text())
                    if row.get('speaker_record_sha'))
    event = reviewed['event_id']
    package = 'CHRG-118hhrg51897'
    author = record('author', 'congress_gov', [dict(witness('Gary Frazer'), source_locator=reviewed['source_locator'])], event_id=event)
    speaker = record('speaker', 'mods', [dict(witness('Stephen Guertin'), source_locator=reviewed['speaker_locator'])], package_id=package)
    author['record_sha_hex'] = reviewed['record_sha']
    if not changed:
        speaker['record_sha_hex'] = reviewed['speaker_record_sha']
    # Add corroborating names so the print passes the same roster test as in production.
    for row in (author, speaker):
        row['appearances'].extend(witness(n) for n in ('Robert Fischman', 'Rick Horton'))
    got = resolve(tmp_path, [author, speaker], [(package, event)], {package: facts()},
                  meetings=[(event, DAY, TITLE)], details=True)
    participants = {row['name']: (row['testified'], row['witness_type']) for row in got['resolved']}
    assert participants['Gary Frazer'] == ((None, None) if changed else (False, 'written_statement'))
    assert participants['Stephen Guertin'] == ((None, None) if changed else (True, None))


def test_compilation_panel_links_do_not_date_every_part_or_add_its_subcommittee(tmp_path):
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    # The committee identifies only the second event as a source of the file.
    # The first panel also appears in the volume and is linked by witness key.
    fixtures = {
        'package_meeting_links': "SELECT 'volume' AS package_id,unnest(make_array(1,2)) AS event_id",
        'meeting_transcript_links': "SELECT 'volume' AS package_id,2 AS event_id",
        'package_mods_facts': "SELECT 'volume' AS package_id",
        'saved_files': "SELECT 10 AS source_id, 'part' AS component",
        'source_annotations': "SELECT 10 AS source_id,'volume' AS package_id,arrow_cast(NULL,'List(Utf8)') AS meeting_keys",
        'document_packages': "SELECT 'part' AS component,'volume' AS package_id",
        'saved_recoveries': "SELECT '' AS component,'' AS id,'' AS original_url WHERE false",
        'effective_filenames': "SELECT '' AS input_id,'' AS filename WHERE false",
        'source_files': "SELECT '' AS body_sha,'' AS source_url,'' AS filename,0 AS source_id WHERE false",
        'document_metadata': "SELECT '' AS component,make_array('1') AS meeting_keys WHERE false",
        'document_witness_keys': "SELECT unnest(make_array('part','testimony')) AS component,make_array('a') AS witness_keys",
        'appearance_records_resolved': "SELECT 'a' AS witness_key,1 AS event_id",
        'meetings_resolved': """SELECT 1 AS event_id,date '2023-01-01' AS meeting_date,'house' AS chamber,118 AS congress,
            make_array(named_struct('system_code','hsag03')) AS committees
            UNION ALL SELECT 2,date '2023-05-02','house',118,make_array(named_struct('system_code','hsag15'))""",
    }
    steps = [dict(name=k, sql=v, materialize=True) for k,v in fixtures.items()]
    steps.append(dict(name='component_meeting_links',sql=sql('component-meeting-links'),materialize=True))
    result=run_job(tmp_path,engine,inputs=[],steps=steps,outputs=[],queries=[
        dict(name='links',sql='SELECT component,meeting_keys,cast(meeting_date AS VARCHAR) AS day,committee_keys FROM component_meeting_links ORDER BY component')])
    assert result['links'] == [
        dict(component='part',meeting_keys=['1','2'],day='2023-05-02',committee_keys=['hsag15']),
        dict(component='testimony',meeting_keys=['1'],day='2023-01-01',committee_keys=['hsag03']),
    ]


def test_capture_contexts_qualify_retained_mods_and_validated_zip_members(tmp_path):
    mods_retained = record('mods-ret', 'mods', [witness('Retained Witness')], package_id='CHRG-118hhrg55555')
    opaque = record('opaque', 'mods', [witness('Another Witness')], package_id='CHRG-118hhrg65432')
    mods_zip_ok = record('mods-zip-ok', 'mods', [witness('Zip Witness')])
    mods_zip_bad = record('mods-zip-bad', 'mods', [witness('Bad Zip Witness')], package_id='CHRG-118shrg88889')
    container_ok = hashlib.sha256(b'zip-ok').hexdigest()
    container_bad = hashlib.sha256(b'zip-bad').hexdigest()
    captures = [
        dict(sha_hex=opaque['record_sha_hex'], family='govinfo/mods', mode='fetch', outcome='stored',
             fidelity='retained-file', original_path='archive/response.bin',
             receipt_key='receipts/opaque.jsonl.gz', receipt_line=1, capture_index=0, run_id='ret-run'),
        dict(sha_hex=mods_retained['record_sha_hex'], family='documents', mode='fetch', outcome='stored',
             fidelity='retained-file', original_path='external-sources/govinfo/CHRG-118hhrg55555/mods.xml',
             receipt_key='receipts/ret.jsonl.gz', receipt_line=1, capture_index=0, run_id='ret-run'),
        dict(sha_hex=container_ok, family='documents', mode='fetch', complete=True, outcome='stored', http_status=200,
             expansion='expanded', url='https://www.govinfo.gov/content/pkg/CHRG-118shrg88888.zip',
             receipt_key='receipts/zip.jsonl.gz', receipt_line=1, capture_index=0, run_id='zip-run'),
        dict(sha_hex=mods_zip_ok['record_sha_hex'], family='documents', mode='retained_import', outcome='stored',
             url='https://www.govinfo.gov/content/pkg/CHRG-118shrg88888.zip',
             member_path='CHRG-118shrg88888/mods.xml',
             receipt_key='receipts/zip.jsonl.gz', receipt_line=1, capture_index=1, run_id='zip-run'),
        dict(sha_hex=container_bad, family='documents', mode='fetch', complete=False, outcome='stored', http_status=206,
             expansion='expanded', url='https://www.govinfo.gov/content/pkg/CHRG-118shrg88889.zip',
             receipt_key='receipts/zip.jsonl.gz', receipt_line=2, capture_index=0, run_id='zip-run'),
        dict(sha_hex=mods_zip_bad['record_sha_hex'], family='documents', mode='retained_import', outcome='stored',
             url='https://www.govinfo.gov/content/pkg/CHRG-118shrg88889.zip',
             member_path='CHRG-118shrg88889/mods.xml',
             receipt_key='receipts/zip.jsonl.gz', receipt_line=2, capture_index=1, run_id='zip-run'),
    ]
    result = resolve(tmp_path, [opaque, mods_retained, mods_zip_ok, mods_zip_bad], [], {}, capture_rows=captures, details=True)
    ctx_by_sha = {row['record_sha_hex']: row for row in result['capture_contexts']}
    obs_by_sha = {row['record_sha_hex']: row for row in result['observations']}

    # Retained MODS without URL classifies as 'mods' (not 'house_xml') and is qualified.
    assert ctx_by_sha[opaque['record_sha_hex']]['source'] == 'mods'
    assert ctx_by_sha[opaque['record_sha_hex']]['source_qualified'] is True
    assert ctx_by_sha[mods_retained['record_sha_hex']]['source'] == 'mods'
    assert ctx_by_sha[mods_retained['record_sha_hex']]['source_qualified'] is True
    assert obs_by_sha[mods_retained['record_sha_hex']]['package_id'] == 'CHRG-118hhrg55555'

    # Validated ZIP member is qualified and binds source_url, member_path, and package_id.
    assert ctx_by_sha[mods_zip_ok['record_sha_hex']]['source'] == 'mods'
    assert ctx_by_sha[mods_zip_ok['record_sha_hex']]['source_qualified'] is True
    assert obs_by_sha[mods_zip_ok['record_sha_hex']]['member_path'] == 'CHRG-118shrg88888/mods.xml'
    assert obs_by_sha[mods_zip_ok['record_sha_hex']]['source_url'] == 'https://www.govinfo.gov/content/pkg/CHRG-118shrg88888.zip'
    assert obs_by_sha[mods_zip_ok['record_sha_hex']]['package_id'] == 'CHRG-118shrg88888'

    # Unvalidated ZIP member stays unqualified and does not populate capture_contexts in appearance_observations.
    assert ctx_by_sha[mods_zip_bad['record_sha_hex']]['source_qualified'] is False
    assert obs_by_sha[mods_zip_bad['record_sha_hex']]['member_path'] is None
    assert obs_by_sha[mods_zip_bad['record_sha_hex']]['source_url'] is None


def test_senate_page_same_host_canonical_url_collapses_cms_alias_without_merging_query_or_directory_pages(tmp_path):
    """hpc-q8aj: WordPress/CMS duplicate alias URLs sharing a non-query same-committee
    <link rel=canonical> collapse to one page_key (both distinct-body and shared-body aliases),
    while ColdFusion ?ID= pages, generic directory canonicals, and cross-committee canonicals stay separate."""
    day = '2026-12-03'
    meeting_title = 'Oversight hearings to examine United States export controls.'
    page_title = "Protecting America's AI Advantage: Oversight of U.S. Export Controls"
    canon_url = 'https://www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/'
    alias_url = 'https://www.banking.senate.gov/hearings/hearings-protecting-americas-ai-advantage-oversight-of-us-export-controls/'
    meetings = ((338900, day, meeting_title, False, 'senate', 'ssbk00'),)

    # 1. Distinct bodies at canonical and duplicate alias URL both link when alias declares canonical.
    rec_canon = record('banking-canon', 'senate_page', [witness('Jane Export')], context_url=canon_url)
    rec_alias = record('banking-alias', 'senate_page', [witness('Jane Export')], context_url=alias_url)
    pages = [dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day)
             for r in (rec_canon, rec_alias)]
    canonicals = [dict(record_sha_hex=r['record_sha_hex'], canonical_url=canon_url) for r in (rec_canon, rec_alias)]
    linked = resolve(tmp_path / 'distinct', [rec_canon, rec_alias], [], {}, meetings=meetings,
                     pages=pages, canonicals=canonicals, details=True)
    assert {(r['record_sha_hex'], r['event_id']) for r in linked['senate_links']} == {
        (rec_canon['record_sha_hex'], 338900), (rec_alias['record_sha_hex'], 338900)}

    # 2. Same body captured at both canonical and alias URL keeps canonical page_key alongside an older copy.
    rec_old = record('banking-old', 'senate_page', [witness('Jane Export')], context_url=canon_url)
    captures = [
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=canon_url, sha_hex=rec_canon['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=alias_url, sha_hex=rec_canon['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=canon_url, sha_hex=rec_old['record_sha_hex']),
    ]
    shared = resolve(
        tmp_path / 'shared-body', [rec_old, rec_canon], [], {}, meetings=meetings, capture_rows=captures,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day)
               for r in (rec_old, rec_canon)],
        canonicals=[dict(record_sha_hex=rec_canon['record_sha_hex'], canonical_url=canon_url)],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in shared['senate_links']} == {
        (rec_old['record_sha_hex'], 338900), (rec_canon['record_sha_hex'], 338900)}

    # 3. ColdFusion ?ID= pages sharing a slug canonical (SBC pattern) must NOT collapse.
    sbc_a = record('sbc-a', 'senate_page', [witness('Alice Small')],
                   context_url='https://www.sbc.senate.gov/public/index.cfm/hearings?ID=1111')
    sbc_b = record('sbc-b', 'senate_page', [witness('Bob Small')],
                   context_url='https://www.sbc.senate.gov/public/index.cfm/hearings?ID=2222')
    sbc_res = resolve(
        tmp_path / 'sbc-query', [sbc_a, sbc_b], [], {},
        meetings=((9201, day, 'Small Business Committee Business Meeting', False, 'senate', 'sssb00'),),
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title='Small Business Committee Business Meeting', content_date=day)
               for r in (sbc_a, sbc_b)],
        canonicals=[dict(record_sha_hex=r['record_sha_hex'],
                         canonical_url='https://www.sbc.senate.gov/public/index.cfm/2026/12/business-meeting')
                    for r in (sbc_a, sbc_b)],
        details=True,
    )
    assert sbc_res['senate_links'] == []

    # 4. Root-relative, fragment-bearing, protocol-relative, and same-committee host-alias canonicals collapse;
    # generic listing directories, query-bearing, cross-committee, off-host base_href, and directory-relative canonicals are ignored.
    for case, good_canon in [
        ('root-relative', '/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/'),
        ('fragment', canon_url + '#witnesses'),
        ('proto-relative', '//www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/'),
    ]:
        ok = resolve(
            tmp_path / case, [rec_canon, rec_alias], [], {}, meetings=meetings, pages=pages,
            canonicals=[dict(record_sha_hex=r['record_sha_hex'], canonical_url=good_canon) for r in (rec_canon, rec_alias)],
            details=True,
        )
        assert {(r['record_sha_hex'], r['event_id']) for r in ok['senate_links']} == {
            (rec_canon['record_sha_hex'], 338900), (rec_alias['record_sha_hex'], 338900)}, case

    ag_a = record('ag-a', 'senate_page', [witness('Sam Farm')],
                  context_url='https://www.ag.senate.gov/hearings/farm-bill-review')
    ag_b = record('ag-b', 'senate_page', [witness('Sam Farm')],
                  context_url='https://www.agriculture.senate.gov/hearings/hearings-farm-bill-review')
    ag_res = resolve(
        tmp_path / 'ag-host-alias', [ag_a, ag_b], [], {},
        meetings=((9202, day, 'Farm Bill Review Hearing', False, 'senate', 'ssaf00'),),
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title='Farm Bill Review Hearing', content_date=day)
               for r in (ag_a, ag_b)],
        canonicals=[dict(record_sha_hex=r['record_sha_hex'],
                         canonical_url='https://www.agriculture.senate.gov/hearings/farm-bill-review')
                    for r in (ag_a, ag_b)],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in ag_res['senate_links']} == {
        (ag_a['record_sha_hex'], 9202), (ag_b['record_sha_hex'], 9202)}

    for case, bad_canon, base_href in [
        ('generic-dir', 'https://www.banking.senate.gov/hearings/', None),
        ('banking-dir', 'https://www.banking.senate.gov/hearings/witness-list', None),
        ('banking-witness-dir', 'https://www.banking.senate.gov/hearings/witness-directory/', None),
        ('banking-transcripts-dir', 'https://www.banking.senate.gov/hearings/transcripts/', None),
        ('committee-activity-dir', 'https://www.banking.senate.gov/committee-activity/hearings', None),
        ('calendar-dir', 'https://www.banking.senate.gov/public/index.cfm/hearings-calendar', None),
        ('query-canon', canon_url + '?foo=1', None),
        ('empty-query-canon', canon_url + '?', None),
        ('other-comm', 'https://www.finance.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/', None),
        ('proto-other-comm', '//www.finance.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/', None),
        ('dir-relative', 'hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/', None),
        ('off-host-base', '/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/', 'https://www.finance.senate.gov/'),
    ]:
        res = resolve(
            tmp_path / case, [rec_canon, rec_alias], [], {}, meetings=meetings, pages=pages,
            canonicals=[dict(record_sha_hex=r['record_sha_hex'], canonical_url=bad_canon, base_href=base_href)
                        for r in (rec_canon, rec_alias)],
            details=True,
        )
        assert res['senate_links'] == [], case


def test_senate_page_canonical_components_collapse_flipped_and_renamed_aliases_without_cross_date_or_listing_bridges(tmp_path):
    """hpc-q8aj: Symmetric/transitive canonical equivalence per (parent_committee, page_date) collapses
    temporarily flipped canonicals (event 338900: A->B on earlier capture, B->A on later capture),
    historical slug renames with uncanonicalized copies, and multi-hop rename chains, while never
    bridging across dates, generic listing paths, or multi-path bodies."""
    day = '2026-12-03'
    other_day = '2026-12-17'
    meeting_title = 'Oversight hearings to examine United States export controls.'
    page_title = "Protecting America's AI Advantage: Oversight of U.S. Export Controls"
    url_a = 'https://www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls/'
    url_b = 'https://www.banking.senate.gov/hearings/hearings-protecting-americas-ai-advantage-oversight-of-us-export-controls/'
    url_c = 'https://www.banking.senate.gov/hearings/oversight-us-export-controls-ai/'
    meetings = ((338900, day, meeting_title, False, 'senate', 'ssbk00'),)

    # 1. Exact Banking 338900 flip-flop: pre-WP copy at A (no canonical), WP copy at A (canonical A),
    # temporarily flipped WP copy at A (canonical B), and later capture at B (canonical A) all link.
    rec_pre = record('flip-pre', 'senate_page', [witness('Jensen Huang')], context_url=url_a.rstrip('/'))
    rec_wp = record('flip-wp', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_flip = record('flip-ab', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_b = record('flip-ba', 'senate_page', [witness('Jensen Huang')], context_url=url_b)
    flip_recs = [rec_pre, rec_wp, rec_flip, rec_b]
    flip_res = resolve(
        tmp_path / 'flip-flop', flip_recs, [], {}, meetings=meetings,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day) for r in flip_recs],
        canonicals=[
            dict(record_sha_hex=rec_wp['record_sha_hex'], canonical_url=url_a),
            dict(record_sha_hex=rec_flip['record_sha_hex'], canonical_url=url_b),
            dict(record_sha_hex=rec_b['record_sha_hex'], canonical_url=url_a),
        ],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in flip_res['senate_links']} == {
        (r['record_sha_hex'], 338900) for r in flip_recs}

    # 2. One-way historical rename A -> B: old uncanonicalized A, renamed A (canonical B), and
    # uncanonicalized B all collapse into one component instead of splitting A from B.
    rec_old_a = record('ren-old-a', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_ren_a = record('ren-a-to-b', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_raw_b = record('ren-raw-b', 'senate_page', [witness('Jensen Huang')], context_url=url_b)
    ren_recs = [rec_old_a, rec_ren_a, rec_raw_b]
    ren_res = resolve(
        tmp_path / 'historical-rename', ren_recs, [], {}, meetings=meetings,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day) for r in ren_recs],
        canonicals=[dict(record_sha_hex=rec_ren_a['record_sha_hex'], canonical_url=url_b)],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in ren_res['senate_links']} == {
        (r['record_sha_hex'], 338900) for r in ren_recs}

    # 3. Transitive 3-hop chain A -> B -> C collapses A, B, and C.
    rec_c1 = record('chain-a', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_c2 = record('chain-b', 'senate_page', [witness('Jensen Huang')], context_url=url_b)
    rec_c3 = record('chain-c', 'senate_page', [witness('Jensen Huang')], context_url=url_c)
    chain_recs = [rec_c1, rec_c2, rec_c3]
    chain_res = resolve(
        tmp_path / 'chain-3', chain_recs, [], {}, meetings=meetings,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day) for r in chain_recs],
        canonicals=[
            dict(record_sha_hex=rec_c1['record_sha_hex'], canonical_url=url_b),
            dict(record_sha_hex=rec_c2['record_sha_hex'], canonical_url=url_c),
        ],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in chain_res['senate_links']} == {
        (r['record_sha_hex'], 338900) for r in chain_recs}

    # 4. Cross-date isolation: alias edge (A, B) on 2026-12-03 must NOT merge A and B on 2026-12-17.
    rec_d3_a = record('d3-a', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_d17_a = record('d17-a', 'senate_page', [witness('Alice Control')], context_url=url_a)
    rec_d17_b = record('d17-b', 'senate_page', [witness('Bob Control')], context_url=url_b)
    xd_recs = [rec_d3_a, rec_d17_a, rec_d17_b]
    xd_res = resolve(
        tmp_path / 'cross-date', xd_recs, [], {},
        meetings=((338900, day, meeting_title, False, 'senate', 'ssbk00'),
                  (338964, other_day, meeting_title, False, 'senate', 'ssbk00')),
        pages=[
            dict(body_hex=rec_d3_a['record_sha_hex'], status='completed', title=page_title, content_date=day),
            dict(body_hex=rec_d17_a['record_sha_hex'], status='completed', title=page_title, content_date=other_day),
            dict(body_hex=rec_d17_b['record_sha_hex'], status='completed', title=page_title, content_date=other_day),
        ],
        canonicals=[dict(record_sha_hex=rec_d3_a['record_sha_hex'], canonical_url=url_b)],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in xd_res['senate_links']} == {
        (rec_d3_a['record_sha_hex'], 338900)}

    # 5a. Listing path cannot adopt a specific hearing's canonical to inherit its event_id (asymmetric leak test):
    # even when only one winning hearing exists on the date, captures at /hearings/markups/ or /hearings/
    # declaring canonical url_a must NOT merge into url_a's page_key or inherit event 338900.
    for case, listing_url in [
        ('listing-markups-no-inherit', 'https://www.banking.senate.gov/hearings/markups/'),
        ('listing-root-no-inherit', 'https://www.banking.senate.gov/hearings/'),
    ]:
        rec_win = record(case + '-win', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
        rec_dir = record(case + '-dir', 'senate_page', [witness('Stray Witness')], context_url=listing_url)
        asym_res = resolve(
            tmp_path / case, [rec_win, rec_dir], [], {}, meetings=meetings,
            pages=[
                dict(body_hex=rec_win['record_sha_hex'], status='completed', title=page_title, content_date=day),
                dict(body_hex=rec_dir['record_sha_hex'], status='completed', title='Hearings', content_date=day),
            ],
            canonicals=[
                dict(record_sha_hex=rec_win['record_sha_hex'], canonical_url=url_a),
                dict(record_sha_hex=rec_dir['record_sha_hex'], canonical_url=url_a),
            ],
            details=True,
        )
        assert {(r['record_sha_hex'], r['event_id']) for r in asym_res['senate_links']} == {
            (rec_win['record_sha_hex'], 338900)}, case

    # 5b. Listing path cannot bridge two distinct hearings: copies captured at /hearings/markups pointing
    # to url_a and url_b must NOT emit bridge edges merging url_a and url_b.
    listing_url = 'https://www.banking.senate.gov/hearings/markups/'
    rec_m1 = record('list-bridge-1', 'senate_page', [witness('Alice Export')], context_url=listing_url)
    rec_m2 = record('list-bridge-2', 'senate_page', [witness('Bob Export')], context_url=listing_url)
    rec_h1 = record('list-h1', 'senate_page', [witness('Alice Export')], context_url=url_a)
    rec_h2 = record('list-h2', 'senate_page', [witness('Bob Export')], context_url=url_b)
    lb_recs = [rec_m1, rec_m2, rec_h1, rec_h2]
    lb_res = resolve(
        tmp_path / 'listing-no-bridge', lb_recs, [], {}, meetings=meetings,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day) for r in lb_recs],
        canonicals=[
            dict(record_sha_hex=rec_m1['record_sha_hex'], canonical_url=url_a),
            dict(record_sha_hex=rec_m2['record_sha_hex'], canonical_url=url_b),
        ],
        details=True,
    )
    assert lb_res['senate_links'] == []

    # 6a. Multi-path body (raw_page_key = body:<sha>, raw_key_specific = FALSE) captured at specific paths
    # {url_a, url_b} declaring canonical url_a joins a non-empty component {url_a, url_b} emitted by single-path copies.
    rec_comp_a = record('multi-comp-a', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    rec_comp_b = record('multi-comp-b', 'senate_page', [witness('Jensen Huang')], context_url=url_b)
    rec_comp_multi = record('multi-comp-shared', 'senate_page', [witness('Jensen Huang')], context_url=url_a)
    comp_multi_caps = [
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_a, sha_hex=rec_comp_a['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_b, sha_hex=rec_comp_b['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_a, sha_hex=rec_comp_multi['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_b, sha_hex=rec_comp_multi['record_sha_hex']),
    ]
    comp_multi_recs = [rec_comp_a, rec_comp_b, rec_comp_multi]
    comp_multi_res = resolve(
        tmp_path / 'multi-joins-nonempty-comp', comp_multi_recs, [], {}, meetings=meetings,
        capture_rows=comp_multi_caps,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day)
               for r in comp_multi_recs],
        canonicals=[
            dict(record_sha_hex=rec_comp_a['record_sha_hex'], canonical_url=url_b),
            dict(record_sha_hex=rec_comp_multi['record_sha_hex'], canonical_url=url_a),
        ],
        details=True,
    )
    assert {(r['record_sha_hex'], r['event_id']) for r in comp_multi_res['senate_links']} == {
        (r['record_sha_hex'], 338900) for r in comp_multi_recs}

    # 6b. Multi-path body (raw_page_key = body:<sha>) declaring canonical url_a must NOT bridge url_b into url_a.
    rec_multi = record('multi-ab', 'senate_page', [witness('Alice Export')], context_url=url_a)
    rec_other_b = record('only-b', 'senate_page', [witness('Bob Export')], context_url=url_b)
    multi_caps = [
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_a, sha_hex=rec_multi['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_b, sha_hex=rec_multi['record_sha_hex']),
        dict(mode='fetch', family='senate/pages', complete=True, outcome='stored', http_status=200,
             url=url_b, sha_hex=rec_other_b['record_sha_hex']),
    ]
    multi_res = resolve(
        tmp_path / 'multi-no-bridge', [rec_multi, rec_other_b], [], {}, meetings=meetings,
        capture_rows=multi_caps,
        pages=[dict(body_hex=r['record_sha_hex'], status='completed', title=page_title, content_date=day)
               for r in (rec_multi, rec_other_b)],
        canonicals=[dict(record_sha_hex=rec_multi['record_sha_hex'], canonical_url=url_a)],
        details=True,
    )
    assert multi_res['senate_links'] == []


def test_senate_page_canonicals_sql_keeps_single_head_links_canonical_only(tmp_path):
    """senate-page-canonicals.sql selects only a unique completed/partial html_metadata head_links canonical URL."""
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    sha_ok = '11' * 32
    sha_dup = '22' * 32
    sha_og_only = '33' * 32
    sha_partial = '44' * 32
    sha_error = '55' * 32
    fields_type = list_of(struct(field='Utf8', value='Utf8'))
    inputs = [
        json_input(tmp_path, 'senate_page_records', [
            dict(record_sha_hex=s) for s in (sha_ok, sha_dup, sha_og_only, sha_partial, sha_error)
        ], record_sha_hex='Utf8'),
        json_input(tmp_path, 'selected_readings_raw', [
            dict(body_hex=sha_ok, parser='html_metadata', status='completed', base_href='https://www.banking.senate.gov/', fields=[
                dict(field='fact:declared_url /head_links/1/href', value='\n  https://www.banking.senate.gov/hearings/ok/ \t'),
                dict(field='fact:declared_url /head_links/2/href', value='https://www.banking.senate.gov/hearings/ok/'),
                dict(field='fact:declared_url /head_links/3/href', value=' \r\n\t '),
                dict(field='fact:declared_url /formats/opengraph/items/0/properties/3/1', value='https://www.banking.senate.gov/hearings/other/'),
            ]),
            dict(body_hex=sha_dup, parser='html_metadata', status='completed', base_href=None, fields=[
                dict(field='fact:declared_url /head_links/1/href', value='https://www.banking.senate.gov/hearings/a/'),
                dict(field='fact:declared_url /head_links/2/href', value='https://www.banking.senate.gov/hearings/b/'),
            ]),
            dict(body_hex=sha_og_only, parser='html_metadata', status='completed', base_href=None, fields=[
                dict(field='fact:declared_url /formats/opengraph/items/0/properties/3/1', value='https://www.banking.senate.gov/hearings/og/'),
            ]),
            dict(body_hex=sha_partial, parser='html_metadata', status='partial', base_href=None, fields=[
                dict(field='fact:declared_url /head_links/0/href', value='https://www.banking.senate.gov/hearings/partial-ok/'),
            ]),
            dict(body_hex=sha_error, parser='html_metadata', status='error', base_href=None, fields=[
                dict(field='fact:declared_url /head_links/0/href', value='https://www.banking.senate.gov/hearings/err/'),
            ]),
        ], body_hex='Utf8', parser='Utf8', status='Utf8', base_href='Utf8', fields=fields_type),
    ]
    steps = [
        dict(name='senate_page_records_typed', sql="SELECT record_sha_hex,arrow_cast(decode(record_sha_hex,'hex'),'FixedSizeBinary(32)') AS sha256 FROM senate_page_records", materialize=True),
        dict(name='selected_readings', sql="SELECT arrow_cast(decode(body_hex,'hex'),'FixedSizeBinary(32)') AS body_sha,parser,status,base_href,fields FROM selected_readings_raw", materialize=True),
    ]
    sql_text = sql('senate-page-canonicals').replace('FROM senate_page_records', 'FROM senate_page_records_typed')
    res = run_job(tmp_path, engine, inputs=inputs, steps=steps, outputs=[],
                  queries=[dict(name='out', sql=sql_text + ' ORDER BY record_sha_hex')])
    assert res['out'] == [
        dict(record_sha_hex=sha_ok, canonical_url='https://www.banking.senate.gov/hearings/ok/', base_href='https://www.banking.senate.gov/'),
        dict(record_sha_hex=sha_partial, canonical_url='https://www.banking.senate.gov/hearings/partial-ok/', base_href=None),
    ]
