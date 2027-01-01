import {HearingMaterials} from './HearingMaterials.tsx';
import {meetingStatusLabel} from './hearing-resources.ts';
import {normalizePersonKey} from '../reader/witness-labels.ts';
import {useEffect, useState} from 'react';
import {RequestMessage, useRequest} from '../view/request-state.tsx';
import type {RelationState} from '../reader/archive-entities.ts';
import {witnessLabel} from '../reader/archive-entities.ts';
import {RelationNotice} from './ArchiveRows.tsx';
import {relatedEditionTitle} from '../reader/edition-title.ts';
import {dateLabels, recoveryLabel, savedCopy} from '../reader/archive-display.ts';
import {formatLabel} from './ArchiveFormats.tsx';
import {
  cleanIdentityNote,
  effectiveFormat,
  formatBytes,
  formatSubject,
  presentDocument,
  spicyGovBillUrl,
  type CommitteeCatalogInput,
} from './archive-metadata.ts';
import {ArchiveRows, PublicLink, day, siteBase} from './ArchiveRows.tsx';
import {trackAction} from '../telemetry.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {validUrl} from '../browse/provenance.ts';
import {CitableReceipt} from './CitableReceipt.tsx';
import {HearingDetail} from './HearingDetail.tsx';
import {CommitteeDetail} from './CommitteeDetail.tsx';
import {WitnessDetail} from './WitnessDetail.tsx';
import {PersonDetail} from './PersonDetail.tsx';
import {OrganizationDetail} from './OrganizationDetail.tsx';
import {MemberDetail} from './MemberDetail.tsx';
import {SubjectDetail} from './SubjectDetail.tsx';
import {InlineCitationText, CitationPreviewLayer} from './InlineCitationText.tsx';
import {BillRedlinePreview} from './BillRedlinePreview.tsx';
import {
  normalizeInlineCitations,
  parseMarkParam,
  parseMarkUnitParam,
  resolveMarkRange,
  sliceCitationsForWindow,
  type InlineCitationRef,
  type OffsetUnit,
} from './inline-citations.ts';

export {
  ArchiveRows,
  HearingDetail,
  CommitteeDetail,
  WitnessDetail,
  PersonDetail,
  OrganizationDetail,
  MemberDetail,
  SubjectDetail,
  InlineCitationText,
  CitationPreviewLayer,
  BillRedlinePreview,
  siteBase,
};

export const keyHex=(value: any)=>typeof value==='string'?value:[...value].map((v:number)=>v.toString(16).padStart(2,'0')).join('');
const mediaTypes:Record<string,string>={
  pdf:'application/pdf',
  xml:'application/xml',
  html:'text/html',
  json:'application/json',
  txt:'text/plain',
  text:'text/plain',
  zip:'application/zip',
  doc:'application/msword',
  docx:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
};
export const bodyDetail=(record:any,format:string)=>{
  const fmt=String(format??'').toLowerCase();
  return {saved_body:record.body,saved_suffix:record.suffix,saved_bytes:record.size??record.bytes,saved_media_type:mediaTypes[fmt]??'application/octet-stream'};
};

function CopyLink({detail,label,rawBase,onOpenSaved,primary=false}:{detail:any;label:string;rawBase:string;onOpenSaved:(detail:any)=>void;primary?:boolean}){
  const saved=savedCopy(detail,rawBase),unpack=detail.saved_suffix==='.gz'&&!saved.compressedDownload;
  const size=formatBytes(detail.saved_bytes);
  const itemId=detail?.link_key?keyHex(detail.link_key):detail?.saved_body?keyHex(detail.saved_body).slice(0,16):'';
  return <span className={primary?'archive-copy-link archive-copy-link-primary':'archive-copy-link'}>
    <a href={saved.url} target="_blank" rel="noreferrer" download={saved.compressedDownload||undefined}
      onClick={event=>{
        trackAction({
          surface:'archive',
          route_template:'/archive/document',
          action_name:'open_proof',
          item_id:itemId,
        });
        if(unpack){event.preventDefault();onOpenSaved(detail);}
      }}>{label}{saved.compressedDownload?' — compressed download (over 100 MB unpacked)':''}</a>
    {size&&<span className="archive-copy-size"> ({size})</span>}
  </span>;
}

const declarationLabels: Record<string, string> = {
  description: 'Description', published_time: 'Page published', modified_time: 'Page updated',
  section: 'Publisher section', declared_url: 'Publisher-declared address',
  declared_type: 'Publisher page type', site_name: 'Publisher site',
};

type LoadSelectedText = (index: number, signal: AbortSignal) => Promise<string>;

function SelectedText({
  expanded,
  index,
  load,
  citations,
  mark,
  markText,
  markUnit,
}: {
  expanded: boolean;
  index: number;
  load: LoadSelectedText;
  citations?: readonly InlineCitationRef[];
  mark?: string | null;
  markText?: string | null;
  markUnit?: string | null;
}) {
  const [state, retry] = useRequest(signal => load(index, signal), [index], expanded, {
    surface: 'archive',
    routeTemplate: '/archive/document',
    actionName: 'selected_text',
  });
  if (!expanded) return null;
  if (state.status !== 'ready') {
    return <RequestMessage state={state} retry={retry} noun="selected text"/>;
  }
  const hasRichCitations = (citations && citations.length > 0) || Boolean(mark);
  const resolvedMarkUnit: OffsetUnit = parseMarkUnitParam(markUnit) ?? 'auto';
  return hasRichCitations
    ? <InlineCitationText body={state.value} refs={citations} mark={mark} markText={markText} markOffsetUnit={resolvedMarkUnit}/>
    : <p style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{state.value}</p>;
}

type LoadPageMetadata = (index: number, signal: AbortSignal) => Promise<any[]>;

function PublisherDeclarations({index, load, expanded}: {index: number; load: LoadPageMetadata; expanded: boolean}) {
  const [state, retry] = useRequest(signal => load(index, signal), [index], expanded, {
    surface: 'archive',
    routeTemplate: '/archive/document',
    actionName: 'page_metadata',
  });
  if (!expanded) return null;
  if (state.status !== 'ready') return <RequestMessage state={state} retry={retry} noun="publisher evidence"/>;
  const declarations = state.value;
  return declarations.length ? <ul>{declarations.map((item: any) => <li key={JSON.stringify([item.path, item.context_url])}>
    <strong>{declarationLabels[item.field] ?? item.field}</strong>{' '}{item.value}{item.selected ? ' (selected)' : ''}
    {item.precision ? <span> · {item.precision}</span> : null}
    {item.context_url ? <p>Capture address <PublicLink url={item.context_url}/></p> : null}
    {item.resolved ? <p>Resolved address <PublicLink url={item.resolved}/></p> : null}
    <p className="archive-source-meta">{item.format}{' '}<code>{item.path}</code></p>
  </li>)}</ul> : null;
}

function PublisherPage({entry, original, onSelectedText, onPageMetadata, mark, markText, markUnit}: {
  entry: any; original: React.ReactNode; onSelectedText?: LoadSelectedText; onPageMetadata?: LoadPageMetadata; mark?: string | null; markText?: string | null; markUnit?: string | null;
}) {
  const {detail, releaseId, document} = entry;
  const content = detail.main_content;
  const parsedMark = parseMarkParam(mark);
  const resolvedMarkUnit: OffsetUnit = parseMarkUnitParam(markUnit) ?? 'auto';
  const snippetText = typeof content?.snippet === 'string' ? content.snippet : '';
  // F1/F7: Attempt exact direct excerpt resolution (without quote-fallback relocation)
  // in the declared coordinate unit so supplementary chars, quote mismatches, & post-excerpt marks expand cleanly.
  const excerptResolvedMark = parsedMark && snippetText
    ? resolveMarkRange(parsedMark, markText, snippetText, resolvedMarkUnit, {allowQuoteFallback: false})
    : null;
  const markUnresolvedInExcerpt = Boolean(parsedMark && !excerptResolvedMark);
  const canAutoExpandForMark = Boolean(markUnresolvedInExcerpt && content?.text_available && onSelectedText);

  const [expanded, setExpanded] = useState(() => canAutoExpandForMark);
  const [evidenceOpen, setEvidenceOpen] = useState(false);

  useEffect(() => {
    if (canAutoExpandForMark) setExpanded(true);
  }, [canAutoExpandForMark]);

  // Additive optional consumer boundary: current document-page-metadata.sql emits
  // `main_content.{snippet,text_sha256,text_available}`; `citations` activates
  // automatically once producers attach rendition-bound occurrence arrays.
  const rawContentCitations = Array.isArray(content?.citations)
    ? content.citations
    : (Array.isArray(detail?.citations) ? detail.citations : []);
  const textSha = typeof content?.text_sha256 === 'string' ? content.text_sha256 : null;
  const fullTextCitations: InlineCitationRef[] = normalizeInlineCitations(rawContentCitations, {
    expectedField: ['body', 'text', 'selected_text'],
    expectedSha256: textSha,
    requireFieldMatch: true,
    requireDigestMatch: Boolean(textSha),
    requireCitationText: true,
  });
  // Map full-text coordinates onto the displayed excerpt window (in declared code-point unit) and drop refs outside it.
  const excerptCitations: InlineCitationRef[] = snippetText
    ? sliceCitationsForWindow(
        normalizeInlineCitations(rawContentCitations, {
          expectedField: ['snippet', 'body', 'text', 'selected_text'],
          expectedSha256: textSha,
          requireFieldMatch: true,
          requireDigestMatch: Boolean(textSha),
          requireCitationText: true,
        }),
        0,
        snippetText,
        {offsetUnit: 'codepoints', requireCitationText: true},
      )
    : [];
  const labels = detail.publisher_labels ?? [];
  const hasMarkedTextArea = Boolean(snippetText) || Boolean(content?.text_available && onSelectedText) || Boolean(parsedMark);
  const hasEvidence = detail.description || detail.published_on || detail.modified_on || labels.length ||
    content?.selector || content?.reading_status === 'partial' || content?.evidence_limited ||
    content?.text_available || Boolean(parsedMark) ||
    ['fallback', 'failed', 'unreadable'].includes(content?.outcome);
  if (!hasEvidence) return null;

  return <section>
    <h3>Publisher page</h3>
    {detail.description ? <p>{detail.description}</p> : null}
    {detail.published_on ? <p><strong>Page published</strong>{' '}{day(detail.published_on)}</p> : null}
    {detail.modified_on ? <p><strong>Page updated</strong>{' '}{day(detail.modified_on)}</p> : null}
    {labels.length ? <p><strong>Publisher sections</strong>{' '}{labels.join(', ')}</p> : null}
    {hasMarkedTextArea ? <section>
      <h4>Publisher-marked text</h4>
      {!expanded ? (
        snippetText ? (
          (excerptCitations.length > 0 || Boolean(mark))
            ? <InlineCitationText
                body={snippetText}
                refs={excerptCitations}
                mark={mark}
                markText={markText}
                markOffsetUnit={resolvedMarkUnit}
                allowMarkQuoteFallback={false}
              />
            : <p style={{whiteSpace: 'pre-wrap'}}>{snippetText}</p>
        ) : (
          parsedMark ? (
            <p role="status" className="archive-source-meta" data-citation-mark-unavailable>
              Linked passage highlight ({mark}) is unavailable because selected text is absent.
            </p>
          ) : null
        )
      ) : null}
      {content?.text_available && onSelectedText ? <>
        <button type="button" className="explorer-button" aria-expanded={expanded} onClick={() => {
          const next = !expanded;
          if (next) {
            trackAction({
              surface: 'archive',
              route_template: '/archive/document',
              action_name: 'expand_text',
              item_id: detail?.link_key ? keyHex(detail.link_key) : '',
            });
          }
          setExpanded(next);
        }}>
          {expanded ? 'Hide selected text' : 'Read selected text'}
        </button>
        <SelectedText expanded={expanded} index={document.list_row} load={onSelectedText} citations={fullTextCitations} mark={mark} markText={markText} markUnit={markUnit}/>
      </> : original}
    </section> : null}
    <details className="archive-provenance-details" onToggle={event => setEvidenceOpen(event.currentTarget.open)}>
      <summary>Publisher declarations and evidence</summary>
      {original}
      {releaseId ? <p>Archive release <code>{releaseId}</code></p> : null}
      {detail.saved_body ? <p>Saved body SHA-256 <code>{keyHex(detail.saved_body)}</code></p> : null}
      {content?.reader_version ? <p>HTML reading version <code>{content.reader_version}</code></p> : null}
      {content?.selector ? <p>Marked element <code>{content.selector}</code></p> : null}
      {content?.text_sha256 ? <p>Selected text SHA-256 <code>{content.text_sha256}</code></p> : null}
      {content?.outcome === 'fallback' ? <p>Read the full page in the original saved copy.</p> : null}
      {content?.facts_limited ? <p>The HTML reading exceeded the publisher metadata size limit.</p>
        : content?.reading_status === 'partial' ? <p>The HTML reading recovered part of the publisher metadata.</p> : null}
      {content?.evidence_limited ? <p>Some publisher evidence exceeded the detail size limit.</p> : null}
      {content?.outcome === 'unreadable' ? <p>The HTML reader could not process this saved page.{' '}
        {content.reason ? <>Reason <code>{content.reason}</code>.{' '}</> : null}
        {content.decision_id ? <>Decision <code>{content.decision_id}</code>.</> : null}
      </p> : null}
      {content?.outcome === 'failed' ? <p>The archive could not complete the HTML reading.</p> : null}
      {onPageMetadata ? <PublisherDeclarations expanded={evidenceOpen} index={document.list_row} load={onPageMetadata}/> : null}
    </details>
  </section>;
}

export function ArchiveDetail({
  entry,
  meetings=[],
  meetingDetails=[],
  relationStates={},
  versions=[],
  committees=[],
  subjects=[],
  witnesses=[],
  members=[],
  committeesCatalog,
  rawBase,
  onSelect,
  onHearing,
  onMeasure,
  onSubject,
  onCommittee,
  onWitness,
  onPerson,
  onMember,
  onOpenSaved,
  onSelectedText,
  onPageMetadata,
  mark,
  markText,
  markUnit,
}:{
  entry:any;
  meetings?:any[];
  meetingDetails?:any[];
  relationStates?:Record<string, RelationState>;
  versions?:any[];
  committees?:any[];
  subjects?:any[];
  witnesses?:any[];
  members?:any[];
  committeesCatalog?:CommitteeCatalogInput;
  rawBase:string;
  onSelect:(row:number)=>void;
  onHearing:(key:string)=>void;
  onMeasure?:(key:string)=>void;
  onSubject?:(key:string)=>void;
  onCommittee?:(key:string)=>void;
  onWitness?:(key:string)=>void;
  onPerson?:(key:string)=>void;
  onMember?:(bioguideId:string)=>void;
  onOpenSaved:(detail:any)=>void;
  onSelectedText?:LoadSelectedText;
  onPageMetadata?:LoadPageMetadata;
  mark?:string|null;
  markText?:string|null;
  markUnit?:string|null;
}){
  const {document,detail,sources,recoveries}=entry,labels=dateLabels(document,detail);
  const catalog=committeesCatalog??committees;
  const editionTitle=relatedEditionTitle(document,versions);
  const presented=presentDocument(editionTitle?{...document,edition_title:editionTitle}:document,detail,sources,recoveries,catalog);
  const packageId=typeof detail?.package_id==='string'&&/^(?:(?:CHRG|CRPT|CDOC|CPRT)-[0-9a-z-]+|BILLS-\d{3}(?:hr|s|hjres|sjres|hconres|sconres|hres|sres)\d+[a-z0-9]*)$/i.test(detail.package_id.trim())?detail.package_id.trim():'';
  const primaryFormat=effectiveFormat(document,detail);
  const primaryDetail=primaryFormat!==String(document.format??'').toLowerCase()&&mediaTypes[primaryFormat]
    ?{...detail,saved_media_type:mediaTypes[primaryFormat]}
    :detail;
  const meetingMap=new Map<string,any>();
  for(const item of meetings)meetingMap.set(String(item.event_id),item);
  for(const item of meetingDetails)meetingMap.set(String(item.event_id),item);
  const meetingLabels=new Map([...meetingMap.entries()].map(([k,item])=>[k,item.title||k]));
  const contextLine=[presented.congress,...presented.kinds.filter((kind:string)=>kind!==presented.title)].filter(Boolean).join(' · ');
  const handleSubject=onSubject||onMeasure;

  const subjectMap=new Map<string,any>();
  for(const m of presented.measures)subjectMap.set(m.key,{subject_key:m.key,label:m.label});
  for(const s of subjects){
    const sk=String(s.subject_key??s.bill_id??s.nomination_id??'');
    if(sk)subjectMap.set(sk,{...s,subject_key:sk,label:formatSubject(sk,s)});
  }
  const allMeasures=[...subjectMap.values()];

  const witnessRows:any[]=witnesses.length||relationStates.witnesses==='ready'
    ?witnesses
    :(document.witness_keys??[]).map((wk:string)=>({witness_key:wk}));
  // Two publisher listings can point to one person. Do not collapse namesakes.
  const witnessGroups = new Map<string,any[]>();
  for (const [i,w] of witnessRows.entries()) {
    const person=normalizePersonKey(w.person_key);
    const key=person ? 'person:'+person : 'listing:'+(w.witness_key || w.name_key || i);
    if (!witnessGroups.has(key)) witnessGroups.set(key,[]);
    witnessGroups.get(key)!.push(w);
  }
  const witnessItems=[...witnessGroups.values()];
  const memberItems:any[]=members.length
    ?members
    :(document.bioguide_ids??[]).map((bio:string)=>({bioguide_id:bio,name:bio}));
  const hearingKeys:string[]=[...new Set([
    ...(document.meeting_keys??[]).map(String),
    ...meetingMap.keys(),
  ].filter(Boolean))];

  const namedWitness = presented.generatedTitle && witnessItems.length === 1 && witnessItems[0][0].name
    && document.document_kind?.some((kind:string)=>['testimony-disclosure','witness-truth-in-testimony','biography','witness-biography','testimony','witness-statement'].includes(kind))
    ? witnessLabel(witnessItems[0][0]) : '';
  return <article className="archive-detail" data-archive-detail>
    {document.hidden&&<aside role="note" className="archive-notice"><h2>Removed by review</h2><p>{detail.review_note||'This document was removed from the public list.'}</p>{detail.review_decided_at&&<p>Review decided {day(detail.review_decided_at)}</p>}</aside>}
    <header className="archive-detail-header">
      <p className="archive-detail-context">{contextLine||'Archived congressional document'}</p>
      <h2>{presented.title}{namedWitness && ` — ${namedWitness}`}</h2>
      {editionTitle && <p className="archive-source-meta">Title from linked edition</p>}
      {presented.committeeItems.length>0 && <p className="archive-detail-context">{presented.committeeItems.map((item,i)=><span key={item.code}>
        {i>0 && ' · '}<ExplorerLink tab="committees" field="committee" value={item.code} onOpen={onCommittee}>{item.label}</ExplorerLink>
      </span>)}</p>}
      {presented.subtitle && <details className="archive-source-meta"><summary>Original filename</summary><p>{presented.subtitle}</p></details>}
    </header>
    <div className="archive-dates">
      {labels.document&&<p><strong>Document date:</strong> {labels.document}</p>}
      <p>{labels.capture}</p>
      {presented.printNumber&&<p><strong>Print number:</strong> {presented.printNumber}</p>}
      {packageId&&<p><strong>GovInfo package:</strong> {packageId} · <a href={`https://www.govinfo.gov/app/details/${encodeURIComponent(packageId)}`} target="_blank" rel="noreferrer" onClick={()=>trackAction({surface:'archive',route_template:'/archive/document',action_name:'outbound_source',item_id:'www.govinfo.gov'})}>View on GovInfo</a></p>}
      {allMeasures.length>0&&<p className="archive-dates-measures"><strong>Related legislation:</strong> <span className="archive-measure-list">{allMeasures.map(m=>{
        const key=m.subject_key??m.key;
        const text=m.short_title||m.title?`${m.label} (${m.short_title||m.title})`:m.label;
        const spicyUrl=spicyGovBillUrl(key);
        return <span key={key} className="archive-pill-group">
          {key?<ExplorerLink className="archive-measure-pill" tab="subjects" field="subject" value={key} onOpen={handleSubject}>{text}</ExplorerLink>:<span className="archive-measure-pill">{text}</span>}
          {spicyUrl&&<a className="archive-measure-pill" href={spicyUrl} target="_blank" rel="noreferrer" onClick={()=>trackAction({surface:'archive',route_template:'/archive/document',action_name:'cross_site',item_id:'spicygov.ai'})}>Explore on SpicyGov →</a>}
        </span>;
      })}</span></p>}
      {witnessItems.length>0&&<p className="archive-dates-measures">
        <strong>Witnesses:</strong>{' '}
        <span className="archive-measure-list">
          {witnessItems.map((group,i)=>{
            const w=group[0];
            const person=normalizePersonKey(w.person_key);
            const key=person || w.witness_key || w.name_key;
            const name=w.name ? witnessLabel(w) : w.organization || 'Witness listing '+(i+1);
            const orgs=[...new Set(group.map(row=>row.organization).filter(org=>org && org!==name))];
            const label=orgs.length ? name+' ('+orgs.join(' · ')+')' : name;
            return key
              ?<ExplorerLink key={key} className="archive-measure-pill" tab="witnesses" field={person?'person':'witness'} value={key} onOpen={person?onPerson:onWitness}>{label}</ExplorerLink>
              :<span key={i} className="archive-measure-pill">{label}</span>;
          })}
        </span>
      </p>}
      {memberItems.length>0&&<p className="archive-dates-measures">
        <strong>Members:</strong>{' '}
        <span className="archive-measure-list">
          {memberItems.map((m:any)=>{
            const bio=String(m.bioguide_id??'');
            const label=m.party||m.state?`${m.name||bio} (${[m.party,m.state].filter(Boolean).join('-')})`:(m.name||bio);
            return bio
              ?<ExplorerLink key={bio} className="archive-measure-pill" tab="members" field="member" value={bio} onOpen={onMember}>{label}</ExplorerLink>
              :<span key={bio} className="archive-measure-pill">{label}</span>;
          })}
        </span>
      </p>}
      {labels.removed&&<p className="archive-removed-callout">{labels.removed}</p>}
    </div>
    <PublisherPage key={document.list_row} entry={entry} onSelectedText={onSelectedText} onPageMetadata={onPageMetadata} mark={mark} markText={markText} markUnit={markUnit}
      original={detail.saved_body ? <CopyLink detail={primaryDetail} label="Open original saved page" rawBase={rawBase} onOpenSaved={onOpenSaved}/> : null}/>
    {(Array.isArray(detail?.main_content?.citations) && detail.main_content.citations.length > 0)
      || (Array.isArray(detail?.citations) && detail.citations.length > 0)
      ? <CitationPreviewLayer/>
      : null}
    <section><h3>Saved copies</h3>{detail.saved_body?<><ul><li><CopyLink detail={primaryDetail} label={`Open saved ${formatLabel(primaryFormat)}`} rawBase={rawBase} onOpenSaved={onOpenSaved} primary/></li>
      {(detail.alternates??[]).map((alternate:any,i:number)=><li key={i}><CopyLink detail={bodyDetail(alternate,alternate.format)} label={`Open alternate ${formatLabel(alternate.format)}`} rawBase={rawBase} onOpenSaved={onOpenSaved}/></li>)}</ul>
      <details className="archive-provenance-details">
        <summary>Archival verification metadata</summary>
        <dl className="archive-provenance-meta">
          <div><dt>SHA-256</dt><dd><code>{keyHex(detail.saved_body)}</code></dd></div>
          {primaryDetail?.saved_media_type&&<div><dt>Media type</dt><dd><code>{primaryDetail.saved_media_type}</code></dd></div>}
          {detail?.link_key&&<div><dt>Archive key</dt><dd><code>{keyHex(detail.link_key)}</code></dd></div>}
        </dl>
      </details></>:<p>No usable primary copy is available.</p>}
      <CitableReceipt
        kind="document"
        releaseId={entry.releaseId}
        rawBase={rawBase}
        linkKey={detail?.link_key?keyHex(detail.link_key):undefined}
        savedBodySha256={detail?.saved_body?keyHex(detail.saved_body):null}
        detailFile={entry.detailShard?.name}
        detailRowStart={entry.detailShard?.rowStart}
      />
    </section>
    {hearingKeys.length>0&&<section><h3>Hearings</h3><ul>{hearingKeys.map((key:string)=>{
      const m=meetingMap.get(String(key));
      const status=m && meetingStatusLabel(m);
      return <li key={key} className="archive-hearing-row">
        <ExplorerLink tab="hearings" field="hearing" value={key} onOpen={onHearing}>{meetingLabels.get(String(key))||'Hearing '+key}</ExplorerLink>
        {m?.meeting_date&&<span className="archive-source-meta"><span aria-hidden="true"> · </span>{day(m.meeting_date)}</span>}
        {status&&<span className="archive-source-meta"><span aria-hidden="true"> · </span>{status}</span>}
        <HearingMaterials listing={m} event={key} onSelect={onSelect} documents={[document]} currentRow={document.list_row} linkedPackage={packageId}/>
      </li>;
    })}</ul></section>}
    {recoveries.length>0&&<section><h3>Recovered and related files</h3><ul>{recoveries.map((recovery:any,i:number)=>{
      const note=cleanIdentityNote(recovery.identity_note);
      const sameAsPrimary=Boolean(detail.saved_body&&recovery.body&&keyHex(recovery.body)===keyHex(detail.saved_body));
      return <li key={i}>
        {sameAsPrimary
          ?<span className="archive-recovery-same-copy">{recoveryLabel(recovery.kind)} (saved copy above)</span>
          :<CopyLink detail={bodyDetail(recovery,primaryFormat)} label={recoveryLabel(recovery.kind)} rawBase={rawBase} onOpenSaved={onOpenSaved}/>}
        {note&&<p>{note}</p>}
        {(recovery.imported_at||recovery.recovered_url)&&<p className="archive-source-meta">{recovery.imported_at&&<>Added to the archive {day(recovery.imported_at)}{recovery.recovered_url&&' · '}</>}{recovery.recovered_url&&<PublicLink url={recovery.recovered_url}>Recovery source</PublicLink>}</p>}
      </li>;
    })}</ul></section>}
    {witnessItems.some(group=>group.length>1) && <details className="archive-source-meta">
      <summary>Original witness listings</summary>
      <ul>{witnessItems.filter(group=>group.length>1).flatMap(group=>group.map((w,i)=>
        <li key={w.witness_key}><ExplorerLink tab="witnesses" field="witness" value={w.witness_key} onOpen={onWitness}>
          {witnessLabel(w)} · Listing {i+1}
        </ExplorerLink></li>))}</ul>
    </details>}
    {(sources.length>0||recoveries.length===0)&&<section><h3>Sources</h3>{sources.length?<ul>{sources.map((source:any,i:number)=><li key={i}>
      <PublicLink url={source.url}>{source.link_text && !/^(?:https?:|pdf$)/i.test(source.link_text)
        ? source.link_text : 'Source file on '+(validUrl(source.url)?.hostname ?? 'publisher website')}</PublicLink>{source.is_saved&&<span className="archive-saved-tag"> · Saved file</span>}
      {source.member_path&&source.member_path!==document.filename&&<p className="archive-source-meta">File in archive: {source.member_path}</p>}
      {source.listed_on&&source.listed_on!==source.url&&<p className="archive-source-meta">Listed on <PublicLink url={source.listed_on}>{validUrl(source.listed_on)?.hostname || 'publisher website'}</PublicLink></p>}
      {source.posted&&<p className="archive-source-meta">Posted {day(source.posted)}</p>}
      {source.first_seen&&day(source.first_seen)!==day(source.posted)&&<p className="archive-source-meta">First seen {day(source.first_seen)}</p>}
    </li>)}</ul>:<p>No source address is recorded.</p>}</section>}
    <RelationNotice label="Hearing details" state={relationStates.meetings}/>
    <RelationNotice label="Recording details" state={relationStates.recordings}/>
    <RelationNotice label="Committee details" state={relationStates.committees}/>
    <RelationNotice label="Witness details" state={relationStates.witnesses}/>
    <RelationNotice label="Member details" state={relationStates.members}/>
    <RelationNotice label="Bill details" state={relationStates.bills}/>
    <RelationNotice label="Nomination details" state={relationStates.nominations}/>
    {versions.some(row=>row.list_row!==document.list_row)&&<section><h3>Other versions</h3><ul>{versions.filter(row=>row.list_row!==document.list_row).map(row=>{
      const ver=presentDocument(row,undefined,undefined,undefined,catalog);
      const verLabels=dateLabels(row,row);
      return <li key={row.list_row}><button type="button" onClick={()=>onSelect(row.list_row)}>{ver.title}</button>{ver.subtitle?` (${ver.subtitle})`:''}{verLabels.document&&verLabels.document!==day(row.first_captured)?` · Document date: ${verLabels.document}`:''} · {verLabels.capture}{ver.format?` · ${ver.format}`:''}</li>;
    })}</ul></section>}
  </article>;
}
