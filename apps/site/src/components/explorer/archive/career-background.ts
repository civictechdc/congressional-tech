import {claimTypeLabel,formatClaimYearSpan,type WitnessCareerClaim} from './witness-profiles-lookup.ts';

export function careerBackground(claims: readonly WitnessCareerClaim[]) {
  const groups = new Map<string,{
    label: string;
    claims: WitnessCareerClaim[];
    roles: Map<string,{label: string|null; period: string|null}>;
  }>();
  for (const claim of claims) {
    const org = claim.organization || claim.normalized_organization;
    const parent = claim.parent_body || claim.normalized_parent_body;
    const orgLabel = parent && org && parent.toLowerCase() !== org.toLowerCase()
      ? parent+' — '+org : org || parent;
    // A registry ID can identify a parent even when the disclosure names separate subsidiaries.
    const disclosedName = (org || parent)?.trim().toLowerCase();
    const identity = claim.spicyentities_org_id && disclosedName
      ? ['registry',claim.spicyentities_org_id,disclosedName]
      : orgLabel && claim.body_sha && claim.witness_key
        ? ['source',claim.body_sha,claim.witness_key,orgLabel.trim().toLowerCase()] : claim.claim_id;
    const key = JSON.stringify([claim.claim_type,identity]);
    const degree = [claim.degree_level,claim.field_of_study].filter(Boolean).join(' in ');
    const role = claim.claim_type === 'education' && degree ? degree : claim.role;
    const label = orgLabel || role || claimTypeLabel(claim.claim_type);
    let group = groups.get(key);
    if (!group) {
      group = {label,claims:[],roles:new Map()};
      groups.set(key,group);
    }
    group.claims.push(claim);
    const period = careerPeriod(claim);
    const roleLabel = orgLabel ? role : null;
    const roleKey = JSON.stringify([roleLabel?.trim().toLowerCase(),period]);
    group.roles.set(roleKey,{label:roleLabel,period});
  }
  return [...groups.values()];
}

function careerPeriod(claim: WitnessCareerClaim) {
  const period = claim.start_year != null && claim.end_year == null
    ? 'From '+claim.start_year+(claim.as_of_date ? ' (reported '+claim.as_of_date.slice(0,10)+')' : '')
    : formatClaimYearSpan(claim);
  return period && claim.date_scope === 'entry_span' ? 'Organization entry dates: '+period : period;
}
