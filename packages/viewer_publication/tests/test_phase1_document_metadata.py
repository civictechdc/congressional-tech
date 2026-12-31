"""Address provenance is one publisher tuple; URL packages precede filename facts."""
import os
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from congress_api.retention.provenance import json_input,list_of,run_job,struct
from docspec_client.client import NativeDatasets
from viewer_publication.archive_format import document_as_of, document_filename_sql, document_limits, document_sql

ROOT=Path(__file__).parents[3]


def test_source_listing_selects_one_earliest_address_compatible_tuple(tmp_path):
    addresses=[dict(component='top',source_id=s,url='https://files.test/report.pdf',member_path=None,first_fetched='2026-10-22T12:00:00Z') for s in ['source-a','source-b']]
    addresses += [dict(component='member',source_id='member',url=url,member_path=path,first_fetched='2026-10-22T12:00:00Z')
        for url,path in [('https://files.test/package.zip','a/report.pdf'),('https://files.test/package.zip','b/report.pdf'),('https://other.test/package.zip','a/report.pdf')]]
    addresses += [dict(component='redirect',source_id='redirect',url='https://actual.test/report.pdf',member_path=None,first_fetched='2026-10-22T12:00:00Z')]
    def link(source,page,label,target_key,target_member=None,day=20):
        return dict(source_id=source,context_url='https://pages.test/'+page,context='https://pages.test/'+page,page_body=page,
            first_good_at=f'2026-10-{day}T12:00:00Z',link_index=0,split_position=0,text=label,doc_type='type-'+label,
            add_date=f'2026-10-{day-1}',url_key=target_key,target_member_path=target_member)
    links=[link('source-a','page-a','Zlabel','files.test/report.pdf'),
           link('source-b','page-z','Alabel','files.test/report.pdf',day=21),
           link('member','member-a','Aonly','files.test/package.zip','a/report.pdf'),
           link('member','container','Container','files.test/package.zip',day=21),
           link('redirect','redirect','Redirect','requested.test/old.pdf')]
    inputs=[json_input(tmp_path,'document_addresses',addresses,component='Utf8',source_id='Utf8',url='Utf8',member_path='Utf8',first_fetched='Utf8'),
        json_input(tmp_path,'saved_files',[dict(component=c,source_id=s,saved_rank=1,can_download=True) for c,s in [('top','source-a'),('member','member'),('redirect','redirect')]],component='Utf8',source_id='Utf8',saved_rank='Int64',can_download='Boolean'),
        json_input(tmp_path,'document_identities',[dict(component=c,document_id='id:'+c) for c in ['top','member','redirect']],component='Utf8',document_id='Utf8'),
        json_input(tmp_path,'publisher_links',links,source_id='Utf8',context_url='Utf8',context='Utf8',page_body='Utf8',first_good_at='Utf8',link_index='Int64',split_position='Int64',text='Utf8',doc_type='Utf8',add_date='Utf8',url_key='Utf8',target_member_path='Utf8'),
        json_input(tmp_path,'model_url_keys',[dict(url=url,url_key=url.removeprefix('https://'),error=None) for url in sorted({row['url'] for row in addresses})],url='Utf8',url_key='Utf8',error='Utf8')]
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=[dict(name='source_input',sql=(ROOT/'model/sql/document-source-input.sql').read_text(),materialize=True)],outputs=[],queries=[
            dict(name='sources',sql='SELECT url,member_path,listed_on,link_text,doc_type,cast(posted AS VARCHAR) AS posted FROM source_input ORDER BY url,member_path')])
    assert result['sources']==[
        dict(url='https://actual.test/report.pdf',member_path=None,listed_on='https://pages.test/redirect',link_text='Redirect',doc_type='type-Redirect',posted='2026-10-19'),
        dict(url='https://files.test/package.zip',member_path='a/report.pdf',listed_on='https://pages.test/member-a',link_text='Aonly',doc_type='type-Aonly',posted='2026-10-19'),
        dict(url='https://files.test/package.zip',member_path='b/report.pdf',listed_on='https://pages.test/container',link_text='Container',doc_type='type-Container',posted='2026-10-20'),
        dict(url='https://files.test/report.pdf',member_path=None,listed_on='https://pages.test/page-a',link_text='Zlabel',doc_type='type-Zlabel',posted='2026-10-19'),
        dict(url='https://other.test/package.zip',member_path='a/report.pdf',listed_on=None,link_text=None,doc_type=None,posted=None)]


def test_document_package_uses_member_url_order_before_any_copys_filename(tmp_path):
    """ct-vq2a: a newer identical copy saved under a plain name keeps the package an earlier copy's
    GovInfo filename named; URL packages still win when filenames name different bills."""
    from viewer_publication.archive_model import registry_inputs

    saved=[dict(component='document',source_id=s,saved_rank=i,first_fetched=f'2026-10-0{i}T12:00:00Z') for i,s in enumerate(['saved','second','third','fourth'],1)]
    saved+=[dict(component='fallback',source_id='only-filename',saved_rank=1,first_fetched='2026-10-01T12:00:00Z'),
            dict(component='copies',source_id='newer-plain',saved_rank=1,first_fetched='2026-10-20T12:00:00Z'),
            dict(component='copies',source_id='later-named',saved_rank=2,first_fetched='2026-10-15T12:00:00Z'),
            dict(component='copies',source_id='earliest-named',saved_rank=3,first_fetched='2026-10-10T12:00:00Z'),
            dict(component='conflict',source_id='bill-5255',saved_rank=1,first_fetched='2026-10-20T12:00:00Z'),
            dict(component='conflict',source_id='bill-5225',saved_rank=2,first_fetched='2026-10-10T12:00:00Z'),
            dict(component='nonbill',source_id='print',saved_rank=1,first_fetched='2026-10-01T12:00:00Z'),
            dict(component='nonbill',source_id='print-as-bill-1',saved_rank=2,first_fetched='2026-10-10T12:00:00Z'),
            dict(component='nonbill',source_id='print-as-bill-2',saved_rank=3,first_fetched='2026-10-20T12:00:00Z'),
            dict(component='none',source_id='plain',saved_rank=1,first_fetched=None)]
    # The reviewed GPO print states the Congress and bill number on page 1
    # and HR 2899 IH in the footer of page 2. Other bytes must not inherit it.
    reviewed_sha = '1a9cae0e1043a2a2af6a4f7b187f15ef4cf64d796a23448b26b82a52989e4ed2'
    saved += [
        dict(component=component, source_id=f'{component}-pdf', saved_rank=1, format='pdf', body_sha=reviewed_sha)
        for component in ('reviewed', 'house-senate-collision', 'authoritative')
    ]
    saved += [
        dict(component='pre-introduction', source_id='draft-pdf', saved_rank=1, format='pdf',
             body_sha='59282bb7d29d214e2f562a6f38ca0b1f901d07a51806bfe01ea88991f7b4e2e1'),
        dict(component='different-bytes', source_id='different-2899', saved_rank=1, format='pdf',
             body_sha='f' + reviewed_sha[1:]),
        # The edition hold is explicit: a later package address needs a fresh
        # reviewed edition decision, while ordinary positive evidence retains
        # the existing authority precedence above.
        dict(component='withheld-authoritative', source_id='withheld-pdf', saved_rank=1, format='pdf',
             body_sha='f984b8439d21b0ef80f8a6f2e16f1dfc20d1ff57a53afe3f65ceefca67b551ee',
             source_url='https://www.congress.gov/118/meeting/house/115732/documents/BILLS-118HR4775ih.pdf'),
    ]
    inputs=registry_inputs(tmp_path/'registries')+[
        json_input(tmp_path,'saved_inputs',saved,component='Utf8',source_id='Utf8',saved_rank='Int64',
                   first_fetched='Utf8',format='Utf8',body_sha='Utf8',source_url='Utf8'),
        json_input(tmp_path,'source_annotation_addresses',[
            dict(source_id='saved',package_id='PUBLISHER-PACKAGE',publisher=True),
            dict(source_id='second',package_id='BILLS-119hr3ih',publisher=False),
            dict(source_id='third',package_id='BILLS-119hr2ih',publisher=False),
            dict(source_id='authoritative-pdf',package_id='BILLS-116s2899is',publisher=False),
            dict(source_id='withheld-pdf',package_id='BILLS-118hr4755ih',publisher=False)],
            source_id='Utf8',package_id='Utf8',publisher='Boolean'),
        json_input(tmp_path,'source_annotations',[dict(source_id='saved',package_id='BILLS-119hr1ih'),
            dict(source_id='fourth',package_id='BILLS-119hr4ih'),dict(source_id='only-filename',package_id='FILENAME-ONLY'),
            dict(source_id='newer-plain',package_id=None),dict(source_id='later-named',package_id='BILLS-117hr1833rh'),
            dict(source_id='earliest-named',package_id='BILLS-117hr1833ih'),dict(source_id='plain',package_id=None),
            dict(source_id='bill-5255',package_id='BILLS-118hr5255ih'),dict(source_id='bill-5225',package_id='BILLS-118hr5225ih'),
            dict(source_id='house-senate-collision-pdf',package_id='BILLS-116s2899is'),
            dict(source_id='print',package_id='CHRG-119hhrg49353'),dict(source_id='print-as-bill-1',package_id='BILLS-119hr1ih'),
            dict(source_id='print-as-bill-2',package_id='BILLS-119hr2ih')],
            source_id='Utf8',package_id='Utf8')]
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=[dict(name='saved_files',sql='SELECT * EXCLUDE(first_fetched),cast(first_fetched AS TIMESTAMP WITH TIME ZONE) AS first_fetched FROM saved_inputs'),
               dict(name='document_bill_decisions',sql=(ROOT/'model/sql/document-bill-decisions.sql').read_text(),materialize=True),
               dict(name='document_packages',sql=(ROOT/'model/sql/document-packages.sql').read_text(),materialize=True)],outputs=[],queries=[dict(name='packages',sql='SELECT * FROM document_packages ORDER BY component')])
    assert result['packages']==[
        dict(component='authoritative',package_id='BILLS-116s2899is',bill_package_conflict=False),
        dict(component='conflict',package_id=None,bill_package_conflict=True),
        dict(component='copies',package_id='BILLS-117hr1833ih',bill_package_conflict=False),
        dict(component='different-bytes',package_id=None,bill_package_conflict=False),
        dict(component='document',package_id='BILLS-119hr3ih',bill_package_conflict=False),
        dict(component='fallback',package_id='FILENAME-ONLY',bill_package_conflict=False),
        dict(component='house-senate-collision',package_id=None,bill_package_conflict=True),
        dict(component='nonbill',package_id='CHRG-119hhrg49353',bill_package_conflict=False),
        dict(component='none',package_id=None,bill_package_conflict=False),
        dict(component='pre-introduction',package_id=None,bill_package_conflict=False),
        dict(component='reviewed',package_id='BILLS-116hr2899ih',bill_package_conflict=False),
        dict(component='withheld-authoritative',package_id=None,bill_package_conflict=False),
    ]


def test_hearing_date_corrections_preserve_held_days_and_require_package_evidence(tmp_path):
    # The 49353 cover says June 23, 2022. Its repost's filename says June 7, 2023.
    # The 60403 cover and its own meeting say May 15, despite MODS saying May 14.
    print_package = 'CHRG-117hhrg49353'
    multi_day_package = 'CHRG-117hhrg50139'
    metadata_error = 'CHRG-119hhrg60403'
    cover_68347 = '09bd414d3340e2460f48c6894ebdea0d3ee2420456ec1fde19a2e8f75f59a81f'
    cover_80849 = 'a600af79338071e29eba24fcb61977e89635fc0e6c1de7948013cddb3fe95749'
    cover_82590 = 'dc3e89f2578626fda386ab7fc85ae735dbeee8b69d6b2801b504b7ba7a88bc56'
    documents = [
        ('repost', print_package, '2023-06-07', 'filename'),
        ('multi-day-held-sitting', multi_day_package, '2022-06-13', 'filename'),
        ('multi-day-repost', multi_day_package, '2023-06-07', 'filename'),
        ('undated', print_package, None, None),
        ('other-date-source', print_package, '2023-06-07', 'meeting'),
        ('uncorroborated-mods', metadata_error, '2025-05-15', 'filename'),
        ('68347', 'CHRG-112hhrg68347', '2011-06-22', 'meeting', cover_68347),
        ('80849', 'CHRG-112hhrg80849', '2012-07-25', 'meeting', cover_80849),
        ('82590', 'CHRG-113hhrg82590', '2013-07-10', 'meeting', cover_82590),
        ('different-bytes', 'CHRG-112hhrg80849', '2012-07-25', 'meeting', 'f' * 64),
    ]
    inputs = [
        json_input(tmp_path, 'documents', [
            dict(doc_key=key, package_id=pkg, day=day, document_date_source=source, body_hex=body[0] if body else None)
            for key, pkg, day, source, *body in documents
        ], doc_key='Utf8', package_id='Utf8', day='Utf8', document_date_source='Utf8', body_hex='Utf8'),
        json_input(tmp_path, 'package_mods_facts', [
            dict(package_id=print_package, held_dates=['2022-06-23']),
            dict(package_id=multi_day_package, held_dates=['2021-07-27', '2022-06-13']),
            dict(package_id=metadata_error, held_dates=['2025-05-14']),
            dict(package_id='CHRG-112hhrg68347', held_dates=['2011-09-22']),
            dict(package_id='CHRG-112hhrg80849', held_dates=['2012-06-25']),
            dict(package_id='CHRG-113hhrg82590', held_dates=['2013-05-09']),
        ], package_id='Utf8', held_dates=list_of('Utf8')),
        json_input(tmp_path, 'package_meeting_links', [
            dict(package_id=print_package, event_id=114899),
            dict(package_id=multi_day_package, event_id=114877),
            dict(package_id='CHRG-112hhrg68347', event_id=103921),
        ], package_id='Utf8', event_id='Int64'),
        json_input(tmp_path, 'meetings', [
            dict(event_id=114899, day='2022-06-23', not_held=False),
            dict(event_id=114877, day='2022-06-13', not_held=False),
            dict(event_id=118173, day='2025-05-15', not_held=False),
            dict(event_id=103921, day='2011-09-22', not_held=False),
        ], event_id='Int64', day='Utf8', not_held='Boolean'),
    ]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=[
        dict(name='base_normalized', sql='SELECT * EXCLUDE(day),cast(day AS DATE) AS document_date FROM documents'),
        dict(name='meetings_resolved', sql='SELECT * EXCLUDE(day),cast(day AS DATE) AS meeting_date FROM meetings'),
        dict(name='document_hearing_date_corrections', sql=(ROOT/'model/sql/document-hearing-date-corrections.sql').read_text(), materialize=True),
    ], outputs=[], queries=[
        dict(name='corrections', sql='''SELECT doc_key,cast(document_date AS VARCHAR) AS document_date,document_date_source
             FROM document_hearing_date_corrections ORDER BY doc_key'''),
    ])
    assert result['corrections'] == [
        dict(doc_key='68347', document_date='2011-09-22', document_date_source='meeting'),
        dict(doc_key='80849', document_date='2012-06-25', document_date_source='content'),
        dict(doc_key='82590', document_date='2013-05-09', document_date_source='content'),
        dict(doc_key='multi-day-repost', document_date=None, document_date_source=None),
        dict(doc_key='repost', document_date='2022-06-23', document_date_source='meeting'),
    ]


def test_document_filename_facts_come_from_every_copy_of_the_saved_bytes(tmp_path):
    """ct-vq2a/ct-kwse: identical bytes saved first under a dated HHRG name, then under a plain name,
    keep the HHRG name's date and Congress; a structured name outranks an earlier plain one; bytes posted
    for two meetings date from the first meeting whichever was fetched first; a copy of other bytes in
    the same document never dates it; a plain name alone still dates it. A committee site's
    '<sha256>.hhrg-...' copy outranks a plain name but not the House name (it can carry the day it was
    posted); a date it misreads (the truncated '-2070906', after its capture or outside its Congress)
    never outranks a plausible one."""
    same,other='a'*64,'b'*64
    def copy(component,source,body,rank,fetched,date=None,valid=False,congress=None,name=None):
        return dict(component=component,source_id=source,body_sha=body,saved_rank=rank,first_fetched=fetched,source_url='https://x.test/'+source,
            filename=name or source+'.pdf',filename_date=date,filename_date_valid=valid,congress=congress,congress_valid=valid)
    hashed=lambda tail: '287CDD43'+'0'*56+'.'+tail
    rows=[copy('moved','plain-newer',same,1,'2026-10-20T12:00:00Z','2019-06-23',congress=None),
          copy('moved','hhrg',same,2,'2026-10-10T12:00:00Z','2020-06-25',True,116),
          copy('moved','other-bytes',other,3,'2026-10-01T12:00:00Z','2001-01-01',True,107),
          copy('ranked','plain-earlier',same,2,'2026-10-01T12:00:00Z','2020-01-01',congress=115),
          copy('ranked','structured',same,1,'2026-10-02T12:00:00Z','2020-02-02',True,116),
          copy('plain','only',same,1,'2026-10-02T12:00:00Z','2021-03-03'),
          copy('reused','later-meeting',same,2,'2026-10-01T12:00:00Z','2024-05-15',True,118),
          copy('reused','first-meeting',same,1,'2026-10-09T12:00:00Z','2024-04-16',True,118),
          copy('reused','plain-earliest',same,3,'2026-09-01T12:00:00Z','2023-01-01'),
          copy('undated','bare',same,1,None),
          copy('webster','plain-statement',same,1,'2026-10-01T12:00:00Z','2012-04-23',name='2012 04 23 Webster testimony.pdf'),
          copy('webster','hashed-hhrg',same,2,'2026-10-20T12:00:00Z','2012-04-25',congress=112,name=hashed('hhrg-112-sy21-wstate-websterj-20120425.pdf')),
          copy('bus','hashed-truncated',same,1,'2026-10-01T12:00:00Z','2070-09-06',congress=115,name=hashed('hhrg-115-sy18-wstate-jbus-2070906.pdf')),
          copy('bus','house',same,2,'2026-10-20T12:00:00Z','2017-09-06',True,115,name='HHRG-115-SY18-Wstate-BusJ-20170906.pdf'),
          copy('off-congress','hashed-early',same,1,'2026-10-01T12:00:00Z','2010-09-06',congress=115,name=hashed('hhrg-115-sy18-wstate-jbus-2010906.pdf')),
          copy('off-congress','plain-dated',same,2,'2026-10-20T12:00:00Z','2017-09-06',name='2017 09 06 Bus testimony.pdf'),
          copy('upload-day','hashed-posted',same,1,'2026-10-01T12:00:00Z','2016-09-13',congress=114,name=hashed('hhrg-114-sy-wstate-jturley-20160913.pdf')),
          copy('upload-day','house-hearing',same,2,'2026-10-20T12:00:00Z','2016-09-14',True,114,name='HHRG-114-SY00-Wstate-TurleyP-20160914.pdf'),
          copy('future','hashed-future',same,1,'2026-10-01T12:00:00Z','2070-09-06',name=hashed('hhrg-115-sy18-wstate-jbus-2070906.pdf')),
          copy('future','plain-statement-2017',same,2,'2026-10-20T12:00:00Z','2017-09-06',name='2017 09 06 Bus testimony.pdf')]
    inputs=[json_input(tmp_path,'copies',rows,component='Utf8',source_id='Utf8',body_sha='Utf8',saved_rank='Int64',first_fetched='Utf8',source_url='Utf8',
        filename='Utf8',filename_date='Utf8',filename_date_valid='Boolean',congress='Int64',congress_valid='Boolean')]
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,steps=[
        dict(name='saved_files',sql='SELECT component,source_id,body_sha,saved_rank,source_url,filename,cast(first_fetched AS TIMESTAMP WITH TIME ZONE) AS first_fetched FROM copies'),
        dict(name='source_filename_readings',sql="""SELECT source_id,filename AS filename_date_name,filename AS congress_name,
            cast(filename_date AS DATE) AS filename_date,filename_date_valid,true AS filename_date_eligible,
            CASE WHEN filename_date IS NULL THEN 'missing' ELSE 'completed' END AS filename_date_status,
            congress,congress_valid,CASE WHEN congress IS NULL THEN 'missing' ELSE 'completed' END AS congress_status FROM copies"""),
        dict(name='document_filename_facts',sql=document_filename_sql(as_of=date(2026, 12, 31)),materialize=True)],outputs=[],
        queries=[dict(name='facts',sql='SELECT component,cast(filename_date AS VARCHAR) AS filename_date,congress FROM document_filename_facts ORDER BY component')])
    assert result['facts']==[dict(component='bus',filename_date='2017-09-06',congress=115),dict(component='future',filename_date='2017-09-06',congress=None),
                             dict(component='moved',filename_date='2020-06-25',congress=116),dict(component='off-congress',filename_date='2017-09-06',congress=115),
                             dict(component='plain',filename_date='2021-03-03',congress=None),
                             dict(component='ranked',filename_date='2020-02-02',congress=116),dict(component='reused',filename_date='2024-04-16',congress=118),
                             dict(component='undated',filename_date=None,congress=None),dict(component='upload-day',filename_date='2016-09-14',congress=114),
                             dict(component='webster',filename_date='2012-04-25',congress=112)]


def test_document_filename_facts_prefers_date_plausible_congress_over_lower_number(tmp_path):
    """A mistagged congress=14 copy must not outrank congress=114 on a 2015 file, and isolated typos cannot win."""
    same = 'a' * 64
    def copy(component, source, date, congress, valid=True):
        return dict(
            component=component, source_id=source, body_sha=same, saved_rank=1,
            first_fetched='2026-10-01T12:00:00Z', source_url='https://x.test/' + source,
            filename=source + '.pdf', filename_date=date, filename_date_valid=valid,
            congress=congress, congress_valid=valid,
        )
    rows = [
        copy('conflict', 'mistagged-14', '2015-03-01', 14),
        copy('conflict', 'correct-114', '2015-03-01', 114),
        copy('future-date', 'HHRG-114-future', '2070-09-06', 114, valid=True),
        copy('future-date', 'misc-119', '2026-10-01', 119, valid=False),
        copy('undated-14', 'HHRG-14-nodate', None, 14, valid=True),
        copy('undated-14', 'HHRG-114-20150301', '2015-03-01', 114, valid=True),
        copy('historical-79', 'CHRG-79', '1945-03-01', 79),
        copy('historical-84', 'chrg-84', '1956-03-01', 84),
        copy('modern-84', 'HHRG-84-AP07', '2025-03-01', 84),
        copy('typo', 'HHRG-12-AP07-Wstate-20250617', '2025-06-17', 12),
        copy('future', 'HHRG-121-AP07-21120617', '2112-06-17', 121),
        copy('advance', 'HHRG-120-AP07', '2027-01-05', 120),
        copy('incorrect-era', 'CHRG-84-2025', '2025-03-01', 84),
        copy('undated-84', 'HHRG-84', None, 84),
        copy('floor', 'CHRG-74', '1935-01-04', 74),
        copy('single-14', 'only-copy', '2015-03-01', 14),
    ]
    inputs = [json_input(
        tmp_path, 'copies', rows, component='Utf8', source_id='Utf8', body_sha='Utf8',
        saved_rank='Int64', first_fetched='Utf8', source_url='Utf8', filename='Utf8',
        filename_date='Utf8', filename_date_valid='Boolean', congress='Int64', congress_valid='Boolean',
    )]
    result = run_job(
        tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs,
        steps=[
            dict(name='saved_files', sql='SELECT component,source_id,body_sha,saved_rank,source_url,filename,cast(first_fetched AS TIMESTAMP WITH TIME ZONE) AS first_fetched FROM copies'),
            dict(name='source_filename_readings', sql="""SELECT source_id,filename AS filename_date_name,filename AS congress_name,
                cast(filename_date AS DATE) AS filename_date,filename_date_valid,true AS filename_date_eligible,
                CASE WHEN filename_date IS NULL THEN 'missing' ELSE 'completed' END AS filename_date_status,
                congress,congress_valid,CASE WHEN congress IS NULL THEN 'missing' ELSE 'completed' END AS congress_status FROM copies"""),
            dict(name='document_filename_facts', sql=document_filename_sql(as_of=date(2026, 12, 31)), materialize=True),
        ],
        outputs=[],
        queries=[dict(name='facts', sql='SELECT component,congress FROM document_filename_facts ORDER BY component'),
                 dict(name='future', sql="SELECT filename_date FROM document_filename_facts WHERE component='future'")],
    )
    assert result['facts'] == [
        dict(component='advance', congress=120),
        dict(component='conflict', congress=114),
        dict(component='floor', congress=74),
        dict(component='future', congress=None),
        dict(component='future-date', congress=114),
        dict(component='historical-79', congress=79),
        dict(component='historical-84', congress=84),
        dict(component='incorrect-era', congress=None),
        dict(component='modern-84', congress=None),
        dict(component='single-14', congress=None),
        dict(component='typo', congress=None),
        dict(component='undated-14', congress=114),
        dict(component='undated-84', congress=None),
    ]
    assert result['future'] == [dict(filename_date=None)]


def test_document_horizon_uses_a_single_utc_day_and_inclusive_bounds(tmp_path):
    from viewer_publication.archive_model import _document_facts

    instant = datetime(2027, 1, 1, 1, tzinfo=timezone(timedelta(hours=3)))
    day = date(2026, 12, 31)
    assert document_as_of(instant) == day
    assert document_limits(instant) == document_limits(instant.astimezone(UTC)) == document_limits(day)
    assert document_limits(date(2025, 1, 2))[0] == 'BETWEEN 74 AND 119'
    assert document_limits(date(2025, 1, 3))[0] == 'BETWEEN 74 AND 120'
    assert document_limits(date(2024, 2, 29))[1].endswith("DATE '2026-02-28'")
    _, bounds = document_limits(day)
    corrected, source, congress = _document_facts(day)
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),
        inputs=[], steps=[], outputs=[], queries=[
            dict(name='days', sql=f"""SELECT cast(d AS VARCHAR) AS day FROM (VALUES
                 (DATE '0001-01-01'),(DATE '1700-05-06'),(DATE '1789-03-03'),(DATE '1789-03-04'),
                 (DATE '2028-12-31'),(DATE '2029-01-01')) dates(d) WHERE d {bounds} ORDER BY d"""),
            dict(name='inferred', sql=f"""SELECT {congress} AS congress,{source} AS source,
                 cast({corrected} AS VARCHAR) AS corrected
                 FROM (SELECT 12 AS congress, 'copy.pdf' AS filename, 'content' AS document_date_source,
                       DATE '2027-01-05' AS document_date, DATE '2026-12-31' AS first_captured,
                       cast(NULL AS DATE) AS in_archive_since) n
                 CROSS JOIN (SELECT 'd' AS doc_key, DATE '2112-06-17' AS document_date,
                             'meeting' AS document_date_source) h""")])
    assert result['days'] == [dict(day='1789-03-04'), dict(day='2028-12-31')]
    assert result['inferred'] == [dict(congress=120, source='content', corrected='2027-01-05')]


def test_document_removals_use_each_pages_latest_timestamp_and_require_all_removed(tmp_path):
    from congress_api.retention.provenance import json_input, run_job
    from docspec_client.client import NativeDatasets
    import os
    page = 'https://docs.house.gov/meetings/AA/AA00/20261001/123456/HHRG-119-AA00-20261001.xml'
    rows = []
    def add(component, stamp, removed, context=page):
        rows.append(dict(source_id=str(len(rows)), component=component,
                         context_url=context, last_good_at=stamp, remove_date=removed))
    add('removed', '2026-01-01T12:00:00Z', '2026-01-02')
    add('readded', '2026-01-01T12:00:00Z', '2026-01-02')
    add('readded', '2026-02-01T12:00:00Z', None)
    add('tied', '2026-03-01T12:00:00Z', '2026-02-02')
    add('tied', '2026-03-01T07:00:00-05:00', '2026-02-01')
    add('tied-readd', '2026-03-01T12:00:00Z', '2026-02-01')
    add('tied-readd', '2026-03-01T12:00:00Z', None)
    add('unknown-time', None, '2026-01-02')
    add('two-pages', '2026-03-01T12:00:00Z', '2026-02-01')
    add('two-pages', '2026-02-01T12:00:00Z', None, page.replace('123456', '123457'))
    add('unrelated', '2026-03-01T12:00:00Z', '2026-02-01', 'https://fixture.test/meeting.xml')
    add(None, '2026-03-01T12:00:00Z', '2026-02-03')
    inputs = [json_input(tmp_path, 'appearances', rows, source_id='Utf8', component='Utf8',
                        context_url='Utf8', last_good_at='Utf8', remove_date='Utf8')]
    steps = [dict(name='document_members', sql='SELECT source_id,component FROM appearances'),
             dict(name='publisher_links', sql='''SELECT * EXCLUDE(component,last_good_at),
                 cast(last_good_at AS TIMESTAMP WITH TIME ZONE) AS last_good_at FROM appearances'''),
             dict(name='document_removals', sql=(ROOT/'model/sql/document-removals.sql').read_text())]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        result = run_job(tmp_path/'job', engine, inputs=inputs, steps=steps, outputs=[],
                         queries=[dict(name='removed', sql='SELECT * FROM document_removals')])
    assert {(row['component'], row['removed_on']) for row in result['removed']} == {
        ('removed', '2026-01-02'), ('tied', '2026-02-01'), (None, '2026-02-03')}


def _saved_file_steps(*, unusable_body=None):
    """Fixture members as document_members, then the name standing and the saved-file order as the model runs them."""
    reviews = "SELECT cast(NULL AS VARCHAR) AS body_sha WHERE false" if unusable_body is None else f"SELECT '{unusable_body}' AS body_sha"
    return [dict(name='unusable_downloads', sql=reviews),
            dict(name='document_members',sql="SELECT * EXCLUDE(first_fetched),cast(first_fetched AS TIMESTAMP WITH TIME ZONE) AS first_fetched FROM members"),
            dict(name='saved_name_standing',sql=(ROOT/'model/sql/saved-name-standing.sql').read_text(),materialize=True),
            dict(name='saved_files',sql=(ROOT/'model/sql/saved-files.sql').read_text(),materialize=True)]


def _name_readings(tmp_path,members,said=None):
    """What each member's name says: `said` maps a source to (official, families); every other name is plain and silent."""
    said=said or {}
    return json_input(tmp_path,'source_filename_readings',[dict(source_id=row['source_id'],valid=said.get(row['source_id'],(False,[]))[0],
        document_family_status='completed',document_family=said.get(row['source_id'],(False,[]))[1]) for row in members],
        source_id='Utf8',valid='Boolean',document_family_status='Utf8',document_family=list_of('Utf8'))


def _name_decisions(tmp_path,rows=()):
    """The reviewed name decisions the standing reads (saved-name-decisions.json); none unless a test plants some."""
    from viewer_publication.archive_model import REGISTRIES
    return json_input(tmp_path,'saved_name_decisions',list(rows),**REGISTRIES['saved_name_decisions'])


def test_saved_file_order_picks_the_body_then_a_named_source_of_it(tmp_path):
    """A NULL-address unnamed source fetched later never names the saved body when a named one exists;
    a named ZIP member (no address of its own) keeps its place as a first-class copy."""
    members=[dict(component='xml',source_id='unnamed',body_sha='b'*64,filename='',source_url=None,format='xml',
                  exact_bytes=True,first_fetched='2026-10-25T12:00:00Z',is_real_file=True),
             dict(component='xml',source_id='named',body_sha='b'*64,filename='BILLS-119hr1ih.xml',
                  source_url='https://www.govinfo.gov/content/pkg/BILLS-119hr1ih/xml/BILLS-119hr1ih.xml',format='xml',
                  exact_bytes=True,first_fetched='2026-10-20T12:00:00Z',is_real_file=True),
             # Two bodies: the later one wins on order, even though only the earlier one is named.
             dict(component='pdf',source_id='later',body_sha='c'*64,filename='',source_url='https://x.test/a/?a=Files.Serve',
                  format='pdf',exact_bytes=True,first_fetched='2026-10-25T12:00:00Z',is_real_file=True),
             dict(component='pdf',source_id='earlier',body_sha='d'*64,filename='a.pdf',source_url='https://x.test/a.pdf',
                  format='pdf',exact_bytes=True,first_fetched='2026-10-20T12:00:00Z',is_real_file=True),
             # Rows of other bodies keep saved-file order, named or not.
             dict(component='pdf',source_id='third',body_sha='f'*64,filename='',source_url='https://x.test/b/?a=Files.Serve',
                  format='pdf',exact_bytes=True,first_fetched='2026-10-22T12:00:00Z',is_real_file=True),
             dict(component='pdf',source_id='fourth',body_sha='0'*64,filename='c.pdf',source_url='https://x.test/c.pdf',
                  format='pdf',exact_bytes=True,first_fetched='2026-10-21T12:00:00Z',is_real_file=True),
             dict(component='zip',source_id='member',body_sha='e'*64,filename='CHRG-1.pdf',source_url=None,
                  format='pdf',exact_bytes=True,first_fetched='2026-10-25T12:00:00Z',is_real_file=True),
             dict(component='zip',source_id='copy',body_sha='e'*64,filename='CHRG-1-copy.pdf',source_url='https://www.congress.gov/x/CHRG-1-copy.pdf',
                  format='pdf',exact_bytes=True,first_fetched='2026-10-20T12:00:00Z',is_real_file=True),
             # A source with neither an address nor a member path never names the saved body over an addressed one.
             dict(component='ctx',source_id='addressless',body_sha='9'*64,filename='P.pdf',source_url=None,
                  format='pdf',exact_bytes=True,first_fetched='2026-10-25T12:00:00Z',is_real_file=True),
             dict(component='ctx',source_id='addressed',body_sha='9'*64,filename='P.pdf',source_url='https://www.govinfo.gov/content/pkg/P/pdf/P.pdf',
                  format='pdf',exact_bytes=True,first_fetched='2026-10-20T12:00:00Z',is_real_file=True)]
    for row in members: row.update(archive_member=row['source_id']=='member',body_stored=True)
    inputs=[json_input(tmp_path,'members',members,component='Utf8',source_id='Utf8',body_sha='Utf8',filename='Utf8',
                       source_url='Utf8',format='Utf8',exact_bytes='Boolean',first_fetched='Utf8',is_real_file='Boolean',archive_member='Boolean',
                       body_stored='Boolean'),
            json_input(tmp_path,'formats',[dict(id='pdf',kind='preference',value='pdf',rank=1),dict(id='xml',kind='preference',value='xml',rank=3)],
                       id='Utf8',kind='Utf8',value='Utf8',rank='Int32'),
            _name_readings(tmp_path,members),_name_decisions(tmp_path)]
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=_saved_file_steps(),outputs=[],
        queries=[dict(name='saved',sql='SELECT component,source_id,body_sha FROM saved_files WHERE saved_rank=1 ORDER BY component')])
    assert result['saved']==[dict(component='ctx',source_id='addressed',body_sha='9'*64),
                             dict(component='pdf',source_id='later',body_sha='c'*64),
                             dict(component='xml',source_id='named',body_sha='b'*64),
                             dict(component='zip',source_id='member',body_sha='e'*64)]
    order=run_job(tmp_path/'order',NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=_saved_file_steps(),outputs=[],
        queries=[dict(name='o',sql="SELECT source_id FROM saved_files WHERE component='pdf' ORDER BY saved_rank")])['o']
    assert [row['source_id'] for row in order]==['later','third','fourth','earlier']
    held = run_job(tmp_path/'held', NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs,
        steps=_saved_file_steps(unusable_body='c'*64), outputs=[], queries=[dict(name='copies',
        sql="SELECT source_id,can_download FROM saved_files WHERE component='pdf' ORDER BY saved_rank")])['copies']
    assert held[0]['source_id']=='third' and held[0]['can_download']
    assert held[-1]==dict(source_id='later',can_download=False)


def test_a_later_capture_of_held_bytes_never_names_the_saved_body(tmp_path):
    """ct-f7hp: a source file whose captures only found the archive already holding its bytes
    (body_stored false; the 2026-11-08 run fetched 621 documents' bytes again at a mirror address) comes
    after one that stored them, so the document keeps its name and what that name says. Naming and
    the address still come first, the body never moves, and copies that each stored the bytes keep
    saved-file order."""
    official='https://docs.house.gov/meetings/ED/ED10/20250520/118261/HHRG-119-ED10-Wstate-PalagashviliL-20250520.pdf'
    mirror='https://democrats-edworkforce.house.gov/imo/media/doc/'
    def member(component,source_id,body,filename,url,fetched,stored):
        return dict(component=component,source_id=source_id,body_sha=body*64,filename=filename,source_url=url,format='pdf',
                    exact_bytes=True,first_fetched=fetched,is_real_file=True,archive_member=False,body_stored=stored)
    early,late='2026-10-01T12:00:00Z','2026-11-08T18:00:00Z'
    members=[
        # An official name fetched first; the same bytes found again later under a generic name.
        member('kept','official','a','HHRG-119-ED10-Wstate-PalagashviliL-20250520.pdf',official,early,True),
        member('kept','generic','a','testimony7.pdf',mirror+'testimony7.pdf',late,False),
        # The only named copy is the later one: a name still comes before who stored the bytes.
        member('named','unnamed','b','','https://edworkforce.house.gov/download/?id=B6029D49',early,True),
        member('named','later-name','b','akers_written_testimony.pdf',mirror+'akers_written_testimony.pdf',late,False),
        # A recovery-only document captured live at its original address: its one file leads.
        member('live','original','c','opening_statement11.pdf',mirror+'opening_statement11.pdf',late,False),
        # A stored copy with neither an address nor a member path never blanks the published address.
        member('address','addressless','d','P.pdf',None,early,True),
        member('address','addressed','d','P.pdf',mirror+'P.pdf',late,False),
        # The saved body is still the newest fetch, whoever stored what.
        member('body','old-body','e','old.pdf','https://x.test/old.pdf',early,True),
        member('body','new-body','f','new.pdf','https://x.test/new.pdf',late,False),
        # Copies that each stored the bytes (every fetch before 2026-10-30 says so) keep saved-file order.
        member('both','first','9','first.pdf','https://x.test/first.pdf',early,True),
        member('both','second','9','second.pdf','https://x.test/second.pdf','2026-10-12T12:00:00Z',True)]
    said=dict(official=(['witness-statement'],['statement'],[dict(field='Witness',value='PalagashviliL')]),
              generic=(['testimony'],['statement'],[]))
    annotations=[dict(source_id=row['source_id'],document_kind=said.get(row['source_id'],([],[],[]))[0],
                      document_family=said.get(row['source_id'],([],[],[]))[1],facts=said.get(row['source_id'],([],[],[]))[2]) for row in members]
    strings=list_of('Utf8')
    inputs=[json_input(tmp_path,'members',members,component='Utf8',source_id='Utf8',body_sha='Utf8',filename='Utf8',
                       source_url='Utf8',format='Utf8',exact_bytes='Boolean',first_fetched='Utf8',is_real_file='Boolean',
                       archive_member='Boolean',body_stored='Boolean'),
            json_input(tmp_path,'source_annotations',annotations,source_id='Utf8',document_kind=strings,document_family=strings,
                       facts=list_of(struct(field='Utf8',value='Utf8'))),
            json_input(tmp_path,'formats',[dict(id='pdf',kind='preference',value='pdf',rank=1)],id='Utf8',kind='Utf8',value='Utf8',rank='Int32'),
            _name_readings(tmp_path,members,dict(official=(True,['statement']),generic=(False,['statement']))),_name_decisions(tmp_path)]
    # The document row reads its name from the leading source file and its kind, family and facts from
    # that file's annotation (document-normalized.sql joins the same two keys).
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=_saved_file_steps(),outputs=[],
        queries=[dict(name='lead',sql="""SELECT s.component,s.source_id,s.body_sha,s.filename,s.source_url,a.document_kind,a.document_family,a.facts
                      FROM saved_files s JOIN source_annotations a ON s.source_id=a.source_id WHERE s.saved_rank=1 ORDER BY s.component"""),
                 dict(name='columns',sql="SELECT * FROM saved_files LIMIT 1")])
    lead={row['component']:row for row in result['lead']}
    assert {c:row['source_id'] for c,row in lead.items()}==dict(kept='official',named='later-name',live='original',
        address='addressed',body='new-body',both='second')
    assert (lead['kept']['filename'],lead['kept']['document_kind'],lead['kept']['document_family'],lead['kept']['facts'])==(
        'HHRG-119-ED10-Wstate-PalagashviliL-20250520.pdf',['witness-statement'],['statement'],[dict(field='Witness',value='PalagashviliL')])
    assert lead['body']['body_sha']=='f'*64
    assert all(row['source_url'] for row in lead.values())
    # The flag orders rows here and goes no further: saved_files keeps its columns.
    assert 'body_stored' not in result['columns'][0] and 'name_standing' not in result['columns'][0]


def test_an_official_name_leads_unless_a_committee_name_contradicts_it(tmp_path):
    """ct-h8dr, ct-yuf0: a document takes its official House or GovInfo name whenever a copy of its saved
    bytes has one, whichever copy was fetched last or stored the bytes; but when a committee's own name
    for the same bytes states a kind and no committee name states the official name's, the committee
    name leads when the official one is a House meeting-document slot (the House repository filed 54
    testimonies under Bio and support-document names, one under another witness's surname) or the
    generic House name (a cover page beside the committee's hearing notice). A GovInfo printed hearing
    is also the hearing's transcript and nomination record, and an official vote record is also the
    amendment it tallies, so those official names lead, though after an official name a committee name
    agrees with outright. A body reviewed one by one takes the review's decision instead of any rule;
    an undecided one keeps saved-file order. Any other contradicted official name stays where
    saved-file order puts it. The saved body never moves, a body with no official name keeps
    saved-file order, and every document whose names state different kinds is counted."""
    house='https://docs.house.gov/meetings/XX/XX00/20200311/110712/'
    congress='https://www.congress.gov/116/meeting/house/110712/witnesses/'
    site='https://democrats-homeland.house.gov/imo/media/doc/'
    early,middle,late='2026-10-01T12:00:00Z','2026-10-12T12:00:00Z','2026-10-31T00:11:00Z'
    said,members={},[]
    def member(component,source_id,body,filename,url,fetched,stored,official,families):
        members.append(dict(component=component,source_id=source_id,body_sha=body*64,filename=filename,source_url=url,format='pdf',
            exact_bytes=True,first_fetched=fetched,is_real_file=True,archive_member=False,body_stored=stored))
        said[source_id]=(official,families)
    # A testimony filed under a House Bio name: the committee's name and kind stay, though the House copy stored the bytes.
    member('bio-slot','knox-house','1','HHRG-117-II13-Bio-KnoxJ-20211026.pdf',house+'HHRG-117-II13-Bio-KnoxJ-20211026.pdf',early,True,True,['biography'])
    member('bio-slot','knox-site','1','Knox Testimony - WOW Ov Hrg 10.26.21.pdf',site+'Knox%20Testimony.pdf',late,False,False,['statement'])
    # Bryan's testimony under Hentz's Bio name, at both official addresses.
    member('bryan','hentz-house','2','HHRG-116-HM08-Bio-HentzA-20200311.pdf',house+'HHRG-116-HM08-Bio-HentzA-20200311.pdf',early,True,True,['biography'])
    member('bryan','hentz-congress','2','HHRG-116-HM08-Bio-HentzA-20200311.pdf',congress+'HHRG-116-HM08-Bio-HentzA-20200311.pdf',middle,True,True,['biography'])
    member('bryan','bryan-site','2','Testimony - Bryan.pdf',site+'Testimony%20-%20Bryan.pdf',late,False,False,['statement'])
    # A real biography: the committee's name agrees, so the House name leads the newer committee copy.
    member('real-bio','hayden-house','3','HHRG-118-HA00-Bio-HaydenC-20240710.pdf',house+'HHRG-118-HA00-Bio-HaydenC-20240710.pdf',early,True,True,['biography'])
    member('real-bio','hayden-site','3','Bio_Dr.Carla Hayden.pdf',site+'Bio_Dr.Carla%20Hayden.pdf',middle,True,False,['biography'])
    # Plain names beside a correct House name, one agreeing and one silent: the House name leads both.
    member('plain','kessler-house','4','HHRG-119-ED10-Wstate-KesslerG-20260224.pdf',house+'HHRG-119-ED10-Wstate-KesslerG-20260224.pdf',early,True,True,['statement'])
    member('plain','kessler-agrees','4','download_testimony95.pdf',site+'download_testimony95.pdf',middle,True,False,['statement'])
    member('plain','kessler-silent','4','kessler.pdf',site+'kessler.pdf',late,True,False,[])
    # A House support-document slot beside a committee name that states what the file is.
    member('support-slot','memo-site','5','hearing_memo_03.20.2024.pdf',site+'hearing_memo_03.20.2024.pdf',early,True,False,['memorandum'])
    member('support-slot','memo-house','5','HHRG-118-II06-20240320-SD003.pdf',house+'HHRG-118-II06-20240320-SD003.pdf',late,True,True,['supporting-material'])
    # Two official names of different kinds: the one a committee name agrees with leads the newer one.
    member('two-official','donaldson-wstate','6','HHRG-118-SY00-Wstate-DonaldsonT-20230419.pdf',house+'HHRG-118-SY00-Wstate-DonaldsonT-20230419.pdf',early,True,True,['statement'])
    member('two-official','donaldson-site','6','2023-04-19-donaldson-testimony.pdf',site+'2023-04-19-donaldson-testimony.pdf',middle,True,False,['statement'])
    member('two-official','odonnell-bio','6','HHRG-118-SY00-Bio-ODonnellS-20230419.pdf',house+'HHRG-118-SY00-Bio-ODonnellS-20230419.pdf',late,True,True,['biography'])
    # Two official names of different kinds and no committee name: saved-file order holds (only a reading settles it).
    member('unsettled','daigh-bio','7','HHRG-113-VR00-Bio-DaighJ-20140409.pdf',house+'HHRG-113-VR00-Bio-DaighJ-20140409.pdf',early,True,True,['biography'])
    member('unsettled','daigh-wstate','7','HHRG-113-VR00-Wstate-DaighJ-20140409.pdf',house+'HHRG-113-VR00-Wstate-DaighJ-20140409.pdf',late,True,True,['statement'])
    # No official name: a name that states a kind does not jump saved-file order.
    member('no-official','ford-says','8','ford_testimony.pdf',site+'ford_testimony.pdf',early,True,False,['statement'])
    member('no-official','ford-silent','8','6.27.2013-Ford.pdf',site+'6.27.2013-Ford.pdf',late,True,False,[])
    # A committee name with no address cannot name the body, so it contradicts nothing.
    member('addressless','smith-house','9','HHRG-118-XX00-Bio-SmithA-20240101.pdf',house+'HHRG-118-XX00-Bio-SmithA-20240101.pdf',early,True,True,['biography'])
    member('addressless','smith-nowhere','9','Smith Testimony.pdf',None,late,True,False,['statement'])
    # A GovInfo printed hearing is also the transcript and the nomination record: its name leads, whichever is newer.
    gpo='https://www.govinfo.gov/content/pkg/'
    member('hearing-new','chrg-new','c','CHRG-119shrg60688.pdf',gpo+'CHRG-119shrg60688/pdf/CHRG-119shrg60688.pdf',late,True,True,['published-hearing'])
    member('hearing-new','transcript-old','c','S.HRG.119-99_Transcript.pdf',site+'S.HRG.119-99_Transcript.pdf',early,True,False,['transcript'])
    member('hearing-old','chrg-old','d','CHRG-118shrg53651.pdf',gpo+'CHRG-118shrg53651/pdf/CHRG-118shrg53651.pdf',early,True,True,['published-hearing'])
    member('hearing-old','transcript-new','d','S. Hrg. 118-126_Transcript_3.16.2023.pdf',site+'S.%20Hrg.%20118-126_Transcript.pdf',late,True,False,['transcript'])
    member('nomination','chrg-vilsack','e','CHRG-117shrg44844.pdf',gpo+'CHRG-117shrg44844/pdf/CHRG-117shrg44844.pdf',early,True,True,['published-hearing'])
    member('nomination','vilsack-site','e','S. Hrg. 117-56 - Nomination of Vilsack.pdf',site+'Vilsack.pdf',late,True,False,['nomination'])
    # A House transcript name the committee's own name agrees with still leads the printed hearing of the same bytes.
    member('hearing-house','ag-transcript','f','HHRG-119-AG22-Transcript-20250409.pdf',house+'HHRG-119-AG22-Transcript-20250409.pdf',early,True,True,['transcript'])
    member('hearing-house','ag-site','f','04.09.25_transcript.pdf',site+'04.09.25_transcript.pdf',middle,True,False,['transcript'])
    member('hearing-house','ag-chrg','f','CHRG-119hhrg63755.pdf',gpo+'CHRG-119hhrg63755/pdf/CHRG-119hhrg63755.pdf',late,True,True,['published-hearing'])
    # An official vote record is also the amendment it tallies: its name leads the committee's amendment name.
    member('tally','vote018','g','CRPT-118-WM00-Vote018-20230613.pdf',house+'CRPT-118-WM00-Vote018-20230613.pdf',early,True,True,['vote-record'])
    member('tally','davis-site','g','3936-Davis-Amendment.pdf',site+'3936-Davis-Amendment.pdf',late,True,False,['amendment'])
    # The generic House cover-page name gives way to the committee's hearing notice, though the House copy is newer.
    member('cover-page','cpg-house','h','HHRG-115-SM00-20180410-CPg.pdf',house+'HHRG-115-SM00-20180410-CPg.pdf',late,True,True,['committee-document'])
    member('cover-page','notice-site','h','4-10-18_hearing_notice.pdf',site+'4-10-18_hearing_notice.pdf',early,True,False,['notice'])
    # Item 6 (ct-jcnd): a 3-copy body with a contradicted non-slot official name, a contradicted slot
    # official name (fetched last), and a committee name keeps saved-file order between the non-slot
    # official name and the committee name while the slot copy still gives way.
    member('mixed-comm-newer','mixed1-bill','m','BILLS-118hr100ih.pdf',house+'BILLS-118hr100ih.pdf',early,True,True,['legislation'])
    member('mixed-comm-newer','mixed1-amdt','m','committee_amendment.pdf',site+'committee_amendment.pdf',middle,True,False,['amendment'])
    member('mixed-comm-newer','mixed1-slot','m','HHRG-118-XX00-20240320-SD001.pdf',house+'HHRG-118-XX00-20240320-SD001.pdf',late,True,True,['supporting-material'])
    member('mixed-off-newer','mixed2-amdt','n','committee_amendment.pdf',site+'committee_amendment.pdf',early,True,False,['amendment'])
    member('mixed-off-newer','mixed2-bill','n','BILLS-118hr100ih.pdf',house+'BILLS-118hr100ih.pdf',middle,True,True,['legislation'])
    member('mixed-off-newer','mixed2-slot','n','HHRG-118-XX00-20240320-SD001.pdf',house+'HHRG-118-XX00-20240320-SD001.pdf',late,True,True,['supporting-material'])
    # Reviewed one by one (saved_name_decisions): the review's name leads, whichever copy is newer.
    member('reviewed-committee','bill-house','i','BILLS-118000rh.pdf',house+'BILLS-118000rh.pdf',late,True,True,['legislation'])
    member('reviewed-committee','comparison-site','i','BILL-TO-BILL_BILLS-118hr3397rh_to_RCP_H3397_xml.pdf',site+'BILL-TO-BILL.pdf',early,True,False,['bill-comparison'])
    member('reviewed-official','amdt-house','j','BILLS-119-0-S001195-Amdt-1-U9.pdf',house+'BILLS-119-0-S001195-Amdt-1-U9.pdf',early,True,True,['amendment'])
    member('reviewed-official','letter-site','j','VE-Letter-AINS.pdf',site+'VE-Letter-AINS.pdf',late,True,False,['letter'])
    # Reviewed but undecided: no rule decides it, so saved-file order holds where a rule would have moved it.
    member('undecided-tally','vote010','k','CRPT-115-WM00-Vote010-20180711.pdf',house+'CRPT-115-WM00-Vote010-20180711.pdf',early,True,True,['vote-record'])
    member('undecided-tally','chu-site','k','20180711-Chu-Amendment-for-AINS-to-H.R.-6306-1.pdf',site+'Chu.pdf',late,True,False,['amendment'])
    member('undecided-cover','cpg-sm','l','HHRG-115-SM00-20180117-CPg.pdf',house+'HHRG-115-SM00-20180117-CPg.pdf',late,True,True,['committee-document'])
    member('undecided-cover','notice-sm','l','1-17-18_hearing_notice.pdf',site+'1-17-18_hearing_notice.pdf',early,True,False,['notice'])
    decisions=[dict(body_sha='i'*64,decision='committee',official_name='BILLS-118000rh.pdf',
                    committee_name='BILL-TO-BILL_BILLS-118hr3397rh_to_RCP_H3397_xml.pdf',evidence='planted'),
               dict(body_sha='j'*64,decision='official',official_name='BILLS-119-0-S001195-Amdt-1-U9.pdf',
                    committee_name='VE-Letter-AINS.pdf',evidence='planted'),
               dict(body_sha='k'*64,decision='undecided',official_name='CRPT-115-WM00-Vote010-20180711.pdf',
                    committee_name='20180711-Chu-Amendment-for-AINS-to-H.R.-6306-1.pdf',evidence='planted'),
               dict(body_sha='l'*64,decision='undecided',official_name='HHRG-115-SM00-20180117-CPg.pdf',
                    committee_name='1-17-18_hearing_notice.pdf',evidence='planted'),
               # A reviewed body no document saves any more (a newer fetch moved it): it decides nothing and is counted.
               dict(body_sha='a'*64,decision='official',official_name='HHRG-118-XX00-Wstate-JonesB-20240101.pdf',
                    committee_name='jones_testimony.pdf',evidence='planted')]
    # The saved body is still the newest fetch: an official name on older bytes names nothing.
    member('body','old-official','a','HHRG-118-XX00-Wstate-JonesB-20240101.pdf',house+'HHRG-118-XX00-Wstate-JonesB-20240101.pdf',early,True,True,['statement'])
    member('body','new-plain','b','jones_revised.pdf',site+'jones_revised.pdf',late,True,False,[])
    kinds=dict(biography='witness-biography',statement='testimony',memorandum='committee-memorandum')
    kinds.update({'supporting-material':'meeting-support','published-hearing':'published-hearing','transcript':'transcript',
        'nomination':'nomination','vote-record':'committee-vote','amendment':'amendment','committee-document':'committee-document',
        'notice':'hearing-notice','legislation':'bill-numbered','bill-comparison':'bill-comparison','letter':'letter'})
    annotations=[dict(source_id=row['source_id'],document_family=said[row['source_id']][1],
        document_kind=[('witness-statement' if said[row['source_id']][0] and f=='statement' else kinds[f]) for f in said[row['source_id']][1]]) for row in members]
    strings=list_of('Utf8')
    inputs=[json_input(tmp_path,'members',members,component='Utf8',source_id='Utf8',body_sha='Utf8',filename='Utf8',
                       source_url='Utf8',format='Utf8',exact_bytes='Boolean',first_fetched='Utf8',is_real_file='Boolean',
                       archive_member='Boolean',body_stored='Boolean'),
            json_input(tmp_path,'source_annotations',annotations,source_id='Utf8',document_kind=strings,document_family=strings),
            json_input(tmp_path,'formats',[dict(id='pdf',kind='preference',value='pdf',rank=1)],id='Utf8',kind='Utf8',value='Utf8',rank='Int32'),
            _name_readings(tmp_path,members,said),_name_decisions(tmp_path,decisions)]
    from viewer_publication.archive_model import SAVED_NAME_DECISIONS_UNUSED,SAVED_NAME_KINDS
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=_saved_file_steps()+[dict(name='saved_name_conflicts',sql=(ROOT/'model/sql/saved-name-conflicts.sql').read_text(),materialize=True)],outputs=[],
        queries=[dict(name='lead',sql="""SELECT s.component,s.source_id,s.body_sha,s.filename,a.document_kind,a.document_family
                      FROM saved_files s JOIN source_annotations a ON s.source_id=a.source_id WHERE s.saved_rank=1 ORDER BY s.component"""),
                 dict(name='conflicts',sql="SELECT * FROM saved_name_conflicts ORDER BY component"),SAVED_NAME_KINDS,SAVED_NAME_DECISIONS_UNUSED,
                 dict(name='rows',sql="SELECT count(*) AS n,count(DISTINCT source_id) AS sources FROM saved_files")])
    lead={row['component']:row for row in result['lead']}
    assert {c:row['source_id'] for c,row in lead.items()}=={'bio-slot':'knox-site','bryan':'bryan-site','real-bio':'hayden-house',
        'plain':'kessler-house','support-slot':'memo-site','two-official':'donaldson-wstate','unsettled':'daigh-wstate',
        'no-official':'ford-silent','addressless':'smith-house','hearing-new':'chrg-new','hearing-old':'chrg-old','nomination':'chrg-vilsack',
        'hearing-house':'ag-transcript','tally':'vote018','cover-page':'notice-site','mixed-comm-newer':'mixed1-amdt',
        'mixed-off-newer':'mixed2-bill','reviewed-committee':'comparison-site',
        'reviewed-official':'amdt-house','undecided-tally':'chu-site','undecided-cover':'cpg-sm','body':'new-plain'}
    for component,name in (('bio-slot','Knox Testimony - WOW Ov Hrg 10.26.21.pdf'),('bryan','Testimony - Bryan.pdf')):
        assert (lead[component]['filename'],lead[component]['document_kind'],lead[component]['document_family'])==(name,['testimony'],['statement'])
    assert (lead['real-bio']['filename'],lead['real-bio']['document_kind'])==('HHRG-118-HA00-Bio-HaydenC-20240710.pdf',['witness-biography'])
    assert (lead['plain']['filename'],lead['plain']['document_kind'])==('HHRG-119-ED10-Wstate-KesslerG-20260224.pdf',['witness-statement'])
    assert (lead['support-slot']['filename'],lead['support-slot']['document_kind'])==('hearing_memo_03.20.2024.pdf',['committee-memorandum'])
    assert lead['body']['body_sha']=='b'*64 and result['rows']==[dict(n=len(members),sources=len(members))]
    # Every document whose leading name's kind another name of the same bytes does not share, and who leads it.
    flags=lambda component,*values:dict(component=component,**dict(zip(('official_leads','official_slot','committee_speaks','committee_agrees'),values)))
    assert result['conflicts']==[flags('bio-slot',False,False,False,False),flags('bryan',False,False,False,False),
        flags('cover-page',False,False,False,False),flags('hearing-house',True,False,True,True),
        flags('hearing-new',True,False,True,False),flags('hearing-old',True,False,True,False),
        flags('mixed-comm-newer',False,False,False,False),flags('mixed-off-newer',True,False,True,False),
        flags('nomination',True,False,True,False),
        flags('reviewed-committee',False,False,False,False),flags('reviewed-official',True,False,True,False),
        flags('support-slot',False,False,False,False),flags('tally',True,False,True,False),flags('two-official',True,True,True,True),
        flags('undecided-cover',True,False,True,False),flags('undecided-tally',False,False,False,False),flags('unsettled',True,True,False,False)]
    assert result['saved_name_kinds']==[dict(documents=17,committee_name_leads=7,official_name_leads_with_committee_agreement=2,
        official_names_disagree_unsettled=1,other_official_name_leads_contradicted=7,slot_name_leads_contradicted=0)]
    assert result['saved_name_decisions_unused']==[dict(entries=1)]


def test_the_name_conflict_step_sees_a_slot_name_leading_against_a_committee_name(tmp_path):
    """ct-yuf0: the conflict step reads the saved files, not the name standing, so it sees an order the
    rule must never produce. Planted: a House Bio name leading a committee "testimony" name of the same
    bytes is the one row the invariant counts. A GovInfo hearing leading a committee "transcript" is
    listed but not refused; names that share a kind, a name on other bytes and a name with no
    address list nothing."""
    from viewer_publication.archive_model import CONTRADICTED_OFFICIAL_SAVED_NAMES_SQL, SAVED_NAME_KINDS
    said,files={},[]
    def saved(component,source_id,body,rank,official,families,url='https://x.test/f.pdf'):
        files.append(dict(component=component,source_id=source_id,body_sha=body*64,filename=source_id+'.pdf',source_url=url,
            archive_member=False,saved_rank=rank))
        said[source_id]=(official,families)
    saved('planted','HHRG-116-HM08-Bio-HentzA-20200311','1',1,True,['biography']); saved('planted','Testimony - Bryan','1',2,False,['statement'])
    saved('agreed','HHRG-119-ED10-Wstate-KesslerG-20260224','2',1,True,['statement']); saved('agreed','kessler_testimony','2',2,False,['statement'])
    saved('hearing','CHRG-119shrg60688','3',1,True,['published-hearing']); saved('hearing','S.HRG.119-99_Transcript','3',2,False,['transcript'])
    saved('other-bytes','HHRG-118-XX00-Bio-JonesB-20240101','4',1,True,['biography']); saved('other-bytes','jones_testimony','5',2,False,['statement'])
    saved('addressless','HHRG-118-XX00-Bio-SmithA-20240101','6',1,True,['biography']); saved('addressless','Smith Testimony','6',2,False,['statement'],url=None)
    inputs=[json_input(tmp_path,'saved_files',files,component='Utf8',source_id='Utf8',body_sha='Utf8',filename='Utf8',source_url='Utf8',
                       archive_member='Boolean',saved_rank='Int64'),
            _name_readings(tmp_path,files,said)]
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,
        steps=[dict(name='saved_name_conflicts',sql=(ROOT/'model/sql/saved-name-conflicts.sql').read_text(),materialize=True)],outputs=[],
        queries=[dict(name='listed',sql='SELECT component FROM saved_name_conflicts ORDER BY component'),
                 dict(name='refused',sql=CONTRADICTED_OFFICIAL_SAVED_NAMES_SQL+" AND component='planted'"),
                 dict(name='all_refused',sql=CONTRADICTED_OFFICIAL_SAVED_NAMES_SQL),SAVED_NAME_KINDS])
    assert [row['component'] for row in result['listed']]==['hearing','planted']
    assert [list(row.values()) for row in result['refused']]==[[1]] and [list(row.values()) for row in result['all_refused']]==[[1]]
    assert result['saved_name_kinds']==[dict(documents=2,committee_name_leads=0,official_name_leads_with_committee_agreement=0,
        official_names_disagree_unsettled=0,other_official_name_leads_contradicted=1,slot_name_leads_contradicted=1)]


def test_the_reviewed_name_decisions_are_keyed_by_saved_bytes_and_hold_what_no_rule_settles():
    """ct-h8dr: the 343 documents whose non-slot official name a committee name contradicts were read one by
    one (.cache/archive-release/investigations/name-clash-review-20261110; the 25 it left undecided were read
    2026-11-11, name-clash-25-20261111). The rules settle 259 as read (132 printed hearings, 59 vote tallies,
    67 cover pages and a table of contents). The registry holds the other 83 decided ones and the 1 with neither
    name right, keyed by the saved body's sha256, which no release renumbers. A neither (or undecided) entry
    keeps saved-file order, so that one stays as published."""
    import json,re
    from collections import Counter
    from viewer_publication.archive_model import REGISTRIES
    assert REGISTRIES['saved_name_decisions']==dict(body_sha='Utf8',decision='Utf8',official_name='Utf8',committee_name='Utf8',evidence='Utf8')
    rows=json.loads((ROOT/'model/registries/saved-name-decisions.json').read_text())
    assert all(re.fullmatch('[0-9a-f]{64}',row['body_sha']) and row['evidence'] and row['official_name'] and row['committee_name']
               for row in rows)
    assert len({row['body_sha'] for row in rows})==len(rows)
    assert Counter(row['decision'] for row in rows)==dict(committee=66,official=41,neither=1)


def test_the_name_decisions_registry_is_refused_at_load_when_a_decision_could_act_unread(tmp_path):
    """Review finding 2 (2026-11-10): a mistyped decision acted as undecided, and the recorded names were
    never loaded. The loader refuses each planted failure, as it does the reviewed bill evidence."""
    import json,shutil
    from copy import deepcopy
    from viewer_publication.archive_model import registry_inputs
    rows=json.loads((ROOT/'model/registries/saved-name-decisions.json').read_text())
    for mutate in (
        lambda r: r[0].update(decision='comittee'),            # a typo acted as undecided
        lambda r: r[0].update(decision=None),
        lambda r: r[0].update(committee_name=None),            # nothing to meet the decision with
        lambda r: r[0].update(official_name=''),
        lambda r: r[0].update(committee_name='a.pdf | '),      # an empty name in a list
        lambda r: r[0].update(official_name='a.pdf |b.pdf'),  # a list joined without the separator's spaces
        lambda r: r.append(deepcopy(r[0])),                    # one body, two decisions
        lambda r: r[0].update(body_sha=r[0]['body_sha'].upper()),
        lambda r: r[0].update(evidence=''),
    ):
        root=tmp_path/str(len(list(tmp_path.iterdir())))
        shutil.copytree(ROOT/'model/registries',root/'model/registries')
        bad=deepcopy(rows); mutate(bad)
        (root/'model/registries/saved-name-decisions.json').write_text(json.dumps(bad))
        with pytest.raises(ValueError,match='reviewed name decision'):
            registry_inputs(root/'inputs',root=root)
    assert any(i['name']=='saved_name_decisions' for i in registry_inputs(tmp_path/'real'))


def test_a_decision_led_by_a_name_the_review_never_read_is_counted(tmp_path):
    """ct-jcnd item 1 (review finding 2): saved-name-standing grants standing 1 only to a copy whose filename
    is among the decision's recorded names, so a newer unreviewed copy ('Comparison-v2.pdf' or 'Amdt-2.pdf')
    cannot silently override the reviewed copy ('BILL-TO-BILL.pdf' or 'BILLS-119-0-S001195-Amdt-1-U9.pdf') when
    both exist. When the reviewed copy is absent ('only-unread') or an undecided body leads under a third unread
    name ('third'), saved_name_decisions_unmet counts each unmet decision."""
    from viewer_publication.archive_model import SAVED_NAME_DECISIONS_UNMET,SAVED_NAME_DECISIONS_UNUSED
    site='https://committee.house.gov/doc/'
    early,middle,late='2026-10-01T12:00:00Z','2026-10-12T12:00:00Z','2026-10-31T00:11:00Z'
    said,members={},[]
    def member(component,source_id,body,filename,fetched,official,families):
        members.append(dict(component=component,source_id=source_id,body_sha=body*64,filename=filename,source_url=site+source_id,
            format='pdf',exact_bytes=True,first_fetched=fetched,is_real_file=True,archive_member=False,body_stored=True))
        said[source_id]=(official,families)
    member('renamed','bill','1','BILLS-118000rh.pdf',early,True,['legislation'])
    member('renamed','read','1','BILL-TO-BILL.pdf',middle,False,['bill-comparison'])
    member('renamed','unread','1','Comparison-v2.pdf',late,False,['bill-comparison'])
    member('met','amdt','2','BILLS-119-0-S001195-Amdt-1-U9.pdf',early,True,['amendment'])
    member('met','amdt-unread','2','BILLS-119-0-S001195-Amdt-2-U9.pdf',middle,True,['amendment'])
    member('met','letter','2','VE-Letter-AINS.pdf',late,False,['letter'])
    member('third','official','3','BILLS-1145033ih.pdf',early,True,['legislation'])
    member('third','ans','3','HR-5033-ANS.pdf',middle,False,['amendment'])
    member('third','slw','3','SLW_311_xml.pdf',late,False,[])
    member('listed','one','4','hearing_notice.pdf',early,False,['notice'])
    member('listed','two','4','HHRG-115-SM00-20180117-CPg.pdf',late,True,['committee-document'])
    member('only-unread','bill-only','6','BILLS-118000rh.pdf',early,True,['legislation'])
    member('only-unread','unread-only','6','Comparison-v2.pdf',late,False,['bill-comparison'])
    decisions=[dict(body_sha='1'*64,decision='committee',official_name='BILLS-118000rh.pdf',committee_name='BILL-TO-BILL.pdf',evidence='planted'),
               dict(body_sha='2'*64,decision='official',official_name='BILLS-119-0-S001195-Amdt-1-U9.pdf',committee_name='VE-Letter-AINS.pdf',evidence='planted'),
               dict(body_sha='3'*64,decision='undecided',official_name='BILLS-1145033ih.pdf',committee_name='HR-5033-ANS.pdf',evidence='planted'),
               dict(body_sha='4'*64,decision='undecided',official_name='HHRG-115-SM00-20180117-CPg.pdf',committee_name='notice.pdf | hearing_notice.pdf',evidence='planted'),
               dict(body_sha='5'*64,decision='official',official_name='gone.pdf',committee_name='gone_too.pdf',evidence='planted'),
               dict(body_sha='6'*64,decision='committee',official_name='BILLS-118000rh.pdf',committee_name='BILL-TO-BILL.pdf',evidence='planted')]
    inputs=[json_input(tmp_path,'members',members,component='Utf8',source_id='Utf8',body_sha='Utf8',filename='Utf8',
                       source_url='Utf8',format='Utf8',exact_bytes='Boolean',first_fetched='Utf8',is_real_file='Boolean',
                       archive_member='Boolean',body_stored='Boolean'),
            json_input(tmp_path,'formats',[dict(id='pdf',kind='preference',value='pdf',rank=1)],id='Utf8',kind='Utf8',value='Utf8',rank='Int32'),
            _name_readings(tmp_path,members,said),_name_decisions(tmp_path,decisions)]
    result=run_job(tmp_path,NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),inputs=inputs,steps=_saved_file_steps(),outputs=[],
        queries=[dict(name='lead',sql='SELECT component,filename FROM saved_files WHERE saved_rank=1 ORDER BY component'),
                 SAVED_NAME_DECISIONS_UNMET,SAVED_NAME_DECISIONS_UNUSED])
    assert {row['component']:row['filename'] for row in result['lead']}=={'renamed':'BILL-TO-BILL.pdf','met':'BILLS-119-0-S001195-Amdt-1-U9.pdf',
        'third':'SLW_311_xml.pdf','listed':'HHRG-115-SM00-20180117-CPg.pdf','only-unread':'Comparison-v2.pdf'}
    assert result['saved_name_decisions_unmet']==[dict(entries=2)]
    assert result['saved_name_decisions_unused']==[dict(entries=1)]


def test_recovery_only_document_reads_the_recovered_page_title_and_the_original_link_text(tmp_path):
    """068f2a40 hard-coded NULL; DM 7.5 gives a recovery-only row the title evidence of any other (titles.sql chooses)."""
    from congress_api.retention.provenance import list_of, struct
    strings = list_of('Utf8')
    recoveries = [dict(component=c, saved_rank=1, can_download=True, id=c, body_sha=b, original_url=f'https://x.test/{c}.pdf', bytes=10,
                       imported_at='2026-10-01T00:00:00Z') for c, b in [('read', 'a' * 64), ('label', 'b' * 64)]]
    annotation = dict(document_kind=[], document_family=[], committee_keys=[], chambers=[], congress=None, filename_date=None,
                      meeting_keys=[], measure_keys=[], bioguide_ids=[], package_id=None, facts=[])
    from viewer_publication.archive_model import registry_inputs
    inputs = registry_inputs(tmp_path / 'registries') + [json_input(tmp_path, 'saved_recoveries', recoveries, component='Utf8', saved_rank='Int64', id='Utf8', body_sha='Utf8',
                         original_url='Utf8', bytes='Int64', imported_at='Utf8', role='Utf8', page_shown='Utf8', can_download='Boolean')] + [
        json_input(tmp_path, 'document_identities', [dict(component=c, document_id='doc:' + c, has_real=False) for c in ('read', 'label')],
                   component='Utf8', document_id='Utf8', has_real='Boolean'),
        json_input(tmp_path, 'effective_filenames', [dict(input_id='recovery:' + c, filename=c + '.pdf') for c in ('read', 'label')],
                   input_id='Utf8', filename='Utf8'),
        json_input(tmp_path, 'source_files', [dict(source_id='s:' + c, body_sha=None, source_url=f'https://x.test/{c}.pdf', filename=c + '.pdf')
                   for c in ('read', 'label')], source_id='Utf8', body_sha='Utf8', source_url='Utf8', filename='Utf8'),
        json_input(tmp_path, 'source_annotations', [dict(annotation, source_id='s:read', listing_title='Original label'),
                   dict(annotation, source_id='s:label', listing_title='Hearing on Rural Lands',
                        congress=12, filename_date='2112-06-17')], source_id='Utf8', listing_title='Utf8',
                   document_kind=strings, document_family=strings, committee_keys=strings, chambers=strings, congress='Int32',
                   filename_date='Date32', meeting_keys=strings, measure_keys=strings, bioguide_ids=strings, package_id='Utf8',
                   facts=list_of(struct(field='Utf8', value='Utf8'))),
        json_input(tmp_path, 'evidence', [dict(body_sha=b, format='html', suffix='') for b in ('a' * 64, 'b' * 64)],
                   body_sha='Utf8', format='Utf8', suffix='Utf8'),
        json_input(tmp_path, 'pages', [dict(body_hex='a' * 64, status='completed', title='Recovered hearing record', heading=None),
                                       dict(body_hex='b' * 64, status='completed', title='Untitled', heading=None)],
                   body_hex='Utf8', status='Utf8', title='Utf8', heading='Utf8'),
        json_input(tmp_path, 'capture_rows', [dict(body_hex='a' * 64, media_type='text/html')], body_hex='Utf8', media_type='Utf8'),
        json_input(tmp_path, 'component_meeting_links', [dict(component='label', congress=118, meeting_date='2025-03-25')], component='Utf8', meeting_date='Date32', meeting_keys=strings, committee_keys=strings, chambers=strings, congress='Int16'),
        json_input(tmp_path, 'document_witness_keys', [], component='Utf8', witness_keys=strings, witness_name='Utf8'),
        json_input(tmp_path, 'package_mods_facts', [], package_id='Utf8', held_dates=strings, title='Utf8', committees=strings)]
    steps = [dict(name='body_evidence', sql='SELECT * FROM evidence'),
             dict(name='page_facts', sql="SELECT decode(body_hex,'hex') AS body_sha,status,title,heading,cast(NULL AS DATE) AS content_date,cast(NULL AS VARCHAR) AS xml_root,cast(NULL AS VARCHAR) AS text_head FROM pages"),
             dict(name='source_annotation_pages', sql=(ROOT / 'model/sql/source-annotations-pages.sql').read_text()),
             dict(name='captures', sql="SELECT decode(body_hex,'hex') AS sha256,media_type FROM capture_rows"),
             dict(name='recovery_rows', sql=document_sql('document-recovery-normalized', as_of=date(2026, 12, 31)))]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=steps, outputs=[],
        queries=[dict(name='fallback', sql="""SELECT congress,cast(document_date AS VARCHAR) AS day,
                 document_date_source FROM recovery_rows WHERE component='label'"""),
                 dict(name='titles', sql='SELECT doc_key,own_title,own_title_source,link_title,media_type FROM recovery_rows ORDER BY doc_key')])
    assert result['fallback'] == [dict(congress=118, day='2025-03-25', document_date_source='meeting')]
    assert result['titles'] == [dict(doc_key='doc:label', own_title=None, own_title_source=None, link_title='Hearing on Rural Lands',
                                     media_type='application/octet-stream'),
                                dict(doc_key='doc:read', own_title='Recovered hearing record', own_title_source='page_title',
                                     link_title='Original label', media_type='text/html')]


def test_crpt_package_ids_derive_chambers_without_package_mods_facts(tmp_path):
    """Committee reports (CRPT-*) infer house/senate/joint chambers from package_id when
    package_mods_facts only holds CHRG- hearing rows, across both document-normalized and recovery."""
    from congress_api.retention.provenance import list_of, struct
    from viewer_publication.archive_model import registry_inputs

    strings = list_of('Utf8')
    cases = [('h', 'CRPT-119hrpt797', ['house']), ('s', 'CRPT-106srpt231', ['senate']),
             ('e', 'CRPT-118erpt4', ['senate']), ('j', 'CRPT-118jrpt1', ['joint'])]
    recoveries = [dict(component=c, saved_rank=1, can_download=True, id=c, body_sha=f'{i}' * 64,
                       original_url=f'https://www.govinfo.gov/content/pkg/{pkg}/pdf/{pkg}.pdf', bytes=10,
                       imported_at='2026-10-01T00:00:00Z') for i, (c, pkg, _) in enumerate(cases, start=1)]
    annotation = dict(document_kind=[], document_family=[], committee_keys=[], chambers=[], congress=None, filename_date=None,
                      meeting_keys=[], measure_keys=[], bioguide_ids=[], facts=[])
    inputs = registry_inputs(tmp_path / 'registries') + [
        json_input(tmp_path, 'saved_recoveries', recoveries, component='Utf8', saved_rank='Int64', id='Utf8', body_sha='Utf8',
                   original_url='Utf8', bytes='Int64', imported_at='Utf8', role='Utf8', page_shown='Utf8', can_download='Boolean'),
        json_input(tmp_path, 'document_identities', [dict(component=c, document_id='doc:' + c, has_real=False) for c, _, _ in cases],
                   component='Utf8', document_id='Utf8', has_real='Boolean'),
        json_input(tmp_path, 'effective_filenames', [dict(input_id='recovery:' + c, filename=pkg + '.pdf') for c, pkg, _ in cases],
                   input_id='Utf8', filename='Utf8'),
        json_input(tmp_path, 'source_files', [dict(source_id='s:' + c, body_sha=None,
                   source_url=f'https://www.govinfo.gov/content/pkg/{pkg}/pdf/{pkg}.pdf', filename=pkg + '.pdf')
                   for c, pkg, _ in cases], source_id='Utf8', body_sha='Utf8', source_url='Utf8', filename='Utf8'),
        json_input(tmp_path, 'source_annotations', [dict(annotation, source_id='s:' + c, listing_title=pkg, package_id=pkg)
                   for c, pkg, _ in cases], source_id='Utf8', listing_title='Utf8',
                   document_kind=strings, document_family=strings, committee_keys=strings, chambers=strings, congress='Int32',
                   filename_date='Date32', meeting_keys=strings, measure_keys=strings, bioguide_ids=strings, package_id='Utf8',
                   facts=list_of(struct(field='Utf8', value='Utf8'))),
        json_input(tmp_path, 'evidence', [dict(body_sha=f'{i}' * 64, format='pdf', suffix='.pdf') for i in range(1, len(cases) + 1)],
                   body_sha='Utf8', format='Utf8', suffix='Utf8'),
        json_input(tmp_path, 'pages', [], body_hex='Utf8', status='Utf8', title='Utf8', heading='Utf8'),
        json_input(tmp_path, 'capture_rows', [], body_hex='Utf8', media_type='Utf8'),
        json_input(tmp_path, 'component_meeting_links', [], component='Utf8', meeting_date='Date32', meeting_keys=strings, committee_keys=strings, chambers=strings, congress='Int16'),
        json_input(tmp_path, 'document_witness_keys', [], component='Utf8', witness_keys=strings, witness_name='Utf8'),
        json_input(tmp_path, 'package_mods_facts', [], package_id='Utf8', held_dates=strings, title='Utf8', committees=strings),
    ]
    steps = [
        dict(name='body_evidence', sql='SELECT * FROM evidence'),
        dict(name='page_facts', sql="SELECT decode(body_hex,'hex') AS body_sha,status,title,heading,cast(NULL AS DATE) AS content_date,cast(NULL AS VARCHAR) AS xml_root,cast(NULL AS VARCHAR) AS text_head FROM pages"),
        dict(name='source_annotation_pages', sql=(ROOT / 'model/sql/source-annotations-pages.sql').read_text()),
        dict(name='captures', sql="SELECT decode(body_hex,'hex') AS sha256,media_type FROM capture_rows"),
        dict(name='recovery_rows', sql=document_sql('document-recovery-normalized', as_of=date(2026, 12, 31))),
    ]
    result = run_job(
        tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=steps, outputs=[],
        queries=[dict(name='r', sql='SELECT doc_key,chambers,congress FROM recovery_rows ORDER BY doc_key')],
    )
    got = {row['doc_key']: (row['chambers'], row['congress']) for row in result['r']}
    assert got == {'doc:h': (['house'], 119), 'doc:s': (['senate'], 106), 'doc:e': (['senate'], 118), 'doc:j': (['joint'], 118)}
    # Verify document-normalized.sql carries the exact same CRPT-* chamber pattern.
    doc_norm_sql = (ROOT / 'model/sql/document-normalized.sql').read_text()
    for pat in ('CRPT-[0-9]{1,3}hrpt', 'CRPT-[0-9]{1,3}(?:srpt|erpt)', 'CRPT-[0-9]{1,3}jrpt'):
        assert pat in doc_norm_sql


def test_a_blank_filename_needs_a_recorded_reason(tmp_path):
    """green-g/red-g: the reason reads every capture of the saved body and the published address."""
    from viewer_publication.archive_model import BLANK_FILENAMES_SQL
    fs = 'https://www.epw.senate.gov/public/?a=Files.Serve&File_id=1'
    docs = [dict(doc_key='files-serve', body_hex='a', source_url=fs, filename=''),
            dict(doc_key='final-url-named', body_hex='b', source_url=fs, filename=''),
            dict(doc_key='context-only', body_hex='c', source_url=None, filename=''),
            dict(doc_key='no-address', body_hex='d', source_url=None, filename=''),
            dict(doc_key='host', body_hex='e', source_url='https://docs.house.gov/', filename=''),
            dict(doc_key='plain-path', body_hex='f', source_url='https://x.test/a/b', filename=''),
            dict(doc_key='named', body_hex='g', source_url='https://x.test/a.pdf', filename='a.pdf')]
    captures = [dict(body_sha='a', url=fs, context_url=fs, filename=''),
                dict(body_sha='b', url=fs, context_url=fs, filename=''),
                dict(body_sha='b', url='https://www.epw.senate.gov/public/_cache/files/x/euler-testimony.pdf', context_url=fs, filename='euler-testimony.pdf'),
                dict(body_sha='c', url=None, context_url='https://www.govinfo.gov/content/pkg/P/pdf/P.pdf', filename='')]
    inputs = [json_input(tmp_path, 'ordered', docs, doc_key='Utf8', body_hex='Utf8', source_url='Utf8', filename='Utf8'),
              json_input(tmp_path, 'capture_sources', captures, body_sha='Utf8', url='Utf8', context_url='Utf8', filename='Utf8')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=[], outputs=[],
        queries=[dict(name='r', sql=f'SELECT doc_key,reason FROM ({BLANK_FILENAMES_SQL}) r ORDER BY doc_key')])
    assert {row['doc_key']: row['reason'] for row in result['r']} == {
        'files-serve': 'query_names_no_file', 'final-url-named': None, 'context-only': None,
        'no-address': 'no_address', 'host': 'host_only', 'plain-path': None}


def test_the_generic_title_check_is_its_own_rule(tmp_path):
    """Independent of the page-signals link_word list: only format, size and download words, and a title
    with no letter in any script (review finding 7: that class came only from the rule's own pattern)."""
    from viewer_publication.archive_model import GENERIC_TITLE_SQL
    titles = ['PDF (48.1 MB)', 'Download XML (6KB)', 'ZIP', 'click here', 'Overview of the Hearing',
              'Testimony of Jane Doe (PDF, 2 MB)', '2024', '$1.5', '中文', None]
    inputs = [json_input(tmp_path, 'ordered', [dict(i=i, title=t) for i, t in enumerate(titles)], i='Int64', title='Utf8')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=[], outputs=[],
        queries=[dict(name='g', sql=f'SELECT i,coalesce({GENERIC_TITLE_SQL},false) AS generic FROM ordered o ORDER BY i')])
    assert [row['generic'] for row in result['g']] == [True, True, True, True, False, False, True, True, False, False]


def test_a_letterless_title_refuses_with_the_rules_pattern_removed(tmp_path):
    """Review finding 7 (2026-11-10): the gate's letterless class came only from the rule's own pattern
    (title-rules link_word_no_name). Planted: that entry removed from the registry; the gate still
    refuses every letterless title, of any length, and still keeps letters of any script."""
    import json, shutil
    from viewer_publication.archive_model import GENERIC_TITLES_SQL, registry_inputs
    root = tmp_path / 'root'
    shutil.copytree(ROOT / 'model/registries', root / 'model/registries')
    signals = root / 'model/registries/title-rules.json'
    kept = [r for r in json.loads(signals.read_text()) if r['id'] != 'link_word_no_name']
    assert len(kept) == len(json.loads(signals.read_text())) - 1
    signals.write_text(json.dumps(kept))
    letterless = ['12', '_3', '.', '16-4', '$1.5', '19-26-03-26-19', '2024 - ' + '0' * 70]
    titles = letterless + ['中文', 'H.R. 1', 'Overview of the Hearing', None]
    inputs = registry_inputs(tmp_path / 'registries', root=root) + [json_input(tmp_path, 'ordered', [dict(doc_key=str(i), title=t)
        for i, t in enumerate(titles)], doc_key='Utf8', title='Utf8')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=[], outputs=[],
        queries=[dict(name='g', sql=f'SELECT title FROM ({GENERIC_TITLES_SQL}) g ORDER BY title')])
    assert sorted(row['title'] for row in result['g']) == sorted(letterless)


def test_a_title_generic_by_either_rule_refuses(tmp_path):
    """red-g2: the gate counts a registry link word OR the independent vocabulary rule."""
    from viewer_publication.archive_model import GENERIC_TITLES_SQL, registry_inputs
    titles = ['Untitled', 'Read more', 'Document', 'Attachment', 'Email', 'Text', 'PDF (48.1 MB)', 'Download XML (6KB)',
              'Printable PDF of this Document', 'Download Report', 'Exhibit A', 'Appendix D', 'Version 2', 'File 7', None]
    inputs = registry_inputs(tmp_path / 'registries') + [json_input(tmp_path, 'ordered', [dict(doc_key=str(i), title=t)
        for i, t in enumerate(titles)], doc_key='Utf8', title='Utf8')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=[], outputs=[],
        queries=[dict(name='g', sql=f'SELECT title FROM ({GENERIC_TITLES_SQL}) g ORDER BY title')])
    assert sorted(row['title'] for row in result['g']) == sorted(titles[:10])


def test_a_title_with_no_name_in_it_refuses(tmp_path):
    """ct-ccsi: a title with no letter, or a numbering word and a number, is a link word for the gate
    as for the rule; a number after a name, and letters of any script, are a title."""
    from viewer_publication.archive_model import GENERIC_TITLES_SQL, registry_inputs
    titles = ['12', '_3', '.', '16-4', '$1.5', '19-26-03-26-19', 'no. 3', 'No 8', 'Number 12', 'nos. 3-5',
              'Amendment No. 3', 'Exhibit 3', 'Version 2', 'No', 'H.R. 1', '中文', 'Number of Farms in 2022', None]
    inputs = registry_inputs(tmp_path / 'registries') + [json_input(tmp_path, 'ordered', [dict(doc_key=str(i), title=t)
        for i, t in enumerate(titles)], doc_key='Utf8', title='Utf8')]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=[], outputs=[],
        queries=[dict(name='g', sql=f'SELECT title FROM ({GENERIC_TITLES_SQL}) g ORDER BY title')])
    assert sorted(row['title'] for row in result['g']) == sorted(titles[:10])


def test_a_bill_number_placeholder_is_a_link_word(tmp_path):
    """Review finding 9 & ct-jcnd item 7: bill/resolution placeholders ('H.R. ___', 'H.R.___,', 'H.Res.___',
    'S ___.pdf'), 'Download ...' link labels ('Download General', 'Download Bio', 'Download QFR Responses'),
    and bare filenames ('BILLS-116hr5430rfs.pdf') pass over to the next real link text and are refused as
    published titles when <= 64 chars, while real numbered bills, multi-word titles, and 'Downloads ...' stay."""
    from viewer_publication.archive_model import GENERIC_TITLES_SQL, registry_inputs
    links = [
        ('placeholder', 'H.R. ___'),
        ('placeholder-comma', 'H.R.___,'),
        ('hres-placeholder', 'H.Res.___'),
        ('senate-pdf-placeholder', 'S ___.pdf'),
        ('placeholder-then-name', 'H.R.___'),
        ('placeholder-then-name', 'Discussion Draft of the Farm Act'),
        ('senate', 'S. ____'),
        ('download-label', 'Download General'),
        ('download-bio-then-name', 'Download Bio'),
        ('download-bio-then-name', 'Biography of Hon. Jane Doe'),
        ('download-qfr', 'Download Responses to Questions for the Record'),
        ('filename-then-bill', 'BILLS-116hr5430rfs.pdf'),
        ('filename-then-bill', 'H.R. 5430'),
        ('downloads-heading', 'Downloads and Hearing Records'),
        ('numbered', 'H.R. 5430'),
        ('named', 'S. ___, Traumatic Brain Injury Program Reauthorization Act of 2018.pdf'),
    ]
    rows = [dict(source_id=source, text=text, doc_type=None, first_good_at=f'2026-10-{i + 1:02d}T12:00:00Z', context='c', page_body='p',
                 link_index=i, split_position=0) for i, (source, text) in enumerate(links)]
    sources = sorted({source for source, _ in links})
    inputs = [i for i in registry_inputs(tmp_path / 'registries') if i['name'] in ('title_rules', 'publisher_kinds')] + [
        json_input(tmp_path, 'links', rows, source_id='Utf8', text='Utf8', doc_type='Utf8', first_good_at='Utf8', context='Utf8',
                   page_body='Utf8', link_index='Int64', split_position='Int64'),
        json_input(tmp_path, 'source_files', [dict(source_id=s) for s in sources], source_id='Utf8'),
        json_input(tmp_path, 'ordered', [dict(doc_key=str(i), title=text) for i, (_, text) in enumerate(links)], doc_key='Utf8', title='Utf8')]
    steps = [dict(name='publisher_links', sql="SELECT * EXCLUDE(first_good_at),cast(first_good_at AS TIMESTAMP WITH TIME ZONE) AS first_good_at FROM links")]
    result = run_job(tmp_path / 'job', NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=steps, outputs=[],
        queries=[dict(name='listing', sql='SELECT source_id,listing_title FROM ('+(ROOT / 'model/sql/source-annotations-publisher.sql').read_text()+') a ORDER BY 1'),
                 dict(name='generic', sql=f'SELECT DISTINCT title FROM ({GENERIC_TITLES_SQL}) g ORDER BY title')])
    assert {row['source_id']: row['listing_title'] for row in result['listing']} == {
        'download-bio-then-name': 'Biography of Hon. Jane Doe',
        'download-label': None,
        'download-qfr': None,
        'downloads-heading': 'Downloads and Hearing Records',
        'filename-then-bill': 'H.R. 5430',
        'hres-placeholder': None,
        'named': links[-1][1],
        'numbered': 'H.R. 5430',
        'placeholder': None,
        'placeholder-comma': None,
        'placeholder-then-name': 'Discussion Draft of the Farm Act',
        'senate': None,
        'senate-pdf-placeholder': None,
    }
    assert [row['title'] for row in result['generic']] == sorted([
        'BILLS-116hr5430rfs.pdf',
        'Download Bio',
        'Download General',
        'Download Responses to Questions for the Record',
        'H.R. ___',
        'H.R.___',
        'H.R.___,',
        'H.Res.___',
        'S ___.pdf',
        'S. ____',
    ])


def test_the_generic_title_gate_checks_the_titles_the_link_word_rule_keeps(tmp_path):
    """A page title longer than the rule's bound is a title, for the rule and the gate alike.

    Raw (body e5abc9c8…, aging.senate.gov): the Aging Committee's 2022-07-28 hearing is named
    'Click Here: Accessible Federal Technology for People with Disabilities, Older Americans,
    and Veterans'; its <title> is the 71-character truncation below. The rule reads link words
    in titles of at most 64 characters, the gate read 96 (bbf7dbd5), so the release refused a
    title the rule had kept.
    """
    from viewer_publication.archive_model import GENERIC_TITLES_SQL, registry_inputs
    aging = 'Click Here: Accessible Federal Technolog... | Senate Committee On Aging'
    pages = [dict(body_hex=f'{i:064x}', status='completed', title=t, heading=None)
             for i, t in enumerate([aging, 'Click here', 'Download testimony'])]
    inputs = registry_inputs(tmp_path / 'registries') + [json_input(tmp_path, 'pages', pages,
        body_hex='Utf8', status='Utf8', title='Utf8', heading='Utf8')]
    steps = [dict(name='page_facts', sql="SELECT decode(body_hex,'hex') AS body_sha,status,title,heading,cast(NULL AS DATE) AS content_date,cast(NULL AS VARCHAR) AS xml_root,cast(NULL AS VARCHAR) AS text_head FROM pages"),
             dict(name='source_annotation_pages', sql=(ROOT / 'model/sql/source-annotations-pages.sql').read_text()),
             dict(name='ordered', sql="SELECT encode(body_sha,'hex') AS doc_key,title FROM source_annotation_pages")]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']), inputs=inputs, steps=steps, outputs=[],
        queries=[dict(name='kept', sql='SELECT title FROM ordered WHERE title IS NOT NULL'),
                 dict(name='generic', sql=f'SELECT title FROM ({GENERIC_TITLES_SQL}) g')])
    assert [row['title'] for row in result['kept']] == [aging]
    assert result['generic'] == []


def test_senate_html_urls_ending_in_bare_uuid_retain_slug_filename_kind_and_family(tmp_path):
    """ct-esuu: Senate HTML pages whose final path segment is a bare UUID preceded by a descriptive
    slug retain their slug-derived filename, document_kind, document_family, and facts both when an
    earlier trailing-slash slug capture exists on the component and when fetched only at /<slug>/<uuid>,
    without turning generic container paths like /services/files/<uuid> into slug filenames."""
    import gzip
    import hashlib
    import json
    import pyarrow.parquet as pq
    from archive_job_fixture import rebuild_model_spec
    from congress_api.lake import readings
    from congress_api.retention.provenance import file_pin
    from viewer_publication.archive_model import build_release

    raw = tmp_path / 'raw'
    raw.mkdir()
    sniff_ver = readings.current_version('sniff')

    def write_body(title, extra=b''):
        html = (
            b'<html><head><title>' + title.encode() + b'</title></head><body><main><p>'
            + (title.encode() + b' substantive committee meeting record. ') * 40
            + b'</p></main>' + extra + b'</body></html>'
        )
        digest = hashlib.sha256(html).hexdigest()
        stored = gzip.compress(html, mtime=0)
        dest = raw / 'bodies/sha256' / digest[:2] / f'{digest}.gz'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(stored)
        return digest, len(html), len(stored), hashlib.md5(stored).hexdigest()

    b1_old = write_body('Business Meeting: Pending Nominations')
    b1_new = write_body('Business Meeting: Pending Nominations', b'<!-- recapture 2026-11-12 -->')
    b2_only = write_body('Nomination Business Meeting')
    b3_container = write_body('Uploaded Committee Handout')

    u1_canon = 'https://www.energy.senate.gov/hearings/2021/11/business-meeting-pending-nominations/60bdf4d2-9524-4699-9553-caf33a0da8be'
    u1_slash = 'https://www.energy.senate.gov/hearings/hearings-2021-11-business-meeting-pending-nominations-60bdf4d2-9524-4699-9553-caf33a0da8be/'
    u2_canon = 'https://www.energy.senate.gov/hearings/2021/5/nomination-business-meeting/5c20db43-6834-46b2-b92f-40c4c719a379'
    u3_files = 'https://www.energy.senate.gov/hearings/deadbeef-1234-4567-89ab-cdef01234567'

    def fetch_row(req_url, final_url, retrieved_at, body_tuple):
        digest, raw_len, stored_len, md5_hex = body_tuple
        return dict(
            writer=dict(job='fixture', commit='a' * 40),
            run_id='fixture',
            mode='fetch',
            family='documents',
            outcome='stored',
            requested_url=req_url,
            url=final_url,
            http_status=200,
            complete=True,
            retrieved_at=retrieved_at,
            captures=[dict(
                sha256=digest,
                bytes=raw_len,
                media_type='text/html',
                fidelity='exact-bytes',
                sniffed_format='html',
                sniff_version=sniff_ver,
                stored_suffix='.gz',
                stored_bytes=stored_len,
                stored_md5=md5_hex,
            )],
        )

    receipt_rows = [
        fetch_row(u1_slash, u1_slash, '2026-10-05T12:00:00Z', b1_old),
        fetch_row(u1_canon, u1_slash, '2026-11-11T12:00:00Z', b1_new),
        fetch_row(u2_canon, u2_canon, '2026-11-11T12:05:00Z', b2_only),
        fetch_row(u3_files, u3_files, '2026-11-11T12:10:00Z', b3_container),
    ]
    receipt = raw / 'receipts/documents/2026-11-11/slice.jsonl.gz'
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_bytes(gzip.compress((''.join(json.dumps(r) + '\n' for r in receipt_rows)).encode(), mtime=0))
    pin = tmp_path / 'receipt-pin.json'
    pin.write_text(json.dumps(dict(path=str(receipt), **file_pin(receipt), producer='fixture creation')))

    spec = rebuild_model_spec(
        tmp_path,
        raw=raw,
        receipts=[('receipts/documents/2026-11-11/slice.jsonl.gz', pin)],
    )
    release = tmp_path / 'release'
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        build_release(
            captures=spec['captures']['path'],
            readings=spec['readings']['path'],
            filename_readings=spec['filename_readings']['path'],
            parser_versions=spec['parser_versions'],
            catalog_version=spec['catalog_version'],
            engine=engine,
            output=release,
            scratch=tmp_path / 'model',
        )

    list_rows = pq.read_table(release / 'list.parquet').to_pylist()
    detail_rows = pq.read_table(release / 'detail.parquet').to_pylist()
    by_title = {
        l_row['title']: (l_row, d_row)
        for l_row, d_row in zip(list_rows, detail_rows)
    }
    expected_facts = [
        {'field': 'document_family', 'value': 'business-meeting'},
        {'field': 'document_kind', 'value': 'business-meeting'},
    ]

    l1, d1 = by_title['Business Meeting: Pending Nominations']
    assert l1['filename'] == 'hearings-2021-11-business-meeting-pending-nominations-60bdf4d2-9524-4699-9553-caf33a0da8be'
    assert l1['document_kind'] == ['business-meeting']
    assert l1['document_family'] == ['business-meeting']
    assert d1['facts'] == expected_facts

    l2, d2 = by_title['Nomination Business Meeting']
    assert l2['filename'] == 'nomination-business-meeting-5c20db43-6834-46b2-b92f-40c4c719a379'
    assert l2['document_kind'] == ['business-meeting']
    assert l2['document_family'] == ['business-meeting']
    assert d2['facts'] == expected_facts

    l3, d3 = by_title['Uploaded Committee Handout']
    assert l3['filename'] == 'deadbeef-1234-4567-89ab-cdef01234567'
    assert l3['document_kind'] == []
    assert l3['document_family'] == []
    assert d3['facts'] == []


def test_bare_uuid_html_ignores_unrelated_secondary_trailing_slash_url(tmp_path):
    """P2-5a (ct-esuu): mode_rank=1 trailing_seg must contain uuid_name so an unrelated secondary
    trailing-slash address on the component cannot replace the <slug>-<uuid> filename."""
    import json
    uuid_str = '5c20db43-6834-46b2-b92f-40c4c719a379'
    inputs = [
        json_input(tmp_path, 'html_uuid_candidates', [
            dict(doc_key='d1', component=1, filename=uuid_str,
                 source_url=f'https://www.energy.senate.gov/hearings/2021/5/nomination-business-meeting/{uuid_str}'),
            dict(doc_key='d2', component=2, filename=uuid_str,
                 source_url=f'https://www.energy.senate.gov/hearings/2021/5/nomination-business-meeting/{uuid_str}'),
        ], doc_key='Utf8', component='Int64', filename='Utf8', source_url='Utf8'),
        json_input(tmp_path, 'saved_files', [], component='Int64', source_id='Utf8', format='Utf8', filename='Utf8', saved_rank='Int64'),
        json_input(tmp_path, 'source_annotations', [], source_id='Utf8', document_kind=list_of('Utf8'), document_family=list_of('Utf8'),
                   facts=list_of(struct(field='Utf8', value='Utf8'))),
        json_input(tmp_path, 'document_addresses', [
            # Unrelated trailing-slash address without the UUID: must be ignored!
            dict(component=1, url='https://www.energy.senate.gov/subcommittee-on-water/'),
            # Redirected trailing-slash slug address containing the UUID: wins mode_rank=1!
            dict(component=2, url=f'https://www.energy.senate.gov/hearings/hearings-2021-5-nomination-business-meeting-{uuid_str}/'),
        ], component='Int64', url='Utf8'),
        json_input(tmp_path, 'display_facts',
                   json.loads((ROOT / 'model/registries/display-facts.json').read_text()),
                   id='Utf8', field='Utf8', label='Utf8'),
    ]
    res = run_job(
        tmp_path / 'job', NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),
        inputs=inputs, steps=[], outputs=[],
        queries=[dict(name='fills', sql='SELECT doc_key,filename FROM (' + (ROOT / 'model/sql/html-uuid-slug-fills.sql').read_text() + ') ORDER BY doc_key')],
    )['fills']
    assert res == [
        dict(doc_key='d1', filename=f'nomination-business-meeting-{uuid_str}'),
        dict(doc_key='d2', filename=f'hearings-2021-5-nomination-business-meeting-{uuid_str}'),
    ]



def test_reused_govinfo_package_keeps_its_hearing_facts(tmp_path):
    from viewer_publication.archive_model import _sql_steps

    package = 'CHRG-111hhrg66029'
    cover = 'cba664aa19e3a4cf26033a6a3e6b66be11c825493f845f258ca848e466307357'
    observations = [
        (package, 'Hearing', '2010-09-15', 'hshm00'),
        (package, '[ERRATA]: another hearing', '2017-05-23', 'hswm00'),
        ('CHRG-solo', '[ERRATA] standalone', '2017-05-23', 'hswm00'),
        ('CHRG-related', 'Hearing', '2010-09-15', 'hshm00'),
        ('CHRG-related', '[ERRATA] same sitting', '2010-09-15', 'hswm00'),
        ('CHRG-related', '[ERRATA] same committee', '2017-05-23', 'hshm00'),
        ('CHRG-related', '[ERRATA] incomplete', '2017-05-23', None),
    ]
    strings = list_of('Utf8')
    facts, readings = [], []
    for index, (pid, title, day, committee) in enumerate(observations, 1):
        digest = f'{index:064x}'
        facts.append(dict(record_sha_hex=digest, source='mods', status='completed', title=title,
                          package_id=pid, held_dates=[day], committees=[committee] if committee else [],
                          committee_members=[]))
        fields = [dict(field='package_id', value=pid)]
        if index in (2, 3):
            fields.append(dict(field='preferred_citation', value='Serial No. 111-FC02'))
        readings.append(dict(digest=digest, fields=fields))
    inputs = [
        json_input(tmp_path, 'selected_appearance_records', facts, record_sha_hex='Utf8',
                   source='Utf8', status='Utf8', title='Utf8', package_id='Utf8',
                   held_dates=strings, committees=strings, committee_members=strings),
        json_input(tmp_path, 'citations', readings, digest='Utf8',
                   fields=list_of(struct(field='Utf8', value='Utf8'))),
        json_input(tmp_path, 'base_normalized', [
            dict(doc_key=key, component=key, body_hex=body, package_id=pid, filename=pid+'.pdf')
            for key, body, pid in [('hearing', cover, package), ('other-body', 'a'*64, package),
                                   ('standalone', 'b'*64, 'CHRG-solo')]],
            doc_key='Utf8', component='Utf8', body_hex='Utf8', package_id='Utf8', filename='Utf8'),
        json_input(tmp_path, 'landing_page_print_numbers', [], component='Utf8', print_number='Utf8'),
    ]
    steps = [
        dict(name='selected_readings', sql="""SELECT arrow_cast(decode(digest,'hex'),'FixedSizeBinary(32)')
             AS body_sha,fields,cast(NULL AS VARCHAR) AS title,'gpo_mods' AS parser,'completed' AS status FROM citations""", materialize=True),
        dict(name='page_facts', sql="""SELECT body_sha,status,make_array(cast(1 AS BIGINT)) AS named_meetings
             FROM selected_readings WHERE false""", materialize=True),
        *_sql_steps(['unrelated-mods-errata', 'package-mods-facts', 'gpo-mods-fields',
                     'gpo-mods-packages', 'gpo-mods-granules', 'document-print-numbers']),
    ]
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),
                     inputs=inputs, steps=steps, outputs=[], queries=[
                         dict(name='excluded', sql='SELECT record_sha_hex FROM unrelated_mods_errata'),
                         dict(name='facts', sql=f"""SELECT held_dates,committees FROM package_mods_facts
                              WHERE package_id='{package}'"""),
                         dict(name='prints', sql='SELECT * FROM document_print_numbers ORDER BY doc_key')])
    assert result['excluded'] == [dict(record_sha_hex=f'{2:064x}')]
    assert result['facts'] == [dict(held_dates=['2010-09-15'], committees=['hshm00'])]
    assert result['prints'] == [dict(doc_key='hearing', print_number='Serial No. 111-79'),
                                dict(doc_key='standalone', print_number='Serial No. 111-FC02')]


def test_original_document_uses_valid_meeting_when_content_and_recovery_disagree(tmp_path):
    # Isolate the real normalization join from the filename and recovery producers.
    # The saved document has a corrupt content date. The linked copy has a corrupt Congress.
    relations = {
        'document_identities': "'doc' AS document_id",
        'saved_files': """1 AS saved_rank, 's' AS source_id, 'doc.pdf' AS filename, true AS can_download,
                          'pdf' AS format, 'sha' AS body_sha, 'url' AS source_url, 'application/pdf' AS media_type""",
        'body_evidence': "'sha' AS body_sha, 'pdf' AS suffix, 1 AS original_size",
        'document_bodies': "make_array('sha') AS link_bodies",
        'source_annotations': """'s' AS source_id, 'title' AS reading_title, 'page' AS reading_source,
            'title' AS listing_title, make_array('kind') AS document_kind, make_array('family') AS document_family,
            make_array('fact') AS facts, DATE '2112-06-17' AS content_date""",
        'document_metadata': """make_array('key') AS committee_keys, make_array('chamber') AS chambers,
            make_array('meeting') AS meeting_keys, make_array('measure') AS measure_keys,
            make_array('id') AS bioguide_ids, DATE '2025-04-01' AS first_fetched, DATE '2025-04-01' AS in_archive_since""",
        'document_versions': "make_array('v') AS version_keys",
        'document_witness_keys': "make_array('w') AS witness_keys",
        'document_alternates': 'NULL AS alternates',
        'document_packages': "false AS bill_package_conflict, cast(NULL AS VARCHAR) AS package_id",
        'document_bill_decisions': 'false AS package_withheld',
        'committee_codes': "'code' AS code, 'key' AS system_code, 'chamber' AS chamber",
        'package_mods_facts': """'pkg' AS package_id, make_array('code') AS committees,
                                 make_array('2024-12-31') AS held_dates, 'title' AS title""",
        'document_filename_facts': "cast(NULL AS INT) AS congress, cast(NULL AS DATE) AS filename_date",
        'recovered_copy_fills': """'HHRG-12-AP07.pdf' AS filename, 12 AS congress, DATE '0001-01-01' AS filename_date,
             'pkg' AS package_id, make_array('kind') AS document_kind, make_array('family') AS document_family,
             make_array('fact') AS facts""",
        'component_meeting_links': """118 AS congress, DATE '2025-03-25' AS meeting_date,
            make_array('key') AS committee_keys, make_array('chamber') AS chambers, make_array('meeting') AS meeting_keys""",
    }
    steps = [dict(name=name, sql=f"SELECT 'd' AS component, {cols}") for name, cols in relations.items()]
    steps.append(dict(name='normalized', sql=document_sql('document-normalized', as_of=date(2026, 12, 31))))
    result = run_job(tmp_path, NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']),
        inputs=[], steps=steps, outputs=[], queries=[dict(name='fallback', sql="""
        SELECT congress, cast(document_date AS VARCHAR) AS day, document_date_source FROM normalized""")])
    assert result['fallback'] == [dict(congress=118, day='2025-03-25', document_date_source='meeting')]
