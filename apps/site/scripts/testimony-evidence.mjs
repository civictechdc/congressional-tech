// Read only verified base catalog objects. The registry names the witness occurrence;
// the archive owns the hearing title, date, organization and navigation keys.
export async function testimonyEvidence(root, readBase, wanted) {
  const byRow = new Map();
  for (const ref of Object.values(root.links)) {
    for (const [key, row] of Object.entries(await readBase(ref))) {
      if (Number.isSafeInteger(row)) byRow.set(row, key);
    }
  }
  const evidence = new Map();
  const buckets = await readBase(root.entities.witness);
  for (const ref of Object.values(buckets)) {
    for (const [,blockRef] of await readBase(ref)) {
      for (const [key,witness] of Object.entries(await readBase(blockRef))) {
        if (!wanted.has(key) || witness.retired || witness.witness_key !== key) continue;
        const candidates = (witness.appearances ?? []).filter(a =>
          (witness.event_id && String(a.event_id) === String(witness.event_id)) ||
          (witness.package_id && a.package_id === witness.package_id) ||
          (witness.occasion && a.occasion === witness.occasion));
        const appearance = candidates.length === 1 ? candidates[0] : null;
        const pkg = appearance?.package_id ?? witness.package_id;
        const doc = pkg && witness.documents?.find(d => d.filename?.toLowerCase() === pkg.toLowerCase()+'.pdf' &&
          d.document_kind?.includes('published-hearing') && byRow.has(d.list_row));
        // On-behalf-of entries can differ from the witness's employer. Keep both
        // candidates labeled and require an exact name match before linking a group.
        const organizations = (witness.org_links ?? []).filter(l => l.org_id && l.display_name)
          .map(l => ({id:l.org_id, name:l.display_name}));
        const url = URL.parse(appearance?.page_url || witness.page_url || '');
        const hearingUrl = url?.protocol === 'https:' && /(^|\.)(senate|house|congress|govinfo)\.gov$/.test(url.hostname)
          ? url.href : undefined;
        evidence.set(key, {
          witnessKey:key, name:witness.display_name || witness.name || undefined, personKey:witness.person_key || undefined,
          title:appearance?.meeting_title || appearance?.title || doc?.title || undefined,
          date:appearance?.meeting_date?.slice(0,10) || undefined,
          eventId:appearance?.event_id ? String(appearance.event_id) : undefined,
          hearingUrl, packageId:pkg || undefined, documentKey:doc ? byRow.get(doc.list_row) : undefined,
          organizations,
        });
      }
    }
  }
  return evidence;
}
