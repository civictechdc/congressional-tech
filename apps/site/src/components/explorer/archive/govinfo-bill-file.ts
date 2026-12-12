const versionNames: Record<string,string> = {
  ih:'Introduced in the House', is:'Introduced in the Senate', rh:'Reported in the House',
  rs:'Reported in the Senate', eh:'Passed by the House', es:'Passed by the Senate', enr:'Enrolled',
};

/** GovInfo identifies the bill, Congress and text version in the published package filename. */
export function govInfoBillFile(filename: unknown) {
  const match = /^(BILLS-(\d{2,3})(hr|s|hjres|sjres|hconres|sconres|hres|sres)(\d+)([a-z]+))\.[a-z0-9]+$/i.exec(String(filename ?? '').trim());
  if (!match) return null;
  const [,pkg,congress,type,number,version] = match;
  return {
    packageId: pkg.toLowerCase(), billKey: [congress,type.toLowerCase(),number].join('-'),
    versionLabel: versionNames[version.toLowerCase()] ?? `Bill text (${version.toUpperCase()})`,
  };
}
