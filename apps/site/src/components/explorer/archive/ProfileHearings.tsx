import {useState} from 'react';
import {day} from './ArchiveRows.tsx';
import {committeeLabel, type CommitteeCatalogInput} from './archive-metadata.ts';
import {ExplorerLink} from './ExplorerLink.tsx';
import {ProfileHearingList} from './ProfileHearingList.tsx';
import {DocumentLinks} from './ProfileDocuments.tsx';
import {HearingMaterials} from './HearingMaterials.tsx';
import {hearingDateText} from './witness-hearing-presentation.ts';
import {publicationId,type HearingCard} from './hearing-timeline.ts';

export function ProfileHearings({hearings,catalog,member,compact,onCommittee,onSelect,onHearing}:{
  hearings:HearingCard[];catalog?:CommitteeCatalogInput;member?:boolean;compact?:boolean;
  onCommittee?:(code:string)=>void;onSelect?:(row:number)=>void;onHearing?:(key:string)=>void;
}) {
  const [scope,setScope]=useState('all');
  const listed=hearings.filter(h=>!h.viaDocument).length;
  const filtered=member && !compact && listed>0 && listed<hearings.length;
  const items=compact ? hearings.slice(0,3) : !filtered || scope==='all' ? hearings :
    hearings.filter(h=>h.viaDocument===(scope==='document'));
  return <>
    <h3>Hearings ({hearings.length.toLocaleString('en-US')})</h3>
    {filtered && <label className="archive-hearing-filter">Connection to this member
      <select value={scope} onChange={e=>setScope(e.target.value)}>
        <option value="all">All hearings</option>
        <option value="listed">Member listed ({listed})</option>
        <option value="document">Document only ({hearings.length-listed})</option>
      </select>
    </label>}
    {compact && hearings.length>items.length && <p className="archive-source-meta">Showing the first {items.length} hearings</p>}
    <ProfileHearingList key={scope} items={items} compact={compact} label="hearings" catalog={catalog}
      placeholder="Topic, committee or year" entries={h=>[h.listing,...h.documents]}>
      {page=><ul className="archive-entity-list archive-hearing-cards">
        {page.map(({key,event,listing:h,documents,viaDocument})=>{
          const date=day(h.meeting_date);
          const title=h.title || (date ? 'Hearing on '+hearingDateText(date) : event ? 'Hearing '+event : 'Published hearing record');
          const files=documents.filter(doc=>!publicationId(doc));
          const committees=[...new Set<string>(h.committee_keys??[])];
          return <li key={key} className="archive-hearing-card" data-hearing-card={key}>
            {date && h.title && <time className="archive-hearing-date" dateTime={date}>{hearingDateText(date)}</time>}
            <h4 className="archive-hearing-title">{event
              ? <ExplorerLink tab="hearings" field="hearing" value={event} onOpen={onHearing}>{title}</ExplorerLink>
              : title}</h4>
            {(member || committees.length>0) && <div className="archive-hearing-context">
              {member && <span>{viaDocument?'Linked by document only':h.name_matched?'Possible appearance':'Member listed'}</span>}
              {committees.map(code=><ExplorerLink key={code} tab="committees" field="committee" value={code} onOpen={onCommittee}>
                {committeeLabel(code,catalog,date)}
              </ExplorerLink>)}
            </div>}
            {onSelect && files.length>0 && <DocumentLinks documents={files} date={date} catalog={catalog} onSelect={onSelect}/>}
            <HearingMaterials event={event} listing={h} documents={documents} onSelect={onSelect}/>
          </li>;
        })}
      </ul>}
    </ProfileHearingList>
  </>;
}
