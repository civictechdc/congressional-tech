// Normalize presentation only. Keep the original title in the underlying appearance.
export function profileRoles(values: readonly (string | null | undefined)[]): string[] {
  const roles = new Map<string,string>();
  for (const raw of values) {
    const value = raw?.trim().replace(/\s+/g,' ');
    if (!value) continue;
    const key = value.toLowerCase();
    if (!roles.has(key) || (roles.get(key) === key && value !== key)) roles.set(key,value);
  }
  // The archive has this exact misspelling alongside the correctly recorded title.
  if (roles.has('president')) roles.delete('presient');
  return [...roles.values()];
}
