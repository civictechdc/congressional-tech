// The directory and profile use the same plain-language type. The research
// classification remains available in the profile's verification details.
const organizationTypes = new Map(Object.entries({
  corporation: 'Corporation',
  research_or_university: 'Research or higher education',
  think_tank: 'Think tank',
  state_local_government: 'State or local government',
  trade_association: 'Trade association',
  nonprofit_advocacy: 'Nonprofit or advocacy group',
  law_or_lobbying_firm: 'Law or lobbying firm',
  federal_agency: 'Federal agency',
  health_care: 'Health care',
  government: 'Government',
  k12_educational: 'K–12 education',
  agriculture: 'Agriculture',
  labor_union: 'Labor union',
  tribal_or_native_american: 'Tribal or Native American organization',
  membership_association: 'Membership association',
  religious: 'Religious organization',
  judicial: 'Judiciary',
  congressional: 'Congressional organization',
  international: 'International organization',
  citizen: 'Individual',
}));

export function organizationType(kind?: string | null): string {
  return organizationTypes.get(kind ?? '') ?? '';
}
