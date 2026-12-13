import {memberFilterKeys, personFilterKeys, toFilterList} from './entity-filters.ts';
import {computeMaxPlausibleDateEpoch, rankDocumentDateEpoch} from './archive-display.ts';
import {memberDocumentHearings, memberHearingContext} from './member-hearing.ts';
import {directorySearchText,publishAllDirectoryRows} from './directory-text.ts';
import {createWitnessDirectory, directoryColumns} from './witness-directory.ts';
import {normalizePersonKey, verifiedWitnessMember, witnessLabel, witnessMember, witnessRecordEntryLabel} from './witness-labels.ts';
export {formatRankedName, normalizePersonKey, verifiedWitnessMember, witnessLabel, witnessMember, witnessRecordEntryLabel} from './witness-labels.ts';
import {ArchiveReleaseChangedError, awaitShared} from './cache.ts';

export type RelationState = 'ready' | 'missing' | 'unavailable';

const hex = (value: Uint8Array) => [...value].map(v => v.toString(16).padStart(2, '0')).join('');
const date = (value: any) => value instanceof Date ? value.toISOString().slice(0, 10) : value == null ? null : String(value).slice(0, 10);

// Keep the evidence available without creating a hearing from a directory
// reference or from an invitation to a postponed session.
export function isWitnessReference(row?: {witness_type?: string | null} | null) {
  return row?.witness_type === 'directory_evidence' || row?.witness_type === 'postponed_listing';
}

export const normalizeOrgId = (key: any): string => String(key ?? '').trim().toLowerCase();

export interface ArchiveEntityContext {
  requireCompleteRelations?: boolean;
  count: number;
  files: Map<string, any>;
  columns: Map<string, any>;
  value: (name: string, i: number) => any;
  row: (i: number) => any;
  documentRank?: (i: number) => number;
  entity: (name: string, only?: string[]) => Promise<any[]>;
  resolve: (key: string) => Promise<number | null>;
  entry: (index: number, signal?: AbortSignal) => Promise<any>;
  versions: (index: number, signal?: AbortSignal) => Promise<any[]>;
  entityHasColumn?: (name: string, column: string) => Promise<boolean>;
  meetingCoverage?: (eventId: string) => Promise<any[]>;
  witnessKeyMap?: (key: string) => Promise<{ key: string; status: string; successor: string | null; basis: string | null; candidates: string[] } | null>;
  memberDocumentsAllowed?: (personKey:string) => boolean;
  personRecord?: (key: string) => Promise<any | null>;
  personAlias?: (key: string) => Promise<{ key: string; status: string; successor: string | null; kind: string | null; decision_id: string | null; last_release_id: string | null; candidates: string[] } | null>;
  orgRecord?: (key: string) => Promise<any | null>;
  orgRedirect?: (key: string) => Promise<{ old_org_id: string; org_id: string | null; event: string | null; release: string | null } | null>;
  orgChildren?: (parentId: string) => Promise<any[]>;
  orgExternalIds?: (orgId: string) => Promise<any[]>;
  witnessOrgsByWitness?: (witnessKeys: string[]) => Promise<any[]>;
  witnessOrgsByOrg?: (orgId: string) => Promise<any[]>;
  videoDurations?: () => Promise<Array<{ video_key: string; duration_seconds: any }>>;
}

export function resolveCommitteeHistoricalName(committee: any, dateOrCongress?: any): string {
  if (!committee) return '';
  const history = Array.isArray(committee.names) ? committee.names : Array.isArray(committee.histories) ? committee.histories : [];
  if (dateOrCongress != null && history.length) {
    const raw = String(dateOrCongress).trim();
    if (/^\d{1,3}$/.test(raw)) {
      const cong = Number(raw);
      for (const h of history) {
        if (h?.congress != null && Number(h.congress) === cong && h.name) return String(h.name);
      }
      const startYear = `${1789 + (cong - 1) * 2}-01-03`, endYear = `${1789 + cong * 2}-01-03`;
      for (const h of history) {
        const s = date(h?.start ?? h?.start_date), e = date(h?.end ?? h?.end_date);
        if ((!s || s < endYear) && (!e || e > startYear) && h?.name) return String(h.name);
      }
    } else {
      const target = date(dateOrCongress);
      if (target) {
        for (const h of history) {
          const s = date(h?.start ?? h?.start_date), e = date(h?.end ?? h?.end_date);
          if ((!s || target >= s) && (!e || target < e) && h?.name) return String(h.name);
        }
      }
    }
  }
  return String(committee.current_name ?? committee.name ?? history.at(-1)?.name ?? '');
}

const pushMap = <K, V>(map: Map<K, V[]>, key: K, item: V) => {
  let list = map.get(key);
  if (!list) { list = []; map.set(key, list); }
  list.push(item);
};

const TRANSCRIPT_SOURCE_LABELS: Record<string, string> = {
  printed_hearing: 'Printed hearing',
  committee_transcript: 'Committee transcript',
  captions: 'Captions or subtitles',
};

export function transcriptSourceLabel(transcript: any): string {
  const source = String(transcript?.source ?? 'printed_hearing');
  return TRANSCRIPT_SOURCE_LABELS[source] ?? source;
}

/** The labelled sources of a meeting's transcripts (ct-1i4q), in the order the release lists them. */
export function transcriptSourceLabels(transcripts: unknown): string[] {
  if (!Array.isArray(transcripts)) return [];
  const labels = transcripts.map(transcriptSourceLabel);
  return [...new Set(labels)];
}

export function publishedHearingPackageId(filename: unknown): string | null {
  return /\b(CHRG-\d+[hsj]hrg\d+)\b/i.exec(String(filename ?? ''))?.[1] ?? null;
}

// Keep the complete relation and choose the preview from the same chronological order as document search.
export function recentCommitteeDocuments(ctx: Pick<ArchiveEntityContext, 'row'|'value'|'documentRank'>, rows:number[]) {
  const bound = computeMaxPlausibleDateEpoch();
  const rank = ctx.documentRank ?? ((i:number) => {
    const day = ctx.value('document_date',i);
    return rankDocumentDateEpoch(day == null ? NaN : typeof day === 'string' ? Date.parse(day) : Number(day),
      bound,ctx.value('document_date_status',i),ctx.value('first_captured',i));
  });
  rows.sort((a,b)=>rank(b)-rank(a)||a-b);
  return rows.slice(0,100).map(ctx.row);
}

export function createArchiveEntities(ctx: ArchiveEntityContext) {
  const { count, files, columns, value, row, entity } = ctx;
  const invertedColumns = new Map<string, Map<string, number[]>>();

  const rowsForColumn = (colName: string, key: any): number[] => {
    if (key == null || !columns.has(colName)) return [];
    let indexMap = invertedColumns.get(colName);
    if (!indexMap) {
      indexMap = new Map<string, number[]>();
      for (let i = 0; i < count; i++) {
        const current = value(colName, i);
        const items = Array.isArray(current) ? current : current != null ? [current] : [];
        for (const item of items) if (item != null) pushMap(indexMap, String(item).toLowerCase(), i);
      }
      invertedColumns.set(colName, indexMap);
    }
    return indexMap.get(String(key).toLowerCase()) ?? [];
  };

    const uniqueInts = (items: Iterable<any>): number[] => {
    const seen = new Set<number>();
    for (const item of items) {
      const n = Number(item);
      if (Number.isSafeInteger(n) && n >= 0 && n < count) seen.add(n);
    }
    return [...seen].sort((a, b) => a - b);
  };

  interface PackageSummary {
    package_id: string;
    title: string | null;
    meeting_date: string | null;
    chamber: string | null;
    congress: number | null;
    committee_keys: string[];
    event_id: string | null;
    list_rows: number[];
  }
  let pkgDocsMap: Map<string, PackageSummary> | undefined;
  const packageSummary = (rawPkgId: any): PackageSummary | undefined => {
    const key = String(rawPkgId ?? '').trim().toLowerCase();
    if (!key) return undefined;
    if (!pkgDocsMap) {
      const rowsByPkg = new Map<string, number[]>();
      const hasPkgCol = columns.has('package_id');
      const hasFileCol = columns.has('filename');
      if (hasPkgCol || hasFileCol) {
        for (let i = 0; i < count; i++) {
          const explicitPkg = hasPkgCol ? value('package_id', i) : null;
          const fname = hasFileCol ? value('filename', i) : null;
          const match = explicitPkg
            ? String(explicitPkg).trim()
            : publishedHearingPackageId(fname);
          if (match) pushMap(rowsByPkg, match.toLowerCase(), i);
        }
      }
      pkgDocsMap = new Map<string, PackageSummary>();
      for (const [pKey, rList] of rowsByPkg) {
        let title: string | null = null;
        let meetingDate: string | null = null;
        let chamber: string | null = null;
        let congress: number | null = null;
        const commSet = new Set<string>();
        const evSet = new Set<string>();
        for (const r of rList) {
          if (!title) {
            const rawT = String(value('title', r) ?? '').trim().replace(/^[-–—]+\s+/, '').trim();
            if (rawT && !/^(?:pdf|htm|html|xml|txt|zip)$/i.test(rawT)) title = rawT;
          }
          if (!meetingDate) {
            const d = date(value('document_date', r));
            if (d) meetingDate = d;
          }
          if (congress == null) {
            const c = value('congress', r);
            if (c != null && Number.isFinite(Number(c))) congress = Number(c);
          }
          if (!chamber) {
            const ch = value('chambers', r);
            const firstCh = Array.isArray(ch) ? ch[0] : ch;
            if (firstCh) chamber = String(firstCh).toLowerCase();
          }
          for (const ck of value('committee_keys', r) ?? []) {
            if (ck) commSet.add(String(ck).toLowerCase());
          }
          for (const mk of value('meeting_keys', r) ?? []) {
            if (mk != null && String(mk).trim()) evSet.add(String(mk).trim());
          }
        }
        const chrgMatch = /^chrg-(\d{3})([hsj])hrg/i.exec(pKey);
        if (congress == null && chrgMatch) congress = Number(chrgMatch[1]);
        if (!chamber && chrgMatch) {
          chamber = ({ h: 'house', s: 'senate', j: 'joint' } as Record<string, string>)[chrgMatch[2].toLowerCase()] ?? null;
        }
        pkgDocsMap.set(pKey, {
          package_id: pKey.toUpperCase(),
          title,
          meeting_date: evSet.size > 1 ? null : meetingDate,
          chamber,
          congress,
          committee_keys: [...commSet],
          event_id: evSet.size === 1 ? [...evSet][0] : null,
          list_rows: uniqueInts(rList),
        });
      }
    }
    const existing = pkgDocsMap.get(key);
    if (existing) return existing;
    const chrgMatch = /^chrg-(\d{3})([hsj])hrg/i.exec(key);
    if (chrgMatch) {
      return {
        package_id: key.toUpperCase(),
        title: null,
        meeting_date: null,
        chamber: ({ h: 'house', s: 'senate', j: 'joint' } as Record<string, string>)[chrgMatch[2].toLowerCase()] ?? null,
        congress: Number(chrgMatch[1]),
        committee_keys: [],
        event_id: null,
        list_rows: [],
      };
    }
    return undefined;
  };

  // A printed volume can cover many dates. Respect package-only attribution
  // from the archive. Older rows can use a single unambiguous meeting link.
  function appearanceContext(index: any, event: string, pkgKey: string, occasion?: string) {
    const pkg = pkgKey ? packageSummary(pkgKey) : undefined;
    if (event || !pkgKey) return {pkg, m: event ? index?.byEventId.get(event)?.[0] : undefined};
    const candidates = index?.byPackageId.get(pkgKey) ?? [];
    const events = new Set<string>(candidates.map((m: any) => String(m.event_id)));
    if (pkg?.event_id) events.add(pkg.event_id);
    if (events.size > 1 || (events.size && occasion?.startsWith('package:'))) {
      return {pkg: pkg && {...pkg, meeting_date: null, event_id: null}, m: undefined};
    }
    return {pkg, m: events.size ? index?.byEventId.get([...events][0])?.[0] : undefined};
  }

  const normalizeMeeting = (m: any) => {
    const eventKey = String(m.event_id ?? m.meeting_key ?? '');
    const mDate = date(m.meeting_date);
    const yr = Number(mDate?.slice(0, 4));
    const pkgCong = /CHRG-(\d{3})/i.exec(String(m.package_id ?? eventKey))?.[1];
    const derivedCong = m.congress != null
      ? Number(m.congress)
      : pkgCong
        ? Number(pkgCong)
        : yr >= 1789
          ? Math.floor((yr - 1789) / 2) + 1
          : null;
    const transcriptRows = Array.isArray(m.transcripts) ? m.transcripts.map((t: any) => t?.list_row).filter((r: any) => r != null) : [];
    const listRows = uniqueInts([...(Array.isArray(m.list_rows) ? m.list_rows : []), ...rowsForColumn('meeting_keys', eventKey), ...transcriptRows]);
    const committeeObjs = Array.isArray(m.committees) ? m.committees.map((c: any) => typeof c === 'string' ? { system_code: c, committee_key: c } : { ...c, system_code: c.system_code ?? c.committee_key, committee_key: c.committee_key ?? c.system_code }) : [];
    const committeeKeys = Array.isArray(m.committee_keys) && m.committee_keys.length
      ? m.committee_keys.map((k: any) => String(k).toLowerCase())
      : committeeObjs.map((c: any) => String(c.committee_key ?? c.system_code ?? '').toLowerCase()).filter(Boolean);
    const subjectKeys = Array.isArray(m.subject_keys) ? m.subject_keys.map(String) : Array.isArray(m.measure_keys) ? m.measure_keys.map(String) : [];
    const rawSittings = Array.isArray(m.sittings) ? m.sittings : [];
    const sittings = rawSittings.map((s: any) => {
      const start = date(s?.start ?? s?.datetime ?? s?.date ?? s?.start_time);
      const end = date(s?.end ?? s?.end_time);
      const bldgRoom = [s?.building, s?.room].filter(Boolean).join(' ');
      const place = s?.place ?? ([bldgRoom, s?.location, s?.address].filter(Boolean).join(', ') || null);
      return { ...s, start, end, place };
    }).filter((s: any) => Boolean(s.start || s.place || s.datetime || s.date || s.start_time || s.status));
    const unlistedSubjects = Array.isArray(m.unlisted_subjects) ? m.unlisted_subjects.map((u: any) => ({
      ...u, subject_key: String(u?.subject_key ?? ''), last_listed_on: date(u?.last_listed_on), unlisted_since: date(u?.unlisted_since),
    })).filter((u: any) => u.subject_key) : [];
    const documentReferences = Array.isArray(m.document_references) ? m.document_references.map((r: any) => ({
      ...r, listing_status: r?.listing_status ?? 'listed', last_listed_on: date(r?.last_listed_on), unlisted_since: date(r?.unlisted_since),
    })) : undefined;
    return {
      ...m, publisher_status: m.publisher_status ?? m.status ?? null, outcome: m.outcome ?? null,
      outcome_evidence_available: Object.hasOwn(m, 'outcome'),
      event_id: eventKey, congress: derivedCong, session: m.session != null ? Number(m.session) : null,
      meeting_key: eventKey, meeting_date: mDate, committees: committeeObjs, committee_keys: committeeKeys, subject_keys: subjectKeys,
      unlisted_subjects: unlistedSubjects,
      ...(documentReferences !== undefined ? { document_references: documentReferences } : {}),
      transcript_sources: transcriptSourceLabels(m.transcripts),
      sittings,
      transcripts: Array.isArray(m.transcripts) ? m.transcripts.map((t: any) => ({ ...t, list_row: t?.list_row != null ? Number(t.list_row) : null })) : [],
      videos: Array.isArray(m.videos) ? m.videos.map((v: any) => ({ ...v, title: v?.title ?? v?.name ?? null, name: v?.name ?? v?.title ?? null })) : [],
      witnesses: Array.isArray(m.witnesses) ? m.witnesses : [], list_rows: listRows,
    };
  };

  const normalizeWitness = (w: any) => {
    const wKey = w.witness_key instanceof Uint8Array ? hex(w.witness_key) : String(w.witness_key ?? w.name_key ?? '');
    const inferredEventId = w.event_id != null ? String(w.event_id) : (typeof w.occasion === 'string' && w.occasion.startsWith('meeting:') ? w.occasion.slice(8) : null);
    const colRows = rowsForColumn('witness_keys', wKey);
    const listingStatus = w.listing_status ?? 'listed';
    const lastListedOn = date(w.last_listed_on);
    const unlistedSince = date(w.unlisted_since);
    const rank = w.rank ? String(w.rank) : null;
    const credentials = w.credentials ? String(w.credentials) : null;
    const rawAppearances = isWitnessReference(w) ? [] : Array.isArray(w.appearances) ? w.appearances : (inferredEventId || w.occasion || w.package_id || w.page_url) ? [{
      event_id: inferredEventId, occasion: w.occasion ?? null, package_id: w.package_id ?? null, page_url: w.page_url ?? null,
      rank, credentials,
      position: w.position ?? null, organization: w.organization ?? null, on_behalf_of: w.on_behalf_of ?? null, location: w.location ?? null,
      panel: w.panel ?? null, panel_order: w.panel_order != null ? Number(w.panel_order) : null, display_order: w.display_order != null ? Number(w.display_order) : null,
      witness_type: w.witness_type ?? null, testified: w.testified ?? null,
      listing_status: listingStatus, last_listed_on: lastListedOn, unlisted_since: unlistedSince,
      list_rows: colRows,
    }] : [];
    const appearances = rawAppearances.map((a: any) => ({
      ...a, event_id: a.event_id != null ? String(a.event_id) : null, congress: a.congress != null ? Number(a.congress) : null,
      rank: a.rank != null ? String(a.rank) : rank,
      credentials: a.credentials != null ? String(a.credentials) : credentials,
      panel: a.panel != null ? (typeof a.panel === 'number' || /^\d+$/.test(String(a.panel)) ? Number(a.panel) : a.panel) : null,
      panel_order: a.panel_order != null ? Number(a.panel_order) : (typeof a.panel === 'number' || /^\d+$/.test(String(a.panel)) ? Number(a.panel) : null),
      display_order: a.display_order != null ? Number(a.display_order) : null, meeting_date: date(a.meeting_date),
      listing_status: a.listing_status ?? listingStatus,
      last_listed_on: date(a.last_listed_on ?? lastListedOn),
      unlisted_since: date(a.unlisted_since ?? unlistedSince),
      list_rows: uniqueInts(Array.isArray(a.list_rows) ? a.list_rows : []),
    }));
    const organizations = Array.isArray(w.organizations) && w.organizations.length ? w.organizations.map(String) : [...new Set([w.organization, ...appearances.map((a: any) => a.organization)].filter(Boolean).map(String))];
    const positions = Array.isArray(w.positions) && w.positions.length ? w.positions.map(String) : [...new Set([w.position, ...appearances.map((a: any) => a.position)].filter(Boolean).map(String))];
    const listRows = uniqueInts([...(Array.isArray(w.list_rows) ? w.list_rows : []), ...colRows, ...appearances.flatMap((a: any) => a.list_rows ?? [])]);
    return {
      ...w, witness_key: wKey, person_key: w.person_key ? normalizePersonKey(w.person_key) : null,
      name_key: w.name_key ?? wKey, event_id: inferredEventId,
      rank, credentials,
      listing_status: listingStatus, last_listed_on: lastListedOn, unlisted_since: unlistedSince,
      panel_order: w.panel_order != null ? Number(w.panel_order) : null, display_order: w.display_order != null ? Number(w.display_order) : null,
      organization: w.organization ?? organizations[0] ?? null, organizations, position: w.position ?? positions[0] ?? null, positions,
      appearances, list_rows: listRows,
    };
  };

  const normalizePerson = (p: any) => {
    const pKey = normalizePersonKey(p.person_key);
    const witnessKeys = Array.isArray(p.witness_keys) ? p.witness_keys.map(String) : [];
    const listRows = uniqueInts([
      ...(Array.isArray(p.list_rows) ? p.list_rows : []),
      ...witnessKeys.flatMap((wk: string) => rowsForColumn('witness_keys', wk)),
    ]);
    const nameVariants = Array.isArray(p.name_variants) ? p.name_variants.map(String) : (p.name ? [String(p.name)] : []);
    const rank = p.rank ? String(p.rank) : null;
    const ranks = Array.isArray(p.ranks) ? p.ranks.map(String).filter(Boolean) : (rank ? [rank] : []);
    const credentials = p.credentials ? String(p.credentials) : null;
    const organizations = Array.isArray(p.organizations) ? p.organizations.map(String) : (p.organization ? [String(p.organization)] : []);
    const positions = Array.isArray(p.positions) ? p.positions.map(String) : [];
    return {
      ...p,
      person_key: pKey,
      bioguide_id: p.bioguide_id ? String(p.bioguide_id) : null,
      name: String(p.name ?? pKey),
      name_variants: nameVariants,
      rank,
      ranks,
      credentials,
      organization: p.organization ?? organizations[0] ?? null,
      organizations,
      positions,
      grouping_basis: String(p.grouping_basis ?? 'singleton'),
      appearance_count: p.appearance_count != null ? Number(p.appearance_count) : witnessKeys.length,
      hearing_count: p.hearing_count != null ? Number(p.hearing_count) : 0,
      first_seen_date: date(p.first_seen_date),
      last_seen_date: date(p.last_seen_date),
      witness_keys: witnessKeys,
      list_rows: listRows,
    };
  };

  const normalizeRecording = (r: any) => {
    const rawEventIds = Array.isArray(r.event_ids) ? r.event_ids : Array.isArray(r.meeting_keys) ? r.meeting_keys : [];
    const eventIds = rawEventIds.map(String), meetingKeys = Array.isArray(r.meeting_keys) ? r.meeting_keys.map(String) : eventIds;
    const tracks = (Array.isArray(r.tracks) ? r.tracks : Array.isArray(r.transcripts) ? r.transcripts : []).map((t: any) => ({
      ...t, sha256: t?.sha256 ?? (t?.body instanceof Uint8Array ? hex(t.body) : typeof t?.body === 'string' ? t.body : null),
    }));
    const recordingScope = r.recording_scope != null ? String(r.recording_scope) : null;
    return { ...r, congress: r.congress != null ? Number(r.congress) : null, ...(r.duration_s != null ? { duration_s: Number(r.duration_s) } : {}), recording_scope: recordingScope, event_ids: eventIds, meeting_keys: meetingKeys, tracks, transcripts: Array.isArray(r.transcripts) ? r.transcripts : tracks };
  };

  const normalizeCommittee = (c: any) => {
    const key = String(c.committee_key ?? c.system_code ?? '').toLowerCase(), parentKey = c.parent_key ?? c.parent_system_code ?? null;
    const names = (Array.isArray(c.names) ? c.names : Array.isArray(c.histories) ? c.histories : []).map((n: any) => ({
      ...n, start: date(n.start ?? n.start_date), end: date(n.end ?? n.end_date), start_date: date(n.start_date ?? n.start), end_date: date(n.end_date ?? n.end),
    }));
    const currentName = String(c.current_name ?? c.name ?? names.at(-1)?.name ?? '');
    const docRows = rowsForColumn('committee_keys', key);
    return {
      ...c, committee_key: key, system_code: String(c.system_code ?? key).toLowerCase(),
      parent_key: parentKey ? String(parentKey).toLowerCase() : null, parent_system_code: parentKey ? String(parentKey).toLowerCase() : null,
      system_codes: Array.isArray(c.system_codes) ? c.system_codes.map((s: any) => String(s).toLowerCase()) : [key].filter(Boolean),
      gpo_codes: Array.isArray(c.gpo_codes) ? c.gpo_codes : [], type: c.type ?? c.committee_type ?? null, committee_type: c.committee_type ?? c.type ?? null,
      current_name: currentName, name: String(c.name ?? currentName), names, histories: names, url: c.url ?? c.website ?? null, website: c.website ?? c.url ?? null,
      subcommittees: Array.isArray(c.subcommittees) ? c.subcommittees : [],
      list_rows: docRows,
      doc_count: c.doc_count != null ? Number(c.doc_count) : docRows.length,
      hearing_count: c.hearing_count != null ? Number(c.hearing_count) : 0,
    };
  };

  const normalizeMember = (m: any) => {
    const bio = String(m.bioguide_id ?? '');
    const terms = (Array.isArray(m.terms) ? m.terms : []).map((t: any) => {
      const start = date(t?.start_date ?? t?.start);
      const end = date(t?.end_date ?? t?.end);
      const startYear = Number(t?.start_year ?? start?.slice(0, 4)) || null;
      const endYear = Number(t?.end_year ?? end?.slice(0, 4)) || null;
      const cong = t?.congress != null ? Number(t.congress) : (startYear ? Math.floor((startYear - 1789) / 2) + 1 : null);
      return { ...t, start, end, start_date: start, end_date: end, start_year: startYear, end_year: endYear, congress: cong };
    });
    const latestTerm = terms.length ? terms[terms.length - 1] : null;
    const appearances = Array.isArray(m.appearances) ? m.appearances.map((a: any) => ({ ...a, meeting_date: date(a.meeting_date) })) : [];
    const listRows = uniqueInts([...(Array.isArray(m.list_rows) ? m.list_rows : []), ...rowsForColumn('bioguide_ids', bio), ...appearances.flatMap((a: any) => Array.isArray(a.list_rows) ? a.list_rows : [])]);
    return {
      ...m,
      bioguide_id: bio,
      party: m.party ?? latestTerm?.party ?? null,
      state: m.state ?? latestTerm?.state ?? null,
      district: m.district ?? latestTerm?.district ?? null,
      chamber: m.chamber ?? latestTerm?.chamber ?? null,
      congress: m.congress != null ? Number(m.congress) : (latestTerm?.congress ?? null),
      terms,
      committees: Array.isArray(m.committees) ? m.committees : [],
      appearances,
      list_rows: listRows,
    };
  };

  const normalizeRoster = (r: any) => {
    const key = String(r.committee_key ?? r.system_code ?? '').toLowerCase();
    return {
      ...r, committee_key: key, system_code: String(r.system_code ?? key).toLowerCase(), congress: r.congress != null ? Number(r.congress) : null,
      role: r.role ?? r.title ?? null, title: r.title ?? r.role ?? null,
      rank_in_party: r.rank_in_party != null ? Number(r.rank_in_party) : (r.rank != null ? Number(r.rank) : null),
      rank: r.rank != null ? Number(r.rank) : (r.rank_in_party != null ? Number(r.rank_in_party) : null),
      start_date: date(r.start_date), end_date: date(r.end_date),
      subcommittee_keys: Array.isArray(r.subcommittee_keys) ? r.subcommittee_keys.map((s: any) => String(s).toLowerCase()) : [],
    };
  };

  const normalizeBill = (b: any) => {
    const subjectKey = String(b.subject_key ?? b.bill_id ?? ''), votes = Array.isArray(b.votes) ? b.votes : Array.isArray(b.floor_votes) ? b.floor_votes : [];
    const listRows = uniqueInts([...(Array.isArray(b.list_rows) ? b.list_rows : []), ...rowsForColumn('measure_keys', subjectKey)]);
    const activities = Array.isArray(b.committee_activities) ? b.committee_activities : [];
    const meetingKeys = Array.isArray(b.meeting_keys) ? b.meeting_keys.map(String) : [...new Set(activities.flatMap((a: any) => a.event_id != null ? [String(a.event_id)] : Array.isArray(a.meeting_keys) ? a.meeting_keys.map(String) : []))];
    const parsedCong = /^(\d+)-/.exec(subjectKey)?.[1];
    const cboEstimates = (Array.isArray(b.cbo_estimates) ? b.cbo_estimates : []).map((c: any) => ({
      ...c,
      date: date(c?.date ?? c?.published_date ?? c?.pub_date),
      pub_date: date(c?.pub_date ?? c?.date ?? c?.published_date),
      title: c?.title ?? c?.description ?? null,
      description: c?.description ?? c?.title ?? null,
      url: c?.url ?? (c?.publication_id ? `https://www.cbo.gov/publication/${c.publication_id}` : null),
    }));
    const amendments = (Array.isArray(b.amendments) ? b.amendments : []).map((a: any) => ({
      ...a,
      amendment_id: a?.amendment_id ?? null,
      purpose: a?.purpose ?? a?.description ?? null,
      sponsor_bioguide_id: a?.sponsor_bioguide_id ?? null,
      date: date(a?.date ?? a?.latest_action_date),
    }));
    return {
      ...b, kind: 'bill' as const, subject_key: subjectKey, bill_id: String(b.bill_id ?? subjectKey),
      congress: b.congress != null ? Number(b.congress) : (parsedCong ? Number(parsedCong) : null),
      bill_number: b.bill_number != null ? Number(b.bill_number) : null,
      introduced_date: date(b.introduced_date ?? b.introduced), introduced: date(b.introduced ?? b.introduced_date),
      latest_action_date: date(b.latest_action_date), status: b.status ?? b.stage ?? null, stage: b.stage ?? b.status ?? null,
      subjects: Array.isArray(b.subjects) ? b.subjects : [],
      public_law_number: b.public_law_number != null && String(b.public_law_number).trim() !== '' ? String(b.public_law_number).trim() : null,
      committees: Array.isArray(b.committees) ? b.committees : [], committee_activities: activities,
      related_bills: Array.isArray(b.related_bills) ? b.related_bills : [], cbo_estimates: cboEstimates,
      amendments,
      amendment_count: b.amendment_count != null ? Number(b.amendment_count) : amendments.length,
      votes, floor_votes: Array.isArray(b.floor_votes) ? b.floor_votes : votes, meeting_keys: meetingKeys, list_rows: listRows,
    };
  };

  const normalizeNomination = (n: any) => {
    const subjectKey = String(n.subject_key ?? n.nomination_id ?? ''), votes = Array.isArray(n.votes) ? n.votes : Array.isArray(n.floor_votes) ? n.floor_votes : [];
    const transcripts = Array.isArray(n.transcripts) ? n.transcripts : [];
    const listRows = uniqueInts([...(Array.isArray(n.list_rows) ? n.list_rows : []), ...rowsForColumn('measure_keys', subjectKey), ...transcripts.map((t: any) => t?.list_row).filter((r: any) => r != null)]);
    const parsedCong = /^(\d+)-/.exec(subjectKey)?.[1];
    return {
      ...n, kind: 'nomination' as const, subject_key: subjectKey, nomination_id: String(n.nomination_id ?? subjectKey),
      congress: n.congress != null ? Number(n.congress) : (parsedCong ? Number(parsedCong) : null),
      received_date: date(n.received_date ?? n.received), received: date(n.received ?? n.received_date),
      latest_action_date: date(n.latest_action_date), nominees: Array.isArray(n.nominees) ? n.nominees : null, committees: Array.isArray(n.committees) ? n.committees : [],
      committee_activities: Object.hasOwn(n, 'committee_activities') ? n.committee_activities ?? null : undefined,
      transcripts, votes, floor_votes: Array.isArray(n.floor_votes) ? n.floor_votes : votes,
      meeting_keys: Array.isArray(n.meeting_keys) ? n.meeting_keys.map(String) : [], list_rows: listRows,
    };
  };

  const normalizedCache = new Map<string, Promise<any>>();
  const memoized = <T>(key: string, build: () => Promise<T>): Promise<T> => {
    if (!normalizedCache.has(key)) {
      const pending = build();
      normalizedCache.set(key, pending);
      pending.catch(() => { if (normalizedCache.get(key) === pending) normalizedCache.delete(key); });
    }
    return normalizedCache.get(key)!;
  };

  const optional = async <T>(name: string, load: () => Promise<T>, signal?: AbortSignal) => {
    if (!files.has(name + '.parquet')) return { state: 'missing' as const, data: null };
    try {
      return { state: 'ready' as const, data: await awaitShared(load(), signal) };
    } catch (error) {
      signal?.throwIfAborted();
      if (ctx.requireCompleteRelations || error instanceof ArchiveReleaseChangedError) throw error;
      return { state: 'unavailable' as const, data: null };
    }
  };

  const sortSubjects = (a: any, b: any) =>
    String(b.latest_action_date ?? b.introduced_date ?? b.received_date ?? '').localeCompare(String(a.latest_action_date ?? a.introduced_date ?? a.received_date ?? ''))
    || ((b.congress ?? 0) - (a.congress ?? 0))
    || (b.list_rows.length - a.list_rows.length)
    || String(a.subject_key ?? '').localeCompare(String(b.subject_key ?? ''));

  const meetingsIndex = () => memoized('meetings', async () => {
    const rows = (await entity('meetings')).map(normalizeMeeting);
    rows.sort((a: any, b: any) => String(b.meeting_date ?? '').localeCompare(String(a.meeting_date ?? '')) || String(b.event_id ?? '').localeCompare(String(a.event_id ?? '')));
    const byEventId = new Map<string, any[]>(), byPackageId = new Map<string, any[]>(), byDocRow = new Map<number, any[]>(), byCommitteeKey = new Map<string, any[]>(), bySubjectKey = new Map<string, any[]>();
    for (const m of rows) {
      if (m.event_id) pushMap(byEventId, String(m.event_id).toLowerCase(), m);
      if (m.package_id) pushMap(byPackageId, String(m.package_id).toLowerCase(), m);
      for (const tr of m.transcripts ?? []) {
        if (tr?.package_id) pushMap(byPackageId, String(tr.package_id).toLowerCase(), m);
      }
      for (const r of m.list_rows) pushMap(byDocRow, r, m);
      for (const ck of m.committee_keys) pushMap(byCommitteeKey, String(ck).toLowerCase(), m);
      for (const sk of m.subject_keys) pushMap(bySubjectKey, String(sk).toLowerCase(), m);
    }
    return { rows, byEventId, byPackageId, byDocRow, byCommitteeKey, bySubjectKey };
  });

  const videosIndex = () => memoized('videos', async () => new Map<string, number | null>(
    (await (ctx.videoDurations ? ctx.videoDurations() : entity('videos'))).map((v: any) => [
      v.video_key,
      v.duration_seconds == null ? null : Number(v.duration_seconds),
    ]),
  ));

  const recordingsIndex = () => memoized('recordings', async () => {
    const rows = (await entity('recordings')).map(normalizeRecording), byEventId = new Map<string, any[]>();
    for (const r of rows) for (const ev of r.meeting_keys) pushMap(byEventId, String(ev), r);
    return { rows, byEventId };
  });

  const withVideoDuration = (recording: any, videos: Map<string, number | null> | null) => ({
    ...recording,
    duration_seconds: videos?.has(recording.video_key)
      ? videos.get(recording.video_key)!
      : (recording.duration_seconds != null ? Number(recording.duration_seconds) : null),
  });

  const recordingMatchesIndex = () => memoized('recording_matches', async () => {
    const hasLinks = await ctx.entityHasColumn?.('recording_matches', 'meeting_links');
    const rows = await entity('recording_matches');
    const byEventId = new Map<string, any[]>(), byPackageId = new Map<string, any[]>();
    for (const observation of rows) {
      if (hasLinks) {
        for (const link of observation.meeting_links) {
          pushMap(byEventId, String(link.event_id), { ...observation, meeting_link: link });
        }
      } else if (observation.event_id != null) {
        pushMap(byEventId, String(observation.event_id), observation);
      } else if (observation.package_id) {
        pushMap(byPackageId, String(observation.package_id), observation);
      }
    }
    return { hasLinks, byEventId, byPackageId };
  });

  const committeesIndex = () => memoized('committees', async () => {
    const rows = (await entity('committees')).map(normalizeCommittee), byCode = new Map<string, any>(), subcommitteesByParent = new Map<string, any[]>();
    rows.sort((a: any, b: any) =>
      (Number(Boolean(b.is_current)) - Number(Boolean(a.is_current)))
      || ((b.list_rows?.length ?? b.doc_count ?? 0) - (a.list_rows?.length ?? a.doc_count ?? 0))
      || String(a.name ?? '').localeCompare(String(b.name ?? '')));
    for (const c of rows) {
      for (const k of [c.committee_key, c.system_code, c.thomas_id, c.house_committee_id, c.senate_code, ...c.system_codes]) if (k) byCode.set(String(k).toLowerCase(), c);
      if (c.parent_key && c.committee_key !== c.parent_key) pushMap(subcommitteesByParent, c.parent_key, c);
    }
    return { rows, byCode, subcommitteesByParent };
  });

  const witnessesIndex = () => memoized('witnesses', async () => {
    const rows = (await entity('witnesses')).map(normalizeWitness);
    rows.sort((a: any, b: any) => (b.list_rows.length - a.list_rows.length) || (b.appearances.length - a.appearances.length) || String(a.name ?? '').localeCompare(String(b.name ?? '')));
    const byKey = new Map<string, any>(), byEventId = new Map<string, any[]>(), byBioguide = new Map<string, any[]>(), byDocRow = new Map<number, any[]>();
    const byMatchedBioguide = new Map<string, any[]>(), byPersonKey = new Map<string, any[]>();
    const currentRows = rows.filter(w => w.superseded_by == null && !witnessRecordEntryLabel(w.witness_type));
    for (const w of rows) {
      if (w.witness_key) byKey.set(w.witness_key.toLowerCase(), w);
      if (w.name_key && w.superseded_by == null && !witnessRecordEntryLabel(w.witness_type)) byKey.set(String(w.name_key).toLowerCase(), w);
      if (w.bioguide_id) pushMap(byBioguide, String(w.bioguide_id).toLowerCase(), w);
      if (w.matched_bioguide_id && w.matched_bioguide_id !== w.bioguide_id) pushMap(byMatchedBioguide, String(w.matched_bioguide_id).toLowerCase(), w);
      if (w.person_key) pushMap(byPersonKey, String(w.person_key).toLowerCase(), w);
      for (const ev of new Set(w.appearances.map((a: any) => String(a.event_id ?? a.meeting_key ?? '')))) {
        if (ev) pushMap(byEventId, String(ev), w);
      }
      for (const r of w.list_rows) pushMap(byDocRow, r, w);
    }
    return { rows, currentRows, byKey, byEventId, byBioguide, byMatchedBioguide, byPersonKey, byDocRow };
  });

  const peopleIndex = () => memoized('people', async () => {
    const rows = (await entity('people')).map(normalizePerson);
    rows.sort((a: any, b: any) => (b.hearing_count - a.hearing_count) || (b.appearance_count - a.appearance_count) || String(a.name ?? '').localeCompare(String(b.name ?? '')));
    const byKey = new Map<string, any>();
    for (const p of rows) if (p.person_key) byKey.set(p.person_key.toLowerCase(), p);
    return { rows, byKey };
  });

  const normalizeOrganization = (o: any) => ({
    ...o,
    org_id: normalizeOrgId(o.org_id),
    display_name: o.display_name == null ? '' : String(o.display_name),
    kind: o.kind == null ? null : String(o.kind),
    taxonomy_parent: o.taxonomy_parent == null ? null : String(o.taxonomy_parent),
    taxonomy_category: o.taxonomy_category == null ? null : String(o.taxonomy_category),
    parent_org_id: o.parent_org_id == null ? null : normalizeOrgId(o.parent_org_id),
    appearance_count: Number(o.appearance_count ?? 0),
    bag_keys: Array.isArray(o.bag_keys) ? o.bag_keys.map(String) : [],
    string_keys: Array.isArray(o.string_keys) ? o.string_keys.map(String) : [],
    anchor: o.anchor == null ? null : String(o.anchor),
    has_conflict: Boolean(o.has_conflict),
  });

  const organizationsIndex = () => memoized('organizations', async () => {
    const rows = (await entity('organizations')).map(normalizeOrganization);
    rows.sort((a: any, b: any) => (b.appearance_count - a.appearance_count) || String(a.display_name ?? '').localeCompare(String(b.display_name ?? '')) || String(a.org_id ?? '').localeCompare(String(b.org_id ?? '')));
    const byId = new Map<string, any>(), byParent = new Map<string, any[]>();
    for (const o of rows) {
      if (o.org_id) byId.set(o.org_id, o);
      if (o.parent_org_id) pushMap(byParent, o.parent_org_id, o);
    }
    return { rows, byId, byParent };
  });

  const organizationIdsIndex = () => memoized('organization_ids', async () => {
    const rows = await entity('organization_ids');
    const byOrgId = new Map<string, any[]>(), byIdValue = new Map<string, string[]>();
    for (const r of rows) {
      const orgId = normalizeOrgId(r.org_id);
      if (!orgId) continue;
      const clean = {
        ...r,
        org_id: orgId,
        scheme: r.scheme == null ? '' : String(r.scheme),
        value: r.value == null ? '' : String(r.value),
      };
      pushMap(byOrgId, orgId, clean);
      if (clean.value) pushMap(byIdValue, clean.value.toLowerCase(), orgId);
    }
    return { rows, byOrgId, byIdValue };
  });

  const witnessOrganizationsIndex = () => memoized('witness_organizations', async () => {
    const rows = await entity('witness_organizations');
    const byOrgId = new Map<string, any[]>(), byWitnessKey = new Map<string, any[]>();
    for (const r of rows) {
      const orgId = normalizeOrgId(r.org_id);
      const witnessKey = String(r.witness_key ?? '').trim();
      if (!orgId || !witnessKey) continue;
      const clean = {
        ...r,
        org_id: orgId,
        witness_key: witnessKey,
        event_id: r.event_id == null ? null : String(r.event_id),
        field: r.field == null ? null : String(r.field),
        raw_text: r.raw_text == null ? null : String(r.raw_text),
        string_key: r.string_key == null ? null : String(r.string_key),
        bag_key: r.bag_key == null ? null : String(r.bag_key),
        decision_id: r.decision_id == null ? null : String(r.decision_id),
        role: r.role == null ? null : String(r.role),
        confidence: r.confidence == null ? null : Number(r.confidence),
      };
      pushMap(byOrgId, orgId, clean);
      pushMap(byWitnessKey, witnessKey.toLowerCase(), clean);
    }
    return { rows, byOrgId, byWitnessKey };
  });

  const organizationRedirectsIndex = () => memoized('organization_redirects', async () => {
    const rows = await entity('organization_redirects');
    const byOldId = new Map<string, any>();
    for (const r of rows) {
      const oldId = normalizeOrgId(r.old_org_id);
      if (!oldId) continue;
      const clean = {
        ...r,
        old_org_id: oldId,
        org_id: normalizeOrgId(r.org_id),
        event: r.event == null ? null : String(r.event),
        release: r.release == null ? null : String(r.release),
      };
      const prev = byOldId.get(oldId);
      if (!prev || String(clean.release ?? '').localeCompare(String(prev.release ?? '')) >= 0) {
        byOldId.set(oldId, clean);
      }
    }
    return { rows, byOldId };
  });

  const resolveOrgRedirect = async (cleanId: string) => {
    if (ctx.orgRedirect) return await ctx.orgRedirect(cleanId);
    if (files.has('organization_redirects.parquet')) {
      return (await organizationRedirectsIndex()).byOldId.get(cleanId) ?? null;
    }
    return null;
  };

  const enrichWitnessOrgLinks = (links: any[], eventId?: string | null) => {
    const evClean = eventId ? String(eventId).toLowerCase() : null;
    const filtered = evClean
      ? links.filter(l => !l.event_id || String(l.event_id).toLowerCase() === evClean)
      : links;
    return filtered.length ? filtered : links;
  };

  const loadWitnessOrgLinksMap = async (witnessKeys: string[], signal?: AbortSignal): Promise<Map<string, any[]>> => {
    const out = new Map<string, any[]>();
    const cleanKeys = [...new Set(witnessKeys.map(k => String(k ?? '').trim().toLowerCase()).filter(Boolean))];
    if (!cleanKeys.length) return out;
    if (!files.has('witness_organizations.parquet') && !ctx.witnessOrgsByWitness) return out;
    let rawLinks: any[] = [];
    if (ctx.witnessOrgsByWitness) {
      try {
        rawLinks = (await awaitShared(ctx.witnessOrgsByWitness(cleanKeys), signal)) ?? [];
      } catch (error) {
        signal?.throwIfAborted();
        if (ctx.requireCompleteRelations || error instanceof ArchiveReleaseChangedError) throw error;
        return out;
      }
    } else {
      const { data: woIdx } = await optional('witness_organizations', witnessOrganizationsIndex, signal);
      if (!woIdx) return out;
      for (const wk of cleanKeys) {
        for (const l of woIdx.byWitnessKey.get(wk) ?? []) rawLinks.push(l);
      }
    }
    if (!rawLinks.length) return out;
    const orgMap = new Map<string, any>();
    const orgIds = [...new Set(rawLinks.map(l => normalizeOrgId(l.org_id)).filter(Boolean))];
    if (ctx.orgRecord) {
      await Promise.all(orgIds.map(async oid => {
        try {
          const rec = await awaitShared(ctx.orgRecord!(oid), signal);
          if (rec) orgMap.set(oid, normalizeOrganization(rec));
        } catch (error) {
          signal?.throwIfAborted();
          if (ctx.requireCompleteRelations || error instanceof ArchiveReleaseChangedError) throw error;
        }
      }));
    } else {
      const { data: orgsIdx } = await optional('organizations', organizationsIndex, signal);
      if (orgsIdx) {
        for (const oid of orgIds) {
          const rec = orgsIdx.byId.get(oid);
          if (rec) orgMap.set(oid, rec);
        }
      }
    }
    for (const r of rawLinks) {
      const wk = String(r.witness_key ?? '').trim();
      const orgId = normalizeOrgId(r.org_id);
      if (!wk || !orgId) continue;
      const org = orgMap.get(orgId);
      pushMap(out, wk.toLowerCase(), {
        ...r,
        org_id: orgId,
        witness_key: wk,
        display_name: org?.display_name ?? null,
        kind: org?.kind ?? null,
        taxonomy_parent: org?.taxonomy_parent ?? null,
        taxonomy_category: org?.taxonomy_category ?? null,
      });
    }
    return out;
  };

  const membersIndex = () => memoized('members', async () => {
    const rows = (await entity('members')).map(normalizeMember), byBioguide = new Map<string, any>(), byDocRow = new Map<number, any[]>();
    rows.sort((a: any, b: any) => (b.list_rows.length - a.list_rows.length) || (b.appearances.length - a.appearances.length) || String(a.name ?? '').localeCompare(String(b.name ?? '')));
    for (const m of rows) {
      if (m.bioguide_id) byBioguide.set(m.bioguide_id.toLowerCase(), m);
      for (const r of m.list_rows) pushMap(byDocRow, r, m);
    }
    return { rows, byBioguide, byDocRow };
  });

  const rostersIndex = () => memoized('rosters', async () => {
    const rows = (await entity('rosters')).map(normalizeRoster), byCommitteeKey = new Map<string, any[]>(), byBioguide = new Map<string, any[]>();
    for (const r of rows) {
      const keys = new Set([r.committee_key, r.system_code, r.committee_key?.replace(/00$/, ''), ...r.subcommittee_keys].filter(Boolean));
      for (const k of keys) pushMap(byCommitteeKey, k, r);
      if (r.bioguide_id) pushMap(byBioguide, String(r.bioguide_id).toLowerCase(), r);
    }
    return { rows, byCommitteeKey, byBioguide };
  });

  const billsIndex = () => memoized('bills', async () => {
    const [rawBills, memIdx] = await Promise.all([
      entity('bills'),
      files.has('members.parquet') ? membersIndex().catch(() => ({ byBioguide: new Map() })) : Promise.resolve({ byBioguide: new Map() }),
    ]);
    const rows = rawBills.map(raw => {
      const b = normalizeBill(raw);
      const sponsorBio = b.sponsor_bioguide_id ? String(b.sponsor_bioguide_id).toLowerCase() : '';
      const mem = sponsorBio ? memIdx.byBioguide.get(sponsorBio) : null;
      const amendments = b.amendments.map((a: any) => {
        const abio = a.sponsor_bioguide_id ? String(a.sponsor_bioguide_id).toLowerCase() : '';
        const amem = abio ? memIdx.byBioguide.get(abio) : null;
        return { ...a, sponsor_name: a.sponsor_name ?? amem?.name ?? null };
      });
      return {
        ...b,
        sponsor_member_key: mem?.bioguide_id ?? null,
        sponsor_name: b.sponsor_name ?? mem?.name ?? null,
        sponsor_party: b.sponsor_party ?? mem?.party ?? null,
        sponsor_state: b.sponsor_state ?? mem?.state ?? null,
        amendments,
      };
    });
    rows.sort(sortSubjects);
    const byKey = new Map<string, any>(), bySponsor = new Map<string, any[]>(), byDocRow = new Map<number, any[]>();
    for (const b of rows) {
      if (b.subject_key) byKey.set(b.subject_key.toLowerCase(), b);
      if (b.bill_id) byKey.set(b.bill_id.toLowerCase(), b);
      if (b.sponsor_bioguide_id) pushMap(bySponsor, String(b.sponsor_bioguide_id).toLowerCase(), b);
      for (const r of b.list_rows) pushMap(byDocRow, r, b);
    }
    return { rows, byKey, bySponsor, byDocRow };
  });

  const nominationsIndex = () => memoized('nominations', async () => {
    const rows = (await entity('nominations')).map(normalizeNomination), byKey = new Map<string, any>(), byDocRow = new Map<number, any[]>();
    rows.sort(sortSubjects);
    for (const n of rows) {
      for (const k of [n.subject_key, n.nomination_id, n.citation]) if (k) byKey.set(String(k).toLowerCase(), n);
      for (const r of n.list_rows) pushMap(byDocRow, r, n);
    }
    return { rows, byKey, byDocRow };
  });

  const prepareQuery = async (rawQuery: any) => {
    const { preparedPersonRows, preparedMemberRows, ...query } = rawQuery ?? {};
    const takeWanted = (keys: string[]) => {
      const list = keys.flatMap(k => toFilterList(query[k]));
      for (const k of keys) delete query[k];
      return list;
    };
    const committeeWanted = takeWanted(['committee_keys', 'committee_key', 'committee']);
    const meetingWanted = takeWanted(['meeting_keys', 'event_id', 'hearing', 'meeting']);
    const subjectWanted = takeWanted(['measure_keys', 'subject_keys', 'subject_key', 'subject', 'bill', 'nomination']);
    const witnessWanted = takeWanted(['witness_keys', 'witness_key', 'witness']);
    const personWanted = takeWanted(personFilterKeys);
    const orgWanted = takeWanted(['org_ids', 'org_id', 'org', 'organization_id']);
    const memberWanted = takeWanted(memberFilterKeys);

    const entitySets: Set<number>[] = [];
    if (committeeWanted.length) {
      const wantedLower = new Set(committeeWanted.map(v => v.toLowerCase())), rowSet = new Set<number>();
      for (const key of wantedLower) for (const r of rowsForColumn('committee_keys', key)) rowSet.add(r);
      if (!rowSet.size && files.has('meetings.parquet')) {
        const mIdx = await meetingsIndex();
        for (const key of wantedLower) for (const m of mIdx.byCommitteeKey.get(key) ?? []) for (const r of m.list_rows) rowSet.add(r);
      }
      entitySets.push(rowSet);
    }
    if (meetingWanted.length) {
      const wantedLower = new Set(meetingWanted.map(v => v.toLowerCase())), rowSet = new Set<number>();
      for (const key of wantedLower) for (const r of rowsForColumn('meeting_keys', key)) rowSet.add(r);
      if (files.has('meetings.parquet')) {
        const mIdx = await meetingsIndex();
        for (const key of wantedLower) for (const m of mIdx.byEventId.get(key) ?? []) for (const r of m.list_rows) rowSet.add(r);
      }
      entitySets.push(rowSet);
    }
    if (subjectWanted.length) {
      const wantedLower = new Set(subjectWanted.map(v => v.toLowerCase())), rowSet = new Set<number>();
      for (const key of wantedLower) for (const r of rowsForColumn('measure_keys', key)) rowSet.add(r);
      if (files.has('bills.parquet')) {
        const bIdx = await billsIndex();
        for (const key of wantedLower) for (const r of bIdx.byKey.get(key)?.list_rows ?? []) rowSet.add(r);
      }
      if (files.has('nominations.parquet')) {
        const nIdx = await nominationsIndex();
        for (const key of wantedLower) for (const r of nIdx.byKey.get(key)?.list_rows ?? []) rowSet.add(r);
      }
      entitySets.push(rowSet);
    }
    if (witnessWanted.length) {
      const wantedLower = new Set(witnessWanted.map(v => v.toLowerCase())), rowSet = new Set<number>();
      const wIdx = files.has('witnesses.parquet') ? await witnessesIndex() : null;
      const expandedKeys = new Set<string>(wantedLower);
      for (const key of wantedLower) {
        let cur = wIdx?.byKey.get(key);
        if (!cur && ctx.witnessKeyMap) {
          const mapped = await ctx.witnessKeyMap(key);
          if (mapped?.status === 'unambiguous' && mapped.successor) {
            const succ = mapped.successor.toLowerCase();
            expandedKeys.add(succ);
            cur = wIdx?.byKey.get(succ);
          }
        }
        const seen = new Set<string>();
        for (let hop = 0; hop < 4 && cur?.superseded_by; hop++) {
          const sup = String(cur.superseded_by).toLowerCase();
          if (!sup || seen.has(sup)) break;
          seen.add(sup);
          expandedKeys.add(sup);
          cur = wIdx?.byKey.get(sup);
        }
      }
      for (const key of expandedKeys) {
        for (const r of rowsForColumn('witness_keys', key)) rowSet.add(r);
        if (wIdx) for (const r of wIdx.byKey.get(key)?.list_rows ?? []) rowSet.add(r);
      }
      entitySets.push(rowSet);
    }
    if (personWanted.length) {
      const rowSet = new Set<number>();
      for (const rawKey of personWanted) {
        let norm = normalizePersonKey(rawKey);
        // The published search includes only reviewed matches, even when that set is empty.
        const rows = preparedPersonRows?.get(norm);
        if (rows) {
          for (const r of rows) rowSet.add(r);
          continue;
        }
        let rec: any = null;
        if (ctx.personRecord) {
          rec = await ctx.personRecord(norm);
        } else if (files.has('people.parquet')) {
          const pIdx = await peopleIndex();
          rec = pIdx.byKey.get(norm.toLowerCase()) ?? null;
        }
        if (!rec && ctx.personAlias) {
          const alias = await ctx.personAlias(norm);
          if (alias?.status === 'unambiguous' && alias.successor) {
            norm = normalizePersonKey(alias.successor);
            if (ctx.personRecord) {
              rec = await ctx.personRecord(norm);
            } else if (files.has('people.parquet')) {
              const pIdx = await peopleIndex();
              rec = pIdx.byKey.get(norm.toLowerCase()) ?? null;
            }
          }
        }
        if (rec?.bioguide_id === norm && ctx.memberDocumentsAllowed?.(norm)) {
          for (const r of rowsForColumn('bioguide_ids', norm.toLowerCase())) rowSet.add(r);
        }
        const wks: string[] = Array.isArray(rec?.witness_keys) ? rec.witness_keys.map(String) : [];
        for (const wk of wks) for (const r of rowsForColumn('witness_keys', wk)) rowSet.add(r);
        if (files.has('witnesses.parquet')) {
          const wIdx = await witnessesIndex();
          for (const w of wIdx.byPersonKey.get(norm.toLowerCase()) ?? []) for (const r of w.list_rows) rowSet.add(r);
          for (const wk of wks) for (const r of wIdx.byKey.get(wk.toLowerCase())?.list_rows ?? []) rowSet.add(r);
        }
      }
      entitySets.push(rowSet);
    }
    if (orgWanted.length) {
      const rowSet = new Set<number>();
      const { data: woIdx } = ctx.witnessOrgsByOrg ? { data: null } : await optional('witness_organizations', witnessOrganizationsIndex);
      const { data: wIdx } = await optional('witnesses', witnessesIndex);
      for (const rawOrgId of orgWanted) {
        let targetId = normalizeOrgId(rawOrgId);
        if (!targetId) continue;
        let hasDirect = false;
        if (ctx.orgRecord) {
          hasDirect = Boolean(await ctx.orgRecord(targetId));
        } else if (files.has('organizations.parquet')) {
          hasDirect = (await organizationsIndex()).byId.has(targetId);
        }
        if (!hasDirect) {
          const redir = await resolveOrgRedirect(targetId);
          if (redir?.org_id) targetId = normalizeOrgId(redir.org_id);
        }
        const links = ctx.witnessOrgsByOrg
          ? await ctx.witnessOrgsByOrg(targetId)
          : (woIdx?.byOrgId.get(targetId) ?? []);
        for (const link of links) {
          const wk = String(link.witness_key ?? '').toLowerCase();
          if (!wk) continue;
          const evRows = link.event_id ? new Set(rowsForColumn('meeting_keys', String(link.event_id).toLowerCase())) : null;
          const wkRows = rowsForColumn('witness_keys', wk);
          let matched = false;
          if (evRows && evRows.size) {
            for (const r of wkRows) {
              if (evRows.has(r)) { rowSet.add(r); matched = true; }
            }
          }
          if (!matched) {
            for (const r of wkRows) rowSet.add(r);
          }
          const w = wIdx?.byKey.get(wk);
          if (w) {
            const wRows: number[] = Array.isArray(w.list_rows) ? w.list_rows : [];
            for (const r of wRows) {
              if (!evRows || !evRows.size || evRows.has(r)) rowSet.add(r);
            }
          }
        }
      }
      entitySets.push(rowSet);
    }
    if (memberWanted.length) {
      const wantedLower = new Set(memberWanted.map(v => v.toLowerCase())), rowSet = new Set<number>();
      // An empty review is authoritative too. Only unresolved IDs use the raw archive.
      for (const key of wantedLower) {
        const rows = preparedMemberRows?.get(key);
        if (!rows) continue;
        for (const r of rows) rowSet.add(r);
        wantedLower.delete(key);
      }
      for (const key of wantedLower) for (const r of rowsForColumn('bioguide_ids', key)) rowSet.add(r);
      if (wantedLower.size && files.has('members.parquet')) {
        const memIdx = await membersIndex();
        for (const key of wantedLower) for (const r of memIdx.byBioguide.get(key)?.list_rows ?? []) rowSet.add(r);
      }
      if (wantedLower.size && files.has('witnesses.parquet')) {
        const wIdx = await witnessesIndex();
        for (const key of wantedLower) {
          for (const w of [...wIdx.byBioguide.get(key) ?? [], ...wIdx.byMatchedBioguide.get(key) ?? []]) {
            if (verifiedWitnessMember(w)?.bioguide_id.toLowerCase() === key)
              for (const r of w.list_rows) rowSet.add(r);
          }
        }
      }
      entitySets.push(rowSet);
    }
    let allowedRows: Set<number> | null = null;
    for (const set of entitySets) allowedRows = allowedRows === null ? set : new Set([...allowedRows].filter((r: number) => set.has(r)));
    return { query, allowedRows };
  };

  async function getMeeting(chamberOrEventId: any, maybeEventId?: any, signal?: AbortSignal) {
    const actualSignal = maybeEventId instanceof AbortSignal ? maybeEventId : signal;
    actualSignal?.throwIfAborted();
    const hasChamber = maybeEventId !== undefined && !(maybeEventId instanceof AbortSignal);
    const chamberFilter = hasChamber ? String(chamberOrEventId ?? '').trim().toLowerCase() : null;
    const eventKey = String(hasChamber ? maybeEventId : chamberOrEventId).trim();
    if (!eventKey) return null;
    const [mIdx, recordings, committees, witnesses, bills, nominations, coverage, matches, videos] = await Promise.all([
      awaitShared(meetingsIndex(), actualSignal),
      optional('recordings', recordingsIndex, actualSignal),
      optional('committees', committeesIndex, actualSignal),
      optional('witnesses', witnessesIndex, actualSignal),
      optional('bills', billsIndex, actualSignal),
      optional('nominations', nominationsIndex, actualSignal),
      optional('meeting_coverage', () => ctx.meetingCoverage!(eventKey), actualSignal),
      optional('recording_matches', recordingMatchesIndex, actualSignal),
      optional('videos', videosIndex, actualSignal),
    ]);
    const { data: recIdx } = recordings, { data: commIdx } = committees, { data: wIdx } = witnesses;
    const { data: bIdx } = bills, { data: nIdx } = nominations;
    const found = (mIdx.byEventId.get(eventKey.toLowerCase()) ?? []).find((m: any) => !chamberFilter || String(m.chamber ?? '').toLowerCase() === chamberFilter);
    const docRows = rowsForColumn('meeting_keys', eventKey);
    if (!found && !docRows.length) return null;
    const baseMeeting = found ?? normalizeMeeting({
      event_id: eventKey, meeting_key: eventKey,
      chamber: chamberFilter ?? (docRows.length ? value('chambers', docRows[0])?.[0] ?? null : null),
      congress: docRows.length ? value('congress', docRows[0]) : null,
      title: `Hearing ${eventKey}`,
      committee_keys: docRows.length ? value('committee_keys', docRows[0]) ?? [] : [],
      subject_keys: docRows.length ? value('measure_keys', docRows[0]) ?? [] : [],
      list_rows: docRows,
    });
    const recRows = (recIdx?.byEventId.get(eventKey) ?? []).map(r => withVideoDuration(r, videos.data));
    const seenVideoKeys = new Set<string>();
    const dedupedVideos: any[] = [];
    for (const v of baseMeeting.videos) {
      const vk = String(v.video_key || v.url || v.video_id || v.title || v.name || '');
      if (vk && seenVideoKeys.has(vk)) continue;
      if (vk) seenVideoKeys.add(vk);
      dedupedVideos.push(withVideoDuration(v, videos.data));
    }
    const sameRecording = (a: any, b: any) => a.video_key && b.video_key
      ? a.video_key === b.video_key
      : Boolean((a.video_id && a.video_id === b.video_id) || (a.url && a.url === b.url));
    const joined = new Set<any>();
    const publisherVideos = dedupedVideos.filter(v => !recRows.some(r => r.url && sameRecording(v, r))).map(v => {
      const captionRow = v.video_key && recRows.find(r => !r.url && r.video_key === v.video_key);
      if (!captionRow) return v;
      joined.add(captionRow);
      return { ...v, recording_scope: v.recording_scope ?? captionRow.recording_scope ?? null, tracks: [...(v.tracks ?? v.transcripts ?? []), ...captionRow.tracks] };
    });
    const allVideos = [
      ...recRows.filter(r => !joined.has(r)),
      ...publisherVideos,
    ];
    const enrichedCommittees = (baseMeeting.committee_keys.length ? baseMeeting.committee_keys : baseMeeting.committees.map((c: any) => c.committee_key ?? c.system_code)).map((code: string) => {
      const lower = String(code ?? '').toLowerCase(), cat = commIdx?.byCode.get(lower);
      const inline = baseMeeting.committees.find((c: any) => String(c.committee_key ?? c.system_code ?? '').toLowerCase() === lower);
      const resolvedName = cat ? resolveCommitteeHistoricalName(cat, baseMeeting.meeting_date ?? baseMeeting.congress) : (inline?.name ?? lower.toUpperCase());
      return { ...(cat ?? {}), ...(inline ?? {}), committee_key: lower, system_code: lower, name: inline?.name || resolvedName, resolved_name: resolvedName };
    });
    const meetingWitnessKeys: string[] = [
      ...baseMeeting.witnesses.map((w: any) => String(w.witness_key ?? wIdx?.byKey.get(String(w.name_key ?? '').toLowerCase())?.witness_key ?? '')),
      ...(wIdx?.byEventId.get(eventKey) ?? []).map((w: any) => String(w.witness_key ?? '')),
    ].filter(Boolean);
    const meetingOrgLinks = await loadWitnessOrgLinksMap(meetingWitnessKeys, actualSignal);
    const mergedWitnesses: any[] = [], seenWitnessKeys = new Set<string>();
    for (const inlineW of baseMeeting.witnesses) {
      const wKey = String(inlineW.witness_key ?? inlineW.name_key ?? '').toLowerCase(), catW = wIdx?.byKey.get(wKey);
      if (inlineW.superseded_by != null || catW?.superseded_by != null) continue;
      const app = catW?.appearances?.find((a: any) => String(a.event_id ?? a.meeting_key ?? '') === eventKey);
      const listRows = uniqueInts([...(Array.isArray(inlineW.list_rows) ? inlineW.list_rows : []), ...(Array.isArray(app?.list_rows) ? app.list_rows : []), ...(catW ? catW.list_rows.filter((r: number) => (value('meeting_keys', r) ?? []).map(String).includes(eventKey)) : [])]);
      if (wKey) seenWitnessKeys.add(wKey);
      if (catW?.witness_key) seenWitnessKeys.add(catW.witness_key.toLowerCase());
      const resolvedWKey = String(inlineW.witness_key ?? catW?.witness_key ?? '').toLowerCase();
      const orgLinks = resolvedWKey ? enrichWitnessOrgLinks(meetingOrgLinks.get(resolvedWKey) ?? [], eventKey) : [];
      mergedWitnesses.push({
        ...(catW ?? {}), ...inlineW, witness_key: inlineW.witness_key ?? catW?.witness_key ?? null, bioguide_id: inlineW.bioguide_id ?? catW?.bioguide_id ?? null,
        organization: inlineW.organization ?? catW?.organization ?? null, position: inlineW.position ?? catW?.position ?? null,
        org_links: orgLinks,
        panel: inlineW.panel ?? app?.panel ?? null, panel_order: inlineW.panel_order ?? inlineW.panel ?? app?.panel ?? null,
        display_order: inlineW.display_order ?? null, list_rows: listRows, documents: listRows.map(row),
      });
    }
    for (const catW of wIdx?.byEventId.get(eventKey) ?? []) {
      if (catW.superseded_by != null || seenWitnessKeys.has(catW.witness_key.toLowerCase())) continue;
      for (const app of catW.appearances) {
        if (app.superseded_by != null || String(app.event_id ?? app.meeting_key ?? '') !== eventKey) continue;
        const listRows = uniqueInts([...app.list_rows, ...catW.list_rows.filter((r: number) => (value('meeting_keys', r) ?? []).map(String).includes(eventKey))]);
        const orgLinks = enrichWitnessOrgLinks(meetingOrgLinks.get(catW.witness_key.toLowerCase()) ?? [], eventKey);
        mergedWitnesses.push({
          ...catW, ...app, witness_key: catW.witness_key, name: catW.name,
          organization: app.organization ?? catW.organization, position: app.position ?? catW.position,
          org_links: orgLinks,
          panel: app.panel ?? catW.panel ?? null, panel_order: app.panel_order ?? app.panel ?? null,
          list_rows: listRows, documents: listRows.map(row),
        });
      }
    }
    mergedWitnesses.sort((a, b) => {
      const pa = Number(a.panel_order ?? a.panel ?? 999), pb = Number(b.panel_order ?? b.panel ?? 999);
      if (Number.isFinite(pa) && Number.isFinite(pb) && pa !== pb) return pa - pb;
      const da = Number(a.display_order ?? 999), db = Number(b.display_order ?? 999);
      if (Number.isFinite(da) && Number.isFinite(db) && da !== db) return da - db;
      return String(a.name ?? '').localeCompare(String(b.name ?? ''));
    });
    const unlistedSubjectByKey = new Map<string, any>();
    for (const u of baseMeeting.unlisted_subjects ?? []) {
      if (u?.subject_key) unlistedSubjectByKey.set(String(u.subject_key).toLowerCase(), u);
    }
    const allSubjectKeys = [...new Set([
      ...baseMeeting.subject_keys,
      ...(baseMeeting.unlisted_subjects ?? []).map((u: any) => u?.subject_key),
      ...baseMeeting.list_rows.flatMap((r: number) => value('measure_keys', r) ?? []),
    ].map(String).filter(Boolean))];
    const subjects = allSubjectKeys.map(sk => {
      const lower = sk.toLowerCase();
      const baseSub = bIdx?.byKey.get(lower) ?? nIdx?.byKey.get(lower) ?? { kind: /^(?:\d+-)?pn-/i.test(sk) ? 'nomination' : 'bill', subject_key: sk, title: null, list_rows: rowsForColumn('measure_keys', sk) };
      const unlisted = unlistedSubjectByKey.get(lower);
      return unlisted ? { ...baseSub, listing_status: 'no_longer_listed', last_listed_on: unlisted.last_listed_on, unlisted_since: unlisted.unlisted_since } : baseSub;
    });
    // An older release can still show observations under their exact original package.
    // These belong to the package and are separate from the hearing's recording associations.
    const legacyPackageObservations = [...new Set(baseMeeting.transcripts.map((t: any) => t.package_id))]
      .flatMap(packageId => {
        const observations = matches.data?.byPackageId.get(String(packageId));
        return observations?.length ? [{ package_id: packageId, observations }] : [];
      });
    return {
      ...baseMeeting, subject_keys: allSubjectKeys, subjects, committees: enrichedCommittees,
      recordings: recRows, videos: allVideos, witnesses: mergedWitnesses, documents: baseMeeting.list_rows.map(row),
      relation_states: { recordings: recordings.state, committees: committees.state, witnesses: witnesses.state,
        bills: bills.state, nominations: nominations.state, coverage: coverage.state, videos: videos.state },
      recording_observations: matches.data?.byEventId.get(eventKey) ?? [],
      original_package_observations: legacyPackageObservations,
      recording_associations_state: matches.state === 'ready' && !matches.data?.hasLinks ? 'missing' : matches.state,
      coverage: Object.fromEntries((coverage.data ?? []).map(item => [item.aspect, item.state])),
    };
  }

  async function getCommittee(committeeKey: string, options: any = {}, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const clean = String(committeeKey ?? '').trim().toLowerCase();
    if (!clean) return null;
    const [commIdx, rostIdx, mIdx, memIdx] = await Promise.all([
      committeesIndex(),
      rostersIndex(),
      meetingsIndex(),
      files.has('members.parquet') ? membersIndex().catch(() => ({ byBioguide: new Map() })) : Promise.resolve({ byBioguide: new Map() }),
    ]);
    const found = commIdx.byCode.get(clean), canonicalKey = found?.committee_key ?? clean;
    const subcommittees = commIdx.subcommitteesByParent.get(canonicalKey) ?? [];
    const explicitSubs = Array.isArray(found?.subcommittees) && found.subcommittees.length ? found.subcommittees : subcommittees;
    const relatedKeys = new Set([canonicalKey, ...subcommittees.map((s: any) => s.committee_key)]);
    const docRows = uniqueInts([...relatedKeys].flatMap(k => rowsForColumn('committee_keys', k)));
    const documents = recentCommitteeDocuments(ctx, docRows);
    const seenMeetingEvents = new Set<string>(), normMeetings: any[] = [];
    for (const k of relatedKeys) for (const m of mIdx.byCommitteeKey.get(k) ?? []) {
      const ev = String(m.event_id);
      if (!seenMeetingEvents.has(ev)) { seenMeetingEvents.add(ev); normMeetings.push(m); }
    }
    normMeetings.sort((a: any, b: any) => (b.meeting_date ?? '').localeCompare(a.meeting_date ?? '') || String(b.event_id).localeCompare(String(a.event_id)));
    const rosterLookupKeys = new Set([
      canonicalKey,
      String(found?.system_code ?? '').toLowerCase(),
      String(found?.thomas_id ?? '').toLowerCase(),
      canonicalKey.replace(/00$/, ''),
    ].filter(Boolean));
    const seenRosterEntries = new Set<string>();
    const rawRosters: any[] = [];
    for (const rk of rosterLookupKeys) {
      for (const r of rostIdx.byCommitteeKey.get(rk) ?? []) {
        const dedupKey = `${String(r.bioguide_id ?? r.name ?? '').toLowerCase()}:${r.congress ?? ''}`;
        if (!seenRosterEntries.has(dedupKey)) {
          seenRosterEntries.add(dedupKey);
          const mem = r.bioguide_id ? memIdx.byBioguide.get(String(r.bioguide_id).toLowerCase()) : null;
          const termState = mem?.terms?.find((t: any) => Number(t.congress) === Number(r.congress))?.state;
          rawRosters.push({
            ...r,
            name: r.name ?? mem?.name ?? r.bioguide_id,
            party: r.party ?? mem?.party ?? null,
            state: r.state ?? termState ?? mem?.state ?? null,
          });
        }
      }
    }
    const chairByCongress = new Map<any, string>();
    for (const r of rawRosters) {
      const roleStr = String(r.role ?? r.title ?? '');
      if (r.party && /chair/i.test(roleStr) && !/vice|sub|ranking/i.test(roleStr)) {
        chairByCongress.set(r.congress, r.party);
      }
    }
    const normRosters = rawRosters.map((r: any) => {
      const chairParty = chairByCongress.get(r.congress);
      const majority = r.majority ?? (chairParty && r.party ? r.party === chairParty : null);
      const role = (!r.role && majority === false && r.rank_in_party === 1) ? 'Ranking Member' : r.role;
      return { ...r, majority, role, title: r.title ?? role };
    }).sort((a: any, b: any) =>
      (Number(b.congress ?? 0) - Number(a.congress ?? 0))
      || ((a.majority === true ? 0 : a.majority === false ? 1 : 2) - (b.majority === true ? 0 : b.majority === false ? 1 : 2))
      || ((a.rank_in_party ?? 999) - (b.rank_in_party ?? 999))
      || ((a.title ? 0 : 1) - (b.title ? 0 : 1))
      || String(a.name ?? '').localeCompare(String(b.name ?? '')));
    const congresses = [...new Set(normRosters.map((r: any) => r.congress).filter((c: any) => c != null))].sort((a: any, b: any) => b - a);
    const activeCongress = options?.congress != null && options.congress !== '' ? Number(options.congress) : (congresses[0] ?? null);
    const activeRoster = activeCongress != null ? normRosters.filter((r: any) => r.congress === activeCongress) : normRosters;
    const parent = found?.parent_key ? commIdx.byCode.get(found.parent_key) ?? null : null;
    if (!found && !docRows.length && !normMeetings.length && !normRosters.length) return null;
    const base = found ?? normalizeCommittee({ committee_key: canonicalKey, system_code: canonicalKey, name: canonicalKey.toUpperCase(), current_name: canonicalKey.toUpperCase() });
    const resolvedName = resolveCommitteeHistoricalName(base, options?.date ?? options?.congress);
    return {
      ...base, resolved_name: resolvedName || base.current_name, parent, subcommittees: explicitSubs, roster: activeRoster,
      all_rosters: normRosters, roster_congresses: congresses, active_congress: activeCongress,
      hearings: normMeetings, hearing_count: base.hearing_count || normMeetings.length,
      doc_count: docRows.length || base.doc_count, list_rows: docRows, documents,
    };
  }

  function witnessProfileDocument(document: any, witnesses: Map<string, any>, personKey: string) {
    if (!personKey || !document.document_kind?.includes('witness-biography')) return document;
    const sources = (document.witness_keys ?? []).map((key: string) => witnesses.get(String(key).toLowerCase()));
    if (!sources.some((source: any) => source?.person_key === personKey)) return document;
    const names = new Set(sources.map((source: any) => String(source?.name ?? '').trim().toLowerCase()));
    if (names.size !== 1 || names.has('')) return document;
    return {...document, recorded_biography_name: [...names][0]};
  }

  async function getWitness(witnessKey: string, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const clean = String(witnessKey ?? '').trim().toLowerCase();
    if (!clean) return null;
    const [wIdx, mIdx, memIdx] = await Promise.all([
      witnessesIndex(), meetingsIndex(), membersIndex(),
    ]);
    let found = wIdx.byKey.get(clean);
    let redirectedFrom: string | null = null;
    if (!found && ctx.witnessKeyMap) {
      const mapped = await ctx.witnessKeyMap(clean);
      if (mapped && !mapped.successor) return { witness_key: clean, retired: mapped };
      if (mapped) {
        found = wIdx.byKey.get(mapped.successor!.toLowerCase());
        if (!found) throw new Error('Witness key map successor is not published.');
        redirectedFrom = clean;
      }
    }
    if (!found) {
      const matchingMeetings = mIdx.rows.filter((m: any) => m.witnesses.some((w: any) => String(w.witness_key ?? w.name_key ?? w.name ?? '').toLowerCase() === clean));
      const colRows = rowsForColumn('witness_keys', clean);
      if (!matchingMeetings.length && !colRows.length) return null;
      const sampleW = matchingMeetings[0]?.witnesses?.find((w: any) => String(w.witness_key ?? w.name_key ?? w.name ?? '').toLowerCase() === clean) ?? {};
      found = normalizeWitness({
        ...sampleW, witness_key: sampleW.witness_key ?? witnessKey, name: sampleW.name ?? witnessKey,
        appearances: matchingMeetings.map((m: any) => ({
          event_id: m.event_id, chamber: m.chamber, congress: m.congress, meeting_date: m.meeting_date, title: m.title,
          list_rows: m.list_rows.filter((r: number) => (value('witness_keys', r) ?? []).map((k: any) => String(k).toLowerCase()).includes(clean)),
        })),
        list_rows: colRows,
      });
    }
    const resolvedWitnessKey = String(found.witness_key ?? clean).toLowerCase();
    const rawOrgLinks = (await loadWitnessOrgLinksMap([resolvedWitnessKey], signal)).get(resolvedWitnessKey) ?? [];
    const biographyCandidates = new Set<number>();
    const enrichedAppearances = found.appearances.map((a: any) => {
      const evKey = String(a.event_id ?? a.meeting_key ?? '').toLowerCase();
      const pkgKey = String(a.package_id ?? '').toLowerCase();
      const {pkg,m} = appearanceContext(mIdx, evKey, pkgKey, a.occasion);
      if (found.person_key) {
        for (const index of m?.list_rows ?? []) {
          if (value('document_kind', index)?.includes('witness-biography')) biographyCandidates.add(index);
        }
      }
      const committeeKeys = (Array.isArray(a.committee_keys) && a.committee_keys.length)
        ? a.committee_keys
        : (m?.committee_keys?.length ? m.committee_keys : (pkg?.committee_keys ?? []));
      return {
        ...(pkg ? { title: pkg.title, meeting_date: pkg.meeting_date, chamber: pkg.chamber, congress: pkg.congress, committee_keys: pkg.committee_keys } : {}),
        ...(m ? { title: m.title, meeting_date: m.meeting_date, chamber: m.chamber, congress: m.congress, committee_keys: m.committee_keys } : {}),
        ...a,
        name: a.name ?? found.name,
        event_id: a.event_id ?? m?.event_id ?? pkg?.event_id ?? null,
        meeting_date: a.meeting_date ?? m?.meeting_date ?? pkg?.meeting_date ?? null,
        chamber: a.chamber ?? m?.chamber ?? pkg?.chamber ?? null,
        congress: a.congress ?? m?.congress ?? pkg?.congress ?? null,
        meeting_title: a.title ?? m?.title ?? pkg?.title ?? null,
        committee_keys: committeeKeys,
        org_links: enrichWitnessOrgLinks(rawOrgLinks, a.event_id ?? m?.event_id ?? null),
        list_rows: uniqueInts([...(a.list_rows ?? []), ...(pkg?.list_rows ?? [])]),
      };
    });
    const witnessDocRows = uniqueInts([
      ...found.list_rows,
      ...enrichedAppearances.flatMap((a: any) => a.list_rows ?? []),
    ]);
    const documentRows = new Map(witnessDocRows.map(index => [index, witnessProfileDocument(row(index), wIdx.byKey, found.person_key)]));
    const recordedName = String(found.name ?? '').trim().toLowerCase();
    for (const index of biographyCandidates) {
      if (documentRows.has(index)) continue;
      const document = witnessProfileDocument(row(index), wIdx.byKey, found.person_key);
      if (document.recorded_biography_name === recordedName) documentRows.set(index, document);
    }
    const named = witnessMember(found);
    const member = named ? memIdx.byBioguide.get(named.bioguide_id.toLowerCase()) ?? null : null;
    return { ...found, org_links: rawOrgLinks, list_rows: [...documentRows.keys()], appearances: enrichedAppearances, hearings: enrichedAppearances, member, member_name_matched: Boolean(member && named?.name_matched),
      documents: [...documentRows.values()], redirected_from: redirectedFrom };
  }

  async function getPerson(personKey: string, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const norm = normalizePersonKey(personKey);
    if (!norm) return null;
    let rawPerson = ctx.personRecord
      ? await ctx.personRecord(norm)
      : (files.has('people.parquet') ? (await peopleIndex()).byKey.get(norm.toLowerCase()) ?? null : null);
    let redirectedFrom: string | null = null;
    if (!rawPerson && ctx.personAlias) {
      const alias = await ctx.personAlias(norm);
      if (alias && (alias.status !== 'unambiguous' || !alias.successor)) {
        return { person_key: norm, retired: alias };
      }
      if (alias && alias.successor) {
        redirectedFrom = norm;
        const targetNorm = normalizePersonKey(alias.successor);
        rawPerson = ctx.personRecord
          ? await ctx.personRecord(targetNorm)
          : (files.has('people.parquet') ? (await peopleIndex()).byKey.get(targetNorm.toLowerCase()) ?? null : null);
        if (!rawPerson) throw new Error('Person alias successor is not published.');
      }
    }
    if (!rawPerson) return null;
    const base = normalizePerson(rawPerson);
    const [{ data: wIdx }, { data: mIdx }] = await Promise.all([
      optional('witnesses', witnessesIndex, signal),
      optional('meetings', meetingsIndex, signal),
    ]);
    const seenWitnessKeys = new Set<string>(), witnessRows: any[] = [];
    const addWitnessRow = (w: any) => {
      if (!w || w.superseded_by != null) return;
      const wk = String(w.witness_key ?? '').toLowerCase();
      if (!wk || seenWitnessKeys.has(wk)) return;
      seenWitnessKeys.add(wk);
      witnessRows.push(w);
    };
    for (const wk of base.witness_keys) addWitnessRow(wIdx?.byKey.get(wk.toLowerCase()));
    for (const w of wIdx?.byPersonKey.get(base.person_key.toLowerCase()) ?? []) addWitnessRow(w);
    const personOrgLinks = await loadWitnessOrgLinksMap(witnessRows.map(w => String(w.witness_key ?? '')), signal);

    const directoryEvidence = witnessRows.filter(w => isWitnessReference(w));
    const appearances = witnessRows.flatMap((w: any) => {
      if (isWitnessReference(w)) return [];
      const apps = w.appearances.length ? w.appearances : [{
        event_id: w.event_id, occasion: w.occasion, package_id: w.package_id,
        rank: w.rank, credentials: w.credentials,
        position: w.position, organization: w.organization, listing_status: w.listing_status,
        last_listed_on: w.last_listed_on, unlisted_since: w.unlisted_since, list_rows: w.list_rows,
      }];
      return apps.map((a: any) => {
        const evKey = String(a.event_id ?? a.meeting_key ?? '').toLowerCase();
        const pkgKey = String(a.package_id ?? '').toLowerCase();
        const {pkg,m} = appearanceContext(mIdx, evKey, pkgKey, a.occasion);
        const committeeKeys = (Array.isArray(a.committee_keys) && a.committee_keys.length)
          ? a.committee_keys
          : (m?.committee_keys?.length ? m.committee_keys : (pkg?.committee_keys ?? []));
        return {
          ...(pkg ? { title: pkg.title, meeting_date: pkg.meeting_date, chamber: pkg.chamber, congress: pkg.congress, committee_keys: pkg.committee_keys } : {}),
          ...(m ? { title: m.title, meeting_date: m.meeting_date, chamber: m.chamber, congress: m.congress, committee_keys: m.committee_keys } : {}),
          ...a,
          event_id: a.event_id ?? m?.event_id ?? pkg?.event_id ?? null,
          meeting_date: a.meeting_date ?? m?.meeting_date ?? pkg?.meeting_date ?? null,
          chamber: a.chamber ?? m?.chamber ?? pkg?.chamber ?? null,
          congress: a.congress ?? m?.congress ?? pkg?.congress ?? null,
          witness_key: w.witness_key,
          name: w.name,
          witness_type: a.witness_type ?? w.witness_type,
          page_url: a.page_url ?? w.page_url ?? null,
          statement_document_urls: w.statement_document_urls,
          statement_document_reviews: w.statement_document_reviews,
          rank: a.rank ?? w.rank ?? null,
          credentials: a.credentials ?? w.credentials ?? null,
          position: a.position ?? w.position ?? null,
          organization: a.organization ?? w.organization ?? null,
          listing_status: a.listing_status ?? w.listing_status ?? 'listed',
          last_listed_on: a.last_listed_on ?? w.last_listed_on ?? null,
          unlisted_since: a.unlisted_since ?? w.unlisted_since ?? null,
          meeting_title: a.title ?? m?.title ?? pkg?.title ?? null,
          committee_keys: committeeKeys,
          org_links: enrichWitnessOrgLinks(personOrgLinks.get(String(w.witness_key ?? '').toLowerCase()) ?? [], a.event_id ?? m?.event_id ?? null),
          list_rows: uniqueInts([...(a.list_rows ?? []), ...(pkg?.list_rows ?? [])]),
        };
      });
    }).sort((a: any, b: any) =>
      String(b.meeting_date ?? '').localeCompare(String(a.meeting_date ?? ''))
      || String(b.event_id ?? '').localeCompare(String(a.event_id ?? ''))
      || String(a.witness_key ?? '').localeCompare(String(b.witness_key ?? '')));

    const personOrgLinksMap = new Map<string, any>();
    for (const w of witnessRows) {
      for (const l of personOrgLinks.get(String(w.witness_key ?? '').toLowerCase()) ?? []) {
        const key = `${l.org_id}:${l.field ?? ''}:${l.raw_text ?? ''}`;
        if (!personOrgLinksMap.has(key)) personOrgLinksMap.set(key, l);
      }
    }
    const allListRows = uniqueInts([
      ...base.list_rows,
      ...witnessRows.flatMap((w: any) => w.list_rows),
      ...appearances.flatMap((a: any) => a.list_rows ?? []),
      ...(base.bioguide_id && base.bioguide_id === base.person_key && ctx.memberDocumentsAllowed?.(base.person_key)
        ? rowsForColumn('bioguide_ids', base.bioguide_id.toLowerCase()) : []),
    ]);
    return {
      ...base,
      org_links: [...personOrgLinksMap.values()],
      directory_evidence: directoryEvidence,
      appearances,
      hearings: appearances,
      list_rows: allListRows,
      documents: allListRows.map(index => wIdx ? witnessProfileDocument(row(index), wIdx.byKey, base.person_key) : row(index)),
      redirectedFrom,
      redirected_from: redirectedFrom,
    };
  }

  async function getOrganization(orgId: string, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const clean = normalizeOrgId(orgId);
    if (!clean) return null;
    let rawOrg = ctx.orgRecord
      ? await ctx.orgRecord(clean)
      : (files.has('organizations.parquet') ? (await organizationsIndex()).byId.get(clean) ?? null : null);
    let redirectedFrom: string | null = null;
    if (!rawOrg) {
      const redir = await resolveOrgRedirect(clean);
      if (redir) {
        if (!redir.org_id) return { org_id: clean, retired: redir };
        redirectedFrom = clean;
        const targetId = normalizeOrgId(redir.org_id);
        rawOrg = ctx.orgRecord
          ? await ctx.orgRecord(targetId)
          : (files.has('organizations.parquet') ? (await organizationsIndex()).byId.get(targetId) ?? null : null);
        if (!rawOrg) throw new Error('Organization redirect successor is not published.');
      }
    }
    if (!rawOrg) return null;
    const base = normalizeOrganization(rawOrg);
    const [
      { data: orgsIdx },
      { data: orgIdsIdx },
      { data: woIdx },
      { data: wIdx },
      { data: mIdx },
    ] = await Promise.all([
      (ctx.orgChildren && (ctx.orgRecord || !base.parent_org_id)) ? Promise.resolve({ state: 'ready' as const, data: null }) : optional('organizations', organizationsIndex, signal),
      ctx.orgExternalIds ? Promise.resolve({ state: 'ready' as const, data: null }) : optional('organization_ids', organizationIdsIndex, signal),
      ctx.witnessOrgsByOrg ? Promise.resolve({ state: 'ready' as const, data: null }) : optional('witness_organizations', witnessOrganizationsIndex, signal),
      optional('witnesses', witnessesIndex, signal),
      optional('meetings', meetingsIndex, signal),
    ]);
    const externalIds = ctx.orgExternalIds
      ? ((await awaitShared(ctx.orgExternalIds(base.org_id), signal)) ?? []).map((r: any) => ({ ...r, org_id: base.org_id, scheme: String(r.scheme ?? ''), value: String(r.value ?? '') }))
      : (orgIdsIdx?.byOrgId.get(base.org_id) ?? []);
    const parentOrg = base.parent_org_id
      ? (ctx.orgRecord ? await awaitShared(ctx.orgRecord(base.parent_org_id), signal) : orgsIdx?.byId.get(base.parent_org_id) ?? null)
      : null;
    const childOrgs = ctx.orgChildren
      ? ((await awaitShared(ctx.orgChildren(base.org_id), signal)) ?? []).map(normalizeOrganization)
      : (orgsIdx?.byParent.get(base.org_id) ?? []);
    const links = ctx.witnessOrgsByOrg
      ? ((await awaitShared(ctx.witnessOrgsByOrg(base.org_id), signal)) ?? [])
      : (woIdx?.byOrgId.get(base.org_id) ?? []);
    const directoryEvidence = links.map((link: any) => wIdx?.byKey.get(String(link.witness_key).toLowerCase()))
      .filter((w: any) => isWitnessReference(w));
    const appearances = links.filter((link: any) =>
      !isWitnessReference(wIdx?.byKey.get(String(link.witness_key).toLowerCase()))
    ).map((link: any) => {
      const wkLower = String(link.witness_key ?? '').toLowerCase();
      let w = wIdx?.byKey.get(wkLower) ?? null;
      const visited = new Set<string>();
      while (w?.superseded_by != null) {
        const succ = String(w.superseded_by).toLowerCase();
        if (visited.has(succ)) break;
        visited.add(succ);
        w = wIdx?.byKey.get(succ) ?? w;
      }
      const linkEvKey = String(link.event_id ?? '').toLowerCase();
      const app = (linkEvKey
        ? w?.appearances?.find((a: any) => String(a.event_id ?? a.meeting_key ?? '').toLowerCase() === linkEvKey)
        : undefined) ?? w?.appearances?.[0];
      const effectiveEvKey = String(link.event_id ?? app?.event_id ?? app?.meeting_key ?? w?.event_id ?? '').toLowerCase();
      const pkgKey = String(app?.package_id ?? w?.package_id ?? '').toLowerCase();
      const {pkg,m} = appearanceContext(mIdx, effectiveEvKey, pkgKey, app?.occasion ?? w?.occasion);
      const committeeKeys = (Array.isArray(app?.committee_keys) && app.committee_keys.length)
        ? app.committee_keys
        : (m?.committee_keys?.length ? m.committee_keys : (pkg?.committee_keys ?? []));
      const evRows = effectiveEvKey ? new Set(rowsForColumn('meeting_keys', effectiveEvKey)) : null;
      const witnessColRows = rowsForColumn('witness_keys', wkLower).filter(r => !evRows || !evRows.size || evRows.has(r));
      const appListRows = uniqueInts([
        ...(app?.list_rows ?? []),
        ...(!app?.list_rows?.length && Array.isArray(w?.list_rows) ? w.list_rows.filter((r: number) => !evRows || !evRows.size || evRows.has(r)) : []),
        ...witnessColRows,
      ]);
      return {
        witness_key: link.witness_key,
        witness_type: w?.witness_type ?? null,
        occasion: app?.occasion ?? w?.occasion ?? null,
        witness_name: w?.name ?? null,
        person_key: w?.person_key ?? null,
        source: wIdx?.byKey.get(wkLower)?.source ?? null,
        ...(!effectiveEvKey && !pkgKey && w?.page_url ? {page_url:w.page_url} : {}),
        package_id: app?.package_id ?? w?.package_id ?? null,
        event_id: link.event_id ?? app?.event_id ?? app?.meeting_key ?? w?.event_id ?? m?.event_id ?? null,
        field: link.field ?? null,
        raw_text: link.raw_text ?? null,
        string_key: link.string_key ?? null,
        bag_key: link.bag_key ?? null,
        role: link.role ?? null,
        confidence: link.confidence ?? null,
        decision_id: link.decision_id ?? null,
        position: app?.position ?? w?.position ?? null,
        organization: app?.organization ?? w?.organization ?? link.raw_text ?? null,
        meeting_date: app?.meeting_date ?? m?.meeting_date ?? pkg?.meeting_date ?? null,
        chamber: app?.chamber ?? m?.chamber ?? pkg?.chamber ?? null,
        congress: app?.congress ?? m?.congress ?? pkg?.congress ?? null,
        meeting_title: app?.title ?? m?.title ?? pkg?.title ?? null,
        committee_keys: committeeKeys,
        list_rows: appListRows,
      };
    }).sort((a: any, b: any) =>
      String(b.meeting_date ?? '').localeCompare(String(a.meeting_date ?? ''))
      || String(b.event_id ?? '').localeCompare(String(a.event_id ?? ''))
      || String(a.witness_key ?? '').localeCompare(String(b.witness_key ?? ''))
      || String(a.field ?? '').localeCompare(String(b.field ?? '')));

    const allListRows = uniqueInts([
      ...appearances.flatMap((a: any) => a.list_rows ?? []),
    ]);
    return {
      ...base,
      organization_ids: externalIds,
      parent_org: parentOrg ? normalizeOrganization(parentOrg) : null,
      child_orgs: childOrgs,
      directory_evidence: directoryEvidence,
      appearances,
      hearings: appearances,
      list_rows: allListRows,
      documents: allListRows.map(row),
      redirectedFrom,
      redirected_from: redirectedFrom,
    };
  }

  async function getMember(bioguideId: string, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const clean = String(bioguideId ?? '').trim().toLowerCase();
    if (!clean) return null;
    const [memIdx, rostIdx, wIdx, mIdx, bIdx, commIdx] = await Promise.all([membersIndex(), rostersIndex(), witnessesIndex(), meetingsIndex(), billsIndex(), committeesIndex()]);
    // The publisher's Bioguide rows, then the archive's name matches of this Member (ct-kw85), each appearance marked.
    const witnessRecords = [
      ...(wIdx.byBioguide.get(clean) ?? []).filter(w => w.superseded_by == null),
      ...(wIdx.byMatchedBioguide.get(clean) ?? []).filter(w => w.superseded_by == null)
        .map(w => ({ ...w, appearances: w.appearances.map((a: any) => ({ ...a, name_matched: w.match_basis !== 'publisher_id' })) })),
    ];
    const found = memIdx.byBioguide.get(clean), rawRosterEntries = rostIdx.byBioguide.get(clean) ?? [], sponsoredBills = bIdx.bySponsor.get(clean) ?? [], colRows = rowsForColumn('bioguide_ids', clean);
    if (!found && !rawRosterEntries.length && !witnessRecords.length && !colRows.length && !sponsoredBills.length) return null;
    const rosterEntries = rawRosterEntries.map((r: any) => {
      const c = commIdx.byCode.get(r.committee_key) ?? commIdx.byCode.get(`${r.committee_key}00`);
      return { ...r, committee_key: c?.committee_key ?? r.committee_key, name: r.name && r.name !== found?.name ? r.name : (c?.current_name ?? null) };
    });
    const base = found ?? normalizeMember({
      bioguide_id: bioguideId.toUpperCase(), name: rawRosterEntries[0]?.name ?? witnessRecords[0]?.name ?? bioguideId.toUpperCase(),
      party: rawRosterEntries[0]?.party ?? null, state: rawRosterEntries[0]?.state ?? null,
      committees: rosterEntries.map((r: any) => ({ committee_key: r.committee_key, system_code: r.system_code, congress: r.congress, role: r.role, rank_in_party: r.rank_in_party })),
      appearances: witnessRecords.flatMap((w: any) => w.appearances),
      list_rows: uniqueInts([...colRows, ...witnessRecords.flatMap((w: any) => w.list_rows)]),
    });
    const allListRows = uniqueInts([...base.list_rows, ...witnessRecords.flatMap((w: any) => w.list_rows)]);
    const seenEvents = new Set<string>(), hearings: any[] = [];
    for (const app of [...base.appearances, ...witnessRecords.flatMap((w: any) => w.appearances)]) {
      const ev = String(app.event_id ?? app.meeting_key ?? '');
      if (ev && seenEvents.has(ev)) continue;
      if (ev) seenEvents.add(ev);
      const m = (mIdx.byEventId.get(ev.toLowerCase()) ?? [])[0];
      hearings.push({ ...(m ?? {}), ...app, ...memberHearingContext(app, m) });
    }
    const documents = allListRows.map(row);
    const document_hearings = memberDocumentHearings({hearings, documents}, key => mIdx.byEventId.get(key)?.[0]);
    return { ...base, roster_entries: rosterEntries, witness_records: witnessRecords, sponsored_bills: sponsoredBills, hearings, document_hearings, list_rows: allListRows, documents };
  }

  const resolveSubjectRecord = async (subjectKey: string, indexLoader: () => Promise<{ byKey: Map<string, any> }>, signal?: AbortSignal) => {
    signal?.throwIfAborted();
    const clean = String(subjectKey ?? '').trim().toLowerCase();
    if (!clean) return null;
    const sIdx = await awaitShared(indexLoader(), signal);
    const found = sIdx.byKey.get(clean);
    if (!found) return null;
    const { data: mIdx } = await optional('meetings', meetingsIndex, signal);
    const canonical = found.subject_key.toLowerCase(), seenEvents = new Set<string>(), normMeetings: any[] = [];
    for (const m of [...(mIdx?.bySubjectKey.get(canonical) ?? []), ...(mIdx?.bySubjectKey.get(clean) ?? [])]) {
      const ev = String(m.event_id);
      if (!seenEvents.has(ev)) { seenEvents.add(ev); normMeetings.push(m); }
    }
    for (const ev of found.meeting_keys) {
      const m = mIdx?.byEventId.get(String(ev).toLowerCase())?.[0];
      if (m && !seenEvents.has(String(m.event_id))) { seenEvents.add(String(m.event_id)); normMeetings.push(m); }
    }
    const meetingKeys = [...new Set([...found.meeting_keys, ...normMeetings.map((m: any) => String(m.event_id))])];
    return { ...found, meeting_keys: meetingKeys, hearings: normMeetings, documents: found.list_rows.map(row) };
  };

  const getBill = (subjectKey: string, signal?: AbortSignal) => resolveSubjectRecord(subjectKey, billsIndex, signal);
  const getNomination = (subjectKey: string, signal?: AbortSignal) => resolveSubjectRecord(subjectKey, nominationsIndex, signal);

  async function getSubject(subjectKey: string, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const clean = String(subjectKey ?? '').trim();
    if (!clean) return null;
    const isNom = /^(?:\d+-)?pn[- ]?\d/i.test(clean);
    if (!isNom) {
      const bill = await getBill(clean, signal);
      if (bill) return bill;
    }
    const nomination = await getNomination(clean, signal);
    if (nomination) return nomination;
    const lower = clean.toLowerCase(), docRows = rowsForColumn('measure_keys', lower);
    const { data: mIdx } = await optional('meetings', meetingsIndex, signal);
    const seenEvents = new Set<string>(), hearings: any[] = [];
    for (const m of [...(mIdx?.bySubjectKey.get(lower) ?? []), ...docRows.flatMap(r => mIdx?.byDocRow.get(r) ?? [])]) {
      const ev = String(m.event_id);
      if (!seenEvents.has(ev)) { seenEvents.add(ev); hearings.push(m); }
    }
    if (!docRows.length && !hearings.length) return null;
    const congMatch = /^(\d+)-/.exec(clean);
    return {
      kind: isNom ? ('nomination' as const) : ('bill' as const), subject_key: clean,
      bill_id: isNom ? undefined : clean, nomination_id: isNom ? clean : undefined,
      congress: congMatch ? Number(congMatch[1]) : (docRows.length ? value('congress', docRows[0]) : null),
      title: null, status: null, committees: [...new Set(docRows.flatMap(r => value('committee_keys', r) ?? []))],
      cbo_estimates: [], votes: [], floor_votes: [], amendments: [], amendment_count: 0,
      related_bills: [], public_law_number: null, nominees: null, meeting_keys: hearings.map((m: any) => String(m.event_id)), hearings,
      list_rows: docRows, documents: docRows.map(row),
    };
  }

  const witnessDirectory = () => memoized('witness_directory', async () => {
    const hasPeople = files.has('people.parquet');
    const [witnesses, people] = await Promise.all([
      entity('witnesses', directoryColumns.witnesses),
      hasPeople ? entity('people', directoryColumns.people) : Promise.resolve([]),
    ]);
    return createWitnessDirectory(witnesses, people, undefined, {
      mode: hasPeople ? 'people' : 'records',
      documentRows: key => rowsForColumn('witness_keys', key),
      documentScope: row => {
        const chambers = value('chambers',row) ?? [];
        const congress = value('congress',row);
        return {
          congress:congress == null ? null : Number(congress),
          chamber:chambers.length===1 ? String(chambers[0]).toLowerCase() : null,
          committee_keys:(value('committee_keys',row) ?? []).map((k:any)=>String(k).toLowerCase()),
          events:(value('meeting_keys',row) ?? []).map(String),
        };
      },
      packageSummary,
    });
  });

  async function listEntities(kind: string, options: any = {}, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const offset = Math.max(0, Number(options.offset) || 0);
    const limit = options[publishAllDirectoryRows] ? Number.MAX_SAFE_INTEGER : Math.min(1000, Math.max(1, Number(options.limit) || 100));
    const text = String(options.q ?? options.text ?? '').trim().toLowerCase();
    const rawCong = options.congress, congressFilter = rawCong != null && rawCong !== '' && rawCong !== 'all' ? Number(rawCong) : null;
    const chamberFilter = options.chamber && options.chamber !== 'all' ? String(options.chamber).toLowerCase() : null;
    const committeeFilter = options.committee ? String(options.committee).toLowerCase() : null;
    if (kind === 'witness_directory') {
      const directory = await awaitShared(witnessDirectory(), signal);
      const filters = {text, congress: congressFilter, chamber: chamberFilter, committee: committeeFilter};
      if (directory.needsMeetings(filters)) {
        await awaitShared(memoized('witness_directory_scope', async () => {
          directory.applyMeetingScopes(await entity('meetings', directoryColumns.meetings));
          return true;
        }), signal);
      }
      const page=directory.page(filters, offset, limit);
      if(options[publishAllDirectoryRows])Object.defineProperty(page,publishAllDirectoryRows,{value:directory.publicationGroups()});
      return page;
    }
    let items: any[] = [];
    switch (kind) {
      case 'meetings': items = (await meetingsIndex()).rows; break;
      case 'witnesses': items = (await witnessesIndex()).currentRows; break;
      case 'people': items = (await peopleIndex()).rows; break;
      case 'organizations': {
        const [orgs, orgIds] = await Promise.all([
          optional('organizations', organizationsIndex, signal),
          optional('organization_ids', organizationIdsIndex, signal),
        ]);
        items = (orgs.data?.rows ?? []).map((o: any) => ({
          ...o,
          organization_ids: orgIds.data?.byOrgId.get(o.org_id) ?? [],
        }));
        break;
      }
      case 'recordings': {
        const [recordings, videos] = await Promise.all([recordingsIndex(), optional('videos', videosIndex, signal)]);
        items = recordings.rows.map(r => withVideoDuration(r, videos.data));
        break;
      }
      case 'committees': items = (await committeesIndex()).rows; break;
      case 'members': items = (await membersIndex()).rows; break;
      case 'rosters': items = (await rostersIndex()).rows; break;
      case 'bills': items = (await billsIndex()).rows; break;
      case 'nominations': items = (await nominationsIndex()).rows; break;
      case 'subjects': {
        const [bIdx, nIdx] = await Promise.all([billsIndex(), nominationsIndex()]);
        items = [...bIdx.rows, ...nIdx.rows].sort(sortSubjects);
        break;
      }
      default: throw new Error(`Unknown archive entity kind: ${kind}`);
    }
    const filtered = items.filter((item: any) => {
      if (congressFilter != null && kind !== 'committees' && kind !== 'organizations') {
        if (Array.isArray(item.terms) && item.terms.length) {
          const matchesTerm = item.terms.some((t: any) =>
            Number(t?.congress) === congressFilter
            || (t?.start_year && t.start_year <= congressFilter * 2 + 1788 && (t.end_year ?? 9999) >= congressFilter * 2 + 1787));
          if (!matchesTerm) return false;
        } else if (item.congress != null) {
          if (Number(item.congress) !== congressFilter) return false;
        } else if (Array.isArray(item.appearances) && item.appearances.length) {
          if (!item.appearances.some((a: any) => Number(a?.congress) === congressFilter)) return false;
        } else {
          return false;
        }
      }
      if (chamberFilter && kind !== 'organizations') {
        if (Array.isArray(item.terms) && item.terms.length) {
          if (!item.terms.some((t: any) => String(t?.chamber ?? '').toLowerCase() === chamberFilter)) return false;
        } else if (item.chamber) {
          if (String(item.chamber).toLowerCase() !== chamberFilter) return false;
        } else if (Array.isArray(item.appearances) && item.appearances.length) {
          if (!item.appearances.some((a: any) => String(a?.chamber ?? '').toLowerCase() === chamberFilter)) return false;
        } else {
          return false;
        }
      }
      if (committeeFilter && kind !== 'organizations') {
        const keys = [
          item.committee_key, item.system_code, item.parent_key,
          ...(Array.isArray(item.committee_keys) ? item.committee_keys : []),
          ...(Array.isArray(item.committees) ? item.committees.map((c: any) => typeof c === 'string' ? c : (c?.committee_key ?? c?.system_code)) : []),
          ...(Array.isArray(item.appearances) ? item.appearances.flatMap((a: any) => Array.isArray(a?.committee_keys) ? a.committee_keys : []) : []),
        ].filter(Boolean).map((k: any) => String(k).toLowerCase());
        if (!keys.includes(committeeFilter)) return false;
      }
      if (text) {
        const hay = directorySearchText(kind,item);
        if (!hay.includes(text)) return false;
      }
      return true;
    });
    return { total: filtered.length, rows: filtered.slice(offset, offset + limit), offset, next: offset + limit < filtered.length ? offset + limit : null };
  }

  async function openDocument(indexOrKey: number | string, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const index = typeof indexOrKey === 'string' && !/^\d+$/.test(indexOrKey) ? await ctx.resolve(indexOrKey) : Number(indexOrKey);
    if (index === null || !Number.isSafeInteger(index) || index < 0 || index >= count) throw new Error('Archive document not found.');
    const [entry, versions, meetings, recordings, committees, witnesses, members, bills, nominations] = await Promise.all([
      ctx.entry(index, signal), ctx.versions(index, signal),
      optional('meetings', meetingsIndex, signal), optional('recordings', recordingsIndex, signal),
      optional('committees', committeesIndex, signal), optional('witnesses', witnessesIndex, signal),
      optional('members', membersIndex, signal), optional('bills', billsIndex, signal),
      optional('nominations', nominationsIndex, signal),
    ]);
    const { data: mIdx } = meetings, { data: recIdx } = recordings, { data: commIdx } = committees;
    const { data: wIdx } = witnesses, { data: memIdx } = members, { data: bIdx } = bills, { data: nIdx } = nominations;
    const doc = entry.document, seenMeetingEvents = new Set<string>(), docMeetings: any[] = [];
    const addMeeting = (m: any) => {
      const ev = String(m.event_id);
      if (!seenMeetingEvents.has(ev)) { seenMeetingEvents.add(ev); docMeetings.push({ ...m, recordings: recIdx?.byEventId.get(ev) ?? [] }); }
    };
    for (const mk of doc.meeting_keys ?? []) for (const m of mIdx?.byEventId.get(String(mk).toLowerCase()) ?? []) addMeeting(m);
    for (const m of mIdx?.byDocRow.get(index) ?? []) addMeeting(m);

    const docCommitteeKeys = new Set([...(doc.committee_keys ?? []).map((k: any) => String(k).toLowerCase()), ...docMeetings.flatMap((m: any) => (m.committee_keys ?? []).map((k: any) => String(k).toLowerCase()))]);
    const seenCommitteeKeys = new Set<string>(), docCommittees: any[] = [];
    for (const ck of docCommitteeKeys) {
      const c = commIdx?.byCode.get(ck);
      if (c && !seenCommitteeKeys.has(c.committee_key)) {
        seenCommitteeKeys.add(c.committee_key);
        docCommittees.push({ ...c, resolved_name: resolveCommitteeHistoricalName(c, doc.document_date ?? doc.congress) });
      }
    }

    const docSubjectKeys = new Set([...(doc.measure_keys ?? []).map((k: any) => String(k).toLowerCase()), ...docMeetings.flatMap((m: any) => (m.subject_keys ?? []).map((k: any) => String(k).toLowerCase()))]);
    const seenSubjects = new Set<string>(), docSubjects: any[] = [];
    const addSubject = (s: any) => { if (s && !seenSubjects.has(String(s.subject_key).toLowerCase())) { seenSubjects.add(String(s.subject_key).toLowerCase()); docSubjects.push(s); } };
    for (const sk of docSubjectKeys) addSubject(bIdx?.byKey.get(sk));
    for (const b of bIdx?.byDocRow.get(index) ?? []) addSubject(b);
    for (const sk of docSubjectKeys) addSubject(nIdx?.byKey.get(sk));
    for (const n of nIdx?.byDocRow.get(index) ?? []) addSubject(n);

    const seenWitnesses = new Set<string>(), docWitnesses: any[] = [];
    const addWitness = (w: any) => {
      const visited = new Set<string>();
      while (w?.superseded_by != null) {
        const successor = String(w.superseded_by).toLowerCase();
        if (visited.has(successor)) return;
        visited.add(successor);
        w = wIdx?.byKey.get(successor);
      }
      if (!w) return;
      const key = String(w.witness_key).toLowerCase();
      if (!seenWitnesses.has(key)) { seenWitnesses.add(key); docWitnesses.push(w); }
    };
    for (const wk of doc.witness_keys ?? []) addWitness(wIdx?.byKey.get(String(wk).toLowerCase()));
    for (const w of wIdx?.byDocRow.get(index) ?? []) addWitness(w);

    const seenMembers = new Set<string>(), docMembers: any[] = [];
    const addMember = (m: any) => { if (m && !seenMembers.has(String(m.bioguide_id).toLowerCase())) { seenMembers.add(String(m.bioguide_id).toLowerCase()); docMembers.push(m); } };
    for (const bio of doc.bioguide_ids ?? []) addMember(memIdx?.byBioguide.get(String(bio).toLowerCase()));
    for (const m of memIdx?.byDocRow.get(index) ?? []) addMember(m);

    return {
      ...entry, versions, meetings: docMeetings, committees: docCommittees, subjects: docSubjects,
      witnesses: docWitnesses, members: docMembers,
      relation_states: { meetings: meetings.state, recordings: recordings.state, committees: committees.state,
        witnesses: witnesses.state, members: members.state, bills: bills.state, nominations: nominations.state },
    };
  }

  async function topOrganizationsByTopic(options: { topic?: string; congress?: string | number; limit?: number; includeIdentifiers?: boolean } = {}, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const topic = String(options.topic ?? '').trim();
    if (!topic) {
      return { state: 'ready' as const, topic: '', matchedDocuments: 0, matchedHearings: 0, totalOrgs: 0, rows: [] };
    }
    if (!files.has('organizations.parquet') || !files.has('witness_organizations.parquet')) {
      return { state: 'unavailable' as const, topic, matchedDocuments: 0, matchedHearings: 0, totalOrgs: 0, rows: [], reason: 'Organizations are not published in this release.' };
    }
    const lowerTopic = topic.toLowerCase();
    const rawCong = options.congress;
    const congressFilter = rawCong != null && rawCong !== '' && rawCong !== 'all' ? Number(rawCong) : null;
    const limit = Math.min(50, Math.max(1, Number(options.limit) || 20));

    const [{ data: mIdx }, { data: woIdx }, { data: orgsIdx }, { data: orgIdsIdx }, { data: wIdx }] = await Promise.all([
      optional('meetings', meetingsIndex, signal),
      optional('witness_organizations', witnessOrganizationsIndex, signal),
      optional('organizations', organizationsIndex, signal),
      options.includeIdentifiers === false ? Promise.resolve({data:null}) : optional('organization_ids', organizationIdsIndex, signal),
      optional('witnesses', witnessesIndex, signal),
    ]);
    if (!woIdx || !orgsIdx) {
      return { state: 'unavailable' as const, topic, matchedDocuments: 0, matchedHearings: 0, totalOrgs: 0, rows: [], reason: 'Organizations could not be loaded.' };
    }

    const matchedWitnesses = new Set<string>();
    const witnessDocs = new Map<string, Set<number>>();
    let matchedDocuments = 0;
    for (let i = 0; i < count; i++) {
      if (value('hidden', i)) continue;
      if (congressFilter != null && Number(value('congress', i)) !== congressFilter) continue;
      const hay = `${value('title', i) ?? ''} ${value('filename', i) ?? ''} ${(value('measure_keys', i) ?? []).join(' ')}`.toLowerCase();
      if (!hay.includes(lowerTopic)) continue;
      matchedDocuments++;
      for (const wk of value('witness_keys', i) ?? []) {
        const cleanWk = String(wk ?? '').trim().toLowerCase();
        if (!cleanWk) continue;
        matchedWitnesses.add(cleanWk);
        let set = witnessDocs.get(cleanWk);
        if (!set) { set = new Set(); witnessDocs.set(cleanWk, set); }
        set.add(i);
      }
    }

    let matchedHearings = 0;
    const matchedEvents = new Set<string>();
    for (const m of mIdx?.rows ?? []) {
      if (congressFilter != null && Number(m.congress) !== congressFilter) continue;
      if (!String(m.title ?? '').toLowerCase().includes(lowerTopic)) continue;
      matchedHearings++;
      const ev = String(m.event_id ?? '');
      if (ev) matchedEvents.add(ev);
      for (const wk of m.witness_keys ?? []) {
        const cleanWk = String(wk ?? '').trim().toLowerCase();
        if (cleanWk) matchedWitnesses.add(cleanWk);
      }
      for (const w of wIdx?.byEventId.get(ev) ?? []) {
        if (w.superseded_by != null) continue;
        const cleanWk = String(w.witness_key ?? '').trim().toLowerCase();
        if (cleanWk) matchedWitnesses.add(cleanWk);
      }
    }

    const byOrg = new Map<string, {
      org: any;
      witnessKeys: Set<string>;
      eventIds: Set<string>;
      docRows: Set<number>;
      sampleHearings: Map<string, string>;
    }>();
    for (const wk of matchedWitnesses) {
      for (const link of woIdx.byWitnessKey.get(wk) ?? []) {
        const org = orgsIdx.byId.get(link.org_id);
        if (!org) continue;
        let bucket = byOrg.get(org.org_id);
        if (!bucket) {
          bucket = { org, witnessKeys: new Set(), eventIds: new Set(), docRows: new Set(), sampleHearings: new Map() };
          byOrg.set(org.org_id, bucket);
        }
        bucket.witnessKeys.add(wk);
        const w = wIdx?.byKey.get(wk);
        const ev = String(link.event_id ?? w?.event_id ?? '');
        if (ev) {
          bucket.eventIds.add(ev);
          if (bucket.sampleHearings.size < 3 && !bucket.sampleHearings.has(ev)) {
            const m = mIdx?.byEventId.get(ev)?.[0];
            if (m?.title) bucket.sampleHearings.set(ev, m.title);
          }
        }
        for (const r of witnessDocs.get(wk) ?? []) bucket.docRows.add(r);
      }
    }

    const rows = [...byOrg.values()]
      .map(b => ({
        ...b.org,
        organization_ids: orgIdsIdx?.byOrgId.get(b.org.org_id) ?? [],
        matching_appearances: b.witnessKeys.size,
        matching_hearings: b.eventIds.size,
        matching_documents: b.docRows.size,
        sample_hearings: [...new Set(b.sampleHearings.values())],
        hearing_examples: Array.from(b.sampleHearings, ([id, title]) => ({id, title})),
      }))
      .sort((a, b) =>
        (b.matching_appearances - a.matching_appearances)
        || (b.matching_hearings - a.matching_hearings)
        || (b.matching_documents - a.matching_documents)
        || (b.appearance_count - a.appearance_count)
        || String(a.display_name ?? '').localeCompare(String(b.display_name ?? '')));

    return {
      state: 'ready' as const,
      topic,
      matchedDocuments,
      matchedHearings,
      totalOrgs: rows.length,
      rows: rows.slice(0, limit),
    };
  }

  return { prepareQuery, getMeeting, getCommittee, getWitness, getPerson, getOrganization, getMember, getBill, getNomination, getSubject, listEntities, openDocument, topOrganizationsByTopic };
}
