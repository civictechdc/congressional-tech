"""Phase-2 entity resolution, spicy-regs projections, and generation pinning."""
from copy import deepcopy
from datetime import date
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.lake import appearance_records as ar_lake, filenames, meeting_records as mr_lake, readings
from congress_api.lake.capture_staging import stage_captures
from congress_api.retention.provenance import parquet_output, run_job
from docspec_client.client import NativeDatasets

from archive_job_fixture import SPICY_GENERATIONS, spicy_input


def _stage_raw_fixture(tmp_path, engine, capture_specs):
    raw = tmp_path / 'raw'
    raw.mkdir()
    rows = []
    for spec in capture_specs:
        data = spec['data']
        fmt = spec.get('format', 'html')
        compress = spec.get('compress', fmt in ('html', 'xml', 'json', 'vtt', 'm3u8'))
        stored = gzip.compress(data, mtime=0) if compress else data
        digest = hashlib.sha256(data).hexdigest()
        suffix = '.gz' if compress else spec.get('suffix', '')
        key = f'bodies/sha256/{digest[:2]}/{digest}{suffix}'
        path = raw / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(stored)
        url = spec['url']
        rows.append(dict(
            writer=dict(job='fixture', commit='a' * 40),
            run_id='fixture',
            mode='fetch',
            family=spec.get('family', 'documents'),
            outcome='stored',
            requested_url=spec.get('requested_url', url),
            url=url,
            response_headers=spec.get('headers', {}),
            http_status=200,
            complete=True,
            retrieved_at=spec.get('retrieved_at', '2026-10-27T12:00:00Z'),
            captures=[dict(
                sha256=digest,
                bytes=len(data),
                media_type=spec.get('media_type', 'text/html' if fmt == 'html' else 'application/pdf'),
                fidelity='exact-bytes',
                sniffed_format=fmt,
                sniff_version=readings.current_version('sniff'),
                intact=True if fmt == 'pdf' else None,
                stored_suffix=suffix,
                stored_bytes=len(stored),
                stored_md5=hashlib.md5(stored).hexdigest(),
                context_url=spec.get('context_url'),
            )],
        ))
    receipt = raw / 'receipts/documents/2026-10-27/slice.jsonl.gz'
    receipt.parent.mkdir(parents=True, exist_ok=True)
    encoded = gzip.compress((''.join(json.dumps(r) + '\n' for r in rows)).encode(), mtime=0)
    receipt.write_bytes(encoded)
    qualification = tmp_path / 'receipt-pin.json'
    qualification.write_text(json.dumps(dict(
        path=str(receipt),
        size=len(encoded),
        sha256=hashlib.sha256(encoded).hexdigest(),
        producer='fixture creation',
    )))
    captures = stage_captures(
        [dict(key=receipt.relative_to(raw).as_posix(), path=str(receipt), qualification=str(qualification))],
        engine=engine,
        work=tmp_path / 'capture-stage',
    ) / 'captures.parquet'
    inventory = tmp_path / 'inventory'
    inventory.mkdir()
    run_job(
        inventory,
        engine,
        inputs=[dict(name='captures', kind='parquet', path=str(captures))],
        steps=[],
        outputs=[parquet_output(
            inventory,
            'bodies',
            """SELECT DISTINCT sha256 AS body_sha,
            'bodies/sha256/'||substr(encode(sha256,'hex'),1,2)||'/'||encode(sha256,'hex')||stored_suffix AS physical_key,
            'bodies/sha256/'||substr(encode(sha256,'hex'),1,2)||'/'||encode(sha256,'hex')||stored_suffix AS relative_path,
            stored_bytes FROM captures WHERE sha256 IS NOT NULL""",
            ['body_sha'],
        )],
    )
    # Page readings for every page format a fixture stores; the model requires each at its pinned version.
    page_formats = ['html'] + sorted({spec['format'] for spec in capture_specs} & {'xml', 'json'})
    has_gpo_mods = any(spec.get('format') == 'xml' and str(spec.get('url', '')).lower().endswith('/mods.xml') for spec in capture_specs)
    if has_gpo_mods:
        page_formats.append('gpo_mods')
    staged_pages = [readings.stage(
        captures=captures,
        body_inventory=inventory / 'bodies.parquet',
        local_root=raw,
        engine=engine,
        work=tmp_path / ('reading-stage' if parser == 'html' else f'reading-stage-{parser}'),
        decided_at='2026-10-27T12:00:00Z',
        parser=parser,
    )['readings'] for parser in page_formats]
    page_readings = staged_pages[0]
    if len(staged_pages) > 1:
        page_readings = tmp_path / 'page-readings.parquet'
        pq.write_table(pa.concat_tables([pq.read_table(path) for path in staged_pages]), page_readings)
    names = filenames.stage(
        captures=captures,
        recovery_files=(),
        engine=engine,
        work=tmp_path / 'filename-stage',
        decided_at='2026-10-27T12:00:00Z',
    )
    return dict(
        captures=captures,
        readings=page_readings,
        filename_readings=names['readings'],
        parser_versions={
            **{p: readings.current_version(p) for p in ['sniff', 'html', 'xml', 'json', *(['gpo_mods'] if has_gpo_mods else [])]},
            'meeting_records': mr_lake.current_versions(),
            'appearance_records': ar_lake.current_versions(),
        },
        catalog_version=names['catalog_version'],
    )


def test_phase2_entities_meetings_witnesses_recordings_and_spicy_projections(tmp_path):
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    hearing_html = (
        b'<html><head><title>Hearing on H.R. 1234 and PN123</title></head><body><p>'
        + b'Substantive committee hearing record for H.R. 1234 and PN 123. ' * 60
        + b'</p>'
        + b'<a href="https://docs.house.gov/meetings/AG/AG00/20230510/115538/HHRG-118-AG00-Wstate-SmithJ-20230510.pdf">Witness Statement</a>'
        + b'<a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ">Hearing Video</a>'
        + b'</body></html>'
    )
    pdf_bytes = b'%PDF-1.7\nwitness statement bytes\n%%EOF\n'
    chrg_pdf_bytes = b'%PDF-1.7\nprinted hearing transcript bytes\n%%EOF\n'
    vtt_old = b'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nOld caption track\n'
    vtt_new = b'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nNew caption track\n'
    vtt_asr = b'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nAuto caption track\n'
    m3u8_bytes = b'#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:12.0,\ntext_1_00001.vtt\n#EXT-X-ENDLIST\n'
    master_bytes = b'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,URI="text_1.m3u8"\n'
    caption_segment = b'WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:183000\n\n00:00:01.000 --> 00:00:02.000\nSegment cue\n'
    complete_english = b'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nIndependent complete English captions\n'
    complete_spanish = b'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nPista completa independiente en espanol\n'
    placeholder_caption = b'WEBVTT\n\n'
    unkeyed_playlist = (b'#EXTM3U\n#EXTINF:12.0,\n'
        b'https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/unkeyed-child.vtt\n')
    segment_bytes = b'G@\x00\x10' + bytes(184)
    # One retained YouTube cache file on a directory channel: a video whose own text names event 115538,
    # and an upload naming no meeting. The Explorer build parses it through the real video_records parser.
    youtube_cache = json.dumps({
        'youtube_channels': {'0': dict(handle='@AgRepublicans', channelId='UCWtWf-QUTnJ-UMP5ZNWVB5Q',
                                      title='House Agriculture Committee Republicans', uploads_scan_complete=True)},
        'youtube_videos_@AgRepublicans': {
            '0': dict(videoId='agHearing01', channelId='UCWtWf-QUTnJ-UMP5ZNWVB5Q', title='Hearing on the farm economy',
                      description='House Agriculture hearing. Event ID: 115538', publishedAt='2023-05-10T18:00:00Z',
                      duration='5400', available=True, caption=True),
            # Collect the captioned YouTube upload too, so it has a video parent.
            '2': dict(videoId='dQw4w9WgXcQ', title='Fixture hearing', duration='3600'),
            '1': dict(videoId='agUpload02', channelId='UCWtWf-QUTnJ-UMP5ZNWVB5Q', title='Chairman remarks on the farm bill',
                      description='Weekly update.', publishedAt='2023-05-12T15:00:00Z', duration='120', available=True,
                      caption=False)}}).encode()

    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(
            url='https://www.congress.gov/118/meeting/house/115538/overview.html',
            data=hearing_html,
            format='html',
            family='congress/meetings',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
        dict(
            url='https://docs.house.gov/meetings/AG/AG00/20230510/115538/HHRG-118-AG00-Wstate-SmithJ-20230510.pdf',
            data=pdf_bytes,
            format='pdf',
            compress=False,
            family='documents',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
        # Only the House meeting record's own file list names this report's meeting (ct-66ns).
        dict(
            url='https://docs.house.gov/billsthisweek/20170515/BILLS-115hr1-RCP115-1.pdf',
            data=b'%PDF-1.7\nrules committee print bytes\n%%EOF\n',
            format='pdf',
            compress=False,
            family='documents',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
        dict(
            url='https://www.govinfo.gov/content/pkg/CHRG-118hhrg55555/pdf/CHRG-118hhrg55555.pdf',
            data=chrg_pdf_bytes,
            format='pdf',
            compress=False,
            family='documents',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
        # The same package's HTML, listed apart from its PDF: still one transcript entry.
        dict(
            url='https://www.govinfo.gov/content/pkg/CHRG-118hhrg55555/html/CHRG-118hhrg55555.htm',
            data=b'<html><head><title>Printed hearing</title></head><body><pre>' + b'Printed hearing transcript text. ' * 60 + b'</pre></body></html>',
            format='html',
            family='documents',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
        dict(
            url='https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en&fmt=vtt',
            data=vtt_old,
            format='vtt',
            media_type='text/vtt',
            family='youtube/captions',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
        dict(
            url='https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en&fmt=vtt',
            data=vtt_new,
            format='vtt',
            media_type='text/vtt',
            family='youtube/captions',
            retrieved_at='2023-05-21T12:00:00Z',
        ),
        dict(
            url='https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en&kind=asr&fmt=vtt',
            data=vtt_asr,
            format='vtt',
            media_type='text/vtt',
            family='youtube/captions',
            retrieved_at='2023-05-21T12:00:00Z',
        ),
        dict(
            url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/text_1.m3u8',
            data=m3u8_bytes,
            format='m3u8',
            media_type='application/vnd.apple.mpegurl',
            family='senate/captions',
            retrieved_at='2023-05-21T12:00:00Z',
        ),
        dict(
            url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/master.m3u8',
            data=master_bytes, format='m3u8', media_type='application/vnd.apple.mpegurl',
            family='senate/captions', retrieved_at='2023-05-22T12:00:00Z',
        ),
        dict(
            requested_url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/text_1_00001.vtt',
            url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/redirected.vtt',
            data=caption_segment, format='vtt', media_type='text/vtt', family='senate/captions',
            retrieved_at='2023-05-22T12:00:00Z',
        ),
        # Complete direct tracks are independent of the same recording's English/live playlist.
        dict(url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/captions/en/complete.vtt',
            data=complete_english,format='vtt',media_type='text/vtt',family='senate/captions',retrieved_at='2023-05-23T12:00:00Z'),
        dict(url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/captions/es/complete.vtt',
            data=complete_spanish,format='vtt',media_type='text/vtt',family='senate/captions',retrieved_at='2023-05-23T12:00:00Z'),
        # The producer's placeholder rule is based on this body's 101 distinct capture contexts.
        *[dict(url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/placeholder.vtt',
            context_url=f'https://fixture.test/caption-context/{i}',data=placeholder_caption,format='vtt',
            media_type='text/vtt',family='senate/captions',retrieved_at='2023-05-24T12:00:00Z') for i in range(101)],
        dict(
            url='https://www.senate.gov/captions/unkeyed.m3u8',
            data=unkeyed_playlist, format='m3u8', media_type='application/vnd.apple.mpegurl',
            family='senate/captions', retrieved_at='2023-05-22T12:00:00Z',
        ),
        dict(
            url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/unkeyed-child.vtt',
            data=caption_segment.replace(b'Segment cue', b'Unkeyed parent'),
            format='vtt', media_type='text/vtt',
            family='senate/captions', retrieved_at='2023-05-22T12:00:00Z',
        ),
        # A later generic route supplies the same bytes and cannot replace the live label.
        dict(
            url='https://www.senate.gov/streams/ag051023/text_1.m3u8',
            data=m3u8_bytes, format='m3u8', media_type='application/vnd.apple.mpegurl',
            family='senate/captions', retrieved_at='2023-05-23T12:00:00Z',
        ),
        # A stream segment is media, never a track or a document (annex §2), even when fetched.
        dict(
            url='https://www-senate-gov-media-srs.akamaized.net/hls/live/2034567/ag/ag051023/master0.ts',
            data=segment_bytes,
            format='other',
            media_type='video/MP2T',
            compress=False,
            family='senate/players',
            retrieved_at='2023-05-22T12:00:00Z',
        ),
        # Legacy segment rows carry no media type (green-e1: three 206 MP2T samples); the segment
        # registry's extension classifies them as media.
        dict(
            url='https://www-senate-gov-msl3archive.akamaized.net/ag/ag051023_1/master0.ts',
            data=segment_bytes + b'legacy',
            format='other',
            media_type=None,
            compress=False,
            family='senate/players',
            retrieved_at='2023-05-22T12:00:00Z',
        ),
        # A newer empty caption body is a failed attempt, not a track (ct-fh62).
        dict(
            url='https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en&fmt=vtt',
            data=b'',
            format='empty',
            media_type='text/vtt',
            family='youtube/captions',
            retrieved_at='2023-05-22T12:00:00Z',
        ),
        dict(
            url='https://raw.githubusercontent.com/example/pipeline-data/main/youtube/youtube_1.json',
            data=youtube_cache,
            format='json',
            media_type='application/json',
            family='pipeline-data',
            retrieved_at='2023-05-21T12:00:00Z',
        ),
    ])

    meeting_records = [
        # congress_gov older record for 115538 (should lose to newer congress_gov and house_xml)
        dict(
            record_sha='22' * 32,
            source='congress_gov',
            meetings=[dict(
                event_id='115538',
                chamber='house',
                congress=118,
                session=1,
                updated='2023-05-09T10:00:00Z',
                title='Stale Congress.gov Title',
                meeting_date='2023-05-09',
                meeting_type='Hearing',
                status='Scheduled',
                document_references=[
                    dict(collection='meetingDocuments',ordinal=0,url=None,
                         role=None,format=None,description=None,name='Earlier agenda entry'),
                ],
                sittings=[],
                committees=[dict(system_code='HSAG00', role='host')],
                subject_keys=['118-hr-9999'],
                transcript_jackets=['99999'],
                videos=[],
            )],
        ),
        # congress_gov newer record for 115538 (provides transcript_jackets and videos where house_xml is empty)
        dict(
            record_sha='11' * 32,
            source='congress_gov',
            meetings=[dict(
                event_id='115538',
                chamber='house',
                congress=118,
                session=1,
                updated='2023-05-11T10:00:00Z',
                title='Congress.gov Title',
                meeting_date='2023-05-11',
                meeting_type='Markup',
                status='Scheduled',
                sittings=[],
                committees=[dict(system_code='HSAG00', role='host')],
                subject_keys=['118-hr-1234'],
                transcript_jackets=['55555'],
                document_urls=['https://www.congress.gov/112/meeting/house/100031/documents/CHRG-112hhrg72212.pdf'],
                document_references=[
                    dict(collection='meetingDocuments',ordinal=0,
                         url='https://www.congress.gov/112/meeting/house/100031/documents/CHRG-112hhrg72212.pdf',
                         role='Support Document',format='PDF',description=None,name='Printed Hearing Record'),
                    dict(collection='witnessDocuments',ordinal=1,
                         url='https://www.congress.gov/112/meeting/house/100031/documents/CHRG-112hhrg72212.pdf',
                         role='Witness Statement',format=None,description='Witness supplied',name=None),
                    dict(collection='witnessDocuments',ordinal=2,url=None,
                         role='Hearing Record',format=None,description='File not linked',name=None),
                    dict(collection='witnessDocuments',ordinal=3,url=None,
                         role='Bill',format=None,description=None,name='Agenda entry'),
                ],
                videos=[
                    dict(title='YouTube Stream', url='https://youtu.be/dQw4w9WgXcQ', video_key=None),
                    dict(title='Senate ISVP', url='https://www.senate.gov/isvp/?comm=ag&filename=ag051023', video_key=None),
                ],
            )],
        ),
        # house_xml record for 115538 (priority 1: wins scalar fields & non-empty arrays)
        dict(
            record_sha='33' * 32,
            source='house_xml',
            meetings=[dict(
                event_id='115538',
                chamber='House',
                congress=118,
                session=1,
                updated='2023-05-10T14:00:00Z',
                title='House XML Official Title',
                meeting_date='2023-05-10',
                meeting_type='Hearing',
                status='Rescheduled',
                document_urls=['http://docs.house.gov/billsthisweek/20170515/BILLS-115hr1-RCP115-1.pdf'],
                sittings=[dict(start='2023-05-10T14:00:00Z', end='2023-05-10T16:00:00Z', room='1300', building='LHOB', address='Washington, DC')],
                committees=[dict(system_code='HSAG00', role='primary')],
                subject_keys=['118-HR-1234', '118-pn-123'],
                transcript_jackets=[],
                videos=[],
            )],
        ),
    ]

    appearance_records = [
        # house_xml appearance for meeting 115538 (priority 1: wins over congress_gov and mods on meeting:115538).
        # Like the retained lists of ct-x78c it has no meeting-id: its own document link states the event.
        dict(
            record_sha='aa' * 32,
            source='house_xml',
            appearances=[
                dict(
                    name_key='smith_jane',
                    name='Dr. Jane Smith',
                    position='Director',
                    organization='Policy Institute',
                    panel='Panel I',
                    panel_order=1,
                    display_order=1,
                    witness_type='non-government',
                    testified=True,
                    document_urls=['https://docs.house.gov/meetings/AG/AG00/20230510/115538/HHRG-118-AG00-Wstate-SmithJ-20230510.pdf'],
                ),
                # Repeated name_key in same record & occasion with distinct display_order / locator:
                # ct-30fp AC 4 & 6: both occurrences are preserved with distinct source_locators and witness_keys
                dict(
                    name_key='smith_jane',
                    name='Dr. Jane Smith Second Panel',
                    position='Senior Advisor',
                    organization='Advisory Board',
                    panel='Panel II',
                    panel_order=2,
                    display_order=2,
                    witness_type='non-government',
                    testified=True,
                    document_urls=[],
                ),
            ],
        ),
        # congress_gov appearance for meeting 115538 (priority 2: loses entire occasion to house_xml)
        dict(
            record_sha='bb' * 32,
            source='congress_gov',
            appearances=[
                dict(
                    event_id='115538',
                    name_key='other_person',
                    name='Other Person',
                    position='Other',
                    organization='Other Org',
                    document_urls=[],
                ),
            ],
        ),
        # mods appearance for CHRG-118hhrg55555: its print was held on 115538's date under its title, so it
        # stands for meeting:115538 and loses to house_xml there.
        dict(
            record_sha='cc' * 32,
            source='mods',
            package_id='CHRG-118hhrg55555',
            held_dates=['2023-05-10'],
            title='HOUSE XML OFFICIAL TITLE',
            appearances=[
                dict(
                    # The print names the meeting's own Congress.gov witness, so it records 115538 (DATA-MODEL 7.11).
                    name_key='other person',
                    name='Other Person',
                    document_urls=[],
                ),
                dict(
                    name_key='jane smith',
                    name='Dr. Jane Smith',
                    document_urls=['https://www.govinfo.gov/content/pkg/CHRG-118hhrg55555/pdf/CHRG-118hhrg55555.pdf'],
                ),
            ],
        ),
        # mods appearance for unlinked CHRG-118shrg77777 (stays package:CHRG-118shrg77777)
        dict(
            record_sha='ce' * 32,
            source='mods',
            package_id='CHRG-118shrg77777',
            appearances=[
                dict(
                    name_key='roe_richard',
                    name='Hon. Richard Roe',
                    bioguide_id='R000001',
                    testified=True,
                    document_urls=[],
                ),
            ],
        ),
        # senate_page appearance
        dict(
            record_sha='dd' * 32,
            source='senate_page',
            appearances=[
                dict(
                    page_url='https://www.congress.gov/118/meeting/house/115538/overview.html',
                    name_key='doe_john',
                    name='John Doe',
                    organization='Senate Witness Org',
                    display_order=1,
                    document_urls=[],
                ),
            ],
        ),
    ]

    spicy_regs = spicy_input(
        spicy_committees=[
            dict(
                system_code='HSAG00',
                name='Committee on Agriculture',
                chamber='House',
                committee_type='Standing',
                parent_system_code=None,
                website_url='https://agriculture.house.gov/',
                is_current=True,
                history=[
                    dict(
                        officialName='Committee on Agriculture',
                        startDate='2021-01-03T05:00:00Z',
                        endDate='2023-01-03T04:59:59Z',
                    ),
                ],
            ),
        ],
        spicy_members=[
            dict(
                bioguide_id='A000001',
                name_first='Alma',
                name_last='Adams',
                lis_id='S001',
                opensecrets_id='N00000001',
                govtrack_id='400001',
                icpsr_id='20001',
                wikidata_id='Q1',
                fec_ids=['H0NC01001'],
            ),
        ],
        spicy_member_terms=[
            dict(
                bioguide_id='A000001',
                term_type='rep',
                term_state='NC',
                term_district=12,
                term_party='Democrat',
                term_start='2021-01-03',
                term_end='2023-01-03',
            ),
            dict(
                bioguide_id='A000001',
                term_type='sen',
                term_state='NC',
                term_district=None,
                term_party='Democrat',
                term_start='2023-01-03',
                term_end='2025-01-03',
            ),
        ],
        spicy_committee_assignments=[
            dict(
                congress=118,
                system_code='HSAG00',
                bioguide_id='A000001',
                position='Chair',
                rank=1,
                party='Democrat',
            ),
        ],
        spicy_congress_bills=[
            dict(
                bill_id='118-hr-1234',
                title='An Act to support agricultural research.',
                short_title='Ag Research Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-03-01',
                latest_action_date='2023-05-15',
                latest_action_text='Ordered to be Reported.',
                stage='committee',
                policy_area='Agriculture and Food',
                public_law_number='118-50',
                cosponsor_count=42,
                related_bills=[
                    dict(
                        bill_id='118-hr-815',
                        title='Making emergency supplemental appropriations',
                        relationship_types=['Related bill'],
                    ),
                ],
            ),
            dict(
                bill_id='118-hr-815',
                title='Making emergency supplemental appropriations',
                short_title='Supplemental Appropriations Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-02-02',
                latest_action_date='2024-04-24',
                latest_action_text='Became Public Law No: 118-50.',
                stage='enacted',
                policy_area='Economics and Public Finance',
                public_law_number='118-50',
                cosponsor_count=5,
                related_bills=[],
            ),
            dict(
                bill_id='118-hr-9999',
                title='Dropped Congress.gov Bill retained as unlisted subject',
                short_title='Retained Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-01-10',
                latest_action_date='2023-01-10',
                latest_action_text='Introduced',
                stage='introduced',
                policy_area='Other',
            ),
            dict(
                bill_id='118-hr-8888',
                title='Unreferenced Bill that must be excluded',
                short_title='Excluded Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-01-10',
                latest_action_date='2023-01-10',
                latest_action_text='Introduced',
                stage='introduced',
                policy_area='Other',
            ),
        ],
        spicy_bill_committees=[
            dict(bill_id='118-hr-1234', system_code='HSAG00'),
        ],
        spicy_bill_committee_activities=[
            dict(bill_id='118-hr-1234', system_code='HSAG00', activity_name='Markup by', activity_date='2023-05-10T14:00:00Z', occurrence=2),
            dict(bill_id='118-hr-1234', system_code='HSAG00', activity_name='Referred to', activity_date='2023-03-01T05:00:00Z', occurrence=1),
        ],
        spicy_cbo_cost_estimates=[
            dict(bill_id='118-hr-1234', publication_id='cbo-1', pub_date='2023-05-12T12:00:00Z', description='CBO estimate for H.R. 1234'),
        ],
        spicy_amendments=[
            dict(
                amendment_id='118-hamdt-10',
                purpose='First-degree amendment to bill',
                sponsor_bioguide_id='A000001',
                latest_action_date='2023-05-13',
                latest_action_text='Offered',
                amended_bill_id='118-hr-1234',
                amended_amendment_id=None,
            ),
            dict(
                amendment_id='118-hamdt-11',
                purpose='Second-degree amendment to hamdt 10',
                sponsor_bioguide_id='A000001',
                latest_action_date='2023-05-14',
                latest_action_text='Agreed to',
                amended_bill_id=None,
                amended_amendment_id='118-hamdt-10',
            ),
        ],
        spicy_bill_vote_references=[
            dict(bill_id='118-hr-1234', congress=118, chamber='House', session=1, roll_number=201),
            dict(bill_id='118-hr-1234', congress=118, chamber='House', session=1, roll_number=202),
        ],
        spicy_roll_call_votes=[
            # Vote 201 has BOTH direct bill_id ('vote_record') and bill_vote_reference ('bill_action'); must deduplicate to 'vote_record'
            dict(
                vote_id='118-h-1-201',
                bill_id='118-hr-1234',
                congress=118,
                chamber='h',
                session=1,
                roll_number=201,
                vote_day='2023-05-15',
                question='On Passage',
                result='Passed',
                yea=220,
                nay=210,
                documents=[],
            ),
            # Vote 202 has only bill_vote_reference ('bill_action')
            dict(
                vote_id='118-h-1-202',
                bill_id=None,
                congress=118,
                chamber='h',
                session=1,
                roll_number=202,
                vote_day='2023-05-16',
                question='On Motion to Recommit',
                result='Failed',
                yea=205,
                nay=225,
                documents=[],
            ),
            # Senate nomination vote for PN0123-00 -> 118-pn-123
            dict(
                vote_id='118-s-1-99',
                bill_id=None,
                congress=118,
                chamber='s',
                session=1,
                roll_number=99,
                vote_day='2023-05-18',
                question='On the Nomination',
                result='Confirmed',
                yea=55,
                nay=44,
                documents=[dict(congress=118, type='PN', number='PN0123-00')],
            ),
        ],
        spicy_nominations=[
            dict(
                congress=118,
                number=123,
                part_number='00',
                description=' Jane Roe, to be Under Secretary of Agriculture',
                organization='Department of Agriculture',
                received_date='2023-02-01',
                latest_action_date='2023-05-18',
                latest_action_text='Confirmed by the Senate.',
                committees_json=json.dumps([
                    dict(systemCode='ssaf00',activities=[
                        dict(name='Hearings By (full committee)',date='2023-04-01T11:22:33.123-04:00'),
                        dict(name='Hearings By (full committee)',date='2023-04-01T11:22:33.123-04:00'),
                        dict(name='Publisher wording',date='date unavailable'),
                    ]),
                    dict(system_code='ssaf00',activities=[]),
                    dict(system_code='ssaf00'),
                ]),
                hearings_json='[{"package_id":"CHRG-118shrg12345"},{"chamber":"Senate","jacket_number":"67890"}]',
            ),
        ],
    )

    from congress_api.lake import playlist_records
    playlists = playlist_records.stage(captures=staged['captures'], engine=engine, work=tmp_path / 'playlist-stage',
                                       local_root=tmp_path / 'raw', decided_at='2026-10-27T12:00:00Z')
    staged['parser_versions']['playlist_records'] = playlist_records.current_versions()
    release_dir = tmp_path / 'release'
    manifest = build_release(
        **staged,
        playlist_records=playlists['records'],
        meeting_records=meeting_records,
        appearance_records=appearance_records,
        spicy_regs=spicy_regs,
        engine=engine,
        output=release_dir,
        scratch=tmp_path / 'model',
    )

    files_by_name = {f['name']: f for f in manifest['files']}
    expected_parquet = {
        'list.parquet', 'detail.parquet', 'links.parquet', 'urls.parquet',
        'sources.parquet', 'recoveries.parquet', 'meetings.parquet',
        'witnesses.parquet', 'witness_key_map.parquet', 'people.parquet', 'person_aliases.parquet',
        'recordings.parquet', 'committees.parquet',
        'members.parquet', 'rosters.parquet', 'bills.parquet',
        'nominations.parquet', 'url_state.parquet', 'url_variants.parquet',
    }
    assert expected_parquet <= set(files_by_name)

    # Check producer, generations, coverage, and gaps metadata on Phase-2 files
    assert files_by_name['committees.parquet']['producer'] == 'spicy-regs'
    assert files_by_name['committees.parquet']['generations'] == {'committee-rosters': '1' * 64}
    assert files_by_name['committees.parquet']['coverage']['date_start'] == '2021-01-03'
    assert files_by_name['committees.parquet']['coverage']['date_end'] == '2023-01-03'
    assert files_by_name['members.parquet']['coverage']['date_start'] == '2021-01-03'
    assert files_by_name['members.parquet']['coverage']['date_end'] == '2025-01-03'
    assert files_by_name['rosters.parquet']['coverage']['congress_start'] == 118
    assert files_by_name['rosters.parquet']['coverage']['congress_end'] == 118
    assert files_by_name['rosters.parquet']['coverage']['gaps'][0] == (
        'Committee seats cover only the Congresses populated in the pinned upstream committee_assignments snapshot; '
        'congress_start and congress_end bound the published Congresses, and any Congress without roster rows, '
        'including every Congress when both are null, is unavailable, not zero seats')
    assert roster_coverage_disagreements(*read_roster_release(release_dir)) == []
    assert files_by_name['bills.parquet']['generations'] == {'bill-family': '3' * 64, 'roll-call-votes': '5' * 64, 'amendments': '6' * 64}
    assert files_by_name['bills.parquet']['coverage']['gaps'] == ['Amendments cover the 119th Congress only until spicy-regs backfills']
    assert files_by_name['nominations.parquet']['generations'] == {'nominations': '4' * 64, 'roll-call-votes': '5' * 64}
    assert files_by_name['nominations.parquet']['coverage']['gaps'] == [
        'Nominations cover the 119th Congress only until spicy-regs backfills',
        'Local nomination profiles include only nominations referenced by published archive documents or meetings; '
        'other retained upstream nominations are outside this collection']
    assert files_by_name['meetings.parquet']['producer'] == 'archive'
    assert files_by_name['meetings.parquet']['coverage']['congress_start'] == 118
    assert files_by_name['meetings.parquet']['coverage']['congress_end'] == 118
    assert files_by_name['meetings.parquet']['coverage']['date_start'] == '2023-05-10'
    assert files_by_name['meetings.parquet']['coverage']['date_end'] == '2023-05-10'
    assert files_by_name['witnesses.parquet']['coverage']['congress_start'] == 118
    assert files_by_name['witnesses.parquet']['coverage']['congress_end'] == 118
    assert files_by_name['witnesses.parquet']['coverage']['date_start'] == '2023-05-10'
    assert files_by_name['witnesses.parquet']['coverage']['date_end'] == '2023-05-10'
    assert 'generations' not in files_by_name['meetings.parquet']

    # Check lake_versions pins and job settings for sort order, Invariant 15, and Annex §2 diagnostics
    profile_doc = json.loads((tmp_path / 'model/profile.json').read_text())
    assert {'captures', 'readings', 'filename_readings', 'meeting_records', 'appearance_records'} <= set(
        profile_doc['profile']['lake_versions']
    )
    job_doc = json.loads((tmp_path / 'model/job.json').read_text())
    outputs_by_name = {o['name']: o for o in job_doc['outputs']}
    assert [f['field'] for f in outputs_by_name['witnesses.parquet']['settings']['order_by']] == [
        'occasion', 'panel_order', 'display_order', 'witness_key',
    ]
    assert [f['field'] for f in outputs_by_name['rosters.parquet']['settings']['order_by']] == [
        'congress', 'system_code', 'rank', 'bioguide_id',
    ]
    assert [f['field'] for f in outputs_by_name['url_variants.parquet']['settings']['order_by']] == [
        'variant_url', 'canonical_url',
    ]
    result_doc = json.loads((tmp_path / 'model/result.json').read_text())
    queries_by_name = {q['name']: q['data'] for q in result_doc['queries']}
    inv = queries_by_name['model_invariants'][0]
    for key in (
        'multi_chamber_events',
        'missing_meeting_keys',
        'invalid_transcript_rows',
        'invalid_url_rows',
        'single_doc_version_keys',
        'missing_witness_keys',
        'missing_committee_keys',
        'missing_member_keys',
    ):
        assert inv[key] == 0
    ent_comp = queries_by_name['entity_profile_completeness'][0]
    assert all(v == 0 for v in ent_comp.values())
    assert len(queries_by_name['senate_cards_without_links']) == 1
    assert queries_by_name['senate_cards_without_links'][0]['name_key'] == 'doe_john'

    # 1. Verify meetings.parquet
    meetings = pq.read_table(release_dir / 'meetings.parquet').to_pylist()
    assert len(meetings) == 1
    m = meetings[0]
    assert m['event_id'] == 115538
    assert m['chamber'] == 'house'
    assert m['title'] == 'House XML Official Title'
    assert m['meeting_date'] == date(2023, 5, 10)
    assert m['meeting_type'] == 'Hearing'
    # Congress.gov leads for status; House XML fills House-only events (ct-n61r).
    assert m['status'] == 'Scheduled'
    assert m['sittings'][0]['place'] == '1300, LHOB, Washington, DC'
    assert m['committees'] == [{'system_code': 'hsag00', 'role': 'primary'}]
    assert m['document_references'] == [
        {**ref, 'listing_status': 'listed', 'last_listed_on': None, 'unlisted_since': None, 'unlisted_by_record_sha': None}
        for ref in meeting_records[1]['meetings'][0]['document_references']
    ]
    assert m['subject_keys'] == ['115-hr-1', '118-hr-1234', '118-hr-9999', '118-pn-123']
    # The print first, then the recording's two complete caption tracks (ct-1i4q).
    assert [(t['source'], t['package_id'], t['video_key'], t['production']) for t in m['transcripts']] == [
        ('printed_hearing', 'CHRG-118hhrg55555', None, None),
        ('captions', None, 'senate:ag051023', 'live'),
        ('captions', None, 'senate:ag051023', 'live'),
        ('captions', None, 'senate:ag051023', 'live'),
        ('captions', None, 'youtube:dQw4w9WgXcQ', 'asr'),
        ('captions', None, 'youtube:dQw4w9WgXcQ', 'caption'),
    ]
    assert m['transcripts'][0]['formats'] == ['pdf', 'html']
    assert [v['video_key'] for v in m['videos']] == ['youtube:dQw4w9WgXcQ', 'senate:ag051023']

    # Verify CHRG document linked to meeting 115538 and inherited meeting_date + canonical MODS witness_keys (cat2-x47u, cat2-8ai9)
    listed = pq.read_table(release_dir / 'list.parquet').to_pylist()
    chrg_doc = next(r for r in listed if r['filename'] == 'CHRG-118hhrg55555.pdf')
    assert [r['format'] for r in listed if r['filename'].startswith('CHRG-118hhrg55555.')] == ['html', 'pdf']
    assert m['transcripts'][0]['list_row'] == listed.index(chrg_doc)  # The PDF, though the HTML lists first.
    stmt_doc = next(r for r in listed if 'Wstate-SmithJ' in r['filename'])
    assert not any(r['filename'].endswith('.ts') for r in listed)
    assert chrg_doc['meeting_keys'] == ['115538']
    assert chrg_doc['measure_keys'] == []
    print_doc = next(r for r in listed if r['filename'] == 'BILLS-115hr1-RCP115-1.pdf')
    assert print_doc['meeting_keys'] == ['115538']
    assert print_doc['measure_keys'] == ['115-hr-1']
    assert chrg_doc['document_date'] == date(2023, 5, 10)
    assert len(chrg_doc['witness_keys']) == 2
    assert len(stmt_doc['witness_keys']) == 1

    # 2. Verify witnesses.parquet
    witnesses = pq.read_table(release_dir / 'witnesses.parquet').to_pylist()
    # Precedence is per person (red-f2): the print's Jane Smith is superseded by the House row, and the
    # Congress.gov list's Other Person, whom no higher source names, is shown.
    superseded = [w for w in witnesses if w['superseded_by']]
    assert sorted((w['source'], w['name']) for w in superseded) == [('mods', 'Dr. Jane Smith'), ('mods', 'Other Person')]
    witnesses = [w for w in witnesses if not w['superseded_by']]
    assert len(witnesses) == 5
    meeting_witnesses = [w for w in witnesses if w['occasion'] == 'meeting:115538' and w['source'] == 'house_xml']
    assert [w['name'] for w in meeting_witnesses] == ['Dr. Jane Smith', 'Dr. Jane Smith Second Panel']
    other_person = next(w for w in witnesses if w['occasion'] == 'meeting:115538' and w['source'] == 'congress_gov')
    assert other_person['name'] == 'Other Person'
    assert meeting_witnesses[0]['witness_key'] != meeting_witnesses[1]['witness_key']
    assert stmt_doc['witness_keys'] == [meeting_witnesses[0]['witness_key']]
    assert set(chrg_doc['witness_keys']) == {meeting_witnesses[0]['witness_key'], other_person['witness_key']}
    by_occasion = {w['occasion']: w for w in witnesses if w['occasion'] != 'meeting:115538'}
    assert 'package:CHRG-118shrg77777' in by_occasion
    assert by_occasion['package:CHRG-118shrg77777']['bioguide_id'] == 'R000001'
    page_occasions = [k for k in by_occasion if k.startswith('page:')]
    assert len(page_occasions) == 1
    assert by_occasion[page_occasions[0]]['name'] == 'John Doe'

    # 3. Verify recordings.parquet
    recordings = {r['video_key']: r for r in pq.read_table(release_dir / 'recordings.parquet').to_pylist()}
    assert {'youtube:dQw4w9WgXcQ', 'senate:ag051023'} <= set(recordings)
    yt = recordings['youtube:dQw4w9WgXcQ']
    assert yt['event_ids'] == [115538]
    tracks = {(t['format'], t['language'], t['production']): t for t in yt['tracks']}
    assert set(tracks) == {('vtt', 'en', 'asr'), ('vtt', 'en', 'caption')}
    assert tracks[('vtt', 'en', 'caption')]['body'] == hashlib.sha256(vtt_new).digest()
    assert tracks[('vtt', 'en', 'asr')]['body'] == hashlib.sha256(vtt_asr).digest()
    senate_tracks = {(t['format'],t['language'],t['production']):t for t in recordings['senate:ag051023']['tracks']}
    assert set(senate_tracks) == {('m3u8','en','live'),('vtt','en','live'),('vtt','es','live')}
    track=senate_tracks[('m3u8','en','live')]
    assert track['body'] == hashlib.sha256(m3u8_bytes).digest()
    assert senate_tracks[('vtt','en','live')]['body'] == hashlib.sha256(complete_english).digest()
    assert senate_tracks[('vtt','es','live')]['body'] == hashlib.sha256(complete_spanish).digest()
    assert not {hashlib.sha256(caption_segment).digest(),hashlib.sha256(placeholder_caption).digest()} & {t['body'] for t in senate_tracks.values()}
    native_caption_inventory = {(t['video_key'],t['formats'][0],t['language'],t['production']) for t in m['transcripts'] if t['source']=='captions'}
    published_caption_roots = {(r['video_key'],t['format'],t['language'],t['production']) for r in recordings.values() if 115538 in r['event_ids'] for t in r['tracks']}
    assert native_caption_inventory-published_caption_roots == set()
    assert published_caption_roots-native_caption_inventory == set()
    resources = pq.read_table(release_dir / 'caption_resources.parquet').to_pylist()
    senate = [r for r in resources if r['video_key'] == 'senate:ag051023' and r['track_body']==track['body']]
    assert [(r['ordinal'],r['status']) for r in senate] == [(0,'retained'),(1,'retained')]
    assert senate[0]['body'] == track['body']
    assert senate[1]['body'] == hashlib.sha256(caption_segment).digest()
    assert senate[1]['declared_uri'] == 'text_1_00001.vtt'
    assert senate[1]['source_url'].endswith('/ag051023/text_1_00001.vtt')
    assert senate[1]['parser_version'] == playlist_records.current_versions()['hls']

    # 4. Verify committees.parquet (including Eastern date conversion)
    committees = pq.read_table(release_dir / 'committees.parquet').to_pylist()
    assert committees == [dict(
        system_code='hsag00',
        name='Committee on Agriculture',
        chamber='house',
        committee_type='standing',
        parent_system_code=None,
        names=[dict(name='Committee on Agriculture', start=date(2021, 1, 3), end=date(2023, 1, 3))],
        website='https://agriculture.house.gov/',
        is_current=True,
    )]

    # 5. Verify members.parquet and rosters.parquet
    members = pq.read_table(release_dir / 'members.parquet').to_pylist()
    assert len(members) == 1
    assert members[0]['bioguide_id'] == 'A000001'
    assert members[0]['name'] == 'Alma Adams'
    assert [t['chamber'] for t in members[0]['terms']] == ['senate', 'house']
    assert members[0]['cross_ids']['fec'] == ['H0NC01001']

    rosters = pq.read_table(release_dir / 'rosters.parquet').to_pylist()
    assert rosters == [dict(
        congress=118,
        system_code='hsag00',
        bioguide_id='A000001',
        title='Chair',
        rank=1,
        party='Democrat',
        # A chamber-file seat carries no directory source labels.
        **dict.fromkeys(('congress_basis', 'edition_date', 'source_granule', 'source_line', 'position_basis',
                         'printed_entry', 'entry_label')),
    )]

    # 6. Verify bills.parquet (referenced + unlisted_subjects retained + related_bills vehicles, unreferenced 118-hr-8888 excluded)
    assert [u['subject_key'] for u in m['unlisted_subjects']] == ['118-hr-9999']
    bills = pq.read_table(release_dir / 'bills.parquet').to_pylist()
    assert [b['bill_id'] for b in bills] == ['118-hr-1234', '118-hr-815', '118-hr-9999']
    bill = bills[0]
    assert bill['public_law_number'] == '118-50'
    assert bill['cosponsor_count'] == 42
    assert bill['related_bills'] == [
        dict(
            bill_id='118-hr-815',
            title='Making emergency supplemental appropriations',
            relationship_types=['Related bill'],
        ),
    ]
    assert bills[1]['public_law_number'] == '118-50'
    assert bills[1]['cosponsor_count'] == 5
    assert bills[1]['related_bills'] == []
    assert [a['amendment_id'] for a in bill['amendments']] == ['118-hamdt-10', '118-hamdt-11']
    assert [(v['vote_id'], v['basis']) for v in bill['floor_votes']] == [
        ('118-h-1-201', 'vote_record'),
        ('118-h-1-202', 'bill_action'),
    ]
    assert [act['activity'] for act in bill['committee_activities']] == ['Referred to', 'Markup by']

    # 7. Verify nominations.parquet (referenced only, parsed committees/hearings, matched PN vote)
    nominations = pq.read_table(release_dir / 'nominations.parquet').to_pylist()
    assert len(nominations) == 1
    nom = nominations[0]
    assert nom['nomination_id'] == '118-pn-123'
    assert nom['committees'] == ['ssaf00']
    assert nom['committee_activities'] == [
        dict(system_code='ssaf00',activities=[
            dict(name='Hearings By (full committee)',date='2023-04-01T11:22:33.123-04:00'),
            dict(name='Hearings By (full committee)',date='2023-04-01T11:22:33.123-04:00'),
            dict(name='Publisher wording',date='date unavailable'),
        ]),
        dict(system_code='ssaf00',activities=[]),
        dict(system_code='ssaf00',activities=None),
    ]
    assert nom['transcripts'] == ['CHRG-118shrg12345', 'CHRG-118shrg67890']
    assert len(nom['floor_votes']) == 1
    assert nom['floor_votes'][0]['vote_id'] == '118-s-1-99'


    # A digest the input never stated must not become an upstream URL.
    released_schema = json.loads((release_dir / 'schema.json').read_text())
    for relation in released_schema['upstream_relations']:
        digest = spicy_regs['generations'][relation['family']]
        assert relation['path'] == f"generations/{relation['family']}/{digest}/{relation['table']}.parquet"
    assert files_by_name['bills.parquet']['generations'] == {
        family: spicy_regs['generations'][family] for family in ('bill-family', 'roll-call-votes', 'amendments')}

    # Explorer tables need their own version pins, and only pinned copies count.
    explorer_versions = dict(staged['parser_versions'], video_records={'youtube_cache': 'pv', 'youtube_api': 'pa'}, committee_records={'house_xml': 'pc'})
    staged = dict(staged, parser_versions=explorer_versions)
    # The same inputs with the Explorer tables: all five appear, and old-shaped outputs do not move.
    from congress_api.lake import committee_records as cr_lake, video_records as vr_lake
    video_path, committee_path, decisions = tmp_path / 'video.parquet', tmp_path / 'committee.parquet', tmp_path / 'decisions.jsonl'
    cache_sha = hashlib.sha256(youtube_cache).hexdigest()
    pq.write_table(vr_lake.table([vr_lake.build_row(cache_sha, 'youtube_cache', youtube_cache, parser_version='pv')]), video_path)
    pq.write_table(cr_lake.table([dict(record_sha='77' * 32, parser_version='pc', source='house_xml', event_id='115538',
        updated='2023-05-10T20:00:00Z', records=[dict(ordinal=0, kind='amendment', bill='H.R. 1234', number='1',
            sponsor_bioguide='S000001', amendment_type='ANS', enbloc=None, description='Amendment in the nature of a substitute; agreed to by voice vote',
            url='https://docs.house.gov/meetings/AG/AG00/20230510/115538/BILLS-118HR1234ih-A001.pdf')])]), committee_path)
    decisions.write_text(''.join(json.dumps(dict(id=letter * 64, subject_kind=kind, subject_id=subject, verdict='found',
        video_refs=['https://example.test/watch'], note=None, disputed_by=None, decided_at=None, supersedes=None)) + '\n'
        for letter,kind,subject in [('a','event','115538'),('b','package','CHRG-118hhrg55555')]))
    explorer = build_release(**staged, playlist_records=playlists['records'], meeting_records=meeting_records, appearance_records=appearance_records, spicy_regs=spicy_regs,
        video_records=video_path, committee_records=committee_path,
        recording_decision_files=[dict(key='provenance/recording_decisions/a.jsonl', path=str(decisions))],
        publish_org_entities=True,
        engine=engine, output=tmp_path / 'release-explorer', scratch=tmp_path / 'model-explorer')
    with_tables = {f['name']: f for f in explorer['files']}
    assert {'videos.parquet', 'channels.parquet', 'recording_matches.parquet', 'committee_records.parquet', 'meeting_coverage.parquet'} <= with_tables.keys()
    assert not {'videos.parquet', 'meeting_coverage.parquet'} & files_by_name.keys()
    for name in ('list.parquet', 'detail.parquet', 'meetings.parquet', 'witnesses.parquet'):
        assert with_tables[name]['sha256'] == files_by_name[name]['sha256'], name
    assert with_tables['channels.parquet']['rows'] == 119
    # One non-empty row per Explorer family, so consumers (site, MCP) read values, not empty tables.
    videos = {v['video_key']: v for v in pq.read_table(tmp_path / 'release-explorer/videos.parquet').to_pylist()}
    assert {k: (v['handle'], v['system_code'], v['stated_event_ids']) for k, v in videos.items()} == {
        'youtube:dQw4w9WgXcQ': ('@AgRepublicans', 'hsag00', []),
        'youtube:agHearing01': ('@AgRepublicans', 'hsag00', [115538]), 'youtube:agUpload02': ('@AgRepublicans', 'hsag00', [])}
    channel = [c for c in pq.read_table(tmp_path / 'release-explorer/channels.parquet').to_pylist() if c['handle'] == '@AgRepublicans']
    assert [(c['title'], c['uploads_scan_complete']) for c in channel] == [('House Agriculture Committee Republicans', True)]
    records = pq.read_table(tmp_path / 'release-explorer/committee_records.parquet').to_pylist()
    assert [(r['event_id'], r['kind'], r['bill'], r['source_description']) for r in records] == [
        (115538, 'amendment', 'H.R. 1234', 'Amendment in the nature of a substitute; agreed to by voice vote')]
    assert with_tables['meeting_coverage.parquet']['rows'] == 5 * with_tables['meetings.parquet']['rows']
    coverage = pq.read_table(tmp_path / 'release-explorer/meeting_coverage.parquet').to_pylist()
    assert {(r['event_id'], r['aspect']): (r['state'], r['basis'], r['reason']) for r in coverage} == {
        (115538, 'captions'): ('present', 'videos.has_caption,recordings.tracks', None),
        (115538, 'documents'): ('present', 'list.meeting_keys', None),
        (115538, 'recording'): ('present', 'recording_matches', None),
        (115538, 'transcript'): ('present', 'meetings.transcripts', 'captions,printed_hearing'),
        (115538, 'witnesses'): ('present', 'appearance_records', None)}
    matches = pq.read_table(tmp_path / 'release-explorer/recording_matches.parquet').to_pylist()
    assert {r['subject_kind']: r['meeting_links'] for r in matches if r['basis'] == 'curated'} == {
        'event': [dict(event_id=115538, basis='direct_event', scope='event')],
        'package': [dict(event_id=115538, basis='print_agreement', scope='package_context')],
    }
    assert [(r['event_id'], r['video_key'], r['status']) for r in matches if r['basis'] == 'video_states_event_id'] == [
        (115538, 'youtube:agHearing01', 'claimed')]
    assert not any(r['video_key'] == 'youtube:agUpload02' for r in matches)
    recordings = {r['video_key']: r['event_ids'] for r in pq.read_table(tmp_path / 'release-explorer/recordings.parquet').to_pylist()}
    assert recordings['youtube:agHearing01'] == [115538]
    assert 'youtube:agUpload02' not in recordings


def test_spicy_generations_pinned_by_publish_and_maintenance():
    from viewer_publication.archive_maintenance import maintain_releases
    from viewer_publication.archive_publish import SPICY_PINS, input_digest
    from viewer_publication.receipt_pins import PREFIX, write_input_receipts
    from test_archive_maintenance import LIVE, NOW, OLD, PINNED, PREVIOUS, Store, add_input
    from datetime import timedelta

    d1 = input_digest(
        receipt_keys=['receipts/documents/a.jsonl.gz'],
        provenance=[],
        profile={'v': 1},
        entity_digests={'members': '1' * 64, 'bill-family': '2' * 64},
    )
    d2 = input_digest(
        receipt_keys=['receipts/documents/a.jsonl.gz'],
        provenance=[],
        profile={'v': 1},
        entity_digests={'members': '9' * 64, 'bill-family': '2' * 64},
    )
    assert d1 != d2
    with pytest.raises(ValueError, match='phase one'):
        input_digest(
            receipt_keys=['receipts/documents/a.jsonl.gz'],
            provenance=[],
            profile={'v': 1},
            entity_digests={'members': 'not-a-sha'},
        )

    store = Store()
    for idx, (rel, ident) in enumerate([(LIVE, 'one'), (LIVE, 'two'), (PREVIOUS, 'previous'), (PINNED, 'external')]):
        rec = add_input(store, rel, ident)
        for k in list(store.objects):
            if k.startswith(PREFIX + rel + '/inputs/'):
                del store.objects[k]
        rec['entity_digests'] = {'members': str((idx % 2) + 1) * 64, 'nominations': 'a' * 64}
        rec['snapshots']['meeting_records'] = dict(
            kind='parquet', path='/not-opened/meeting_records.parquet', sha256='b' * 64, size=19
        )
        keys = ['receipts/documents/' + ident + '.jsonl.gz']
        rec['input_digest'] = input_digest(
            receipt_keys=keys,
            provenance=rec['provenance'],
            profile=rec['profile'],
            entity_digests=rec['entity_digests'],
        )
        write_input_receipts(store, rel, rec['input_digest'], rec, keys)
    store.create(PREFIX + OLD + '/manifest.json', b'{}')
    store.times[PREFIX + OLD + '/manifest.json'] = NOW - timedelta(days=2)

    result = maintain_releases(store, now=NOW, external_pins=[PINNED], execute=True)
    expected_generations = [
        {'family': 'members', 'digest': '1' * 64},
        {'family': 'members', 'digest': '2' * 64},
        {'family': 'nominations', 'digest': 'a' * 64},
    ]
    assert result['spicy_generations'] == expected_generations
    pinned_doc = json.loads(store.objects[SPICY_PINS])
    assert pinned_doc == {
        'version': 1,
        'generations': expected_generations,
    }


def test_phase2_invariant15_diagnostics_and_entity_completeness_guards(tmp_path):
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(
            url='https://docs.house.gov/meetings/AG/AG00/20230510/115538/HHRG-118-AG00-Wstate-SmithJ-20230510.pdf',
            data=b'%PDF-1.7\nwitness statement bytes\n%%EOF\n',
            format='pdf',
            compress=False,
            family='documents',
            retrieved_at='2023-05-20T12:00:00Z',
        ),
    ])
    min_spicy = spicy_input(
        spicy_committees=[
            dict(
                system_code='HSAG00',
                name='Committee on Agriculture',
                chamber='House',
                committee_type='Standing',
                parent_system_code=None,
                website_url='https://agriculture.house.gov/',
                is_current=True,
                history=[],
            ),
            dict(
                system_code='HSIF00',
                name='Committee on Energy and Commerce',
                chamber='House',
                committee_type='Standing',
                parent_system_code=None,
                website_url='https://energycommerce.house.gov/',
                is_current=True,
                history=[],
            ),
        ],
    )

    # 1. Verify non-fatal appearance_name_key_variants report detects multi-title and multi-initial variants within one occasion
    valid_meetings = [
        dict(
            record_sha='11' * 32,
            source='house_xml',
            meetings=[dict(
                event_id='115538',
                chamber='house',
                congress=118,
                session=1,
                updated='2023-05-10T14:00:00Z',
                title='House Hearing',
                meeting_date='2023-05-10',
                meeting_type='Hearing',
                status='Published',
                sittings=[],
                committees=[dict(system_code='hsif00', role='host')],
                subject_keys=[],
                transcript_jackets=[],
                videos=[],
            )],
        ),
    ]
    variant_appearances = [
        dict(
            record_sha='aa' * 32,
            source='house_xml',
            appearances=[
                dict(
                    event_id='115538',
                    name_key='the honorable dr jane smith',
                    name='The Honorable Dr. Jane Smith',
                    panel_order=1,
                    display_order=1,
                    document_urls=['https://docs.house.gov/meetings/AG/AG00/20230510/115538/HHRG-118-AG00-Wstate-SmithJ-20230510.pdf'],
                ),
                dict(
                    event_id='115538',
                    name_key='jane smith',
                    name='Jane Smith',
                    panel_order=1,
                    display_order=2,
                    document_urls=[],
                ),
                dict(
                    event_id='115538',
                    name_key='john q p public',
                    name='John Q. P. Public',
                    panel_order=1,
                    display_order=3,
                    document_urls=[],
                ),
                dict(
                    event_id='115538',
                    name_key='john public',
                    name='John Public',
                    panel_order=1,
                    display_order=4,
                    document_urls=[],
                ),
            ],
        ),
    ]
    build_release(
        **staged,
        meeting_records=valid_meetings,
        appearance_records=variant_appearances,
        spicy_regs=min_spicy,
        engine=engine,
        output=tmp_path / 'release-variants',
        scratch=tmp_path / 'model-variants',
    )
    res_variants = json.loads((tmp_path / 'model-variants/result.json').read_text())
    q_variants = {q['name']: q['data'] for q in res_variants['queries']}
    assert q_variants['appearance_name_key_variants'] == [
        dict(
            occasion='meeting:115538',
            base_key='jane smith',
            first_name_key='jane smith',
            second_name_key='the honorable dr jane smith',
            variant_count=2,
        ),
        dict(
            occasion='meeting:115538',
            base_key='john public',
            first_name_key='john public',
            second_name_key='john q p public',
            variant_count=2,
        ),
    ]

    # 1b. Verify Invariant 15 missing_committee_keys refuses when committees_export is empty (0 rows) and committee_keys exist
    with pytest.raises(ValueError, match='Release key invariant failed'):
        build_release(
            **staged,
            meeting_records=valid_meetings,
            appearance_records=variant_appearances,
            spicy_regs=spicy_input(),
            engine=engine,
            output=tmp_path / 'release-empty-committees',
            scratch=tmp_path / 'model-empty-committees',
        )
    res_empty_comm = json.loads((tmp_path / 'model-empty-committees/result.json').read_text())
    inv_empty_comm = next(q['data'][0] for q in res_empty_comm['queries'] if q['name'] == 'model_invariants')
    assert inv_empty_comm['missing_committee_keys'] > 0

    # 2. Verify Invariant 15 multi_chamber_events refuses a release when one event_id names two chambers
    conflicting_meetings = valid_meetings + [
        dict(
            record_sha='22' * 32,
            source='congress_gov',
            meetings=[dict(
                event_id='115538',
                chamber='senate',
                congress=118,
                session=1,
                updated='2023-05-10T14:00:00Z',
                title='Conflicting Chamber Meeting',
                meeting_date='2023-05-10',
                meeting_type='Hearing',
                status='Published',
                sittings=[],
                committees=[],
                subject_keys=[],
                transcript_jackets=[],
                videos=[],
            )],
        ),
    ]
    with pytest.raises(ValueError, match='Release key invariant failed'):
        build_release(
            **staged,
            meeting_records=conflicting_meetings,
            appearance_records=variant_appearances,
            spicy_regs=min_spicy,
            engine=engine,
            output=tmp_path / 'release-conflict',
            scratch=tmp_path / 'model-conflict',
        )

    # 3. Verify entity_profile_completeness refuses duplicate (record_sha, parser_version) rows
    with pytest.raises(ValueError, match='Release key invariant failed'):
        build_release(
            **staged,
            meeting_records=valid_meetings + valid_meetings,
            appearance_records=variant_appearances,
            spicy_regs=min_spicy,
            engine=engine,
            output=tmp_path / 'release-dup',
            scratch=tmp_path / 'model-dup',
        )


def test_senate_coldfusion_download_query_stripped_in_witness_document_matching(tmp_path):
    """ct-v51p: aging, appropriations, banking, budget, finance, and veterans strip ?download=1 / &download=1 in url_key."""
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    hosts = ('aging', 'appropriations', 'banking', 'budget', 'finance', 'veterans')
    pdf_bytes = b'%PDF-1.7\nsenate testimony pdf bytes\n%%EOF\n'
    capture_specs = []
    appearances = []
    for idx, host in enumerate(hosts, start=1):
        # Exercise all 4 combinations required by ct-v51p AC 4 across the 6 Senate ColdFusion hosts:
        # 1 (testimony-a): capture ?download=1 vs card bare
        # 2 (testimony-b): capture bare vs card ?download=1
        # 3 (testimony-c): capture ?download=1 vs card &download=1
        # 4 (testimony-d): capture bare vs card &download=1
        combo = (idx - 1) % 4
        if combo == 0:
            base = f'https://www.{host}.senate.gov/download/testimony-a' if idx == 1 else f'https://www.{host}.senate.gov/download/witness-{host}-statement'
            capture_url = f'{base}?download=1'
            card_url = base
        elif combo == 1:
            base = f'https://www.{host}.senate.gov/download/testimony-b' if idx == 2 else f'https://www.{host}.senate.gov/download/witness-{host}-statement'
            capture_url = base
            card_url = f'{base}?download=1'
        elif combo == 2:
            base = f'https://www.{host}.senate.gov/download/testimony-c'
            capture_url = f'{base}?download=1'
            card_url = f'{base}&download=1'
        else:
            base = f'https://www.{host}.senate.gov/download/testimony-d'
            capture_url = base
            card_url = f'{base}&download=1'
        capture_specs.append(dict(
            url=capture_url,
            data=pdf_bytes + f'\n% {host}\n'.encode(),
            format='pdf',
            compress=False,
            family='documents',
            retrieved_at='2023-05-20T12:00:00Z',
        ))
        appearances.append(dict(
            event_id='335001',
            page_url='https://www.finance.senate.gov/hearings/senate-coldfusion-hearing',
            name_key=f'witness {host}',
            name=f'Witness {host.title()}',
            panel_order=1,
            display_order=idx,
            document_urls=[card_url],
        ))

    staged = _stage_raw_fixture(tmp_path, engine, capture_specs)
    meetings = [dict(
        record_sha='33' * 32,
        source='congress_gov',
        meetings=[dict(
            event_id='335001',
            chamber='senate',
            congress=118,
            session=1,
            updated='2023-05-10T14:00:00Z',
            title='Senate Hearing',
            meeting_date='2023-05-10',
            meeting_type='Hearing',
            status='Scheduled',
            sittings=[],
            committees=[],
            subject_keys=[],
            transcript_jackets=[],
            videos=[],
        )],
    )]
    appearance_rows = [dict(
        record_sha='44' * 32,
        source='senate_page',
        appearances=appearances,
    )]
    build_release(
        **staged,
        meeting_records=meetings,
        appearance_records=appearance_rows,
        spicy_regs=spicy_input(),
        engine=engine,
        output=tmp_path / 'release-senate-dl',
        scratch=tmp_path / 'model-senate-dl',
    )
    list_rows = pq.read_table(tmp_path / 'release-senate-dl/list.parquet').to_pylist()
    assert len(list_rows) == 6
    assert all(row['witness_keys'] and len(row['witness_keys']) == 1 for row in list_rows)
    # urls.parquet lookup_url remains untouched (only #fragment stripped, query preserved)
    url_rows = pq.read_table(tmp_path / 'release-senate-dl/urls.parquet').to_pylist()
    assert len(url_rows) == 6


def test_context_free_a_then_b_capture_binding_and_collection_states(tmp_path):
    """ct-30fp AC 1, 2, 3 & Note:
    - Context-free senate_page bytes captured first at URL A and later at URL B resolve to both contexts,
      and capturing at B does NOT refresh A's older observation over a newer distinct body at A.
    - Explicit empty ('empty') replaces lower-priority sources without falling back.
    - 'absent' falls back to lower-priority sources.
    - 'unrecognized' blocks fallback to lower-priority sources.
    """
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    shared_html = (
        b'<html><head><title>Senate Hearing Shared</title></head><body>'
        + b'<p>Substantive Senate hearing page content for shared body. ' * 50 + b'</p>'
        + b'<div class="paragraph--witness"><div class="witness__field-name">Shared Body Witness</div></div>'
        + b'</body></html>'
    )
    updated_a_html = (
        b'<html><head><title>Senate Hearing A Updated</title></head><body>'
        + b'<p>Updated substantive Senate hearing page content for URL A. ' * 50 + b'</p>'
        + b'<div class="paragraph--witness"><div class="witness__field-name">Updated A Witness</div></div>'
        + b'</body></html>'
    )
    sha_shared = hashlib.sha256(shared_html).hexdigest()
    sha_updated_a = hashlib.sha256(updated_a_html).hexdigest()
    url_a = 'https://www.banking.senate.gov/hearings/hearing-a'
    url_b = 'https://www.banking.senate.gov/hearings/hearing-b'
    pdf_bytes = b'%PDF-1.7\nstatement\n%%EOF\n'
    wlist_old = b'<?xml version="1.0"?><witness-list meeting-id="HHRG2004"><panel sort-order="1"><witness display-order="1"><witness-name><firstname>Stale</firstname><lastname>Witness</lastname></witness-name></witness></panel></witness-list>'
    wlist_empty = b'<?xml version="1.0"?><witness-list meeting-id="HHRG2004"></witness-list>'
    wlist_dup1 = b'<?xml version="1.0"?><witness-list meeting-id="HHRG2005"><panel sort-order="1"><witness display-order="1"><witness-name><firstname>Earlier</firstname><lastname>Witness</lastname></witness-name></witness></panel></witness-list>'
    wlist_dup2 = b'<?xml version="1.0"?><witness-list meeting-id="HHRG2005"><panel sort-order="1"><witness display-order="1"><witness-name><firstname>Fresher</firstname><lastname>Witness</lastname></witness-name></witness></panel></witness-list>'
    sha_wlist_old = hashlib.sha256(wlist_old).hexdigest()
    sha_wlist_empty = hashlib.sha256(wlist_empty).hexdigest()
    sha_wlist_dup1 = hashlib.sha256(wlist_dup1).hexdigest()
    sha_wlist_dup2 = hashlib.sha256(wlist_dup2).hexdigest()

    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url=url_a, data=shared_html, format='html', family='senate/pages', retrieved_at='2023-05-10T12:00:00Z'),
        dict(url=url_a, data=updated_a_html, format='html', family='senate/pages', retrieved_at='2023-05-20T12:00:00Z'),
        dict(url=url_b, data=shared_html, format='html', family='senate/pages', retrieved_at='2023-05-25T12:00:00Z'),
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230510/2001/HHRG-118-AG00-Wstate-Test-20230510.pdf',
             data=pdf_bytes, format='pdf', compress=False, family='documents', retrieved_at='2023-05-20T12:00:00Z'),
        # 2004: older URL 1 has 'present' witness list, newer URL 2 has revised 'empty' witness list
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230510/2004/HHRG-118-AG00-WList-20230510-v1.xml',
             data=wlist_old, format='xml', media_type='text/xml', family='house/witness-xml', retrieved_at='2023-05-10T12:00:00Z'),
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230510/2004/HHRG-118-AG00-WList-20230510-v2.xml',
             data=wlist_empty, format='xml', media_type='text/xml', family='house/witness-xml', retrieved_at='2023-05-11T12:00:00Z'),
        # 2005: two 'present' captures at different URLs for the same (occasion, source) -> only fresher one wins without duplication
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230510/2005/HHRG-118-AG00-WList-20230510-a.xml',
             data=wlist_dup1, format='xml', media_type='text/xml', family='house/witness-xml', retrieved_at='2023-05-10T12:00:00Z'),
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230510/2005/HHRG-118-AG00-WList-20230510-b.xml',
             data=wlist_dup2, format='xml', media_type='text/xml', family='house/witness-xml', retrieved_at='2023-05-12T12:00:00Z'),
    ])
    import pyarrow as pa
    xml_pages = readings.stage(
        captures=staged['captures'],
        body_inventory=tmp_path / 'inventory/bodies.parquet',
        local_root=tmp_path / 'raw',
        engine=engine,
        work=tmp_path / 'reading-xml-ctx-stage',
        decided_at='2026-10-27T12:00:00Z',
        parser='xml',
        existing=staged['readings'],
    )
    combined_readings = tmp_path / 'combined-ctx-readings.parquet'
    pq.write_table(
        pa.concat_tables([pq.read_table(staged['readings']), pq.read_table(xml_pages['readings'])]),
        combined_readings,
    )
    staged['readings'] = combined_readings

    meetings = [
        dict(
            record_sha='11' * 32,
            source='house_xml',
            meetings=[
                dict(event_id=str(eid), chamber='house', congress=118, session=1, updated='2023-05-10T14:00:00Z',
                     title=f'Hearing {eid}', meeting_date='2023-05-10', meeting_type='Hearing', status='Published',
                     sittings=[], committees=[], subject_keys=[], transcript_jackets=[], videos=[])
                for eid in (2001, 2002, 2003, 2004, 2005)
            ],
        ),
    ]
    appearances = [
        # Context-free senate_page observations (no context_url stored in the observation rows!)
        ar_lake.build_appearance_record_row(sha_shared, 'senate_page', shared_html,
                                            parser_version=ar_lake.current_version('senate_page')),
        ar_lake.build_appearance_record_row(sha_updated_a, 'senate_page', updated_a_html,
                                            parser_version=ar_lake.current_version('senate_page')),
        # 2001: house_xml 'empty' replaces congress_gov 'present' -> 0 witnesses on meeting:2001
        dict(record_sha='a1' * 32, source='house_xml', event_id=2001, collection_state='empty', appearances=[]),
        dict(record_sha='b1' * 32, source='congress_gov', event_id=2001, collection_state='present',
             appearances=[dict(source_locator='congress_gov:witness[1]', name_key='cg fallback 2001', name='CG Fallback 2001', document_links=[])]),
        # 2002: house_xml 'absent' falls back to congress_gov 'present' -> 'CG Fallback 2002'
        dict(record_sha='a2' * 32, source='house_xml', event_id=2002, collection_state='absent', appearances=[]),
        dict(record_sha='b2' * 32, source='congress_gov', event_id=2002, collection_state='present',
             appearances=[dict(source_locator='congress_gov:witness[1]', name_key='cg fallback 2002', name='CG Fallback 2002', document_links=[])]),
        # 2003: house_xml 'unrecognized' blocks fallback to congress_gov 'present' -> 0 witnesses on meeting:2003
        dict(record_sha='a3' * 32, source='house_xml', event_id=2003, collection_state='unrecognized', appearances=[]),
        dict(record_sha='b3' * 32, source='congress_gov', event_id=2003, collection_state='present',
             appearances=[dict(source_locator='congress_gov:witness[1]', name_key='cg blocked 2003', name='CG Blocked 2003', document_links=[])]),
        # 2004: multi-context supersession where newer 'empty' at URL v2 supersedes older 'present' at URL v1
        ar_lake.build_appearance_record_row(sha_wlist_old, 'house_xml', wlist_old,
                                            parser_version=ar_lake.current_version('house_xml')),
        ar_lake.build_appearance_record_row(sha_wlist_empty, 'house_xml', wlist_empty,
                                            parser_version=ar_lake.current_version('house_xml')),
        # 2005: multi-context supersession where newer 'present' at URL b supersedes older 'present' at URL a without duplicating witnesses
        ar_lake.build_appearance_record_row(sha_wlist_dup1, 'house_xml', wlist_dup1,
                                            parser_version=ar_lake.current_version('house_xml')),
        ar_lake.build_appearance_record_row(sha_wlist_dup2, 'house_xml', wlist_dup2,
                                            parser_version=ar_lake.current_version('house_xml')),
    ]

    spicy_regs = spicy_input(
        spicy_committees=[
            dict(
                system_code='HSAG00',
                name='Committee on Agriculture',
                chamber='House',
                committee_type='Standing',
                parent_system_code=None,
                website_url='https://agriculture.house.gov/',
                is_current=True,
                history=[],
            ),
        ],
    )
    build_release(
        **staged,
        spicy_regs=spicy_regs,
        meeting_records=meetings,
        appearance_records=appearances,
        engine=engine,
        output=tmp_path / 'release-ctx',
        scratch=tmp_path / 'model-ctx',
    )
    witnesses = pq.read_table(tmp_path / 'release-ctx/witnesses.parquet').to_pylist()
    by_occ = {}
    for w in witnesses:
        by_occ.setdefault(w['occasion'], []).append(w['name'])

    # Both page occasions resolve, and URL A has Updated A Witness (not overwritten by URL B's later capture of shared_html)
    page_witnesses = {occ: names for occ, names in by_occ.items() if occ.startswith('page:')}
    assert len(page_witnesses) == 2
    assert sorted(names[0] for names in page_witnesses.values()) == ['Shared Body Witness', 'Updated A Witness']

    # Collection state replacement rules on 2001, 2002, 2003, 2004, 2005
    assert 'meeting:2001' not in by_occ  # 'empty' replaced congress_gov with []
    assert by_occ.get('meeting:2002') == ['CG Fallback 2002']  # 'absent' fell back to congress_gov
    assert 'meeting:2003' not in by_occ  # 'unrecognized' blocked fallback to congress_gov
    assert 'meeting:2004' not in by_occ  # newer 'empty' at v2 superseded older 'present' at v1
    assert by_occ.get('meeting:2005') == ['Fresher Witness']  # only fresher context selected without duplication


def test_entity_record_version_selection_and_completeness_admission(tmp_path):
    """ct-kw9b AC 1-6 & ct-vpo2:
    - Multiple parser_version rows for the same (record_sha, source) select only the pinned current version.
    - Expected candidates in captures + readings must be settled in meeting_records / appearance_records or active_unreadable.
    """
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    house_cm_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<committee-meeting congress-num="118" session-num="1" meeting-id="HHRG118888" meeting-type="HHRG">
  <meeting-details>
    <meeting-title>Current Version Title</meeting-title>
    <meeting-date><calendar-date>2023-06-01</calendar-date></meeting-date>
    <committees><committee-name id="AG00">Committee on Agriculture</committee-name></committees>
  </meeting-details>
</committee-meeting>"""
    house_wl_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<witness-list meeting-id="HHRG118888">
  <panel sort-order="1">
    <witness display-order="1">
      <witness-name><firstname>Current</firstname><lastname>Witness</lastname></witness-name>
    </witness>
  </panel>
</witness-list>"""
    pdf_bytes = b'%PDF-1.7\nstatement\n%%EOF\n'
    sha_cm = hashlib.sha256(house_cm_xml).hexdigest()
    sha_wl = hashlib.sha256(house_wl_xml).hexdigest()

    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230601/118888/HHRG-118-AG00-20230601.xml',
             data=house_cm_xml, format='xml', media_type='text/xml', family='house/meeting-xml', retrieved_at='2023-06-01T12:00:00Z'),
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230601/118888/HHRG-118-AG00-WList-20230601.xml',
             data=house_wl_xml, format='xml', media_type='text/xml', family='house/witness-xml', retrieved_at='2023-06-01T12:00:00Z'),
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230601/118888/HHRG-118-AG00-Wstate-W-20230601.pdf',
             data=pdf_bytes, format='pdf', compress=False, family='documents', retrieved_at='2023-06-01T12:00:00Z'),
    ])
    # Also stage XML readings so readings table has xml_root='committee-meeting' and 'witness-list'
    raw = tmp_path / 'raw'
    xml_pages = readings.stage(
        captures=staged['captures'],
        body_inventory=tmp_path / 'inventory/bodies.parquet',
        local_root=raw,
        engine=engine,
        work=tmp_path / 'reading-xml-stage',
        decided_at='2026-10-27T12:00:00Z',
        parser='xml',
        existing=staged['readings'],
    )
    import pyarrow as pa
    combined_readings = tmp_path / 'combined-readings.parquet'
    pq.write_table(
        pa.concat_tables([pq.read_table(staged['readings']), pq.read_table(xml_pages['readings'])]),
        combined_readings,
    )
    staged['readings'] = combined_readings

    cur_mr_ver = mr_lake.current_version('house_xml')
    cur_ar_ver = ar_lake.current_version('house_xml')
    cur_mr_row = mr_lake.build_meeting_record_row(sha_cm, 'house_xml', house_cm_xml, parser_version=cur_mr_ver)
    old_mr_row = dict(cur_mr_row, parser_version='old-mr-v0',
                      meetings=[dict(cur_mr_row['meetings'][0], title='Stale Old Version Title')])
    cur_ar_row = ar_lake.build_appearance_record_row(sha_wl, 'house_xml', house_wl_xml, parser_version=cur_ar_ver)
    old_ar_row = dict(cur_ar_row, parser_version='old-ar-v0',
                      appearances=[dict(cur_ar_row['appearances'][0], name='Stale Old Version Witness')])

    spicy_regs = spicy_input(
        spicy_committees=[
            dict(
                system_code='HSAG00',
                name='Committee on Agriculture',
                chamber='House',
                committee_type='Standing',
                parent_system_code=None,
                website_url='https://agriculture.house.gov/',
                is_current=True,
                history=[],
            ),
        ],
    )

    # 1. Both old and current versions present: SQL selects only current version and completeness succeeds
    build_release(
        **staged,
        spicy_regs=spicy_regs,
        meeting_records=[old_mr_row, cur_mr_row],
        appearance_records=[old_ar_row, cur_ar_row],
        engine=engine,
        output=tmp_path / 'release-ok',
        scratch=tmp_path / 'model-ok',
    )
    m_out = pq.read_table(tmp_path / 'release-ok/meetings.parquet').to_pylist()
    assert len(m_out) == 1 and m_out[0]['title'] == 'Current Version Title'
    w_out = pq.read_table(tmp_path / 'release-ok/witnesses.parquet').to_pylist()
    assert len(w_out) == 1 and w_out[0]['name'] == 'Current Witness'

    # 2. Only old version present (missing current reading): refused by entity_profile_completeness
    with pytest.raises(ValueError, match='Release key invariant failed'):
        build_release(
            **staged,
            spicy_regs=spicy_regs,
            meeting_records=[old_mr_row],
            appearance_records=[cur_ar_row],
            engine=engine,
            output=tmp_path / 'release-old-mr',
            scratch=tmp_path / 'model-old-mr',
        )

    # 3. Missing current reading settled via active_unreadable for meeting_records.house_xml at cur_mr_ver: succeeds!
    unreadable_file = tmp_path / 'unreadable-mr.jsonl'
    unreadable_file.write_text(json.dumps(dict(
        id='u1',
        body_sha256=None,
        record_sha=sha_cm,
        parser='meeting_records.house_xml',
        parser_version=cur_mr_ver,
        supersedes=None,
    )) + '\n')
    build_release(
        **staged,
        spicy_regs=spicy_regs,
        unreadable_files=[dict(key='unreadable/mr.jsonl', path=str(unreadable_file))],
        meeting_records=[old_mr_row],
        appearance_records=[cur_ar_row],
        engine=engine,
        output=tmp_path / 'release-unreadable-settled',
        scratch=tmp_path / 'model-unreadable-settled',
    )


def _lake_subject_lists(steps):
    """Give ranked records the lake's non-null subject_keys elements, which JSON fixtures cannot declare."""
    for step in steps:
        if step['name'] == 'meeting_records_ranked':
            yield dict(step, name='meeting_records_ranked_json')
            yield dict(name='meeting_records_ranked', materialize=True, sql="SELECT * REPLACE "
                       "(arrow_cast(subject_keys,'List(non-null Utf8)') AS subject_keys) FROM meeting_records_ranked_json")
        else:
            yield step


def _resolved_meetings(tmp_path, records, pins=(), conflicts=(), lake_lists=False):
    """Run only the maintained meeting SQL over stated records, with no capture history."""
    from congress_api.retention.provenance import json_input, run_job
    from docspec_client.client import NativeDatasets
    from viewer_publication.archive_model import MEETING_RECORD_FIELDS, SPICY_SCHEMAS, _normalize_meeting_rows, meeting_steps, selected_record_step
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    inputs = [json_input(tmp_path, 'meeting_records_input', _normalize_meeting_rows(records, 'v'), **MEETING_RECORD_FIELDS),
        json_input(tmp_path, 'parser_versions', list(pins), parser='Utf8', version='Utf8'),
        json_input(tmp_path, 'meeting_sources', [dict(kind='meeting', source='house_xml', priority=1), dict(kind='meeting', source='congress_gov', priority=2)], kind='Utf8', source='Utf8', priority='Int64'),
        json_input(tmp_path, 'recording_sources', [], kind='Utf8', pattern='Utf8', key_template='Utf8'),
        json_input(tmp_path, 'meeting_status_conflicts', [dict(event_id=e, held_date='2019-11-13', publisher_status='Canceled', evidence='read') for e in conflicts],
            event_id='Int64', held_date='Utf8', publisher_status='Utf8', evidence='Utf8'),
        json_input(tmp_path, 'committee_codes', [], id='Utf8', code='Utf8', system_code='Utf8', chamber='Utf8'),
        json_input(tmp_path, 'spicy_bill_committee_activities', [], **SPICY_SCHEMAS['spicy_bill_committee_activities']),
        json_input(tmp_path, 'spicy_congress_bills', [], **SPICY_SCHEMAS['spicy_congress_bills']),
        json_input(tmp_path, 'spicy_nominations', [], **SPICY_SCHEMAS['spicy_nominations'])]
    captures = """SELECT arrow_cast(NULL,'FixedSizeBinary(32)') AS sha256,cast(NULL AS VARCHAR) AS retrieved_at,cast(NULL AS VARCHAR) AS mode,
        cast(NULL AS BOOLEAN) AS complete,cast(NULL AS VARCHAR) AS outcome,cast(NULL AS INT) AS http_status WHERE false"""
    result = run_job(tmp_path, engine, inputs=inputs, outputs=[],
        steps=[dict(name='captures', sql=captures), selected_record_step('meeting_records', 'meeting_records_input'),
               *(_lake_subject_lists(meeting_steps()) if lake_lists else meeting_steps())],
        queries=[dict(name='rows', sql=f"""SELECT event_id,congress,congress_gov_updated,house_xml_updated,congress_gov_meeting_type,
            sittings[1]['start'] AS s_start,sittings[1]['end'] AS s_end,sittings[1]['place'] AS place,sittings[1]['room'] AS room,
            coalesce(array_length(sittings),0) AS sitting_count,status,not_held,
            coalesce(array_length(videos),0) AS video_count,videos[1]['url'] AS video_url,
            array_to_string(transcript_jackets,' ') AS jackets,subject_keys FROM meetings_resolved ORDER BY event_id""")])
    return result['rows']


def _record(sha, source, *, states=None, sittings=(), **fields):
    return dict(record_sha=sha * 32, source=source, meetings=[dict(dict(event_id='100', chamber='house', congress=118,
        sittings=list(sittings), collection_states=states or {}), **fields)])


CONGRESS_SITTING = dict(start='2019-11-13T19:00:00Z', room='1300', building='Longworth House Office Building')
HOUSE_SITTING = dict(start='2019-11-13T14:00:00-05:00', end='2019-11-13T16:30:00-05:00', room='9', building='LHOB', address='DC 20515')


@pytest.mark.parametrize('lake_lists', [False, True])
@pytest.mark.parametrize('event_id,matching_body,independent_subject,expected', [
    ('115732', True, False, ['118-hr-4755']),
    ('115732', True, True, ['118-hr-4755', '118-hr-4775']),
    ('115732', False, False, ['118-hr-4755', '118-hr-4775']),
    ('115733', True, False, ['118-hr-4755', '118-hr-4775']),
])
def test_conflicting_house_attachment_filename_does_not_supply_a_meeting_subject(
        tmp_path, event_id, matching_body, independent_subject, expected, lake_lists):
    # A current observation can omit the collection and inherit it from a
    # record of the same update time. The correction follows the chosen list.
    stamp = '2023-07-27T17:42:41.120'
    house = _record('aa', 'house_xml', event_id=event_id, updated=stamp,
                    subject_keys=['118-hr-4755', '118-hr-4775'])
    if matching_body:
        house['record_sha'] = 'b342348e26e8a37a2f4f0a5be44d2fc9bccdaac195305a122cedb534dad6916a'
    records = [_record('00', 'house_xml', event_id=event_id, updated=stamp), house]
    if independent_subject:
        records.append(_record('11', 'congress_gov', event_id=event_id, subject_keys=['118-hr-4775']))
    row, = _resolved_meetings(tmp_path, records, lake_lists=lake_lists)
    assert row['subject_keys'] == expected


def test_congress_gov_leads_and_house_fills_only_what_it_lacks(tmp_path):
    rows = _resolved_meetings(tmp_path, [
        _record('11', 'house_xml', updated='2019-11-10T08:00:00', meeting_type='HHRG', sittings=[HOUSE_SITTING]),
        _record('22', 'congress_gov', updated='2019-11-11T00:00:00Z', meeting_type='Hearing', sittings=[CONGRESS_SITTING])])
    assert str(rows[0]['s_start']).startswith('2019-11-13T19:00:00') and rows[0]['room'] == '1300'
    assert str(rows[0]['s_end']).startswith('2019-11-13T21:30:00')  # Only House states the end.
    assert rows[0]['place'] == '1300, Longworth House Office Building, DC 20515'  # Only House states the address.
    assert rows[0]['house_xml_updated'] == '2019-11-10T08:00:00' and rows[0]['congress_gov_meeting_type'] == 'Hearing'
    assert str(rows[0]['congress_gov_updated']).startswith('2019-11-11T00:00:00')


@pytest.mark.parametrize('conflicts,day,expected', [((), '2019-11-13', True), ((100,), '2019-11-13', False),
    ((100,), '2019-11-14', True), ((100,), None, True)])
def test_a_curated_status_conflict_keeps_the_publisher_status_but_the_meeting_sat(tmp_path, conflicts, day, expected):
    rows = _resolved_meetings(tmp_path, [_record('22', 'congress_gov', meeting_date=day, status='Canceled', not_held=True, title='Water resources development acts review')], conflicts=conflicts)
    assert (rows[0]['status'], rows[0]['not_held']) == ('Canceled', expected)


def test_field_hearing_place_comes_from_the_house_record(tmp_path):
    field = dict(start='2019-11-13T14:00:00-05:00', building='City Hall', address='1 Main St, Richmond, MI, 48062')
    rows = _resolved_meetings(tmp_path, [_record('11', 'house_xml', sittings=[field]),
        _record('22', 'congress_gov', sittings=[dict(start='2019-11-13T19:00:00Z')])])
    assert rows[0]['place'] == 'City Hall, 1 Main St, Richmond, MI, 48062'


def test_house_only_sitting_keeps_its_stated_instant(tmp_path):
    rows = _resolved_meetings(tmp_path, [_record('11', 'house_xml', sittings=[HOUSE_SITTING])])
    assert str(rows[0]['s_start']).startswith('2019-11-13T19:00:00') and rows[0]['congress_gov_updated'] is None


@pytest.mark.parametrize('state', ['empty', 'unrecognized'])
def test_explicit_empty_house_sittings_never_fall_back(tmp_path, state):
    rows = _resolved_meetings(tmp_path, [_record('11', 'house_xml', states=dict(sittings=state)),
        _record('22', 'congress_gov', sittings=[CONGRESS_SITTING])])
    assert rows[0]['sitting_count'] == 0


STAMP = '2024-05-17T15:48:16Z'
STATED_VIDEO = dict(url='https://www.youtube.com/watch?v=fczBew_ooZ8', title='Hearing')


@pytest.mark.parametrize('omitting,stating', [('11', '22'), ('22', '11')])
def test_a_record_omitting_a_collection_under_the_same_updated_keeps_the_stated_one(tmp_path, omitting, stating):
    """ct-5kk7: event 102827 was re-served with its updateDate unchanged and no videos key, and won the tie."""
    rows = _resolved_meetings(tmp_path, [
        _record(omitting, 'congress_gov', updated=STAMP, states=dict(videos='absent', transcript_jackets='present'),
            transcript_jackets=[94939]),
        _record(stating, 'congress_gov', updated=STAMP, states=dict(videos='present', transcript_jackets='absent'),
            videos=[STATED_VIDEO])])
    assert (rows[0]['video_count'], rows[0]['video_url'], rows[0]['jackets']) == (1, STATED_VIDEO['url'], '94939')


def test_a_later_updated_that_omits_videos_removes_them(tmp_path):
    rows = _resolved_meetings(tmp_path, [
        _record('11', 'congress_gov', updated=STAMP, states=dict(videos='present'), videos=[STATED_VIDEO]),
        _record('22', 'congress_gov', updated='2024-06-01T00:00:00Z', states=dict(videos='absent'))])
    assert rows[0]['video_count'] == 0


@pytest.mark.parametrize('state', ['empty', 'unrecognized'])
def test_explicit_empty_videos_under_the_same_updated_never_fall_back(tmp_path, state):
    rows = _resolved_meetings(tmp_path, [
        _record('11', 'congress_gov', updated=STAMP, states=dict(videos=state)),
        _record('22', 'congress_gov', updated=STAMP, states=dict(videos='present'), videos=[STATED_VIDEO])])
    assert rows[0]['video_count'] == 0


def test_congress_is_only_what_a_record_states(tmp_path):
    rows = _resolved_meetings(tmp_path, [_record('11', 'congress_gov', congress=None, sittings=[CONGRESS_SITTING])])
    assert rows[0]['congress'] is None


def _versioned(sha, event, version):
    record = _record(sha, 'house_xml', event_id=event)
    return dict(record, parser_version=version)


def test_pinned_versions_select_by_equality_and_an_unpinned_job_takes_all(tmp_path):
    records = [_versioned('11', '100', 'pinned'), _versioned('22', '200', 'other'), _versioned('33', '300', 'pinned')]
    selected = lambda work, pins: [row['event_id'] for row in _resolved_meetings(tmp_path / work, records, pins)]
    for work in ('all', 'one', 'absent', 'repeat'):
        (tmp_path / work).mkdir()
    assert selected('all', []) == [100, 200, 300]
    pin = dict(parser='meeting_records.house_xml', version='pinned')
    assert selected('one', [pin]) == [100, 300]  # An extra version in the input is refused.
    assert selected('repeat', [pin, pin]) == [100, 300]  # A repeated pin cannot duplicate records.
    # A pin no record has selects nothing rather than falling back to every record.
    assert selected('absent', [dict(pin, version='missing')]) == []


def test_another_chambers_pin_does_not_select_this_source(tmp_path):
    rows = _resolved_meetings(tmp_path, [_versioned('11', '100', 'pinned')], [dict(parser='meeting_records.congress_gov', version='pinned')])
    assert rows == []


def test_zip_contents_are_the_documents_from_receipts_to_release(tmp_path):
    """Real receipt lines through captures, readings and the model, not model-only rows."""
    from viewer_publication.archive_model import build_release
    import io, zipfile
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    pdf = b'%PDF-1.7\nzip member transcript bytes\n%%EOF\n'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('CHRG-1/pdf/CHRG-1.pdf', pdf)
    zip_bytes = buffer.getvalue()
    lone_zip = b'PK\x05\x06' + bytes(18)
    direct = b'%PDF-1.7\ndirect document bytes\n%%EOF\n'
    bad = b'%PDF-1.7\nmember of a failed container\n%%EOF\n'
    raw = tmp_path / 'raw'
    def body(data, gz=False):
        digest = hashlib.sha256(data).hexdigest()
        path = raw / f'bodies/sha256/{digest[:2]}/{digest}'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return dict(sha256=digest, bytes=len(data), media_type='application/octet-stream', fidelity='exact-bytes', stored_suffix='', stored_bytes=len(data),
            stored_md5=hashlib.md5(data).hexdigest(), sniff_version=readings.current_version('sniff'))
    def line(url, entries, **extra):
        return dict(writer=dict(job='fixture', commit='a' * 40), run_id='fixture', mode='fetch', family='documents', outcome='stored', requested_url=url, url=url,
            response_headers={}, http_status=200, complete=True, retrieved_at='2026-10-27T12:00:00Z', captures=entries, **extra)
    good_url, failed_url = 'https://fixture.test/CHRG-1.zip', 'https://fixture.test/failed.zip'
    lines = [
        line(good_url, [dict(body(zip_bytes), sniffed_format='zip', expansion='expanded'),
            dict(body(pdf), sniffed_format='pdf', intact=True, member_path='CHRG-1/pdf/CHRG-1.pdf')]),
        # A repeated container row on another attempt must not fan the member out.
        line(good_url, [dict(body(zip_bytes), sniffed_format='zip', expansion='expanded'),
            dict(body(pdf), sniffed_format='pdf', intact=True, member_path='CHRG-1/pdf/CHRG-1.pdf')]),
        line(failed_url, [dict(body(bad), sniffed_format='pdf', intact=True, member_path='x/bad.pdf')], complete=False) if False else
        dict(line(failed_url, [dict(body(bad), sniffed_format='pdf', intact=True, member_path='x/bad.pdf')]), complete=False),
        line('https://fixture.test/lone.zip', [dict(body(lone_zip), sniffed_format='zip')]),
        line('https://fixture.test/direct.pdf', [dict(body(direct), sniffed_format='pdf', intact=True)]),
    ]
    build_release(**_staged_lines(tmp_path, engine, raw, lines), engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    release = tmp_path / 'release'
    rows = pq.read_table(release / 'list.parquet').to_pylist()
    formats = sorted(row['format'] for row in rows)
    assert formats == ['pdf', 'pdf', 'zip'], rows  # Member and direct PDFs, and the ZIP with no contents.
    key = lambda data: hashlib.sha256(data).digest()[:8]
    details = pq.read_table(release / 'detail.parquet').to_pylist()
    member = next(d for d in details if d['saved_body'] == hashlib.sha256(pdf).digest())
    assert not member['alternates']
    links = {row['link_key']: row['list_row'] for row in pq.read_table(release / 'links.parquet').to_pylist()}
    row_of_member = details.index(member)
    assert links[key(zip_bytes)] == links[key(pdf)] == row_of_member  # The ZIP's public key finds its document.
    assert key(bad) not in links  # A failed container's member stays out.
    sources = pq.read_table(release / 'sources.parquet').to_pylist()
    mine = [s for s in sources if s['list_row'] == row_of_member]
    assert {(s['url'], s['member_path']) for s in mine} == {(good_url, 'CHRG-1/pdf/CHRG-1.pdf')}
    assert all(s['url'] for s in sources)


def test_imported_zip_identical_to_a_good_download_keeps_its_members(tmp_path):
    """The Senate Finance shape, as raw lines: a direct good fetch with no expansion, and a retained
    import of the same bytes that expanded it. Its members have no other good row."""
    from viewer_publication.archive_model import build_release
    import io, zipfile
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    pdf = b'%PDF-1.7\nimported member only\n%%EOF\n'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('A/one.pdf', pdf)
    data = buffer.getvalue()
    other = b'PK\x03\x04 an import with no good download'
    orphan = b'%PDF-1.7\nmember of an unverified import\n%%EOF\n'
    raw = tmp_path / 'raw'
    url = 'https://fixture.test/download/appendix&download=1'
    def body(content):
        digest = hashlib.sha256(content).hexdigest()
        path = raw / f'bodies/sha256/{digest[:2]}/{digest}'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return dict(sha256=digest, bytes=len(content), fidelity='exact-bytes', stored_suffix='', stored_bytes=len(content),
            stored_md5=hashlib.md5(content).hexdigest(), sniff_version=readings.current_version('sniff'))
    def entry(content, fmt, **extra):
        return dict(body(content), media_type='application/octet-stream', sniffed_format=fmt, **extra)
    direct = dict(writer=dict(job='fixture', commit='a' * 40), run_id='fixture', mode='fetch', family='documents', outcome='stored', requested_url=url, url=url,
        response_headers={}, http_status=200, complete=True, retrieved_at='2026-09-29T00:00:00Z', captures=[entry(data, 'zip')])
    def imported(page, zipped, member, name):
        return dict(direct, mode='retained_import', requested_url=page, url=page, retrieved_at='2026-10-16T00:00:00Z',
            source_associations=[dict(original_url=page + '-original', basis='explicit_retained_download_wrapper')],
            captures=[entry(zipped, 'zip', expansion='expanded'), entry(member, 'pdf', intact=True, member_path=name)])
    lines = [direct, imported(url, data, pdf, 'A/one.pdf'), imported('https://fixture.test/unverified', other, orphan, 'B/two.pdf')]
    decisions = tmp_path / 'recoveries.jsonl'
    decisions.write_text(''.join(json.dumps(dict(id=name, body_sha256=hashlib.sha256(content).hexdigest(), original_url=page + '-original', recovered_filename=None,
        recovered_url=page, kind='recovered_document', identity_note=None, decided_at='2026-10-16T00:00:00Z', supersedes=None, recovery_record_version=2)) + '\n'
        for name, content, page in (('one', data, url), ('two', other, 'https://fixture.test/unverified'))))
    recovery_files = [dict(key='provenance/recoveries/fixture.jsonl', path=str(decisions))]
    staged = _staged_lines(tmp_path, engine, raw, lines, day='2026-10-16', recovery_files=recovery_files)
    modes = {(r['mode'], r['member_path']) for r in pq.read_table(staged['captures'], columns=['mode', 'member_path']).to_pylist()}
    assert ('retained_import', 'A/one.pdf') in modes, modes
    # The unverified import's ZIP and its member are two recovered files of one dead link, whose text the model
    # cannot read: a review must name them before the build publishes (ct-u9y4 item 4).
    from viewer_publication.archive_model_profile import ROOT, _definition_hashes
    root = tmp_path / 'root'
    for relative in _definition_hashes(ROOT):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, root / relative)
    roles = root / 'model/registries/recovered-file-roles.json'
    roles.write_text(json.dumps(json.loads(roles.read_text()) + [dict(original_url='https://fixture.test/unverified-original',
        body_sha=hashlib.sha256(content).hexdigest(), role='undecided', evidence='fixture') for content in (other, orphan)]))
    build_release(**staged, recovery_files=recovery_files, engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model', root=root)
    release = tmp_path / 'release'
    details = pq.read_table(release / 'detail.parquet').to_pylist()
    bodies = {d['saved_body'] for d in details}
    assert hashlib.sha256(pdf).digest() in bodies
    assert hashlib.sha256(orphan).digest() not in bodies  # No good download proves that import's bytes.
    member = next(i for i, d in enumerate(details) if d['saved_body'] == hashlib.sha256(pdf).digest())
    links = {row['link_key']: row['list_row'] for row in pq.read_table(release / 'links.parquet').to_pylist()}
    assert links[hashlib.sha256(data).digest()[:8]] == member
    assert hashlib.sha256(data).digest() not in bodies  # The ZIP is a source record, not a document.
    assert {(s['url'], s['member_path']) for s in pq.read_table(release / 'sources.parquet').to_pylist() if s['list_row'] == member} == {(url, 'A/one.pdf')}
    lookup = hashlib.sha256(b'lookup:fixture.test/download/appendix&download=1').digest()[:8]
    assert [r['list_row'] for r in pq.read_table(release / 'urls.parquet').to_pylist() if r['lookup_key'] == lookup] == [member]


def _stored(raw, data, fmt, **extra):
    """One capture entry whose body is stored uncompressed under `raw` (a PDF is intact)."""
    digest = hashlib.sha256(data).hexdigest()
    path = raw / f'bodies/sha256/{digest[:2]}/{digest}'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return dict(sha256=digest, bytes=len(data), media_type='application/octet-stream', fidelity='exact-bytes', stored_suffix='',
        stored_bytes=len(data), stored_md5=hashlib.md5(data).hexdigest(), sniff_version=readings.current_version('sniff'),
        sniffed_format=fmt, **({'intact': True} if fmt == 'pdf' else {}), **extra)


def _fetched(url, entries, requested_url=None):
    """One good fetch line answered at `url`."""
    return dict(writer=dict(job='fixture', commit='a' * 40), run_id='fixture', mode='fetch', family='documents', outcome='stored',
        requested_url=requested_url or url, url=url, response_headers={}, http_status=200, complete=True,
        retrieved_at='2026-10-27T12:00:00Z', captures=entries)


def _govinfo_zip(package, member_html, pdf):
    """A GovInfo package ZIP holding P/html/P.htm and P/pdf/P.pdf."""
    import io, zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(f'{package}/html/{package}.htm', member_html)
        archive.writestr(f'{package}/pdf/{package}.pdf', pdf)
    return buffer.getvalue()


def _staged_lines(tmp_path, engine, raw, lines, *, day='2026-10-27', recovery_files=()):
    """Receipt lines, their bodies already under `raw`, through captures, html readings and
    filenames: the capture inputs and pins build_release takes."""
    receipt = raw / f'receipts/documents/{day}/slice.jsonl.gz'
    receipt.parent.mkdir(parents=True, exist_ok=True)
    encoded = gzip.compress(''.join(json.dumps(r) + '\n' for r in lines).encode(), mtime=0)
    receipt.write_bytes(encoded)
    pin = tmp_path / 'pin.json'
    pin.write_text(json.dumps(dict(path=str(receipt), size=len(encoded), sha256=hashlib.sha256(encoded).hexdigest(), producer='fixture creation')))
    captures = stage_captures([dict(key=receipt.relative_to(raw).as_posix(), path=str(receipt), qualification=str(pin))], engine=engine, work=tmp_path / 'stage') / 'captures.parquet'
    inventory = tmp_path / 'inventory'
    inventory.mkdir()
    run_job(inventory, engine, inputs=[dict(name='captures', kind='parquet', path=str(captures))], steps=[], outputs=[parquet_output(inventory, 'bodies',
        """SELECT DISTINCT sha256 AS body_sha,'bodies/sha256/'||substr(encode(sha256,'hex'),1,2)||'/'||encode(sha256,'hex') AS physical_key,
        'bodies/sha256/'||substr(encode(sha256,'hex'),1,2)||'/'||encode(sha256,'hex') AS relative_path,stored_bytes FROM captures WHERE sha256 IS NOT NULL""", ['body_sha'])])
    pages = readings.stage(captures=captures, body_inventory=inventory / 'bodies.parquet', local_root=raw, engine=engine, work=tmp_path / 'read', decided_at='2026-10-27T12:00:00Z', parser='html')
    names = filenames.stage(captures=captures, recovery_files=recovery_files, engine=engine, work=tmp_path / 'names', decided_at='2026-10-27T12:00:00Z')
    return dict(captures=captures, readings=pages['readings'], filename_readings=names['readings'],
        parser_versions={p: readings.current_version(p) for p in ['sniff', 'html', 'xml', 'json']}, catalog_version=names['catalog_version'])


def _govinfo_release(tmp_path, packages):
    """Receipt lines for GovInfo packages through captures, html readings and the model.

    Each package: a details page linking the PDF, the HTML and the ZIP each in its own
    `li`; direct HTML bodies; a ZIP holding P/html/P.htm and P/pdf/P.pdf; the direct PDF
    with the member PDF's bytes.
    """
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    raw = tmp_path / 'raw'
    lines, bodies = [], {}
    for package, (direct_htmls, member_html) in packages.items():
        base = f'https://www.govinfo.gov/content/pkg/{package}'
        pdf = f'%PDF-1.7\n{package} transcript\n%%EOF\n'.encode()
        zip_bytes = _govinfo_zip(package, member_html, pdf)
        details = (f'<html><head><title>{package} details</title></head><body><ul>'
                   f'<li><a href="{base}/pdf/{package}.pdf">PDF</a></li><li><a href="{base}/html/{package}.htm">Text</a></li>'
                   f'<li><a href="{base}.zip">ZIP</a></li></ul></body></html>').encode()
        bodies[package] = dict(pdf=pdf, zip=zip_bytes, member=member_html, direct=direct_htmls)
        lines.append(_fetched(f'https://www.govinfo.gov/app/details/{package}', [_stored(raw, details, 'html')]))
        lines.extend(_fetched(f'{base}/html/{package}.htm', [_stored(raw, data, 'html')]) for data in direct_htmls)
        lines.append(_fetched(f'{base}/pdf/{package}.pdf', [_stored(raw, pdf, 'pdf')]))
        lines.append(_fetched(f'{base}.zip', [_stored(raw, zip_bytes, 'zip', expansion='expanded'),
            _stored(raw, member_html, 'html', member_path=f'{package}/html/{package}.htm'),
            _stored(raw, pdf, 'pdf', member_path=f'{package}/pdf/{package}.pdf')]))
    build_release(**_staged_lines(tmp_path, engine, raw, lines), engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    release = tmp_path / 'release'
    return bodies, {name: pq.read_table(release / f'{name}.parquet').to_pylist() for name in ('list', 'detail', 'links', 'sources')}


def _transcript_html(package, address, tail=''):
    paragraph = f'    The committee received testimony on {package}, rural transportation and public lands. \n' * 40
    return (f'<html><head><title>Hearing {package}</title></head><body><pre>{paragraph}'
            f'    Please also email it to {address}.\n{tail}</pre></body></html>').encode()


def _cloudflare(address, key):
    token = bytes([key]) + bytes(b ^ key for b in address.encode())
    return f'<a href="/cdn-cgi/l/email-protection" class="__cf_email__" data-cfemail="{token.hex()}">[email&#160;protected]</a>'


def test_govinfo_member_and_its_direct_copy_are_one_document(tmp_path):
    """The direct HTML (Cloudflare-obfuscated per fetch, once with a \\x1a) and the ZIP member HTML
    sit at one published address, so equal text is one document; really different text is two
    versions of it."""
    address = 'DocumentsTI@mail.house.gov'
    bodies, release = _govinfo_release(tmp_path, {
        'CHRG-119hhrg1': ([_transcript_html(1, _cloudflare(address, 0x4d)), _transcript_html(1, _cloudflare(address, 0x21), '\x1a\n')],
                          _transcript_html(1, address)),
        'CHRG-119hhrg2': ([_transcript_html(2, _cloudflare(address, 0x4d))],
                          _transcript_html(2, address).replace(b'public lands', b'tribal lands'))})
    key = lambda data: hashlib.sha256(data).digest()[:8]
    links = {row['link_key']: row['list_row'] for row in release['links']}
    details, rows = release['detail'], release['list']
    one = bodies['CHRG-119hhrg1']
    row = links[key(one['pdf'])]
    assert all(links[key(data)] == row for data in [one['zip'], one['member'], *one['direct']])
    assert [r for r, d in enumerate(details) if d['package_id'] == 'CHRG-119hhrg1'] == [row]
    assert rows[row]['format'] == 'pdf' and not rows[row]['version_keys']
    assert [a['format'] for a in details[row]['alternates']] == ['html']
    assert rows[row]['title'] == 'Hearing 1'  # The HTML rendition's title, never the link word "PDF".
    mine = {(s['url'], s['member_path']) for s in release['sources'] if s['list_row'] == row}
    assert ('https://www.govinfo.gov/content/pkg/CHRG-119hhrg1.zip', 'CHRG-119hhrg1/html/CHRG-119hhrg1.htm') in mine
    two = bodies['CHRG-119hhrg2']
    versions = {links[key(two['member'])], links[key(two['direct'][0])]}
    assert len(versions) == 2
    shared = [set(rows[r]['version_keys']) for r in versions]
    assert shared[0] and shared[0] == shared[1]


def test_a_page_never_groups_itself_through_its_own_navigation_links(tmp_path):
    """green-g: alert_act_title_ii_ans_section_by_section.pdf took a press release's <title> because the
    release page's share ('#') and skip ('#main') links sit in the PDF link's row and resolve to the page."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    page_url = 'https://armedservices.house.gov/news/documentsingle.aspx?DocumentID=6459'
    pdf_url = 'https://armedservices.house.gov/uploadedfiles/alert_act_title_ii_ans_section_by_section.pdf'
    words = 'The committee passed the air safety bill with bipartisan support. ' * 30
    page = (f'<html><head><title>Chairman Praises Committee Passage of Air Safety Bill</title></head><body>'
            f'<a href="#main">Skip to Content</a><main id="main"><p>{words}</p><table><tr><td>'
            f'<a href="#">Share on Facebook</a><a href="#">Print this Page</a> Read the section by section '
            f'<a href="{pdf_url}">here</a></td></tr></table></main><a href="#wrapper">Back to top</a></body></html>').encode()
    pdf = b'%PDF-1.7\nALERT Act Title II section by section\n%%EOF\n'
    staged = _stage_raw_fixture(tmp_path, engine, [dict(url=page_url, data=page, format='html'),
                                                   dict(url=pdf_url, data=pdf, format='pdf', compress=False)])
    build_release(captures=staged['captures'], readings=staged['readings'], filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json']},
        catalog_version=staged['catalog_version'], engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    rows = pq.read_table(tmp_path / 'release/detail.parquet').to_pylist()
    saved = next(r for r in rows if r['filename'] == 'alert_act_title_ii_ans_section_by_section.pdf')
    assert not saved['alternates'] and saved['title'] is None  # 'here' is a link word; the page is not a rendition.
    assert len(rows) == 2


def test_a_page_listed_beside_a_file_is_not_one_of_its_formats(tmp_path):
    """ct-h3jb (candidate a70ebc3d1466): each Financial Services event page has a table row with a
    "here" link to that hearing's PDF and a "Full Committee" link to one listing page. The listing
    page became every PDF's HTML version, so seven PDFs were one document and six could not be
    opened. Files a publisher lists together are one document only when they also share a name.
    The real listing page (/events/default.aspx) is site furniture since ct-xj8s, never a document, so
    a listing page the furniture list does not name stands in for it here."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    site = 'https://democrats-financialservices.house.gov'
    listing_url = f'{site}/news/documentquery.aspx?DocumentTypeID=27'
    words = 'The committee considers legislation and holds hearings on housing and insurance. ' * 30
    listing = (f'<html><head><title>Committee Events</title></head><body><main><p>{words}</p></main></body></html>').encode()
    dates = ['20260604', '20260714', '20260915']
    pdf_urls = [f'https://docs.house.gov/meetings/BA/BA00/{d}/1193{i}/HHRG-119-BA00-{d}-SD002.pdf' for i, d in enumerate(dates)]
    pdfs = [f'%PDF-1.7\nMinority views for the hearing of {d}\n%%EOF\n'.encode() for d in dates]
    events = [(f'{site}/events/eventsingle.aspx?EventID=41533{i}',
               (f'<html><head><title>Hearing of {d}</title></head><body><main><p>Hearing {d}. {words}</p><table><tr><td>'
                f'<a href="{listing_url}">Full Committee</a> Read the minority views <a href="{pdf_url}">here</a>'
                f'</td></tr></table></main></body></html>').encode())
              for i, (d, pdf_url) in enumerate(zip(dates, pdf_urls))]
    # One bill text in two formats under one name, listed in one row: these are one document.
    bill = 'https://www.congress.gov/117/bills/hr5376'
    bill_pdf, bill_html = b'%PDF-1.7\nH.R. 5376 engrossed amendment Senate\n%%EOF\n', (
        f'<html><head><title>H.R. 5376</title></head><body><pre>{"An Act to provide for reconciliation. " * 40}</pre></body></html>').encode()
    floor = (f'<html><head><title>Bills This Week</title></head><body><main><p>{words}</p><table><tr><td>'
             f'<a href="{bill}/BILLS-117hr5376eas.pdf">PDF</a> <a href="{bill}/generated/BILLS-117hr5376eas.html">HTML</a>'
             f'</td></tr></table></main></body></html>').encode()
    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url=listing_url, data=listing, format='html'),
        *[dict(url=url, data=data, format='html') for url, data in events],
        *[dict(url=url, data=data, format='pdf', compress=False) for url, data in zip(pdf_urls, pdfs)],
        dict(url='https://docs.house.gov/floor/Default.aspx', data=floor, format='html'),
        dict(url=f'{bill}/BILLS-117hr5376eas.pdf', data=bill_pdf, format='pdf', compress=False),
        dict(url=f'{bill}/generated/BILLS-117hr5376eas.html', data=bill_html, format='html')])
    build_release(captures=staged['captures'], readings=staged['readings'], filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json']},
        catalog_version=staged['catalog_version'], engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    details = pq.read_table(tmp_path / 'release/detail.parquet').to_pylist()
    links = {row['link_key']: row['list_row'] for row in pq.read_table(tmp_path / 'release/links.parquet').to_pylist()}
    key = lambda data: hashlib.sha256(data).digest()[:8]
    pdf_rows = [links[key(data)] for data in pdfs]
    assert len(set(pdf_rows)) == 3 and links[key(listing)] not in pdf_rows
    for row, data, url in zip(pdf_rows, pdfs, pdf_urls):
        saved = details[row]
        # Each link key answers its own file, with no page as its HTML version or its title.
        assert saved['saved_body'] == hashlib.sha256(data).digest() and saved['filename'] == url.rsplit('/', 1)[1]
        assert not saved['alternates'] and saved['title'] != 'Committee Events'
    both = details[links[key(bill_pdf)]]
    assert links[key(bill_html)] == links[key(bill_pdf)]
    assert both['format'] == 'pdf' and [a['format'] for a in both['alternates']] == ['html']


def test_a_sites_help_page_is_not_a_document_of_the_meetings_that_link_it(tmp_path):
    """ct-aoxp (release 619db5f9e08e): every House Committee Repository page carries a "Help" link in its
    chrome, including the error page the site serves at a missing meeting file's address. The capture
    job followed it, the help page became a document, and each error page's address gave it that
    address's meeting: one document of 81 meetings. A site's help page is furniture, never a document."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    site = 'https://docs.house.gov'
    help_url = f'{site}/committee/Help.aspx'
    words = 'The committee will receive testimony on farm programs and rural development. ' * 30
    chrome = f'<div id="footer"><a href="/committee/Help.aspx">Help</a></div>'
    help_page = (f'<html><head><title>Help | Committee Repository | U.S. House of Representatives</title></head><body><main>'
                 f'<p>{"This site holds committee documents. Use the calendar to find a meeting. " * 30}</p></main>{chrome}</body></html>').encode()
    folder = f'{site}/meetings/AG/AG00/20260604/119301'
    pdf_url, missing_url = f'{folder}/HHRG-119-AG00-Wstate-DoeJ-20260604.pdf', f'{folder}/HHRG-119-AG00-20260604-SD001.pdf'
    pdf = b'%PDF-1.7\nStatement of Jane Doe on farm programs\n%%EOF\n'
    event_url = f'{site}/Committee/Calendar/ByEvent.aspx?EventID=119301'
    event = (f'<html><head><title>Hearing: Farm Programs | Committee Repository</title></head><body><main><p>{words}</p>'
             f'<ul><li><a href="{pdf_url}">PDF</a></li></ul></main>{chrome}</body></html>').encode()
    error_url = f'{site}/committee/Error/Error.aspx?Code=404'
    error = (f'<html><head><title>Error | Committee Repository</title></head><body><main><p>{"The document you requested could not be found. " * 30}'
             f'</p></main>{chrome}</body></html>').encode()
    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url=event_url, data=event, format='html'),
        dict(url=pdf_url, data=pdf, format='pdf', compress=False),
        dict(url=error_url, requested_url=missing_url, context_url=missing_url, data=error, format='html'),
        dict(url=help_url, data=help_page, format='html')])
    build_release(captures=staged['captures'], readings=staged['readings'], filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json']},
        catalog_version=staged['catalog_version'], engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    details = pq.read_table(tmp_path / 'release/detail.parquet').to_pylist()
    links = {row['link_key'] for row in pq.read_table(tmp_path / 'release/links.parquet').to_pylist()}
    addresses = {row['url'] for row in pq.read_table(tmp_path / 'release/sources.parquet').to_pylist()}
    # The meeting page and the statement are the documents; the statement keeps its meeting.
    assert sorted(row['filename'] for row in details) == ['ByEvent.aspx', 'HHRG-119-AG00-Wstate-DoeJ-20260604.pdf']
    assert next(row for row in details if row['format'] == 'pdf')['meeting_keys'] == ['119301']
    assert hashlib.sha256(help_page).digest()[:8] not in links and help_url not in addresses


GOVINFO = 'https://www.govinfo.gov'
LANDED, TEXT_ONLY, PARTS = 'CHRG-119hhrg7', 'CHRG-119shrg8', 'CHRG-119hhrg9'


def _landing_page(name, title, links):
    """A GovInfo Content Details page (release 619db5f9e08e shape): site navigation, the package's title
    and links to its files; about 3 KB of text, far below the listing share of link text."""
    nav = 'Skip to main content Browse A to Z Category Date Committee Author About Policies Authentication Help Developers'
    items = ''.join(f'<li><a href="{href}">{text}</a></li>' for href, text in links)
    return (f'<html><head><title>{title} - {name} | Content Details | GovInfo</title></head><body><header>{nav}</header>'
            f'<main><h1>Content Details</h1><p>{"Share this page. Metadata, summary and related documents for this publication. " * 5}</p>'
            f'<ul>{items}</ul></main></body></html>').encode()


def _landing_fixture(tmp_path, engine):
    """Three GovInfo hearings, each with its Content Details page, as raw receipt lines.

    LANDED: a ZIP of its PDF and HTML text, the direct PDF, and another site's different copy of
    the PDF under the same GovInfo name; its page links the ZIP. TEXT_ONLY: the .htm alone, its page
    requested at GPO's retired search address and answered at GovInfo's (the CHRG-113hhrg85449
    shape). PARTS: a
    multi-part package with no package-level file, so its package page names no saved file; each of
    its two parts has its own granule page (the CHRG-115hhrg24725 shape)."""
    raw = tmp_path / 'raw'
    pdf = f'%PDF-1.7\n{LANDED} transcript\n%%EOF\n'.encode()
    other = f'%PDF-1.7\n{LANDED} transcript as the committee posted it\n%%EOF\n'.encode()
    member, text_only = _transcript_html(7, 'clerk@mail.house.gov'), _transcript_html(8, 'clerk@mail.senate.gov')
    parts = [f'%PDF-1.7\n{PARTS} part {n}\n%%EOF\n'.encode() for n in (1, 2)]
    zip_bytes = _govinfo_zip(LANDED, member, pdf)
    content = f'{GOVINFO}/content/pkg'
    pages = {
        f'{GOVINFO}/app/details/{LANDED}': _landing_page(LANDED, 'Serial No. 119-7 - FARM PROGRAMS', [(f'{content}/{LANDED}.zip', 'ZIP')]),
        f'{GOVINFO}/app/details/{TEXT_ONLY}': _landing_page(TEXT_ONLY, 'S. Hrg. 119-8 - RURAL ROADS', [(f'{content}/{TEXT_ONLY}/html/{TEXT_ONLY}.htm', 'Text')]),
        f'{GOVINFO}/app/details/{PARTS}': _landing_page(PARTS, 'Serial No. 119-9 - PUBLIC LANDS',
                                                        [(f'{GOVINFO}/app/details/{PARTS}/{PARTS}-pt{n}', f'Part {n}') for n in (1, 2)]),
        **{f'{GOVINFO}/app/details/{PARTS}/{PARTS}-pt{n}': _landing_page(f'{PARTS}-pt{n}', f'Serial No. 119-9, Part {n} - PUBLIC LANDS',
                                                                         [(f'{content}/{PARTS}/pdf/{PARTS}-pt{n}.pdf', 'PDF')]) for n in (1, 2)}}
    retired_search = f'http://www.gpo.gov/fdsys/search/pagedetails.action?packageId={TEXT_ONLY}'
    lines = [_fetched(url, [_stored(raw, data, 'html')], requested_url=retired_search if TEXT_ONLY in url else None)
             for url, data in pages.items()]
    lines += [
        _fetched(f'{content}/{LANDED}.zip', [_stored(raw, zip_bytes, 'zip', expansion='expanded'),
            _stored(raw, member, 'html', member_path=f'{LANDED}/html/{LANDED}.htm'), _stored(raw, pdf, 'pdf', member_path=f'{LANDED}/pdf/{LANDED}.pdf')]),
        _fetched(f'{content}/{LANDED}/pdf/{LANDED}.pdf', [_stored(raw, pdf, 'pdf')]),
        _fetched(f'https://www.indian.senate.gov/wp-content/uploads/documents/{LANDED}.pdf', [_stored(raw, other, 'pdf')]),
        _fetched(f'{content}/{TEXT_ONLY}/html/{TEXT_ONLY}.htm', [_stored(raw, text_only, 'html')]),
        *[_fetched(f'{content}/{PARTS}/pdf/{PARTS}-pt{n}.pdf', [_stored(raw, data, 'pdf')]) for n, data in zip((1, 2), parts)]]
    files = dict(pdf=pdf, other=other, member=member, text_only=text_only, part=parts[0], part2=parts[1])
    return _staged_lines(tmp_path, engine, raw, lines), pages, files, retired_search


def _lookup_key(url):
    """Data model §8.2 lookup key: scheme, a leading www. and one trailing slash dropped."""
    spelled = re.sub(r'^[a-z]+://(www[.])?', '', url).rstrip('/')
    return hashlib.sha256(b'lookup:' + spelled.encode()).digest()[:8]


def test_a_govinfo_landing_page_is_another_address_of_the_hearing_it_names(tmp_path):
    """ct-m878 (release 619db5f9e08e): 34,826 GovInfo Content Details pages were documents beside the
    hearing file they describe: no hearing text, about 3 KB of site navigation. Owner, 2026-11-10: fold
    in, no redirect. The page is a wrapper. Its address and lookup keys answer the document named for
    it, as a ZIP's address stays on its contents: the PDF before the HTML text, the .htm when it is the
    only file, and the package's own copy, which the page links, before another site's copy under the
    same name. Its link key retires with the ordinary notice, which lists that document. Owner,
    2026-11-11 (ct-egoo): a package page that names no saved file is an address of each of its parts
    (the documents its granule pages took), so its notice and lookup key list them. Built twice from
    one capture set: without the rule (as published) and with it, against the first as the live
    release; the publish gate passes."""
    from viewer_publication.archive_model import build_release
    from viewer_publication.archive_model_profile import ROOT, _definition_hashes
    from viewer_publication.release_comparison import compare
    from viewer_publication.release_gate import prior_links
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    staged, pages, files, retired_search = _landing_fixture(tmp_path, engine)
    before_root = tmp_path / 'before-root'
    for relative in _definition_hashes(ROOT):
        (before_root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, before_root / relative)
    signals = before_root / 'model/registries/page-signals.json'
    signals.write_text(json.dumps([r for r in json.loads(signals.read_text()) if r['kind'] != 'landing_url'], indent=2))
    build_release(**staged, engine=engine, output=tmp_path / 'before', scratch=tmp_path / 'before-model', root=before_root)
    prior, retired = prior_links(tmp_path / 'before', [], tmp_path / 'ledger')
    build_release(**staged, engine=engine, output=tmp_path / 'after', scratch=tmp_path / 'after-model', prior_links=prior, base_retired=retired)
    read = lambda side, name: pq.read_table(tmp_path / side / f'{name}.parquet').to_pylist()
    key = lambda data: hashlib.sha256(data).digest()[:8]
    landing_keys = {key(data) for data in pages.values()}
    before, after = read('before', 'detail'), read('after', 'detail')
    # As published, each page was a document saved at its own address.
    assert sorted(s['url'] for s in read('before', 'sources') if s['is_saved'] and '/app/details/' in s['url']) == sorted(pages)
    # No row is saved at a details address; every hearing keeps its files; only the pages leave.
    sources = read('after', 'sources')
    assert not [s for s in sources if s['is_saved'] and '/app/details/' in s['url']]
    held = lambda rows: sorted((d['saved_body'], tuple(a['body'] for a in d['alternates'])) for d in rows)
    assert held(after) == held(d for d in before if d['link_key'] not in landing_keys) and len(after) == len(before) - 5
    row_of = lambda data: next(i for i, d in enumerate(after) if d['saved_body'] == hashlib.sha256(data).digest())
    hearing, text_only, part, part2 = (row_of(files[name]) for name in ('pdf', 'text_only', 'part', 'part2'))
    assert [a['format'] for a in after[hearing]['alternates']] == ['html'] and row_of(files['other']) != hearing
    # Each page's address is an unsaved address of the document named for it, never of another site's copy;
    # the package page's, which names no saved file, of each of its parts.
    package = f'{GOVINFO}/app/details/{PARTS}'
    landed = {url: [hearing] for url in pages if url.endswith(LANDED)} | {url: [text_only] for url in pages if url.endswith(TEXT_ONLY)}
    landed |= {f'{package}/{PARTS}-pt1': [part], f'{package}/{PARTS}-pt2': [part2], package: sorted([part, part2])}
    assert sorted((s['url'], s['list_row']) for s in sources if '/app/details/' in s['url']) == sorted(
        (url, row) for url, rows in landed.items() for row in rows)
    # Its lookup keys, the retired GPO request included, answer those rows alone.
    urls = read('after', 'urls')
    for url, rows in [*landed.items(), (retired_search, [text_only])]:
        assert sorted(u['list_row'] for u in urls if u['lookup_key'] == _lookup_key(url)) == rows, url
    # Each page's link key retires with the ordinary notice: no successor, the documents at its address listed.
    assert not landing_keys & {k['link_key'] for k in read('after', 'links')}
    notices = {r['link_key']: (r['successor_key'], r['address_versions']) for r in read('after', 'retired_links')}
    assert notices == {key(pages[url]): (None, sorted(after[row]['link_key'] for row in rows)) for url, rows in landed.items()}
    reports = {q['name']: q['data'] for q in json.loads((tmp_path / 'after-model/result.json').read_text())['queries']}
    assert reports['unplaced_landing_pages'] == []
    assert reports['landing_page_invariants'] == [dict(saved_landing_addresses=0, unaddressed_landing_pages=0, lost_landing_addresses=0)]
    after_list = read('after', 'list')
    expected_print_numbers = ['Serial No. 119-7', 'S. Hrg. 119-8', 'Serial No. 119-9, Part 1', 'Serial No. 119-9, Part 2', None]
    target_rows = [hearing, text_only, part, part2, row_of(files['other'])]
    assert [after[r]['print_number'] for r in target_rows] == expected_print_numbers
    assert [after_list[r]['print_number'] for r in target_rows] == expected_print_numbers
    assert [after[r]['title'] for r in (hearing, text_only)] == ['Hearing 7', 'Hearing 8']
    # The publish gate's link rule: no key vanishes, and no live key, lookup key or address answers another file.
    rule = compare(tmp_path / 'before', tmp_path / 'after')['link_rule']
    assert rule['ok'], rule


def test_govinfo_print_number_from_mods_preferred_citation(tmp_path):
    """ct-n131: detail and list carry print_number read from MODS preferredCitation (parsers/gpo.py) without overwriting title."""
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    mods_dir = Path(__file__).parents[2] / 'congress_api/tests/fixtures/gpo_metadata'
    single_mods = (mods_dir / 'CHRG-116shrg42251.xml').read_bytes()
    multi_mods = (mods_dir / 'CHRG-115hhrg24725.xml').read_bytes()
    single_pdf = b'%PDF-1.7\n% CHRG-116shrg42251\n%%EOF\n'
    pt1_pdf = b'%PDF-1.7\n% CHRG-115hhrg24725-pt1\n%%EOF\n'
    pt2_pdf = b'%PDF-1.7\n% CHRG-115hhrg24725-pt2\n%%EOF\n'
    non_hearing_pdf = b'%PDF-1.7\n% HHRG-119-AG00-Wstate-DoeJ-20260604\n%%EOF\n'

    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url='https://www.govinfo.gov/metadata/pkg/CHRG-116shrg42251/mods.xml', data=single_mods, format='xml'),
        dict(url='https://www.govinfo.gov/content/pkg/CHRG-116shrg42251/pdf/CHRG-116shrg42251.pdf', data=single_pdf, format='pdf'),
        dict(url='https://www.govinfo.gov/metadata/pkg/CHRG-115hhrg24725/mods.xml', data=multi_mods, format='xml'),
        dict(url='https://www.govinfo.gov/content/pkg/CHRG-115hhrg24725/pdf/CHRG-115hhrg24725-pt1.pdf', data=pt1_pdf, format='pdf'),
        dict(url='https://www.govinfo.gov/content/pkg/CHRG-115hhrg24725/pdf/CHRG-115hhrg24725-pt2.pdf', data=pt2_pdf, format='pdf'),
        dict(url='https://docs.house.gov/meetings/AG/AG00/20260604/119301/HHRG-119-AG00-Wstate-DoeJ-20260604.pdf', data=non_hearing_pdf, format='pdf'),
    ])
    build_release(
        captures=staged['captures'],
        readings=staged['readings'],
        filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json', 'gpo_mods']},
        catalog_version=staged['catalog_version'],
        engine=engine,
        output=tmp_path / 'release',
        scratch=tmp_path / 'model',
    )
    details = {r['filename']: r for r in pq.read_table(tmp_path / 'release/detail.parquet').to_pylist()}
    listed = {r['filename']: r for r in pq.read_table(tmp_path / 'release/list.parquet').to_pylist()}
    expected = {
        'CHRG-116shrg42251.pdf': 'S. Hrg. 116-439',
        'CHRG-115hhrg24725-pt1.pdf': 'Serial No. 115-3, Part 1',
        'CHRG-115hhrg24725-pt2.pdf': 'Serial No. 115-3, Part 2',
        'HHRG-119-AG00-Wstate-DoeJ-20260604.pdf': None,
    }
    assert {k: details[k]['print_number'] for k in expected} == expected
    assert {k: listed[k]['print_number'] for k in expected} == expected


@pytest.mark.parametrize('sql, sound, broken, invariant, count', [
    # The role rule lost: every page stays a document saved at its details address.
    ('locator-signals.sql', "IN ('wrapper_url', 'landing_url')", "IN ('wrapper_url')", 'saved_landing_addresses', 5),
    # The fold lost: the four pages that name a saved file, and the package page on each of its two parts,
    # leave no address on the document.
    ('document-addresses.sql', 'FROM landing_pages l', 'FROM (SELECT * FROM landing_pages WHERE false) l', 'unaddressed_landing_pages', 6),
    # A page the fold never admits (here: its role is not exactly wrapper, as when a source mixes roles) is
    # neither a document nor a landing page: all five addresses vanish, which unaddressed_landing_pages,
    # starting from landing_pages, cannot see (review finding 3, 2026-11-10).
    ('landing-page-files.sql', "m.record_role='wrapper'", "m.record_role='wrapper-never'", 'lost_landing_addresses', 5)])
def test_a_lost_landing_rule_refuses_the_build(tmp_path, sql, sound, broken, invariant, count):
    """Planted defects for the three landing-page invariants (ct-m878): each refuses before the manifest."""
    from viewer_publication.archive_model import build_release
    from viewer_publication.archive_model_profile import ROOT, _definition_hashes
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    staged = _landing_fixture(tmp_path, engine)[0]
    root = tmp_path / 'broken-root'
    for relative in _definition_hashes(ROOT):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, root / relative)
    path = root / 'model/sql' / sql
    assert path.read_text().count(sound) == 1
    path.write_text(path.read_text().replace(sound, broken))
    with pytest.raises(ValueError, match='Release key invariant failed'):
        build_release(**staged, engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model', root=root)
    reports = {q['name']: q['data'] for q in json.loads((tmp_path / 'model/result.json').read_text())['queries']}
    assert reports['landing_page_invariants'][0][invariant] == count


def test_a_details_sub_page_that_is_no_govinfo_id_names_no_file_and_is_counted(tmp_path):
    """Review finding 3 (2026-11-10): the landing rule accepts any path under /app/details/ and matches a
    page's last segment to any host's file stem, so a sub-page that is no package or granule ID would attach
    to an unrelated summary.pdf. Its stem must be a GovInfo ID (page signals govinfo_details_name). Such a
    page then is neither a document nor a landing page: lost_landing_addresses counts its address. An error
    page or an unread page at a details address is not counted."""
    from congress_api.lake.model_sql import model_steps
    from congress_api.retention.provenance import json_input
    from viewer_publication.archive_model import LANDING_PAGE_INVARIANTS, registry_inputs
    package = f'{GOVINFO}/app/details/{LANDED}'
    members = [
        dict(component='page', source_id='page', body_sha='1' * 64, source_url=package, filename=LANDED, record_role='wrapper', is_real_file=False, format='html'),
        dict(component='sub', source_id='sub', body_sha='2' * 64, source_url=f'{package}/summary', filename='summary', record_role='wrapper', is_real_file=False, format='html'),
        dict(component='hearing', source_id='pdf', body_sha='3' * 64, source_url=f'{GOVINFO}/content/pkg/{LANDED}/pdf/{LANDED}.pdf', filename=f'{LANDED}.pdf', record_role='document', is_real_file=True, format='pdf'),
        dict(component='summary', source_id='other', body_sha='4' * 64, source_url='https://committee.house.gov/files/summary.pdf', filename='summary.pdf', record_role='document', is_real_file=True, format='pdf'),
        # An error page or an unread page at a details address is no landing page by the general role rules
        # (url_state and the reading counts see those), so its address is not lost to the fold.
        dict(component='error', source_id='error', body_sha='5' * 64, source_url=f'{GOVINFO}/app/details/{TEXT_ONLY}', filename=TEXT_ONLY, record_role='error_response', is_real_file=False, format='html'),
        dict(component='unread', source_id='unread', body_sha='6' * 64, source_url=f'{GOVINFO}/app/details/{PARTS}', filename=PARTS, record_role=None, is_real_file=False, format='html')]
    for row in members:
        row['first_fetched'] = '2026-10-01T12:00:00Z'
    strings = dict(component='Utf8', source_id='Utf8', body_sha='Utf8', source_url='Utf8', filename='Utf8', record_role='Utf8', format='Utf8')
    inputs = [i for i in registry_inputs(tmp_path / 'registries') if i['name'] in ('page_signals', 'formats')] + [
        json_input(tmp_path, 'members', members, is_real_file='Boolean', first_fetched='Utf8', **strings),
        json_input(tmp_path, 'publisher_links', [], page_body='Utf8', source_id='Utf8'),
        json_input(tmp_path, 'capture_source_contexts', [dict(source_id='page', context_url=package, outcome='stored')],
                   source_id='Utf8', context_url='Utf8', outcome='Utf8'),
        json_input(tmp_path, 'document_identities', [dict(document_id=c, component=c) for c in ('hearing', 'summary')],
                   document_id='Utf8', component='Utf8'),
        # Published rows: each real file saved at its address, the package page an unsaved address of the hearing.
        json_input(tmp_path, 'source_rows', [dict(doc_key='hearing', url=members[2]['source_url'], is_saved=True, member_path=None),
            dict(doc_key='summary', url=members[3]['source_url'], is_saved=True, member_path=None),
            dict(doc_key='hearing', url=package, is_saved=False, member_path=None)],
            doc_key='Utf8', url='Utf8', is_saved='Boolean', member_path='Utf8')]
    steps = [dict(name='document_members', sql="SELECT * EXCLUDE(first_fetched),cast(first_fetched AS TIMESTAMP WITH TIME ZONE) AS first_fetched FROM members"),
             *model_steps(['landing-pages'], provided={'document_members', 'publisher_links', 'page_signals', 'formats'}, materialize=True)]
    result = run_job(tmp_path / 'job', NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=steps, outputs=[],
                     queries=[dict(name='files', sql='SELECT page_id,source_id FROM landing_page_files ORDER BY 1,2'),
                              dict(name='pages', sql='SELECT source_id,component FROM landing_pages ORDER BY 1'), LANDING_PAGE_INVARIANTS])
    assert result['files'] == [dict(page_id='page', source_id='pdf')]
    assert result['pages'] == [dict(source_id='page', component='hearing')]
    assert result['landing_page_invariants'] == [dict(saved_landing_addresses=0, unaddressed_landing_pages=0, lost_landing_addresses=1)]


def test_a_committee_transcript_that_is_a_printed_hearing_is_tagged_as_one(tmp_path):
    """ct-isnv (owner, 2026-11-11: filter the transcript words together, and label each document as what
    it is). Committees post GPO's printed hearing under their own transcript label (release 77673bfb8fcf:
    17 such, House Veterans' Affairs and Energy and Commerce). A document a committee calls a transcript
    whose own text opens with a printed hearing's cover (page signals kind print_cover: the hearing number
    and the GPO imprint) is that printed hearing: kind and family published-hearing. A court reporter's
    transcript, with neither, stays a transcript."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    site = 'http://veterans.house.gov/hearing-transcript'  # the committee's pages, as published (77673bfb8fcf)
    words = 'Mr. MILLER. The hearing will come to order. Thank you all for being here this morning. ' * 40
    cover = ("VA FEE BASIS CARE: EXAMINING SOLUTIONS TO A FLAWED SYSTEM\n\nHEARING\n\nBEFORE THE\n\nSUBCOMMITTEE ON HEALTH\n\n"
             "OF THE\n\nCOMMITTEE ON VETERANS' AFFAIRS\nU.S. HOUSE OF REPRESENTATIVES\n\nONE HUNDRED TWELFTH CONGRESS\n"
             "SECOND SESSION\n\nSEPTEMBER 14, 2012\n\nSERIAL No. 112-75\n\nPrinted for the use of the Committee on Veterans' Affairs\n\n"
             "U.S. GOVERNMENT PRINTING OFFICE\nWASHINGTON, DC: 2012\n\n")
    printed = f'<html><head><title>VA FEE BASIS CARE</title></head><body><pre>{cover}{words}</pre></body></html>'.encode()
    reporter = (f'<html><head><title>Fee basis care</title></head><body><pre>STENOGRAPHIC TRANSCRIPT OF PROCEEDINGS\n\n'
                f'HEARING BEFORE THE SUBCOMMITTEE ON HEALTH\n\nALDERSON COURT REPORTING\n\n{words}</pre></body></html>').encode()
    staged = _stage_raw_fixture(tmp_path, engine, [dict(url=f'{site}/final-transcript-hearing-va-fee-basis-care', data=printed, format='html'),
                                                   dict(url=f'{site}/final-transcript-hearing-va-fee-basis-care-day-two', data=reporter, format='html')])
    build_release(captures=staged['captures'], readings=staged['readings'], filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json']},
        catalog_version=staged['catalog_version'], engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    rows = {r['filename']: (r['document_kind'], r['document_family']) for r in pq.read_table(tmp_path / 'release/list.parquet').to_pylist()}
    assert rows == {'final-transcript-hearing-va-fee-basis-care': (['published-hearing'], ['published-hearing']),
                    'final-transcript-hearing-va-fee-basis-care-day-two': (['transcript'], ['transcript'])}


def test_a_newer_identical_copy_never_renames_or_redates_the_document(tmp_path):
    """ct-vq2a, ct-kwse (nightly ef4c1632): the saved copy is the newest fetch, but package, filename date
    and Congress come from every copy of the bytes, and only a GovInfo-form filename names a package;
    an act's title year dates nothing. The document shows its official name where a copy has one
    (ct-h8dr): the House names of Batcheller and Bus and the GovInfo bill name, not the newer committee
    copies' names; a committee site's sha256-prefixed copy of a House name is not an official name."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    pdf = lambda text: f'%PDF-1.7\n{text}\n%%EOF\n'.encode()
    act = 'AFWA%20testimony_H.R.%202264_Bear%20Protection%20Act%20of%202019_6-23-20_final.pdf'
    # Committee-site copies of House names behind a sha256 prefix; the Bus one truncates its date to 2070-09-06.
    webster = '287CDD43' + '0' * 56 + '.hhrg-112-sy21-wstate-websterj-20120425.pdf'
    bus = '93A38B30' + '1' * 56 + '.hhrg-115-sy18-wstate-jbus-2070906.pdf'
    captures = [
        ('https://docs.house.gov/meetings/II/II13/20200625/110838/HHRG-116-II13-Wstate-BatchellerG-20200625.pdf', 'Batcheller statement', '2026-10-01T12:00:00Z'),
        (f'https://naturalresources.house.gov/uploadedfiles/{act}', 'Batcheller statement', '2026-10-20T12:00:00Z'),
        ('https://homeland.house.gov/files/BILLS-117hr1833ih.pdf', 'H.R. 1833 introduced', '2026-10-01T12:00:00Z'),
        ('https://homeland.house.gov/files/hr1833-text.pdf', 'H.R. 1833 introduced', '2026-10-20T12:00:00Z'),
        ('https://homeland.house.gov/files/BILLS-117hr1833ih-Katko.pdf', 'Katko amendment', '2026-10-01T12:00:00Z'),
        ('https://naturalresources.house.gov/uploadedfiles/Wildlife%20Act%20of%202019_6-23-20_testimony.pdf', 'Wildlife testimony', '2026-10-01T12:00:00Z'),
        (f'https://science.house.gov/uploadedfiles/{webster}', 'Webster testimony', '2026-10-01T12:00:00Z'),
        ('https://science.house.gov/uploadedfiles/2012%2004%2023%20Webster%20testimony.pdf', 'Webster testimony', '2026-10-20T12:00:00Z'),
        ('https://docs.house.gov/meetings/SY/SY18/20170906/106360/HHRG-115-SY18-Wstate-BusJ-20170906.pdf', 'Bus testimony', '2026-10-01T12:00:00Z'),
        (f'https://science.house.gov/uploadedfiles/{bus}', 'Bus testimony', '2026-10-20T12:00:00Z')]
    staged = _stage_raw_fixture(tmp_path, engine, [dict(url=url, data=pdf(text), format='pdf', compress=False, retrieved_at=at)
                                                   for url, text, at in captures])
    build_release(captures=staged['captures'], readings=staged['readings'], filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json']},
        catalog_version=staged['catalog_version'], engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    rows = pq.read_table(tmp_path / 'release/detail.parquet').to_pylist()
    facts = {r['filename']: (r['package_id'], r['document_date'] and str(r['document_date']), r['document_date_source'], r['congress']) for r in rows}
    assert facts == {
        'HHRG-116-II13-Wstate-BatchellerG-20200625.pdf': (None, '2020-06-25', 'filename', 116),
        'BILLS-117hr1833ih.pdf': ('BILLS-117hr1833ih', None, None, 117),
        'BILLS-117hr1833ih-Katko.pdf': (None, None, None, 117),
        'Wildlife Act of 2019_6-23-20_testimony.pdf': (None, None, None, None),
        '2012 04 23 Webster testimony.pdf': (None, '2012-04-25', 'filename', 112),
        'HHRG-115-SY18-Wstate-BusJ-20170906.pdf': (None, '2017-09-06', 'filename', 115)}, facts


def test_a_later_capture_of_held_bytes_never_renames_the_document(tmp_path):
    """ct-f7hp (candidate 8c3a3cae): the 2026-11-08 run fetched 621 documents' bytes again at a mirror
    address, and each took the mirror's name, kind, family and facts. A fetch that found the archive
    already holding its bytes (receipt outcome 'unchanged') no longer leads a copy that stored them.
    The only named copy still names its document, a recovery-only document captured live at its
    original address still becomes an original, and every document keeps a saved address."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    raw = tmp_path / 'raw'
    mirror = 'https://democrats-edworkforce.house.gov/'
    official = 'https://docs.house.gov/meetings/ED/ED10/20250520/118261/HHRG-119-ED10-Wstate-PalagashviliL-20250520.pdf'
    generic = mirror + 'imo/media/doc/testimony7.pdf'
    unnamed = 'https://edworkforce.house.gov/download/?id=B6029D49-F86F-497E-B2E7-94CB6D9D0E6C'
    named_later = mirror + 'imo/media/doc/akers_written_testimony.pdf'
    dead, dead_copy = mirror + 'hearings/opening-statement-10', 'https://web.archive.org/web/2020/' + mirror + 'hearings/opening-statement-10'
    live = mirror + 'imo/media/doc/opening_statement11.pdf'
    lost, lost_copy = mirror + 'hearings/witness-testimony', 'https://web.archive.org/web/2020/' + mirror + 'hearings/witness-testimony'
    pdf = {name: f'%PDF-1.7\n{name} body\n%%EOF\n'.encode() for name in ('kept', 'named', 'live', 'lost')}

    def entry(content):
        digest = hashlib.sha256(content).hexdigest()
        path = raw / f'bodies/sha256/{digest[:2]}/{digest}'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return dict(sha256=digest, bytes=len(content), media_type='application/pdf', fidelity='exact-bytes', sniffed_format='pdf',
            sniff_version=readings.current_version('sniff'), intact=True, stored_suffix='', stored_bytes=len(content),
            stored_md5=hashlib.md5(content).hexdigest())

    def fetch(url, content, at, outcome='stored', requested=None, status=200):
        return dict(writer=dict(job='fixture', commit='a' * 40), run_id='fixture', mode='fetch', family='documents', outcome=outcome,
            requested_url=requested or url, url=url, response_headers={}, http_status=status, complete=True, retrieved_at=at,
            captures=[entry(content)] if content else [])

    def recovered(original, content, copy_url):
        return dict(writer=dict(job='fixture', commit='a' * 40), run_id='fixture', mode='retained_import', family='documents',
            outcome='saved', requested_url=copy_url, url=copy_url, response_headers={}, http_status=200, complete=True,
            retrieved_at='2026-10-15T13:43:02Z', source_associations=[dict(original_url=original, basis='user_accepted_url_variant')],
            recovery_evidence=dict(original_url=original, imported_at='2026-10-15T14:00:50Z', match_basis='user_accepted_url_variant',
                acquisition=dict(prior_access_category='recovered_document', recovered_url=copy_url, source='user_accepted_recovery')),
            captures=[entry(content)])

    early, late = '2026-10-01T12:00:00Z', '2026-11-08T18:00:00Z'
    lines = [fetch(official, pdf['kept'], early), fetch(generic, pdf['kept'], late, outcome='unchanged'),
        fetch(unnamed, pdf['named'], early), fetch(named_later, pdf['named'], late, outcome='unchanged'),
        fetch(dead, None, early, outcome='failed', status=410), recovered(dead, pdf['live'], dead_copy),
        fetch(live, pdf['live'], late, outcome='unchanged', requested=dead),
        fetch(lost, None, early, outcome='failed', status=410), recovered(lost, pdf['lost'], lost_copy)]
    receipt = raw / 'receipts/documents/2026-11-08/slice.jsonl.gz'
    receipt.parent.mkdir(parents=True, exist_ok=True)
    encoded = gzip.compress(''.join(json.dumps(r) + '\n' for r in lines).encode(), mtime=0)
    receipt.write_bytes(encoded)
    pin = tmp_path / 'pin.json'
    pin.write_text(json.dumps(dict(path=str(receipt), size=len(encoded), sha256=hashlib.sha256(encoded).hexdigest(), producer='fixture creation')))
    decisions = tmp_path / 'recoveries.jsonl'
    decisions.write_text(''.join(json.dumps(dict(id=name, body_sha256=hashlib.sha256(pdf[name]).hexdigest(), original_url=original,
        recovered_filename=None, recovered_url=copy_url, kind='recovered_document', identity_note=None, decided_at='2026-10-27T15:46:39Z',
        supersedes=None, recovery_record_version=2)) + '\n' for name, original, copy_url in (('live', dead, dead_copy), ('lost', lost, lost_copy))))
    recovery_files = [dict(key='provenance/recoveries/fixture.jsonl', path=str(decisions))]
    captures = stage_captures([dict(key=receipt.relative_to(raw).as_posix(), path=str(receipt), qualification=str(pin))],
        engine=engine, work=tmp_path / 'stage') / 'captures.parquet'
    assert sorted(r['outcome'] for r in pq.read_table(captures, columns=['outcome', 'mode']).to_pylist() if r['mode'] == 'fetch') == [
        'failed', 'failed', 'stored', 'stored', 'unchanged', 'unchanged', 'unchanged']
    inventory = tmp_path / 'inventory'
    inventory.mkdir()
    run_job(inventory, engine, inputs=[dict(name='captures', kind='parquet', path=str(captures))], steps=[], outputs=[parquet_output(inventory, 'bodies',
        """SELECT DISTINCT sha256 AS body_sha,'bodies/sha256/'||substr(encode(sha256,'hex'),1,2)||'/'||encode(sha256,'hex') AS physical_key,
        'bodies/sha256/'||substr(encode(sha256,'hex'),1,2)||'/'||encode(sha256,'hex') AS relative_path,stored_bytes FROM captures WHERE sha256 IS NOT NULL""", ['body_sha'])])
    pages = readings.stage(captures=captures, body_inventory=inventory / 'bodies.parquet', local_root=raw, engine=engine, work=tmp_path / 'read',
        decided_at='2026-10-27T12:00:00Z', parser='html')
    names = filenames.stage(captures=captures, recovery_files=recovery_files, engine=engine, work=tmp_path / 'names', decided_at='2026-10-27T12:00:00Z')
    build_release(captures=captures, readings=pages['readings'], filename_readings=names['readings'], recovery_files=recovery_files,
        parser_versions={p: readings.current_version(p) for p in ['sniff', 'html', 'xml', 'json']}, catalog_version=names['catalog_version'],
        engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    release = tmp_path / 'release'
    details = pq.read_table(release / 'detail.parquet').to_pylist()
    sources = pq.read_table(release / 'sources.parquet').to_pylist()
    row = {name: next(i for i, d in enumerate(details) if d['saved_body'] == hashlib.sha256(body).digest()) for name, body in pdf.items() if name != 'lost'}
    saved = lambda name: {s['url'] for s in sources if s['list_row'] == row[name] and s['is_saved']}
    shown = lambda name: {s['url'] for s in sources if s['list_row'] == row[name]}

    kept = details[row['kept']]
    assert (kept['filename'], kept['document_kind'], kept['document_family']) == (
        'HHRG-119-ED10-Wstate-PalagashviliL-20250520.pdf', ['witness-statement'], ['statement'])
    # What the official name says, none of which 'testimony7.pdf' can.
    assert {f['field']: f['value'] for f in kept['facts']} == dict(committee_code='ED10', congress='119',
        date_token_candidates='2025-05-20', document_family='statement', document_kind='witness-statement')
    assert saved('kept') == {official} and shown('kept') == {official, generic}
    assert details[row['named']]['filename'] == 'akers_written_testimony.pdf' and saved('named') == {named_later}
    live_row = details[row['live']]
    assert (live_row['saved_kind'], live_row['filename']) == ('original', 'opening_statement11.pdf') and saved('live') == {live}
    assert live_row['link_key'] == hashlib.sha256(pdf['live']).digest()[:8]
    lost_row = next(d for d in details if d['saved_kind'] == 'recovery')
    assert lost_row['saved_body'] == hashlib.sha256(pdf['lost']).digest()
    assert all(s['url'] for s in sources) and all(saved(name) for name in row)


def test_printed_hearing_date_and_conflicting_bill_packages_reach_the_export(tmp_path):
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    package = 'CHRG-117hhrg49353'
    govinfo = 'https://www.govinfo.gov/content/pkg'
    house = 'https://docs.house.gov/meetings/GO/GO00/20230607/116064'
    committee = 'https://financialservices.house.gov/files'
    hearing = b'%PDF-1.7\nHEARING ON THE JANUARY 6TH INVESTIGATION\nJUNE 23, 2022\n%%EOF\n'
    conflicting = b'%PDF-1.7\n118TH CONGRESS\nH. R. 5255\n%%EOF\n'
    supported = b'%PDF-1.7\n119TH CONGRESS\nH. R. 225\n%%EOF\n'
    captures = [
        (f'{govinfo}/{package}/pdf/{package}.pdf', hearing, '2026-10-02T12:00:00Z'),
        (f'{house}/HHRG-118-GO00-20230607-SD016.pdf', hearing, '2026-10-01T12:00:00Z'),
        (f'{committee}/BILLS-118hr5225ih.pdf', conflicting, '2026-10-01T12:00:00Z'),
        (f'{committee}/BILLS-118hr5255ih.pdf', conflicting, '2026-10-02T12:00:00Z'),
        (f'{committee}/BILLS-119hr225ih.pdf', supported, '2026-10-01T12:00:00Z'),
        (f'{committee}/BILLS-119hr2225ih.pdf', supported, '2026-10-02T12:00:00Z'),
        (f'{govinfo}/BILLS-119hr225ih/pdf/BILLS-119hr225ih.pdf', supported, '2026-10-03T12:00:00Z'),
    ]
    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url=url, data=body, format='pdf', compress=False, retrieved_at=at)
        for url, body, at in captures
    ])
    build_release(
        **staged, engine=engine, output=tmp_path/'release', scratch=tmp_path/'model',
        emit_debug_evidence=True,
        spicy_regs=spicy_input(spicy_committees=[dict(system_code='HSGO00', name='Oversight', chamber='House')]),
        meeting_records=[dict(
            record_sha='dd'*32, source='congress_gov', meetings=[dict(
                event_id='114899', congress=117, chamber='house', meeting_date='2022-06-23',
                title='On the January 6th Investigation', transcript_jackets=['49353'],
            )],
        )],
        appearance_records=[dict(
            record_sha='cc'*32, source='mods', package_id=package, held_dates=['2022-06-23'],
            title='HEARING ON THE JANUARY 6TH INVESTIGATION', appearances=[],
        )],
    )
    rows = pq.read_table(tmp_path/'release/detail.parquet').to_pylist()
    facts = {r['filename']: (r['package_id'], r['document_date'], r['document_date_source']) for r in rows}
    assert facts == {
        f'{package}.pdf': (package, date(2022, 6, 23), 'meeting'),
        'BILLS-118hr5255ih.pdf': (None, None, None),
        'BILLS-119hr225ih.pdf': ('BILLS-119hr225ih', None, None),
    }
    annotations = pq.read_table(tmp_path/'model/evidence/source_annotations.parquet').to_pylist()
    assert {r['package_id'] for r in annotations if r['package_id']} == {
        package, 'BILLS-118hr5225ih', 'BILLS-118hr5255ih', 'BILLS-119hr225ih', 'BILLS-119hr2225ih',
    }


def test_a_listing_label_outranks_another_formats_page_title(tmp_path):
    """red-g F1: a rendition's <title> fills a title only when no listing label names the document.
    The HTML shares the PDF's name: a page merely listed beside a PDF is not its rendition (ct-h3jb).
    It sits outside /files/, where an HTML body is a failed download, never a real file."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    base = 'https://appropriations.house.gov/files'
    html_url = 'https://appropriations.house.gov/hearings/text/appendix-d.html'
    words = 'The subcommittee received the appendix tables for fiscal year spending. ' * 30
    listing = (f'<html><head><title>Hearing documents</title></head><body><p>{words}</p><ul>'
               f'<li><a href="{base}/appendix-d.pdf">Appendix D</a> <a href="{html_url}">HTML</a></li>'
               f'</ul></body></html>').encode()
    html = ('<html><head><title>Press release headline</title></head><body><main><article><h1>Appendix D</h1><p>'
            + 'Table D-1 lists obligations by account and fiscal year for the subcommittee. ' * 40 + '</p></article></main></body></html>').encode()
    pdf = b'%PDF-1.7\nAppendix D tables\n%%EOF\n'
    staged = _stage_raw_fixture(tmp_path, engine, [dict(url='https://appropriations.house.gov/hearing', data=listing, format='html'),
        dict(url=html_url, data=html, format='html'), dict(url=f'{base}/appendix-d.pdf', data=pdf, format='pdf', compress=False)])
    build_release(captures=staged['captures'], readings=staged['readings'], filename_readings=staged['filename_readings'],
        parser_versions={p: staged['parser_versions'][p] for p in ['sniff', 'html', 'xml', 'json']},
        catalog_version=staged['catalog_version'], engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    rows = pq.read_table(tmp_path / 'release/detail.parquet').to_pylist()
    saved = next(r for r in rows if r['filename'] == 'appendix-d.pdf')
    assert [a['format'] for a in saved['alternates']] == ['html'] and saved['title'] == 'Appendix D', [(r['filename'], r['format'], r['title'], r['alternates']) for r in rows]


def test_hhrg_slug_witness_matching_precedence_title_enrichment_and_meeting_propagation(tmp_path):
    """ct-2o4d, ct-o7t4 item 2d, ct-j2yo F1/F2/F6:
    - House witness docs (HHRG-*-{Wstate,TTF,Bio}-*) without URL match resolve to canonical meeting witness via HHRG slug.
    - URL-matched witnesses superseded by a higher-priority source propagate only canonical superseded_by onto document witness_keys (cat2-8ai9).
    - Generic witness titles ('Witness Statement', 'Witness Biography', 'Truth in Testimony Form') are enriched with witness_name.
    - Witness-linked documents inherit meeting_keys, committee_keys, chambers, and congress from their linked meeting.
    """
    from viewer_publication.archive_model import build_release

    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    url_smith = 'https://docs.house.gov/meetings/AG/AG00/20230510/115901/HHRG-118-AG00-Wstate-SmithJ-20230510.pdf'
    url_brown = 'https://docs.house.gov/meetings/AG/AG00/20230510/115901/HHRG-118-AG00-Bio-BrownR-20230510.pdf'
    url_cruz = 'https://docs.house.gov/meetings/AG/AG00/20230510/115901/HHRG-118-AG00-TTF-DeLaCruzPhDMPHA-20230510.pdf'
    url_senate_doc = 'https://www.banking.senate.gov/imo/media/doc/jones_testimony.pdf'
    listing_html = (
        '<html><head><title>Committee Hearing</title></head><body><p>'
        + 'Committee hearing witness documents and statements for rural credit. ' * 25
        + f'</p><ul><li><a href="{url_smith}">Witness Statement</a></li>'
        + f'<li><a href="{url_brown}">Witness Biography</a></li>'
        + f'<li><a href="{url_cruz}">Truth in Testimony Form</a></li></ul></body></html>'
    ).encode()
    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url='https://docs.house.gov/meetings/AG/AG00/20230510/115901/index.html', data=listing_html, format='html'),
        dict(url=url_smith, data=b'%PDF-1.7\nSmith statement\n%%EOF\n', format='pdf', compress=False),
        dict(url=url_brown, data=b'%PDF-1.7\nBrown biography\n%%EOF\n', format='pdf', compress=False),
        dict(url=url_cruz, data=b'%PDF-1.7\nDe La Cruz disclosure\n%%EOF\n', format='pdf', compress=False),
        dict(url=url_senate_doc, data=b'%PDF-1.7\nJones testimony\n%%EOF\n', format='pdf', compress=False),
    ])
    meetings = [dict(
        record_sha='55' * 32,
        source='congress_gov',
        meetings=[
            dict(
                event_id='115901',
                chamber='house',
                congress=118,
                session=1,
                updated='2023-05-10T14:00:00Z',
                title='House Farm Credit Hearing',
                meeting_date='2023-05-10',
                meeting_type='Hearing',
                status='Scheduled',
                sittings=[],
                committees=[dict(system_code='hsag00', name='House Agriculture')],
                subject_keys=[],
                transcript_jackets=[],
                videos=[],
            ),
            dict(
                event_id='335902',
                chamber='senate',
                congress=118,
                session=1,
                updated='2023-05-12T14:00:00Z',
                title='Senate Banking Oversight Hearing',
                meeting_date='2023-05-12',
                meeting_type='Hearing',
                status='Scheduled',
                sittings=[],
                committees=[dict(system_code='ssbk00', name='Senate Banking')],
                subject_keys=[],
                transcript_jackets=[],
                videos=[],
            ),
        ],
    )]
    appearance_rows = [
        dict(
            record_sha='66' * 32,
            source='congress_gov',
            appearances=[
                dict(
                    event_id='115901',
                    name_key='jane smith',
                    name='Dr. Jane Smith',
                    given_name='Jane',
                    family_name='Smith',
                    honorific_prefix='Dr.',
                    panel_order=1,
                    display_order=1,
                    document_urls=[],
                ),
                dict(
                    event_id='115901',
                    name_key='robert brown',
                    name='Hon. Robert Brown',
                    given_name='Robert',
                    family_name='Brown',
                    honorific_prefix='Hon.',
                    panel_order=1,
                    display_order=2,
                    document_urls=[],
                ),
                dict(event_id='115901', name_key='ana de la cruz', name='Ana De La Cruz',
                     given_name='Ana', family_name='De La Cruz', panel_order=1, display_order=3, document_urls=[]),
            ],
        ),
        dict(
            record_sha='77' * 32,
            source='congress_gov',
            appearances=[
                dict(
                    event_id='335902',
                    name_key='sarah jones',
                    name='Hon. Sarah Jones',
                    given_name='Sarah',
                    family_name='Jones',
                    honorific_prefix='Hon.',
                    panel_order=1,
                    display_order=1,
                    document_urls=[],
                ),
            ],
        ),
        dict(
            record_sha='88' * 32,
            source='senate_page',
            appearances=[
                dict(
                    event_id='335902',
                    page_url='https://www.banking.senate.gov/hearings/05/12/2023/senate-banking-oversight-hearing',
                    name_key='sarah jones',
                    name='Ms. Sarah Jones',
                    given_name='Sarah',
                    family_name='Jones',
                    panel_order=1,
                    display_order=1,
                    document_urls=[url_senate_doc],
                ),
            ],
        ),
    ]
    spicy = spicy_input(spicy_committees=[
        dict(system_code='HSAG00', name='House Agriculture', chamber='House'),
        dict(system_code='SSBK00', name='Senate Banking', chamber='Senate', website_url='https://www.banking.senate.gov/'),
    ])
    build_release(
        **staged,
        meeting_records=meetings,
        appearance_records=appearance_rows,
        spicy_regs=spicy,
        engine=engine,
        output=tmp_path / 'release-witness-slug',
        scratch=tmp_path / 'model-witness-slug',
    )
    list_rows = {r['filename']: r for r in pq.read_table(tmp_path / 'release-witness-slug/list.parquet').to_pylist()}
    smith_row = list_rows['HHRG-118-AG00-Wstate-SmithJ-20230510.pdf']
    assert len(smith_row['witness_keys']) == 1
    assert smith_row['title'] == 'Witness Statement - Dr. Jane Smith'

    brown_row = list_rows['HHRG-118-AG00-Bio-BrownR-20230510.pdf']
    assert len(brown_row['witness_keys']) == 1
    assert brown_row['title'] == 'Witness Biography - Hon. Robert Brown'

    cruz_row = list_rows['HHRG-118-AG00-TTF-DeLaCruzPhDMPHA-20230510.pdf']
    assert len(cruz_row['witness_keys']) == 1
    assert cruz_row['title'] == 'Truth in Testimony Form - Ana De La Cruz'

    jones_row = list_rows['jones_testimony.pdf']
    assert len(jones_row['witness_keys']) == 1
    assert jones_row['meeting_keys'] == ['335902']
    assert jones_row['committee_keys'] == ['ssbk00']
    assert jones_row['chambers'] == ['senate']
    assert jones_row['congress'] == 118


def test_a_number_or_a_label_alone_is_not_a_title(tmp_path):
    """ct-ccsi (release 619db5f9e08e): 268 newly captured event pages titled documents with their link
    text: 111 bare numbers ("3", "no. 3"), 163 "Biography" and one ".". A text with no letter, or a
    numbering word and a number, is a link word. A label alone takes the witness's name when the
    document is one witness's; otherwise the filename shows. A named link text is still the title,
    whichever page gives it."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    folder = 'https://docs.house.gov/meetings/AG/AG00/20230510/115901'
    files = {name: (f'{folder}/{name}', f'%PDF-1.7\n{name}\n%%EOF\n'.encode()) for name in [
        'HHRG-118-AG00-Bio-BrownR-20230510.pdf', 'Parker_Bio_05_10_23.pdf', 'garcia_testimony.pdf',
        'BILLS-118-HR1-S000001-Amdt-3.pdf', 'BILLS-118-HR1-T000002-Amdt-4.pdf', 'figure-10.pdf', 'votes.pdf', 'rural-credit-report.pdf']}
    # A file whose address names nothing: with no filename to show, its label is all there is.
    files[''] = ('https://agriculture.house.gov/?p=55', b'%PDF-1.7\nA statement served from a query address\n%%EOF\n')
    link = lambda name, text: f'<li><a href="{files[name][0]}">{text}</a></li>'
    words = 'Committee hearing witness documents and statements for rural credit. ' * 25
    event = (f'<html><head><title>Committee Hearing</title></head><body><p>{words}</p><ul>'
             + link('HHRG-118-AG00-Bio-BrownR-20230510.pdf', 'Biography') + link('Parker_Bio_05_10_23.pdf', 'Biography')
             + link('garcia_testimony.pdf', 'Testimony') + link('BILLS-118-HR1-S000001-Amdt-3.pdf', 'no. 3')
             + link('BILLS-118-HR1-T000002-Amdt-4.pdf', '4') + link('figure-10.pdf', '.') + link('votes.pdf', '16-4')
             + link('rural-credit-report.pdf', 'Rural Credit Report No. 3') + link('', 'Testimony') + '</ul></body></html>').encode()
    # A later page names the fourth amendment; the first page's "4" must not outrank it.
    markup = (f'<html><head><title>Markup Results</title></head><body><p>{"The committee considered amendments to the bill. " * 30}</p><ul>'
              + link('BILLS-118-HR1-T000002-Amdt-4.pdf', 'Thompson Amendment on Loan Limits') + '</ul></body></html>').encode()
    staged = _stage_raw_fixture(tmp_path, engine, [
        dict(url='https://agriculture.house.gov/calendar/eventsingle.aspx?EventID=7001', data=event, format='html', retrieved_at='2026-10-27T12:00:00Z'),
        dict(url='https://agriculture.house.gov/news/markup-results', data=markup, format='html', retrieved_at='2026-10-28T12:00:00Z'),
        *[dict(url=url, data=data, format='pdf', compress=False) for url, data in files.values()]])
    meetings = [dict(record_sha='55' * 32, source='congress_gov', meetings=[dict(
        event_id='115901', chamber='house', congress=118, session=1, updated='2023-05-10T14:00:00Z', title='House Farm Credit Hearing',
        meeting_date='2023-05-10', meeting_type='Hearing', status='Scheduled', sittings=[],
        committees=[dict(system_code='hsag00', name='House Agriculture')], subject_keys=[], transcript_jackets=[], videos=[])])]
    appearances = [dict(record_sha='66' * 32, source='congress_gov', appearances=[dict(
        event_id='115901', name_key='robert brown', name='Hon. Robert Brown', given_name='Robert', family_name='Brown',
        honorific_prefix='Hon.', panel_order=1, display_order=1, document_urls=[])])]
    build_release(**staged, meeting_records=meetings, appearance_records=appearances,
        spicy_regs=spicy_input(spicy_committees=[dict(system_code='HSAG00', name='House Agriculture', chamber='House')]),
        engine=engine, output=tmp_path / 'release', scratch=tmp_path / 'model')
    titles = {row['filename']: row['title'] for row in pq.read_table(tmp_path / 'release/list.parquet').to_pylist() if row['format'] == 'pdf'}
    assert titles == {
        'HHRG-118-AG00-Bio-BrownR-20230510.pdf': 'Biography - Hon. Robert Brown',   # one witness's document: the label takes the name
        'Parker_Bio_05_10_23.pdf': None, 'garcia_testimony.pdf': None,              # a label alone: the filename shows
        'BILLS-118-HR1-S000001-Amdt-3.pdf': None, 'figure-10.pdf': None, 'votes.pdf': None,
        'BILLS-118-HR1-T000002-Amdt-4.pdf': 'Thompson Amendment on Loan Limits',    # another page gives a name
        'rural-credit-report.pdf': 'Rural Credit Report No. 3',                     # a number inside a name is part of it
        '': 'Testimony'}                                                            # no filename to show: the label stays


def test_subject_key_reconciliation_and_historical_rosters(tmp_path):
    """ct-mj9f & ct-8cno: reconcile meetings.subject_keys across all 5 authoritative sources,
    publish bills.parquet with public_law_number/cosponsor_count/related_bills, and wire
    multi-Congress (113-119) rosters with normalized codes, supplied or unknown party, and synthesized rank."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])

    chrg_pdf = b'%PDF-1.4\n% Senate nomination hearing CHRG-119shrg58025\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n'
    staged = _stage_raw_fixture(
        tmp_path,
        engine,
        [
            dict(
                url='https://www.govinfo.gov/content/pkg/CHRG-119shrg58025/pdf/CHRG-119shrg58025.pdf',
                data=chrg_pdf,
                format='pdf',
            ),
        ],
    )
    meeting_records = [
        dict(
            record_sha='10' * 32,
            source='congress_gov',
            meetings=[
                # Source 2 (1:1 committee/parent_committee activity_date) + Source 5b (title bill ref ignoring U.S. 1)
                dict(
                    event_id='334254',
                    chamber='senate',
                    congress=118,
                    session=1,
                    updated='2023-05-02T10:00:00Z',
                    title='Hearing on H.R. 7521 and U.S. 1 Highway Safety',
                    meeting_date='2023-05-02',
                    meeting_type='Hearing',
                    status='Scheduled',
                    sittings=[],
                    committees=[dict(system_code='SSJU00', role='primary')],
                    subject_keys=[],
                    transcript_jackets=[],
                    videos=[],
                ),
                # Source 2 via subcommittee (hsvr09 -> parent hsvr00)
                dict(
                    event_id='112789',
                    chamber='house',
                    congress=117,
                    session=1,
                    updated='2021-06-24T10:00:00Z',
                    title='Legislative Hearing on Toxic Exposure',
                    meeting_date='2021-06-24',
                    meeting_type='Hearing',
                    status='Scheduled',
                    sittings=[],
                    committees=[dict(system_code='HSVR00', role='primary')],
                    subject_keys=[],
                    transcript_jackets=[],
                    videos=[],
                ),
                # Source 3 ("original bill entitled '...'" markup with parenthetical acronym stripped)
                dict(
                    event_id='334517',
                    chamber='senate',
                    congress=118,
                    session=1,
                    updated='2023-06-22T10:00:00Z',
                    title=(
                        'Business meeting to consider an original bill entitled '
                        '"Modernizing Electronic Prior Authorization (MEPA) Act of 2023" '
                        'and an original bill entitled '
                        '"Military Construction, Veterans Affairs, and Related Agencies Appropriations Act, 2024".'
                    ),
                    meeting_date='2023-06-22',
                    meeting_type='Markup',
                    status='Scheduled',
                    sittings=[],
                    committees=[dict(system_code='SSAP00', role='primary')],
                    subject_keys=[],
                    transcript_jackets=[],
                    videos=[],
                ),
                # Source 5a (confirmation hearing linked to CHRG-119shrg58025 via transcript_jackets)
                dict(
                    event_id='336580',
                    chamber='senate',
                    congress=119,
                    session=1,
                    updated='2025-02-12T10:00:00Z',
                    title='Hearings to examine the nomination of John Doe',
                    meeting_date='2025-02-12',
                    meeting_type='Hearing',
                    status='Scheduled',
                    sittings=[],
                    committees=[dict(system_code='SSBK00', role='primary')],
                    subject_keys=[],
                    transcript_jackets=['58025'],
                    videos=[],
                ),
            ],
        ),
    ]
    spicy_regs = spicy_input(
        spicy_committees=[
            dict(
                system_code='SSJU00',
                name='Committee on the Judiciary',
                chamber='Senate',
                committee_type='Standing',
                parent_system_code=None,
                website_url=None,
                is_current=True,
                history=[dict(officialName='Committee on the Judiciary', startDate='2021-01-03T05:00:00Z', endDate=None)],
            ),
            dict(
                system_code='HSVR00',
                name='Committee on Veterans Affairs',
                chamber='House',
                committee_type='Standing',
                parent_system_code=None,
                website_url=None,
                is_current=True,
                history=[dict(officialName='Committee on Veterans Affairs', startDate='2021-01-03T05:00:00Z', endDate=None)],
            ),
            dict(
                system_code='SSAP00',
                name='Committee on Appropriations',
                chamber='Senate',
                committee_type='Standing',
                parent_system_code=None,
                website_url=None,
                is_current=True,
                history=[dict(officialName='Committee on Appropriations', startDate='2021-01-03T05:00:00Z', endDate=None)],
            ),
            dict(
                system_code='SSBK00',
                name='Committee on Banking, Housing, and Urban Affairs',
                chamber='Senate',
                committee_type='Standing',
                parent_system_code=None,
                website_url=None,
                is_current=True,
                history=[dict(officialName='Committee on Banking', startDate='2021-01-03T05:00:00Z', endDate=None)],
            ),
            dict(
                system_code='HLIG00',
                name='Permanent Select Committee on Intelligence',
                chamber='House',
                committee_type='Select',
                parent_system_code=None,
                website_url=None,
                is_current=True,
                history=[dict(officialName='Permanent Select Committee on Intelligence', startDate='2021-01-03T05:00:00Z', endDate=None)],
            ),
        ],
        spicy_members=[
            dict(
                bioguide_id='A000001',
                name_first='Alma',
                name_last='Adams',
                lis_id=None,
                opensecrets_id=None,
                govtrack_id=None,
                icpsr_id=None,
                wikidata_id=None,
                fec_ids=[],
            ),
            dict(
                bioguide_id='B000002',
                name_first='Bob',
                name_last='Baker',
                lis_id=None,
                opensecrets_id=None,
                govtrack_id=None,
                icpsr_id=None,
                wikidata_id=None,
                fec_ids=[],
            ),
            dict(
                bioguide_id='C000003',
                name_first='Carol',
                name_last='Clark',
                lis_id=None,
                opensecrets_id=None,
                govtrack_id=None,
                icpsr_id=None,
                wikidata_id=None,
                fec_ids=[],
            ),
        ],
        spicy_member_terms=[
            dict(
                bioguide_id='A000001',
                term_type='rep',
                term_state='NC',
                term_district=12,
                term_party='Democrat',
                term_start='2013-01-03',
                term_end='2027-01-03',
            ),
            dict(
                bioguide_id='B000002',
                term_type='rep',
                term_state='TX',
                term_district=1,
                term_party='Republican',
                term_start='2013-01-03',
                term_end='2025-01-03',
            ),
            # Party-switcher C000003: Democrat in 113th-115th (2013-2019), Republican in 116th-119th (2019-2027)
            dict(
                bioguide_id='C000003',
                term_type='sen',
                term_state='WV',
                term_district=None,
                term_party='Democrat',
                term_start='2013-01-03',
                term_end='2019-01-03',
            ),
            dict(
                bioguide_id='C000003',
                term_type='sen',
                term_state='WV',
                term_district=None,
                term_party='Republican',
                term_start='2019-01-03',
                term_end='2027-01-03',
            ),
        ],
        spicy_committee_assignments=[
            # 113th Congress: two sessions for same (congress, system_code, bioguide_id) with HSIG00 -> hlig00
            dict(
                congress=113,
                session='1',
                system_code='HSIG00',
                bioguide_id='A000001',
                position='Member',
                rank=2,
                party='Democrat',
            ),
            dict(
                congress=113,
                session='2',
                system_code='HSIG00',
                bioguide_id='A000001',
                position='Chair',
                rank=1,
                party='Democrat',
            ),
            # 113th Congress: historical select subcommittee HSIG01 with parent HSIG00 -> hlig01 with parent hlig00
            dict(
                congress=113,
                session='2',
                chamber='House',
                is_subcommittee=True,
                parent_system_code='HSIG00',
                committee_name='Technical and Tactical Intelligence',
                system_code='HSIG01',
                bioguide_id='A000001',
                name_first='Alma',
                name_last='Adams',
                position='Member',
                rank=1,
                party='Democrat',
            ),
            # 115th Congress: service terms cannot establish this missing assignment party.
            dict(
                congress=115,
                session='1',
                system_code='SSBK00',
                bioguide_id='C000003',
                name_first='Carol',
                name_last='Clark',
                position='Member',
                rank=1,
                party=None,
            ),
            # 117th Congress: same supplied party, explicit rank=1 and missing rank.
            dict(
                congress=117,
                session='1',
                chamber='House',
                is_subcommittee=True,
                parent_system_code='HSVR00',
                committee_name='Health',
                system_code='HSVR09',
                bioguide_id='C000003',
                name_first='Carol',
                name_last='Clark',
                position='Chair',
                rank=1,
                party='Republican',
            ),
            dict(
                congress=117,
                session='1',
                chamber='House',
                is_subcommittee=True,
                parent_system_code='HSVR00',
                committee_name='Health',
                system_code='HSVR09',
                bioguide_id='B000002',
                name_first='Bob',
                name_last='Baker',
                position='Ranking Member',
                rank=None,
                party='Republican',
            ),
            # 119th Congress: current assignment
            dict(
                congress=119,
                system_code='SSBK00',
                bioguide_id='A000001',
                position='Member',
                rank=1,
                party='Democrat',
            ),
        ],
        spicy_congress_bills=[
            dict(
                bill_id='118-s-686',
                title='RESTRICT Act',
                short_title='RESTRICT Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-03-07',
                latest_action_date='2023-05-02',
                latest_action_text='Committee on the Judiciary. Hearings held.',
                stage='committee',
                policy_area='Science, Technology, Communications',
                public_law_number=None,
                cosponsor_count=26,
                related_bills=[],
            ),
            dict(
                bill_id='118-hr-7521',
                title='Protecting Americans from Foreign Adversary Controlled Applications Act',
                short_title='PAFACA Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2024-03-05',
                latest_action_date='2024-03-20',
                latest_action_text='Received in the Senate.',
                stage='passed_house',
                policy_area='Science, Technology, Communications',
                public_law_number=None,
                cosponsor_count=53,
                related_bills=[
                    dict(
                        bill_id='118-hr-815',
                        title='Making emergency supplemental appropriations',
                        relationship_types=['Related bill'],
                    ),
                ],
            ),
            dict(
                bill_id='118-hr-815',
                title='Making emergency supplemental appropriations',
                short_title='National Security Supplemental',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-02-02',
                latest_action_date='2024-04-24',
                latest_action_text='Became Public Law No: 118-50.',
                stage='enacted',
                policy_area='International Affairs',
                public_law_number='118-50',
                cosponsor_count=6,
                related_bills=[],
            ),
            # Unreferenced substantive bill (cosponsor_count >= 10) with an unreferenced low-cosponsor companion
            dict(
                bill_id='118-hr-9001',
                title='Substantive Unreferenced Bill',
                short_title='Substantive Bill',
                sponsor_bioguide_id='A000001',
                introduced_date='2024-01-10',
                latest_action_date='2024-01-10',
                latest_action_text='Referred to committee.',
                stage='introduced',
                policy_area='Health',
                public_law_number=None,
                cosponsor_count=15,
                related_bills=[
                    dict(
                        bill_id='118-s-9002',
                        title='Unreferenced Low-Cosponsor Companion',
                        relationship_types=['Identical bill'],
                    ),
                ],
            ),
            dict(
                bill_id='118-s-9002',
                title='Unreferenced Low-Cosponsor Companion',
                short_title='Low-Cosponsor Companion',
                sponsor_bioguide_id='C000003',
                introduced_date='2024-01-10',
                latest_action_date='2024-01-10',
                latest_action_text='Read twice and referred.',
                stage='introduced',
                policy_area='Health',
                public_law_number=None,
                cosponsor_count=2,
                related_bills=[],
            ),
            # 118-s-1 exists in upstream bills, but 'U.S. 1 Highway Safety' must NOT match it!
            dict(
                bill_id='118-s-1',
                title='Unrelated S. 1 Bill',
                short_title='Unrelated S. 1',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-01-03',
                latest_action_date='2023-01-03',
                latest_action_text='Introduced',
                stage='introduced',
                policy_area='Other',
                public_law_number=None,
                cosponsor_count=0,
                related_bills=[],
            ),
            dict(
                bill_id='117-hr-3967',
                title='Sergeant First Class Heath Robinson Honoring our PACT Act of 2022',
                short_title='Honoring our PACT Act of 2022',
                sponsor_bioguide_id='A000001',
                introduced_date='2021-06-17',
                latest_action_date='2022-08-10',
                latest_action_text='Became Public Law No: 117-168.',
                stage='enacted',
                policy_area='Armed Forces and National Security',
                public_law_number='117-168',
                cosponsor_count=112,
                related_bills=[],
            ),
            dict(
                bill_id='118-s-2137',
                title='Modernizing Electronic Prior Authorization Act of 2023',
                short_title='Modernizing Electronic Prior Authorization Act',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-06-22',
                latest_action_date='2023-06-22',
                latest_action_text='Ordered to be reported.',
                stage='reported',
                policy_area='Health',
                public_law_number=None,
                cosponsor_count=12,
                related_bills=[],
            ),
            dict(
                bill_id='118-s-2127',
                title='Military Construction, Veterans Affairs, and Related Agencies Appropriations Act, 2024',
                short_title='MilCon-VA Appropriations Act, 2024',
                sponsor_bioguide_id='A000001',
                introduced_date='2023-06-22',
                latest_action_date='2023-06-22',
                latest_action_text='Original measure reported to Senate.',
                stage='reported',
                policy_area='Armed Forces and National Security',
                public_law_number=None,
                cosponsor_count=0,
                related_bills=[],
            ),
        ],
        spicy_bill_committee_activities=[
            dict(bill_id='118-s-686', system_code='SSJU00', activity_name='Hearings By (full committee)', activity_date='2023-05-02T14:00:00Z', occurrence=1),
            dict(bill_id='117-hr-3967', system_code='HSVR09', activity_name='Hearings By (subcommittee)', activity_date='2021-06-24T14:00:00Z', occurrence=1),
            dict(bill_id='118-s-2137', system_code='SSAP00', activity_name='Reported original measure', activity_date='2023-06-22T14:00:00Z', occurrence=1),
            dict(bill_id='118-s-2127', system_code='SSAP00', activity_name='Reported original measure', activity_date='2023-06-22T14:00:00Z', occurrence=1),
        ],
        spicy_nominations=[
            dict(
                congress=119,
                number=12,
                part_number='10',
                description='John Doe, to be Member of the Federal Reserve Board',
                organization='Federal Reserve System',
                received_date='2025-01-20',
                latest_action_date='2025-02-12',
                latest_action_text='Committee on Banking. Hearings held.',
                committees_json=None,
                hearings_json='[{"chamber":"Senate","citation":"S.Hrg.119-475","date":"2026-06-23","jacketNumber":58025,"number":475}]',
            ),
            dict(
                congress=119,
                number=850,
                part_number='0',
                description='Jane Roe, to be Member of the Federal Reserve Board',
                organization='Federal Reserve System',
                received_date='2025-01-22',
                latest_action_date='2025-02-12',
                latest_action_text='Committee on Banking. Hearings held.',
                committees_json='[]',
                hearings_json='[{"chamber":"Senate","citation":"S.Hrg.119-475","date":"2026-06-23","jacketNumber":58025,"number":475}]',
            ),
        ],
    )

    release_dir = tmp_path / 'release'
    manifest = build_release(
        **staged,
        meeting_records=meeting_records,
        appearance_records=[],
        spicy_regs=spicy_regs,
        engine=engine,
        output=release_dir,
        scratch=tmp_path / 'model',
    )

    meetings = {m['event_id']: m for m in pq.read_table(release_dir / 'meetings.parquet').to_pylist()}
    # 334254 gets 118-s-686 (Source 2) and 118-hr-7521 (Source 5b), NOT 118-s-1 ('U.S. 1')
    assert meetings[334254]['subject_keys'] == ['118-hr-7521', '118-s-686']
    # 112789 gets 117-hr-3967 (Source 2 via subcommittee hsvr09 -> hsvr00)
    assert meetings[112789]['subject_keys'] == ['117-hr-3967']
    # 334517 gets 118-s-2127 and 118-s-2137 (Source 3 original bill entitled markup with (MEPA) stripped)
    assert meetings[334517]['subject_keys'] == ['118-s-2127', '118-s-2137']
    # 336580 gets 119-pn-12-10 and 119-pn-850 (Source D/5a confirmation hearing jacketNumber=58025 and part_number='0')
    assert meetings[336580]['subject_keys'] == ['119-pn-12-10', '119-pn-850']

    nominations = {n['nomination_id']: n for n in pq.read_table(release_dir / 'nominations.parquet').to_pylist()}
    assert sorted(nominations) == ['119-pn-12-10', '119-pn-850']
    assert nominations['119-pn-12-10']['transcripts'] == ['CHRG-119shrg58025']
    assert nominations['119-pn-850']['transcripts'] == ['CHRG-119shrg58025']
    assert nominations['119-pn-12-10']['committee_activities'] is None
    assert nominations['119-pn-850']['committee_activities'] == []

    bills = {b['bill_id']: b for b in pq.read_table(release_dir / 'bills.parquet').to_pylist()}
    assert '118-hr-7521' in bills
    assert '118-hr-815' in bills
    assert '118-hr-9001' in bills
    # F8: 1-hop related_bills of unreferenced cosponsored bills (118-hr-9001 -> 118-s-9002) must NOT be pulled in
    assert '118-s-9002' not in bills
    assert '118-s-1' not in bills

    rosters = pq.read_table(release_dir / 'rosters.parquet').to_pylist()
    # The fixture's assignments carry no directory source labels, so every label column is empty.
    labels = dict.fromkeys(('congress_basis', 'edition_date', 'source_granule', 'source_line', 'position_basis',
                            'printed_entry', 'entry_label'))
    assert rosters == [dict(row, **labels) for row in (
        dict(congress=113, system_code='hlig00', bioguide_id='A000001', title='Chair', rank=1, party='Democrat'),
        dict(congress=113, system_code='hlig01', bioguide_id='A000001', title='Member', rank=1, party='Democrat'),
        dict(congress=115, system_code='ssbk00', bioguide_id='C000003', title='Member', rank=1, party=None),
        dict(congress=117, system_code='hsvr09', bioguide_id='C000003', title='Chair', rank=1, party='Republican'),
        dict(congress=117, system_code='hsvr09', bioguide_id='B000002', title='Ranking Member', rank=None, party='Republican'),
        dict(congress=119, system_code='ssbk00', bioguide_id='A000001', title='Member', rank=1, party='Democrat'),
    )]
    files_by_name = {f['name']: f for f in manifest['files']}
    assert files_by_name['rosters.parquet']['coverage']['congress_start'] == 113
    assert files_by_name['rosters.parquet']['coverage']['congress_end'] == 119

    committees = {c['system_code']: c for c in pq.read_table(release_dir / 'committees.parquet').to_pylist()}
    assert 'hsvr09' in committees
    assert committees['hsvr09']['committee_type'] == 'subcommittee'
    assert committees['hsvr09']['parent_system_code'] == 'hsvr00'
    assert committees['hsvr09']['is_current'] is False
    assert 'hlig01' in committees
    assert committees['hlig01']['committee_type'] == 'subcommittee'
    assert committees['hlig01']['parent_system_code'] == 'hlig00'
    assert committees['hlig01']['is_current'] is False
    assert roster_coverage_disagreements(*read_roster_release(release_dir)) == []


CONGRESS_ORDINALS = re.compile(r'(\d{1,3})(?:st|nd|rd|th)\b(?:\s*[–-]\s*(\d{1,3})(?:st|nd|rd|th)\b)?')
SCHEMA_SUPPORT = re.compile(r'[Ss]chema supports (\d{1,3})(?:st|nd|rd|th)\s*[–-]\s*(\d{1,3})(?:st|nd|rd|th)')


def read_roster_release(release_dir):
    """The Congresses the published roster rows hold, and the metadata emitted beside them."""
    congresses = sorted(set(pq.read_table(release_dir / 'rosters.parquet', columns=['congress']).column('congress').to_pylist()))
    return (congresses, json.loads((release_dir / 'manifest.json').read_text()),
            json.loads((release_dir / 'schema.json').read_text()))


def roster_coverage_disagreements(congresses, manifest, schema):
    """List what emitted roster metadata says that the published roster rows contradict.

    ``congresses`` comes from the rows, not from the coverage query, so a range or
    a note can be wrong in either direction: naming Congresses the rows lack, or
    leaving out ones they hold. Every text describing rosters is read: the table's
    own entry, relationships with a rosters endpoint, and upstream relations that
    join rosters. A "Schema supports X–Y" span is a support bound and must contain
    every published Congress; any other Congress a text names is a coverage claim
    and must equal the published range. The range only bounds the rows: when it
    has Congresses without rows, or is null because the history is empty, the note
    must say such a Congress is unavailable rather than zero seats.
    """
    published = (congresses[0], congresses[-1]) if congresses else (None, None)
    coverage = next(f for f in manifest['files'] if f['name'] == 'rosters.parquet')['coverage']
    table = next(t for t in schema['files'] if t['name'] == 'rosters.parquet')
    problems = []
    stated = (coverage['congress_start'], coverage['congress_end'])
    if stated != published:
        problems.append(f'coverage states {stated}; rows publish {published}')
    if coverage['gaps'] != table['gaps']:
        problems.append('manifest coverage gaps differ from schema.json gaps')
    texts = [*coverage['gaps'], *table['gaps'], table['purpose'], table['row_meaning'],
             *([table['description']] if table.get('description') else []),
             *table.get('notes', {}).values(), *(column['meaning'] for column in table['columns'])]
    texts += [r[key] for r in schema['relationships'] if 'rosters' in (r['source'].get('table'), r['target'].get('table'))
              for key in ('meaning', 'scope')]
    texts += [u[key] for u in schema.get('upstream_relations', ()) if any(j['table'] == 'rosters' for j in u['joins'])
              for key in ('row_meaning', 'limits')]
    for text in texts:
        for support in SCHEMA_SUPPORT.finditer(text):
            low, high = int(support[1]), int(support[2])
            if any(not low <= congress <= high for congress in congresses):
                problems.append(f'{text!r} supports {low}-{high}; rows publish {congresses}')
        for claim in CONGRESS_ORDINALS.finditer(SCHEMA_SUPPORT.sub('', text)):
            named = (int(claim[1]), int(claim[2] or claim[1]))
            if named != published:
                problems.append(f'{text!r} names {named}; rows publish {published}')
    if not congresses and not any('null' in gap and 'unavailable' in gap for gap in coverage['gaps']):
        problems.append('a null roster range has no note saying it is unavailable, not zero seats')
    elif congresses and len(congresses) <= congresses[-1] - congresses[0] and not any(
            'without roster rows' in gap and 'unavailable' in gap for gap in coverage['gaps']):
        problems.append(f'range {published} has Congresses without rows and no note saying they are unavailable, not zero seats')
    return problems


def _roster_release(tmp_path, congresses):
    """A compact model release whose committee_assignments snapshot holds exactly ``congresses``."""
    from viewer_publication.archive_model import build_release
    engine = NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG'])
    staged = _stage_raw_fixture(tmp_path, engine, [dict(
        url='https://www.govinfo.gov/content/pkg/CHRG-119shrg58025/pdf/CHRG-119shrg58025.pdf',
        data=b'%PDF-1.4\n% roster coverage fixture\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n', format='pdf')])
    committee = dict(name='Committee on Banking, Housing, and Urban Affairs', chamber='Senate', committee_type='Standing',
                     parent_system_code=None, website_url=None, is_current=True,
                     history=[dict(officialName='Committee on Banking', startDate='2013-01-03T05:00:00Z', endDate=None)])
    member = dict(lis_id=None, opensecrets_id=None, govtrack_id=None, icpsr_id=None, wikidata_id=None, fec_ids=[])
    spicy_regs = spicy_input(
        spicy_committees=[dict(system_code='SSBK00', **committee)],
        spicy_members=[dict(bioguide_id='A000001', name_first='Alma', name_last='Adams', **member),
                       dict(bioguide_id='B000002', name_first='Bob', name_last='Baker', **member)],
        spicy_member_terms=[dict(bioguide_id=bioguide, term_type='sen', term_state='NC', term_district=None,
                                 term_party=party, term_start='2013-01-03', term_end='2027-01-03')
                            for bioguide, party in (('A000001', 'Democrat'), ('B000002', 'Republican'))],
        spicy_committee_assignments=[dict(congress=congress, session='1', chamber='Senate', system_code='SSBK00',
                                          bioguide_id=bioguide, position=position, rank=1, party=party)
                                     for congress in congresses
                                     for bioguide, position, party in (('A000001', 'Chair', 'Democrat'),
                                                                       ('B000002', 'Ranking Member', 'Republican'))],
    )
    release_dir = tmp_path / 'release'
    build_release(**staged, meeting_records=[], appearance_records=[], spicy_regs=spicy_regs,
                  engine=engine, output=release_dir, scratch=tmp_path / 'model')
    return release_dir


def _with(document, path, value):
    """A copy of emitted metadata with one planted value at ``path`` (keys, or a name to match in a list)."""
    planted = deepcopy(document)
    target = planted
    for step in path[:-1]:
        target = next(item for item in target if item.get('name') == step) if isinstance(target, list) else target[step]
    target[path[-1]] = value
    return planted


OLD_ROSTER_NOTE = 'Committee seats cover the 113th–119th Congresses only'
PINNED_119_MEANING = 'One member assignment to a committee or subcommittee in a Congress (currently 119th Congress in the pinned snapshot)'


@pytest.mark.parametrize('congresses,published', [
    ((119,), (119, 119)),
    ((113, 116, 119), (113, 119)),
    ((), (None, None)),
], ids=['119-only', 'multi-congress', 'empty-history'])
def test_roster_coverage_metadata_agrees_with_published_rows(tmp_path, congresses, published):
    """ct-mx3g: the emitted rosters range and note agree with the rows, for any snapshot."""
    release_dir = _roster_release(tmp_path, congresses)
    rows, manifest, schema = read_roster_release(release_dir)
    assert rows == list(congresses)
    coverage = next(f for f in manifest['files'] if f['name'] == 'rosters.parquet')['coverage']
    assert (coverage['congress_start'], coverage['congress_end']) == published
    assert roster_coverage_disagreements(rows, manifest, schema) == []

    def noted(gaps):
        return (_with(manifest, ['files', 'rosters.parquet', 'coverage', 'gaps'], gaps),
                _with(schema, ['files', 'rosters.parquet', 'gaps'], gaps))

    old_note = noted([OLD_ROSTER_NOTE])
    silent = noted(['Committee seats cover only the Congresses populated in the pinned upstream committee_assignments '
                    'snapshot; congress_start and congress_end give the published range'])
    pinned_119 = _with(schema, ['files', 'rosters.parquet', 'row_meaning'], PINNED_119_MEANING)
    if congresses == (119,):
        assert roster_coverage_disagreements(rows, *old_note) == [
            f'{OLD_ROSTER_NOTE!r} names (113, 119); rows publish (119, 119)'] * 2
        assert roster_coverage_disagreements(rows, manifest, pinned_119) == []
        assert roster_coverage_disagreements(rows, *silent) == []
        widened = _with(manifest, ['files', 'rosters.parquet', 'coverage', 'congress_start'], 113)
        assert roster_coverage_disagreements(rows, widened, schema) == ['coverage states (113, 119); rows publish (119, 119)']
    elif congresses:
        assert roster_coverage_disagreements(rows, manifest, pinned_119) == [
            f'{PINNED_119_MEANING!r} names (119, 119); rows publish (113, 119)']
        assert roster_coverage_disagreements(rows, *silent) == [
            'range (113, 119) has Congresses without rows and no note saying they are unavailable, not zero seats']
        assert 'range (113, 119) has Congresses without rows and no note saying they are unavailable, not zero seats' \
            in roster_coverage_disagreements(rows, *old_note)
        narrowed = _with(manifest, ['files', 'rosters.parquet', 'coverage', 'congress_start'], 119)
        assert roster_coverage_disagreements(rows, narrowed, schema) == ['coverage states (119, 119); rows publish (113, 119)']
    else:
        assert f'{OLD_ROSTER_NOTE!r} names (113, 119); rows publish (None, None)' in roster_coverage_disagreements(rows, *old_note)
        zero = _with(_with(manifest, ['files', 'rosters.parquet', 'coverage', 'congress_start'], 0),
                     ['files', 'rosters.parquet', 'coverage', 'congress_end'], 0)
        assert 'coverage states (0, 0); rows publish (None, None)' in roster_coverage_disagreements(rows, zero, schema)
        assert roster_coverage_disagreements(rows, *silent) == [
            'a null roster range has no note saying it is unavailable, not zero seats']

