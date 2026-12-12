// Retiring an archive URL is not evidence that the publisher removed a file.
// Related editions can differ in content. Only a designated successor redirects.
type Address = {link_key:string; last_filename:string|null; last_release_id:string|null};
type Retired = Address & {successor_key:string|null; address_versions:string[]};
type Target = {key:string; index:number};
export function retiredChanges(links:Retired[], resolved:Map<string,number>) {
  const groups = new Map<string, {targets:Target[]; history:Retired[]; successor_key:string|null; churn_kind:string; link_key:string}>();
  for (const address of links) {
    const {successor_key,address_versions}=address;
    const keys = new Set([successor_key,...address_versions]);
    const targets:Target[] = [];
    for (const key of keys) {
      if (!key) continue;
      const index = resolved.get(key);
      if (index!==undefined && !targets.some(target=>target.index===index)) targets.push({key,index});
    }
    // Combine duplicate histories only when they resolve to exactly the same public records.
    const successor = successor_key && resolved.has(successor_key) ? successor_key : null;
    const identity = targets.length
      ? JSON.stringify([successor ? targets[0].index : null,targets.map(t=>t.index).sort()])
      : address.link_key;
    const prior = groups.get(identity);
    if (prior) prior.history.push(address);
    else groups.set(identity,{
      churn_kind:successor?'retired_redirected':'retired_removed',
      link_key:address.link_key, successor_key:successor, targets, history:[address],
    });
  }
  return [...groups.values()];
}

// If the single current edition has other changes, keep its recovery and review
// evidence on that card. Never attribute a shared address to just one of several editions.
export function attachAddressHistory(items:any[], addresses:ReturnType<typeof retiredChanges>) {
  const documents=new Map(items.map(item=>[item.list_row,item]));
  const linked=addresses.map(address=>{
    const doc=address.targets.length===1 && documents.get(address.targets[0].index);
    if(!doc || doc.history) return address;
    doc.churn_kinds.push(address.churn_kind);
    doc.targets=address.targets;
    doc.history=address.history;
    doc.successor_key=address.successor_key;
    return doc;
  });
  return items.filter(item=>!item.history).concat(linked);
}

export function changePage(items:any[], options:any, value:(name:string,i:number)=>any, row:(i:number)=>any) {
  const kind=options.kind||'all';
  const offset=Math.max(0,Number(options.offset)||0);
  const limit=Math.min(200,Math.max(1,Number(options.limit)||30));
  const q=String(options.q??'').trim().toLowerCase();
  const congress=options.congress && options.congress!=='all'?Number(options.congress):null;
  const counts={all:0,removedOn:0,hidden:0,retiredRedirected:0,retiredRemoved:0,recoveredOnly:0,withIdentityNote:0,multiEdition:0};
  let total=0;
  const rows:any[]=[];
  for (const item of items) {
    const targets:Target[]|undefined=item.targets;
    if (congress!=null && !(targets
      ? targets.some(t=>value('congress',t.index)===congress)
      : item.document?.congress===congress)) continue;
    if (q) {
      const doc=item.document;
      const text = [doc?.title,doc?.edition_title,doc?.filename,item.review_note,
        ...(item.recoveries??[]).map((r:any)=>r.identity_note)];
      if(targets){
        for (const t of targets) text.push(t.key,value('title',t.index),value('filename',t.index));
        for (const r of item.history) text.push(r.last_filename,r.link_key,r.last_release_id);
      }
      if (!text.some(v=>v && String(v).toLowerCase().includes(q))) continue;
    }
    // Count each matching record once before slicing pages, including multi-status records.
    counts.all++;
    let match=kind==='all';
    if (targets) {
      if (item.successor_key) counts.retiredRedirected++; else counts.retiredRemoved++;
      match ||= kind==='retired';
    }
    if (item.document) {
      if (item.removed_on) { counts.removedOn++; match ||= kind==='removed'; }
      if (item.document.hidden) { counts.hidden++; match ||= kind==='review'; }
      if (item.document.saved_kind==='recovery') { counts.recoveredOnly++; match ||= kind==='recovered'; }
      if (item.has_identity_note) { counts.withIdentityNote++; match ||= kind==='identity_notes'; }
      if (item.edition_count>0) { counts.multiEdition++; match ||= kind==='multi_edition'; }
    }
    if (!match) continue;
    if (total++<offset || rows.length>=limit) continue;
    rows.push(targets ? {...item,targets:targets.map(t=>({key:t.key,document:row(t.index)}))} : item);
  }
  return {counts,total,rows,offset,next:offset+limit<total?offset+limit:null};
}
