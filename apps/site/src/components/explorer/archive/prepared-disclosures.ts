import {readEnrichment,type EnrichmentRef} from './enrichment-assets.ts';
import type {ResolvedSpicyEntity} from './spicyentities-lookup.ts';
import type {WitnessProfileData} from './witness-profiles-lookup.ts';

export type PreparedDisclosureSummary={
  status:'verified'|'partial'|'held';appearanceOnly?:boolean;scopeHash?:string;
  available:boolean;releaseId:string;publishedAt:string;grants:number;career:number;ref?:EnrichmentRef;
};
export type PreparedOrganizationBadge={available:boolean;entity:ResolvedSpicyEntity|null};
export type DisclosureProfile=WitnessProfileData & {
  sources?:Record<string,{witnessKeys:string[];review?:{subject:string;subjectPages:number[];claimPages:Record<string,number>};list_row:number;link_key:string;filename:string|null;title:string|null}|null>;
  organizationBadges?:Record<string,PreparedOrganizationBadge>;
};

export async function preparedDisclosureProfile(summary:PreparedDisclosureSummary,keys:string[],signal:AbortSignal,
  read:typeof readEnrichment=readEnrichment):Promise<DisclosureProfile>{
  signal.throwIfAborted();
  if(summary.status==='held'||!summary.available||!['partial','verified'].includes(summary.status))throw new Error('The witness disclosure publication is unavailable.');
  if(!Number.isSafeInteger(summary.grants)||!Number.isSafeInteger(summary.career)||summary.grants<0||summary.career<0)
    throw new Error('Invalid disclosure counts.');
  if(!summary.grants&&!summary.career&&!summary.ref&&summary.status==='verified'){
    return {available:true,releaseId:summary.releaseId,publishedAt:summary.publishedAt,witnessKeys:keys,grants:[],careerClaims:[]};
  }
  if(!summary.ref) throw new Error('The witness disclosure record is missing.');
  if(!summary.scopeHash || !/^[0-9a-f]{64}$/.test(summary.scopeHash)) throw new Error('Missing disclosure verification.');
  const value=await read(summary.ref,signal);
  if(value?.scopeHash!==summary.scopeHash || value?.available!==true || value.releaseId!==summary.releaseId || value.publishedAt!==summary.publishedAt ||
    !Array.isArray(value.witnessKeys)||value.witnessKeys.length!==keys.length||value.witnessKeys.some((k:string,i:number)=>k!==keys[i])||
    !Array.isArray(value.grants)||value.grants.length!==summary.grants||
    !Array.isArray(value.careerClaims)||value.careerClaims.length!==summary.career||
    !value.sources || !value.organizationBadges) throw new Error('The witness disclosure data differs from this profile.');
  const seen = new Set<string>();
  for (const row of [...value.grants,...value.careerClaims]) {
    const source = value.sources[row.body_sha];
    if (!row.claim_id || seen.has(row.claim_id) || !keys.includes(row.witness_key) ||
        row.attachment_status !== 'accepted_at_appearance' || !row.evidence_quote ||
        !/^[a-f0-9]{64}$/.test(row.body_sha) || source?.witnessKeys?.length !== 1 ||
        source.witnessKeys[0] !== row.witness_key || !/^[a-f0-9]{16}$/.test(source.link_key) ||
        !Number.isSafeInteger(source.list_row) || source.list_row < 0)
      throw new Error('A disclosure source could not be verified.');
    const review = source.review;
    if (review && (!review.subject || !Array.isArray(review.subjectPages) || !review.subjectPages.length ||
        !review.subjectPages.every((n:number)=>Number.isSafeInteger(n) && n>0) ||
        !Number.isSafeInteger(review.claimPages?.[row.claim_id]) || review.claimPages[row.claim_id]<1))
      throw new Error('A shared disclosure has no verified page.');
    seen.add(row.claim_id);
  }
  return value;
}
