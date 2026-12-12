import {useState, type ReactNode} from 'react';

export function RecordPage<T>({items,limit,label,children}:{
  items: readonly T[]; limit: number; label: string; children: (rows: T[]) => ReactNode;
}) {
  const [page,setPage] = useState(0);
  const last = Math.max(0, Math.ceil(items.length / limit) - 1);
  const current = Math.min(page,last), start = current * limit;
  return <>
    {children(items.slice(start,start + limit))}
    {last > 0 && <nav className="explorer-pagination" aria-label={label+' pages'}>
      <button type="button" className="explorer-button" aria-label={'Previous '+label} disabled={!current} onClick={()=>setPage(current-1)}>Previous</button>
      <span aria-live="polite">{start+1}–{Math.min(start+limit,items.length)} of {items.length}</span>
      <button type="button" className="explorer-button" aria-label={'Next '+label} disabled={current===last} onClick={()=>setPage(current+1)}>Next</button>
    </nav>}
  </>;
}
