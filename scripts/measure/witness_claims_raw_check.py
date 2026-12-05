"""Judge the ct-8pbz witness claims bundle from retained body text and published witness rows, both ways.

    witness_claims_raw_check.py --slice DIR --release DIR --body-text DIR [--plant] --output OUT.json

Imports no producer, parser or model package and reads no model SQL or registry. The rule under test
(the slice attachment rule) matches a model-quoted subject name to the appearance name with CT's name steps, corroborates
the committee organisation, and bounds the document date. This check uses facts the rule does not:

Forward (accepted claims are right):
  F1 replay: the retained body_text row for the body digest, at the pinned parser version, hashes to the
     bundle's text_sha256; the claim's byte range decodes and equals its quote after whitespace collapse.
  F2 heading: the published witness's family name occurs in the document's heading (first 400 bytes) or in
     a "Name" form field -- position in the raw text, not the model's subject quote.
  F3 dates: a stated start year after the appearance year, or a "current" role whose stated end year is
     before it, is wrong for that appearance.
  F4 role lead: some accepted claim of the document shares a 4+ letter word with the committee position
     or organisation (a lead for reading, not a failure).
Reverse (withheld links were unsupported):
  R1 a withheld link whose published given and family name stand together in the heading and whose
     committee organisation words all occur in the text is listed as possibly wrongly withheld.
  R2 a quote the verifier found absent, but a punctuation-blind token search finds, is listed.
Every link or claim not read (no retained text, no appearance date) is named. --plant swaps one accepted
claim onto another document's appearance (a wrong attribution the rule would make if its name step failed)
and reports which checks flag it. Cite F4 as the deciding signal: the plant is chosen with the donor's family
name absent from the heading, which is F2's own test, and F2 also flags 39 of 1,323 natural claims
(flattened forms; second review 2026-12-05).
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random
import re

import duckdb
import pyarrow.parquet as pq

SUFFIX = {'jr', 'sr', 'ii', 'iii', 'iv', 'md', 'phd', 'esq', 'ret', 'dr', 'mr', 'mrs', 'ms', 'hon'}
HEADING_BYTES = 400


def words(s):
    return re.findall(r'[a-z0-9]+', (s or '').lower())


def family_given(name):
    toks = [t for t in words(re.sub(r'\([^)]*\)', ' ', (name or '').split(',')[0])) if t not in SUFFIX and len(t) > 1]
    return (toks[-1], toks[0]) if len(toks) >= 2 else (toks[-1] if toks else None, None)


def collapse(s):
    return ' '.join((s or '').split())


def read_texts(body_dir, bodies, version):
    db = duckdb.connect()
    db.execute('SET threads=1')
    db.execute("SET memory_limit='1GB'")
    want = [bytes.fromhex(b) for b in bodies]
    found = {}
    for part in sorted(Path(body_dir).glob('*.parquet')):
        rows = db.execute('SELECT body_sha, text, text_sha256 FROM read_parquet(?) WHERE parser = ? AND parser_version = ? '
                          'AND body_sha IN (SELECT unnest(?))', [str(part), 'pdf_text', version, want]).fetchall()
        for b, text, tsha in rows:
            found[b.hex()] = (text, tsha.hex())
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--slice', required=True, type=Path)
    ap.add_argument('--release', required=True, type=Path)
    ap.add_argument('--body-text', required=True, type=Path)
    ap.add_argument('--plant', action='store_true')
    ap.add_argument('--output', required=True, type=Path)
    a = ap.parse_args()
    rows = pq.read_table(a.slice / 'bundle' / 'claims.parquet').to_pylist()
    qual = json.loads((a.slice / 'qualification' / 'witness-claims-qualification.json').read_text())
    version = {r['parser_version'] for r in rows}
    assert len(version) == 1
    version = version.pop()
    db = duckdb.connect()
    db.execute('SET threads=1')
    keys = sorted({r['witness_key'] for r in rows if r['witness_key']} | {u['witness_key'] for u in qual['unresolved'] if u['witness_key']})
    wit = {r[0]: r[1:] for r in db.execute(
        'SELECT w.witness_key, w.name, w.position, w.organization, m.meeting_date FROM read_parquet(?) w '
        'LEFT JOIN read_parquet(?) m ON m.event_id = w.event_id WHERE w.witness_key IN (SELECT unnest(?))',
        [str(a.release / 'witnesses.parquet'), str(a.release / 'meetings.parquet'), keys]).fetchall()}
    texts = read_texts(a.body_text, sorted({r['body_sha'] for r in rows}), version)

    accepted = [r for r in rows if r['disposition'] == 'accepted_at_appearance']
    plant = None
    if a.plant:
        rng = random.Random('ct-8pbz-raw-plant')
        victim = rng.choice(accepted)
        vfam = family_given(wit[victim['witness_key']][0])[0]
        donors = [r for r in accepted if r['body_sha'] != victim['body_sha'] and family_given(wit[r['witness_key']][0])[0] != vfam
                  and vfam not in words(texts.get(r['body_sha'], ('', ''))[0][:HEADING_BYTES])]
        donor = rng.choice(donors)
        victim = dict(victim, witness_key=donor['witness_key'], claim_id='PLANT-' + victim['claim_id'])
        plant = {'claim_id': victim['claim_id'], 'body_sha': victim['body_sha'], 'offered_witness_key': donor['witness_key'],
                 'offered_name': wit[donor['witness_key']][0]}
        accepted = accepted + [victim]

    findings, not_read, leads = [], [], []
    for r in accepted:
        got = texts.get(r['body_sha'])
        if got is None:
            not_read.append({'claim_id': r['claim_id'], 'why': 'no retained body_text row at the pinned version'})
            continue
        text, tsha = got
        data = text.encode()
        if sha256(data).hexdigest() != tsha or tsha != r['text_sha256']:
            findings.append({'claim_id': r['claim_id'], 'check': 'F1', 'why': 'text digest differs'})
            continue
        span = data[r['start_byte']:r['end_byte']].decode('utf-8', 'replace')
        if collapse(span) != collapse(r['evidence_quote']) and not r['ocr_repaired']:
            findings.append({'claim_id': r['claim_id'], 'check': 'F1', 'why': 'bytes differ from quote',
                             'bytes': span[:200], 'quote': (r['evidence_quote'] or '')[:200]})
        name, position, org, mdate = wit.get(r['witness_key'], (None, None, None, None))
        fam, given = family_given(name)
        head = words(data[:HEADING_BYTES].decode('utf-8', 'ignore'))
        field = re.search(r'name\s*:?\s*([^\n]{0,80})', text, re.I)
        in_field = bool(field and fam and fam in words(field.group(1)))
        if not fam or (fam not in head and not in_field):
            findings.append({'claim_id': r['claim_id'], 'check': 'F2', 'why': 'witness family name not in heading or name field',
                             'witness': name, 'heading': collapse(data[:160].decode('utf-8', 'ignore'))})
        year = mdate.year if mdate else None
        if year is None:
            not_read.append({'claim_id': r['claim_id'], 'why': 'F3 skipped: appearance has no meeting date'})
        else:
            sy = int(r['start_year']) if (r['start_year'] or '').isdigit() else None
            ey = int(r['end_year']) if (r['end_year'] or '').isdigit() else None
            if sy and sy > year + 1:
                findings.append({'claim_id': r['claim_id'], 'check': 'F3', 'why': f'starts {sy}, appearance {year}'})
            if r['current'] and ey and ey < year - 1:
                findings.append({'claim_id': r['claim_id'], 'check': 'F3', 'why': f'current role ended {ey}, appearance {year}'})
    by_doc = {}
    for r in accepted:
        by_doc.setdefault((r['body_sha'], r['witness_key']), []).append(r)
    for (body, wk), rs in by_doc.items():
        name, position, org, _ = wit.get(wk, (None, None, None, None))
        ref = {w for w in words(f'{position} {org}') if len(w) >= 4}
        mine = {w for r in rs for w in words(f"{r['organization']} {r['title']}") if len(w) >= 4}
        if not ref & mine:
            leads.append({'body_sha': body, 'witness_key': wk, 'check': 'F4', 'committee': f'{position} | {org}'})

    withheld_leads = []
    for u in qual['unresolved']:
        link_key = u['link_id'].split(':')[0]
        match = [r for r in rows if r['link_key'] == link_key]
        if not match:
            not_read.append({'link_id': u['link_id'], 'why': 'R1 skipped: link has no claim rows in the bundle'})
            continue
        got = texts.get(match[0]['body_sha'])
        if not got:
            not_read.append({'link_id': u['link_id'], 'why': 'R1 skipped: no retained text'})
            continue
        name, position, org, _ = wit.get(u['witness_key'], (None, None, None, None))
        fam, given = family_given(name)
        head = ' '.join(words(got[0].encode()[:HEADING_BYTES].decode('utf-8', 'ignore')))
        alltext = set(words(got[0]))
        orgw = {w for w in words(org) if len(w) >= 4}
        if fam and given and f'{given} {fam}' in head and orgw and orgw <= alltext:
            withheld_leads.append({'link_id': u['link_id'], 'name': name, 'organization': org, 'reason': u['reason']})
    rejected_present = []
    for r in rows:
        if r['reason'] != 'evidence_quote_not_in_text' or r['body_sha'] not in texts:
            continue
        toks = words(r['evidence_quote'])
        if toks and re.search(r'\W+'.join(map(re.escape, toks)), texts[r['body_sha']][0].lower()):
            rejected_present.append({'claim_id': r['claim_id'], 'reason': r['reason']})

    out = {'accepted_claims_checked': len(accepted) - (1 if plant else 0), 'findings': findings,
           'finding_counts': dict(Counter(f['check'] for f in findings)), 'leads_F4': leads,
           'withheld_possibly_wrong_R1': withheld_leads, 'rejected_but_present_R2': rejected_present,
           'not_read': not_read, 'plant': plant,
           'plant_flagged': bool(plant) and any(f['claim_id'] == plant['claim_id'] and f['check'] == 'F2' for f in findings)}
    # F2's plant is chosen so the donor's family name is absent from the heading, which is the shape F2 tests;
    # F4 (no shared word with the committee role) is the independent signal, so report both and F2's natural rate.
    if plant:
        out['plant_flagged_by'] = sorted({f['check'] for f in findings if f['claim_id'] == plant['claim_id']} |
                                         ({'F4'} if any(l['body_sha'] == plant['body_sha'] and
                                                        l['witness_key'] == plant['offered_witness_key'] for l in leads) else set()))
    out['f2_natural_rate'] = [sum(f['check'] == 'F2' and not f['claim_id'].startswith('PLANT-') for f in findings),
                              out['accepted_claims_checked']]
    a.output.write_text(json.dumps(out, indent=1, sort_keys=True, default=str) + '\n')
    print(json.dumps({k: out.get(k) for k in ('accepted_claims_checked', 'finding_counts', 'plant', 'plant_flagged', 'plant_flagged_by', 'f2_natural_rate')}, default=str))
    print('leads F4', len(leads), 'R1', len(withheld_leads), 'R2', len(rejected_present), 'not read', len(not_read))


if __name__ == '__main__':
    main()
