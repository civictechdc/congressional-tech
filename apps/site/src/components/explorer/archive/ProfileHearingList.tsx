import {useMemo, useState, type ReactNode} from 'react';
import {foldName} from '../reader/witness-directory.ts';
import {committeePageLabel} from './witness-hearing-presentation.ts';
import {RecordPage} from './RecordPage.tsx';
import {committeeLabel, type CommitteeCatalogInput} from './archive-metadata.ts';

type Entry = {
  page_url?: string; meeting_title?: string; title?: string; meeting_date?: string; congress?: number;
  committee_keys?: string[]; witness_name?: string; position?: string; organization?: string;
};



// Search the already-loaded profile, including records beyond the displayed page.
export function ProfileHearingList<T>({items, compact, organization, entries, catalog, children, pageSize=10, label="hearing records", placeholder}:{
  pageSize?:number; label?:string; placeholder?:string;
  items:T[]; compact?:boolean; organization?:boolean; entries:(item:T)=>Entry[];
  catalog?:CommitteeCatalogInput; children:(rows:T[])=>ReactNode;
}) {
  const [query,setQuery] = useState('');
  const searchable = !compact && items.length > pageSize;
  const index = useMemo(() => !searchable ? [] : items.map(item => foldName(entries(item).flatMap(a => [
    a.meeting_title || a.title || (a.page_url && committeePageLabel(a.page_url)), a.meeting_date,
    a.witness_name, a.position, a.organization,
    ...(a.committee_keys ?? []).map(code=>committeeLabel(code,catalog,a.meeting_date || a.congress)),
  ]).filter(Boolean).join(' ').toLowerCase())), [items,entries,catalog,searchable]);
  const filter = foldName(query.toLowerCase());
  const words = filter.split(' ');
  const matches = filter && searchable ? items.filter((_,i)=>words.every(word=>index[i].includes(word))) : items;
  return <>
    {searchable && <div className="archive-profile-filter">
      <label>Filter {label}
        <input type="search" value={query} onChange={event=>setQuery(event.currentTarget.value)}
          placeholder={placeholder ?? (organization?'Witness, topic, committee or year':'Topic, organization, committee or year')} />
      </label>
      {query && <button type="button" className="explorer-text-button" onClick={()=>setQuery('')}>Clear filter</button>}
      <span role="status">{filter && (matches.length ? matches.length.toLocaleString('en-US')+' matching '+(matches.length===1?'record':'records') : 'No matching records. Try a different name or year.')}</span>
    </div>}
    {matches.length>0 && <RecordPage key={filter} items={matches} limit={pageSize} label={label}>{children}</RecordPage>}
  </>;
}
