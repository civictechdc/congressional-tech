import {readEnrichment,type EnrichmentRef} from './enrichment-assets.ts';
import type {ResolvedSpicyEntity} from './spicyentities-lookup.ts';
import type {WitnessProfileData} from './witness-profiles-lookup.ts';

export type PreparedDisclosureSummary={
  available:boolean;releaseId:string;publishedAt:string;grants:number;career:number;ref?:EnrichmentRef;
};
export type PreparedOrganizationBadge={available:boolean;entity:ResolvedSpicyEntity|null};
export type DisclosureProfile=WitnessProfileData & {
  sources?:Record<string,{list_row:number;link_key:string;filename:string|null;title:string|null}|null>;
  organizationBadges?:Record<string,PreparedOrganizationBadge>;
};

export async function preparedDisclosureProfile(summary:PreparedDisclosureSummary,keys:string[],signal:AbortSignal,
  read:typeof readEnrichment=readEnrichment):Promise<DisclosureProfile>{
  signal.throwIfAborted();
  if(!summary.available)throw new Error('The witness disclosure publication is unavailable.');
  if(!Number.isSafeInteger(summary.grants)||!Number.isSafeInteger(summary.career)||summary.grants<0||summary.career<0)
    throw new Error('Invalid disclosure counts.');
  if(!summary.grants&&!summary.career&&!summary.ref){
    return {available:true,releaseId:summary.releaseId,publishedAt:summary.publishedAt,witnessKeys:keys,grants:[],careerClaims:[]};
  }
  if(!summary.ref) throw new Error('The witness disclosure record is missing.');
  const value=await read(summary.ref,signal);
  if(value?.available!==true || value.releaseId!==summary.releaseId || value.publishedAt!==summary.publishedAt ||
    !Array.isArray(value.witnessKeys)||value.witnessKeys.length!==keys.length||value.witnessKeys.some((k:string,i:number)=>k!==keys[i])||
    !Array.isArray(value.grants)||value.grants.length!==summary.grants||
    !Array.isArray(value.careerClaims)||value.careerClaims.length!==summary.career||
    !value.sources || !value.organizationBadges) throw new Error('The witness disclosure data differs from this profile.');
  return value;
}
