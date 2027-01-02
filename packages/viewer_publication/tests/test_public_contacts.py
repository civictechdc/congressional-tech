"""Exhaustive Unicode, fuzz parity, and micro-benchmark tests for public_contacts prefilters."""
from __future__ import annotations

import json
import os
from pathlib import Path
import random
import time

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from congress_api.retention.provenance import run_job
from docspec_client.client import NativeDatasets
from viewer_publication import body_text_publish as btp
from viewer_publication import public_contacts as pc


def _legacy_public_text_sql(value: str, *, video: bool = False) -> str:
    """Exact pre-optimization unguarded regex chain (using [^\\S\\n]) for parity oracle checks."""
    space = r"(?:[^\S\n]*(\n\s*)|[^\S\n]+)"
    unit = r"[^\S\n]*(\n\s*)?#?[\w-]+"

    def street_name(initial: str) -> str:
        word = rf"\d*{initial}[\p{{L}}0-9.'-]*{space}"
        return r"\b[0-9]{1,6}" + space + word + rf"(?:{word})?" * 4

    home = (
        r"(?i)(\b(?:(?:home|residential|residence|personal|my)\s+(?:street\s+)?address\s*[:=-]?"
        r"|(?:home|residence|residential)\s*:)\s*|\[email redacted\][\s.,|;-]+(?:address:?\s*)?)"
        rf"{street_name(r'\p{L}')}(?:{pc.STREET}|court)\b\.?"
        rf"(?:[ ,]+(?:apt\.?|apartment|unit|#){unit})?"
    )
    unlabelled = (
        rf"(?i){street_name(r'(?-i:\p{Lu})')}(?:(?:(?:{pc.STREET})\b\.?[ ,]+unit"
        rf"|(?:{pc.STREET}|court)\b\.?[ ,]+(?:apt\.?|apartment)){unit}"
        rf"|(?:{pc.STREET}|court)\b\.?{pc.CITY}([\s.,|;-]+\[email redacted\]))"
    )
    value = pc._mask(value, pc.MAIL, r'\1[email redacted]\2')
    if video:
        value = pc._mask(value, pc.PERSONAL + pc.PHONE, r'\1[phone redacted]')
        value = pc._mask(value, pc.VIDEO_LABEL + pc._video_phone(labelled=True), r'\1[phone redacted]')
        return pc._mask(value, r'(^|[^\w+])' + pc._video_phone(labelled=False), r'\1[phone redacted]')
    value = pc._mask(value, home, r'\1[address redacted]\2\3\4\5\6\7\8')
    value = pc._mask(value, unlabelled, r'[address redacted]\1\2\3\4\5\6\7\8\9')
    value = pc._mask(value, pc.PERSONAL + pc.PHONE, r'\1[phone redacted]')
    return pc._mask(value, pc.HOME_PHONE + pc.PHONE, r'\1[phone redacted]')


def test_hspace_matches_exact_same_unicode_scalars_as_negated_whitespace(tmp_path: Path) -> None:
    """Exhaustively prove HSPACE == [^\\S\\n] across all 1,112,064 valid Unicode scalar values."""
    chars = [chr(cp) for cp in range(0x110000) if not (0xD800 <= cp <= 0xDFFF)]
    table_path = tmp_path / 'unicode.parquet'
    pq.write_table(
        pa.table({'cp': pa.array([ord(c) for c in chars], pa.int32()), 'ch': chars}),
        table_path,
    )
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        res = run_job(
            tmp_path / 'hspace-job',
            engine,
            inputs=[dict(name='u', kind='parquet', path=str(table_path))],
            steps=[],
            outputs=[],
            queries=[
                dict(
                    name='diffs',
                    sql=(
                        "SELECT cp FROM u "
                        f"WHERE regexp_like(ch, '(?i)[^\\S\\n]') IS DISTINCT FROM regexp_like(ch, '(?i){pc.HSPACE}')"
                    ),
                ),
                dict(
                    name='counts',
                    sql=(
                        "SELECT count(*) FILTER (WHERE regexp_like(ch, '(?i)[^\\S\\n]')) AS legacy, "
                        f"count(*) FILTER (WHERE regexp_like(ch, '(?i){pc.HSPACE}')) AS fast FROM u"
                    ),
                ),
            ],
        )
    assert res['diffs'] == []
    assert res['counts'] == [{'legacy': 24, 'fast': 24}]


def _fuzz_corpus() -> list[str | None]:
    from contact_examples import DOMAINS, MAIL_CASES, OFFICIAL

    hand_crafted: list[str | None] = [
        None,
        '',
        'Plain congressional hearing text with no contacts.',
        OFFICIAL,
        *(before for before, _ in MAIL_CASES),
        *(f'Contact user+1@{d.upper()} now.' for d in DOMAINS),
        'Staff at user@gmail.com.gov and user@house.gov',
        'Call (202) 225-0100.jane@gmail.com',
        'Call 202-224-3121',
        'Reply to alice@proton.me--thanks',
        'Reply to bob@cox.net..',
        # Isolated single-cue HOME address branches
        'Home address: 123 Main Street',
        'Home address: 123 Main Street Apt. 4B, Arlington, VA 22201, Phone: (703) 555-0142',
        'RESIDENTIAL STREET ADDRESS= 456\u00a0Oak\nAvenue\tUnit\n9C',
        'Residence address: 789 Pine Blvd. #12',
        'Personal address: 10 Elm Dr.',
        'My address: 11 Maple Way',
        'Home: 12 Birch Ln.',
        'Residence: 10 Elm Ct. Apt 3',
        'Residential: 15 Cedar Pl.',
        '[EMAIL REDACTED] - address: 42 Cedar Lane',
        '[email redacted], 42 Cedar Lane',
        # Isolated single-cue UNLABELLED address branches (each cue alone!)
        '123 Example\nStreet Apt.\n2',
        '123 Main Street Unit5',
        '123 Main Street Unit 5',
        '100 Main St. Unit 5',
        '123 Main Street Apartment 4B',
        '123 Main Street Apartment7B',
        '456 Oak Court, Apartment 12',
        '456 Oak Court, Apt. 12',
        '123 Main Street Apartment 4B, Arlington, VA 22201, Phone: (703) 555-0142',
        '123 Oak Court, Washington, DC 20001 | [EMAIL REDACTED]',
        '123 Oak Court, Washington, DC 20001 | jane@gmail.com',
        '2024 Supreme Court, Unit 3',
        # Isolated single-cue PERSONAL + PHONE branches
        'Home phone: (703) 555-0142',
        'Home tel: +1 703-555-0142',
        'Home telephone: 703.555.0142',
        'Home cell: 703-555-0142',
        'Home mobile: 703-555-0142',
        'Personal phone: (703) 555-0142',
        'Personal tel: 703-555-0142',
        'Personal cell: +1 (202) 555-0199',
        'Personal mobile: (202) 555-0199',
        'Cell: (703) 555-0142',
        'Cell phone: (703) 555-0142',
        'Mobile: (202) 555-0188',
        'Mobile phone: 202-225-0100',
        'Home: +1 703-555-0199',
        # Isolated single-cue HOME_PHONE + PHONE branches
        '[ADDRESS REDACTED], Washington, DC 20001; phone: (703) 555-0155',
        '[ADDRESS REDACTED] (202) 555-0100',
        '[ADDRESS REDACTED] (202) 225-0100',
        # Isolated single-cue VIDEO branches
        'Call: 1-800-555-0199',
        'Fax: (818) 555-0122',
        'Phone: 888-555-0100',
        'Tel: (703) 555-0144',
        'Telephone: (202) 200-0100',
        'Join meeting 1234567890',
        'Reach us at (703) 555-0144',
        'Reach us at 202-555-0100',
        'Reach us at 202-225-0100',
        'Dial 800-555-0199',
        'Dial 833-555-0199',
        'Dial 810-555-0199',
        'Dial (844) 555-0199',
        'Reach us at 202-200-0100',
        'Café ✓ 𝄞 123 Étoile\u2002Rue Street Apt\u00a02',
    ]

    rng = random.Random(20270102)
    tokens = [
        'hearing', '2024', '123', '4567', 'Main', 'Oak', 'Capitol', 'Supreme',
        'Street', 'St.', 'Ave', 'Court', 'Blvd', 'Ln', 'Dr', 'Way', 'Pl',
        'Unit', 'unit5', 'Apt.', 'Apartment', '#4B', 'Home:', 'Home address:',
        'Personal phone:', 'Cell:', 'Mobile', 'Call:', 'Fax:', 'Tel:',
        'jane@gmail.com', 'ALICE@PROTON.ME', 'staff@mail.house.gov', 'x@gmail.com.gov',
        '[email redacted]', '[EMAIL REDACTED]', '[address redacted]', '[ADDRESS REDACTED]',
        '(703) 555-0142', '202-225-0100', '202-555-0199', '+1 800-555-0100', '818-555-0122',
        'Washington, DC 20001', 'Arlington, VA 22201-1234', 'United States',
        ' ', '  ', '\n', '\t', '\u00a0', '\u2002', '\u3000', ', ', '; ', ' | ', '--', '..', '.',
    ]
    fuzz: list[str | None] = list(hand_crafted)
    for _ in range(500):
        k = rng.randint(1, 14)
        fuzz.append(''.join(rng.choices(tokens, k=k)))
    return fuzz


@pytest.mark.parametrize('video', [False, True])
def test_prefiltered_public_text_sql_is_bit_identical_to_legacy(tmp_path: Path, video: bool) -> None:
    """Prove 100% bit-for-bit output equivalence on hand-crafted edge cases + 500 fuzz texts."""
    samples = _fuzz_corpus()
    table_path = tmp_path / f'samples_{video}.parquet'
    pq.write_table(
        pa.table({
            'id': pa.array(list(range(len(samples))), pa.int32()),
            'text': pa.array(samples, pa.string()),
        }),
        table_path,
    )
    legacy_sql = _legacy_public_text_sql('text', video=video)
    fast_sql = pc.public_text_sql('text', video=video)
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        res = run_job(
            tmp_path / f'parity_{video}',
            engine,
            inputs=[dict(name='t', kind='parquet', path=str(table_path))],
            steps=[],
            outputs=[],
            queries=[
                dict(
                    name='mismatches',
                    sql=(
                        f"SELECT id, text, {legacy_sql} AS expected, {fast_sql} AS actual "
                        f"FROM t WHERE ({legacy_sql}) IS DISTINCT FROM ({fast_sql})"
                    ),
                ),
                dict(
                    name='changed',
                    sql=f"SELECT count(*) FILTER (WHERE ({fast_sql}) IS DISTINCT FROM text) AS n FROM t",
                ),
            ],
        )
    assert res['mismatches'] == [], f'Parity mismatches (video={video}): {res["mismatches"][:3]}'
    assert res['changed'][0]['n'] > 50  # Ensure the corpus actually exercises redactions


def test_every_redaction_branch_individually_satisfies_prefilter(tmp_path: Path) -> None:
    """Dedicated per-branch necessity test: every isolated pattern branch MUST trip its prefilter."""
    doc_isolated = [
        # MAIL
        'Email jane.doe@gmail.com',
        'Email user@proton.me',
        'Email user@comcast.net',
        # HOME
        'Home address: 123 Main Street',
        'Residential street address: 456 Oak Ave',
        'Residence address: 789 Pine Rd',
        'Personal address: 10 Elm Dr',
        'My address: 11 Maple Way',
        'Home: 12 Birch Ln',
        'Home: 012 Birch Ln',
        'Residence: 14 Cedar Ct',
        'Residential: 15 Walnut Pl',
        '[EMAIL REDACTED] - address: 42 Cedar Lane',
        '[email redacted], 42 Cedar Lane',
        # UNLABELLED (each branch in complete isolation!)
        '123 Main Street Unit 5',
        '123 Main Street Unit5',
        '123 Main Street Apt. 4B',
        '123 Main Street Apartment 4B',
        '123 Main Street Apartment7B',
        '456 Oak Court, Apt 12',
        '456 Oak Court, Apartment 12',
        '123 Main Street Apartment 4B, Arlington, VA 22201, Phone: (703) 555-0142',
        '456 Oak Court, Washington, DC 20001 | [EMAIL REDACTED]',
        # PERSONAL + PHONE
        'Home phone: (703) 555-0142',
        'Personal tel: +1 703-555-0142',
        'Personal cell: 703.555.0142',
        'Personal mobile: (202) 555-0199',
        'Cell: (703) 555-0142',
        'Cell phone: 703-555-0142',
        'Mobile: (202) 555-0188',
        'Home: +1 703-555-0199',
        # HOME_PHONE + PHONE
        '[ADDRESS REDACTED] (703) 555-0142',
        '[ADDRESS REDACTED], Arlington, VA 22201; Tel: (703) 555-0142',
    ]
    video_label_only = [
        'Phone: 7035550142',
        'Tel: 2025550199',
        'Telephone: 8185550122',
        'Call: +17035550142',
        'Fax: 7035550199',
    ]
    video_personal_only = [
        'Cell: 7035550142',
        'Cell: 703-012-3456',
        'Home: +17030123456',
    ]
    video_isolated = [
        # MAIL
        'Reach me at jane.doe@yahoo.com',
        # PERSONAL + PHONE (strictly isolated from _VIDEO_UNLABELLED_PREFILTER)
        *video_personal_only,
        'Cell: (703) 555-0142',
        'Home: +1 800-555-0100',
        # VIDEO_LABEL + labelled phone (strictly isolated from _VIDEO_UNLABELLED_PREFILTER)
        *video_label_only,
        'Phone: (703) 555-0142',
        'Tel: 202-555-0199',
        'Telephone: (818) 555-0122',
        'Call: +1 (703) 555-0142',
        'Fax: (703) 555-0199',
        # Unlabelled video phone
        'Reach us at (703) 555-0142',
        'Reach us at 703-555-0142',
        'Reach us at 202-555-0199',
        'Reach us at 202-200-0100',
        'Reach us at 810.555.0199',
    ]
    with NativeDatasets.from_config(os.environ['DOCSPEC_JOB_CONFIG']) as engine:
        for video, samples in ((False, doc_isolated), (True, video_isolated)):
            prefilter = pc.VIDEO_PREFILTER if video else pc.DOCUMENT_PREFILTER
            p = tmp_path / f'branches_{video}.parquet'
            pq.write_table(
                pa.table({'id': pa.array(list(range(len(samples))), pa.int32()), 'text': samples}),
                p,
            )
            legacy_sql = _legacy_public_text_sql('text', video=video)
            fast_sql = pc.public_text_sql('text', video=video)
            res = run_job(
                tmp_path / f'branch_check_{video}',
                engine,
                inputs=[dict(name='t', kind='parquet', path=str(p))],
                steps=[],
                outputs=[],
                queries=[
                    dict(
                        name='missed_prefilter',
                        sql=f"SELECT id, text FROM t WHERE NOT ({pc._prefilter('text', prefilter)})",
                    ),
                    dict(
                        name='unredacted',
                        sql=f"SELECT id, text FROM t WHERE ({fast_sql}) = text",
                    ),
                    dict(
                        name='parity',
                        sql=(
                            f"SELECT id, text, {legacy_sql} AS expected, {fast_sql} AS actual "
                            f"FROM t WHERE ({legacy_sql}) IS DISTINCT FROM ({fast_sql})"
                        ),
                    ),
                ],
            )
            assert res['missed_prefilter'] == [], f'Prefilter missed isolated branch (video={video}): {res["missed_prefilter"]}'
            assert res['unredacted'] == [], f'Isolated branch did not redact (video={video}): {res["unredacted"]}'
            assert res['parity'] == [], f'Parity diff (video={video}): {res["parity"]}'

        # Prove strict single-cue isolation: each branch triggers ONLY its own cue regex,
        # never piggybacking on _VIDEO_UNLABELLED_PREFILTER or _PERSONAL_LABEL_PREFILTER.
        isolation_rows = [
            ('video_label', text) for text in video_label_only
        ] + [
            ('video_personal', text) for text in video_personal_only
        ] + [
            ('doc_home_only', 'Home: 012 Birch Ln'),
        ]
        iso_path = tmp_path / 'cue_isolation.parquet'
        pq.write_table(
            pa.table({
                'kind': [k for k, _ in isolation_rows],
                'text': [t for _, t in isolation_rows],
            }),
            iso_path,
        )
        iso_res = run_job(
            tmp_path / 'cue_isolation_job',
            engine,
            inputs=[dict(name='t', kind='parquet', path=str(iso_path))],
            steps=[],
            outputs=[],
            queries=[dict(
                name='cues',
                sql=(
                    "SELECT kind, text, "
                    f"{pc._prefilter('text', '(?i)' + pc._MAIL_CUE_PREFILTER)} AS m_mail, "
                    f"{pc._prefilter('text', '(?i)' + pc._HOME_LABEL_PREFILTER)} AS m_home, "
                    f"{pc._prefilter('text', '(?i)' + pc._UNLABELLED_CUE_PREFILTER)} AS m_unlab, "
                    f"{pc._prefilter('text', '(?i)' + pc._PERSONAL_LABEL_PREFILTER)} AS m_pers, "
                    f"{pc._prefilter('text', '(?i)' + pc._VIDEO_LABEL_PREFILTER)} AS m_vlab, "
                    f"{pc._prefilter('text', '(?i)' + pc._VIDEO_UNLABELLED_PREFILTER)} AS m_vunlab "
                    "FROM t"
                ),
            )],
        )['cues']
        for row in iso_res:
            if row['kind'] == 'video_label':
                assert row['m_vlab'] is True
                assert not any((row['m_mail'], row['m_pers'], row['m_vunlab'])), row
            elif row['kind'] == 'video_personal':
                assert row['m_pers'] is True
                assert not any((row['m_mail'], row['m_vlab'], row['m_vunlab'])), row
            elif row['kind'] == 'doc_home_only':
                assert row['m_home'] is True
                assert not any((row['m_mail'], row['m_unlab'], row['m_pers'])), row


def test_prefiltered_public_text_sql_speedup_over_legacy(tmp_path: Path) -> None:
    """Verify major speedup on multi-KB congressional hearing texts under production engine limits."""
    para = (
        'Mr. CHAIRMAN. On page 1245 of the 2024 National Defense Authorization Act (H.R. 8070), '
        'Section 1042 addresses 34500 veterans living in 1200 rural counties across the United States. '
        'In 2023, the Supreme Court heard 45 cases on East Capitol Street and First Street NW, Washington, DC 20515. '
        'Witnesses from the Subcommittee on Health at (202) 225-3625 and hearings@mail.house.gov '
        'discussed home health agencies, residential care facilities, stem cell therapies, mobile units, '
        'and 100 Park Avenue business districts. Call 1-800-555-0199 or 202-224-3121 for committee info.\n'
    )
    body_clean = para * 40  # ~22 KB
    body_hit = body_clean + 'Contact me at jane.doe@gmail.com or Home address: 123 Main Street, Cell: (703) 555-0199.\n'
    rows = [{'id': i, 'text': body_hit if i % 200 == 0 else body_clean} for i in range(400)]
    inp = tmp_path / 'bench.parquet'
    pq.write_table(pa.Table.from_pylist(rows), inp)

    base_cfg = json.loads(Path(os.environ['DOCSPEC_JOB_CONFIG']).read_text(encoding='utf-8'))
    lim_path = tmp_path / 'limits.json'
    lim_path.write_text(json.dumps(btp.BODY_TEXT_ENGINE_LIMITS), encoding='utf-8')
    cfg_path = tmp_path / 'runtime.json'
    cfg_path.write_text(json.dumps(dict(base_cfg, limits=str(lim_path), workspace=str(tmp_path / 'ws'))), encoding='utf-8')

    legacy_sql = _legacy_public_text_sql('text')
    fast_sql = pc.public_text_sql('text')
    with NativeDatasets.from_config(str(cfg_path)) as engine:
        t0 = time.monotonic()
        legacy_res = run_job(
            tmp_path / 'legacy',
            engine,
            inputs=[dict(name='t', kind='parquet', path=str(inp))],
            steps=[],
            outputs=[],
            queries=[dict(name='q', sql=f'SELECT sum(octet_length({legacy_sql})) AS b FROM t')],
        )
        legacy_s = time.monotonic() - t0

        t1 = time.monotonic()
        fast_res = run_job(
            tmp_path / 'fast',
            engine,
            inputs=[dict(name='t', kind='parquet', path=str(inp))],
            steps=[],
            outputs=[],
            queries=[dict(name='q', sql=f'SELECT sum(octet_length({fast_sql})) AS b FROM t')],
        )
        fast_s = time.monotonic() - t1

    assert fast_res['q'] == legacy_res['q']
    assert fast_s < legacy_s, f'Expected speedup: fast={fast_s:.3f}s vs legacy={legacy_s:.3f}s'
