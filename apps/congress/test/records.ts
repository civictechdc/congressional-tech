/** Real records, trimmed, for tests that must not depend on the network. */
import type { Bill, Hearing, Records, Vote } from '../src/model.ts';

const bill = (b: Partial<Bill> & Pick<Bill, 'type' | 'number' | 'title'>): Bill => ({
  id: `119-${b.type}-${b.number}`, congress: 119, introduced: '', otherTitles: [], actions: [], cosponsors: [], versions: [], lobbying: { groups: 0, list: [] }, costEstimates: [], ...b,
});
const vote = (v: Partial<Vote> & Pick<Vote, 'chamber' | 'number' | 'date' | 'question' | 'result' | 'yes' | 'no' | 'required'>): Vote => ({
  id: `${v.chamber.toLowerCase()}-2-${v.number}`, subject: '', ...v,
});

export const lending = bill({
  type: 'hr', number: 7866, title: 'American Lending Fairness Act of 2026', introduced: '2026-03-09',
  sponsor: { id: 'D000626', name: 'Warren Davidson', party: 'R', state: 'OH' }, policyArea: 'Finance and Financial Sector',
  actions: [
    { date: '2026-03-09', text: 'Introduced in House' },
    { date: '2026-03-09', text: 'Referred to the House Committee on Financial Services.' },
    { date: '2026-09-16', text: 'Ordered to be Reported (Amended) by the Yeas and Nays: 31 - 18.' },
    { date: '2026-11-24', text: 'Reported (Amended) by the Committee on Financial Services. H. Rept. 119-893.' },
    { date: '2026-11-24', text: 'Placed on the Union Calendar, Calendar No. 762.' },
  ],
  cosponsors: [{ id: 'B001282', name: 'Andy Barr', party: 'R', state: 'KY' }, { id: 'H001066', name: 'Steven Horsford', party: 'D', state: 'NV' }],
  versions: [{ code: 'rh', name: 'Reported in House', date: '2026-11-24' }, { code: 'ih', name: 'Introduced in House', date: '2026-03-09' }],
  lobbying: { groups: 1, list: [{ client: 'Example & Sons <Bankers>', filings: 2, latest: '2026-10-20', text: 'H.R. 7866, American Lending Fairness Act', url: 'https://lda.senate.gov/filings/public/filing/x/print/' }] },
});
export const files = bill({
  type: 'hr', number: 185, title: 'Epstein Files Transparency Act II', introduced: '2025-01-03',
  actions: [
    { date: '2025-01-03', text: 'Introduced in House' },
    { date: '2026-12-02', text: 'Passed/agreed to in House: On passage Passed by voice vote.' },
    { date: '2026-12-04', text: 'Passed/agreed to in Senate: Passed Senate without amendment by Unanimous Consent.' },
    { date: '2026-12-08', text: 'Presented to President.' },
    { date: '2026-12-16', text: 'Vetoed by President.' },
    { date: '2026-12-17', text: 'Passed House over veto: 415 - 5 (Roll no. 379).' },
    { date: '2026-12-17', text: 'Passed Senate over veto by Yea-Nay Vote. 98 - 1. Record Vote Number: 316.' },
    { date: '2026-12-17', text: 'Became Public Law No: 119-164.' },
  ],
});
export const nasa = bill({
  type: 'hr', number: 7273, title: 'NASA Authorization Act', introduced: '2026-02-01',
  actions: [
    { date: '2026-12-16', text: 'Passed/agreed to in House: On motion to suspend the rules and pass the bill, as amended Agreed to by the Yeas and Nays: (2/3 required): 413 - 10 (Roll no. 377).' },
    { date: '2026-12-18', text: 'Passed/agreed to in Senate: Passed Senate without amendment by Unanimous Consent.' },
    { date: '2026-12-22', text: 'Presented to President.' },
  ],
});
export const defense = bill({ type: 'hr', number: 11244, title: 'National Defense Authorization Act for Fiscal Year 2027', introduced: '2026-10-01' });

export const votes: Vote[] = [
  vote({ chamber: 'House', number: 379, date: '2026-12-17', question: 'Passage, Objections of the President To The Contrary Notwithstanding', result: 'Passed', yes: 415, no: 5, required: '2/3', billId: files.id, url: 'https://clerk.house.gov/evs/2026/roll379.xml' }),
  vote({ chamber: 'Senate', number: 316, date: '2026-12-17', question: 'On Overriding the Veto', result: 'Veto Overridden', yes: 98, no: 1, required: '2/3', billId: files.id }),
  vote({ chamber: 'House', number: 377, date: '2026-12-16', question: 'On Motion to Suspend the Rules and Pass, as Amended', result: 'Passed', yes: 413, no: 10, required: '2/3', billId: nasa.id }),
  vote({ chamber: 'House', number: 366, date: '2026-12-16', question: 'On Motion to Suspend the Rules and Pass, as Amended', result: 'Failed', yes: 205, no: 216, required: '2/3', billId: defense.id }),
  vote({ chamber: 'Senate', number: 334, date: '2026-12-20', question: 'On the Nomination', subject: 'Christopher Mufarrige, of Virginia, to be a Federal Trade Commissioner', result: 'Nomination Rejected', yes: 47, no: 51, required: '1/2' }),
];
export const hearing: Hearing = {
  id: '119522', title: 'Strengthening the American Economy: Promoting Growth, Opportunity, and Prosperity', date: '2026-09-02', chamber: 'House', type: 'Hearing', status: 'Scheduled',
  start: '10:00 a.m.', place: '2128 Rayburn House Office Building', committees: ['House Financial Services Committee'], billIds: [lending.id],
  witnesses: [
    { key: 'a', name: 'Kathleen Kraninger', position: 'President and CEO', organization: 'Florida Bankers Association', documents: [{ kind: 'Written statement', url: 'https://docs.house.gov/x.pdf' }] },
    { key: 'b', name: 'Heath Tarbert', documents: [] },
  ],
  documents: [{ title: 'Committee memo', kind: 'Support document', url: 'https://docs.house.gov/m.pdf' }],
  recordings: [{ url: 'https://www.youtube.com/watch?v=kXMzTThB06o', name: '' }], coverage: { recording: 'present', documents: 'present', witnesses: 'present', transcript: 'unknown' },
};
export const records: Records = {
  congress: 119, asOf: '2026-12-23', releases: [{ catalog: 'SpicyGov', id: 'abcdef0123456789' }], bills: [lending, files, nasa, defense], votes, hearings: [hearing],
  senators: { voteIds: ['senate-2-316'], states: { FL: [{ name: 'Rick Scott', votes: ['Yea'] }, { name: 'Ashley Moody', votes: ['Yea'] }] } },
};
