import {ExplorerLink} from './ExplorerLink.tsx';
import {PublicLink,day} from './ArchiveRows.tsx';
import {congressGovBillUrl,congressGovNominationUrl,formatSubject} from './archive-metadata.ts';
import {isNomination, subjectHeadline,subjectKey} from './hearing-resources.ts';
import {hearingDateText} from './witness-hearing-presentation.ts';
import {RecordPage} from './RecordPage.tsx';
import {appearanceListingNote as unlistedText} from './WitnessHearingSections.tsx';

export function HearingSubjects({subjects,citations,onSubject,compact}:{
  subjects:any[];citations:Map<string,any[]>;onSubject?:(key:string)=>void;compact?:boolean;
}) {
  return <>{[true,false].map(nomination=>{
    const items=subjects.filter(s=>isNomination(s)===nomination);
    if(!items.length)return null;
    const title=nomination?'Nominations':'Bills and resolutions';
    return <section key={title} className="archive-entity-section" aria-label={title}>
      <h3>{title} ({items.length})</h3>
      <RecordPage items={items} limit={compact?3:10} label={title.toLowerCase()}>{page=>
        <ul className="archive-entity-list">{page.map((sub,i)=>{
          const key=subjectKey(sub);
          // A key can be known even when its catalog row is unavailable.
          const external=!sub.nomination_id&&!sub.bill_id&&!sub.citation&&!subjectHeadline(sub)
            ? nomination?congressGovNominationUrl(key):congressGovBillUrl(key) : null;
          const label=formatSubject(key,sub);
          const headline=subjectHeadline(sub);
          const name=[label,headline!==label?headline:null].filter(Boolean).join(' — ');
          const notice=unlistedText(sub);
          const files=(citations.get(key)??[]).filter(ref=>ref.url);
          return <li key={key||i}>
            {external ? <PublicLink url={external}>{name} on Congress.gov</PublicLink>
              :key ? <ExplorerLink tab="subjects" field="subject" value={key} onOpen={onSubject}>{name}</ExplorerLink> : name}
            {notice && <p className="archive-source-meta">{notice}</p>}
            {sub.latest_action_text && <p className="archive-source-meta">
              {sub.latest_action_date ? hearingDateText(day(sub.latest_action_date)) : 'Latest recorded action'} · {sub.latest_action_text}
            </p>}
            {files.map((file,j)=><div key={j}><PublicLink url={file.url}>{file.name||file.description||'Bill text'}
              {file.format?' ('+file.format+')':''}{files.length>1?' · '+(j+1)+' of '+files.length:''}</PublicLink></div>)}
          </li>;
        })}</ul>
      }</RecordPage>
    </section>;
  })}</>;
}
