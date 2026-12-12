const genericAnchorTitles = new Set([
  'zip', 'pdf', 'html', 'htm', 'xml', 'doc', 'docx', 'txt', 'text', 'json', 'csv',
  'xls', 'xlsx', 'ppt', 'pptx', 'mp3', 'mp4', 'click here', 'please click here',
  'here', 'link', 'document', 'file', 'download', 'download file', 'download pdf',
  'download testimony', 'download witness testimony',
  'download executive business meeting results', 'view', 'view pdf', 'view testimony',
  'open', 'read more', 'more', 'email', 'print', 'share', 'website', 'webpage',
  'untitled', 'attachment',
]);

export function isPublisherErrorTitle(title: unknown): boolean {
  return /^(?:error|page not found|404 not found)(?:\s*[|–—]\s*.+)?$/i.test(String(title ?? '').trim());
}

export function isGenericTitle(title: any): boolean {
  const clean = String(title ?? '').trim().replace(/\s+/g, ' ');
  if (!clean) return true;
  const lower = clean.toLowerCase().replace(/[.!:]+$/, '');
  if (genericAnchorTitles.has(lower)) return true;
  if (isPublisherErrorTitle(lower)) return true;
  if (/^(?:please\s+)?click\s+here\b/i.test(lower)) return true;
  if (/^(?:download|view|open)\s+(?:witness\s+)?(?:testimony|statement|document|pdf|file|results)\b/i.test(lower)) return true;
  return false;
}

function informativeTitle(doc:any) {
  const title = String(doc.title ?? '').trim();
  return !isGenericTitle(title) && title.toLowerCase() !== String(doc.filename ?? '').trim().toLowerCase() ? title : '';
}

// A version key identifies a shared address. It may have hosted different hearings over time.
export function relatedEditionTitle(document:any, versions:any[]): string | null {
  if (document.hidden || informativeTitle(document) || isPublisherErrorTitle(document.title)) return null;
  const titles = new Set<string>();
  for (const version of versions) {
    if (version.hidden || version.list_row === document.list_row) continue;
    if (!version.version_keys?.some((key:string) => document.version_keys?.includes(key))) continue;
    const title = informativeTitle(version);
    if (title) titles.add(title);
  }
  return titles.size === 1 ? [...titles][0] : null;
}
