// Directory cards need counts and labels. Full relationship rows stay in the detail request.
const fields:Record<string,string[]> = {
  meetings: ['event_id','meeting_key','committee_keys','meeting_date','congress','chamber','meeting_type','title','status','publisher_status','outcome'],
  committees: ['committee_key','system_code','current_name','name','parent_key','chamber','type','committee_type','doc_count','hearing_count','jurisdiction'],
  members: ['bioguide_id','name','state','district','party','chamber'],
  organizations: ['org_id','taxonomy_parent','taxonomy_category','kind','appearance_count','display_name'],
};
const subjectFields = ['subject_key','bill_id','nomination_id','kind','citation','bill_type','bill_number','short_title','title','description','congress','status','stage','policy_area','latest_action_date','introduced_date','received_date','sponsor_name','sponsor_member_key'];
for(const kind of ['subjects','bills','nominations']) fields[kind]=subjectFields;

export function cardPage(kind:string, page:any) {
  if(!Object.hasOwn(fields,kind)) return page;
  return {...page,rows:page.rows.map((row:any)=>{
    const card:Record<string,any>={};
    for(const key of fields[kind]) if(Object.hasOwn(row,key)) card[key]=row[key];
    if(kind==='organizations') {
      card.recordedNameCount=row.string_keys?.length??0;
      card.externalIdCount=row.organization_ids?.length??0;
      card.organization_ids=(row.organization_ids??[]).slice(0,2).map((id:any)=>({scheme:id.scheme??id.id_scheme,value:id.value??id.id_value}));
    } else if(kind!=='committees') {
      card.documentCount=row.list_rows?.length??0;
      if(kind==='meetings') card.witnessCount=row.witnesses?.length??0;
      if(kind==='members') card.termCount=row.terms?.length??0;
    }
    return card;
  })};
}

const workspaceFacets=new Set(['congress','committee_keys','document_kind','format']);
export function workspaceInfo(info:any) {
  const {releaseId,count,facets,kindSynonyms,committees,entityCounts}=info;
  return {releaseId,count,facets:facets?.filter((row:any)=>workspaceFacets.has(row.facet)),kindSynonyms,committees,entityCounts};
}
