// A source spelling attested in both the committee and Congress.gov listings.
// The profile shows the established title, and source listings retain the original.
const roleLabels = new Map([['presient','President'], ['president','President']]);

export function profileRole(raw?: string | null) {
  const value = raw?.trim().replace(/\s+/g,' ') ?? '';
  return roleLabels.get(value.toLowerCase()) ?? value;
}

export function profileRoles(values: readonly (string | null | undefined)[]): string[] {
  const roles = new Map<string,string>();
  for (const raw of values) {
    const value = profileRole(raw);
    if (!value) continue;
    const key = value.toLowerCase();
    if (!roles.has(key) || (roles.get(key) === key && value !== key)) roles.set(key,value);
  }
  return [...roles.values()];
}
