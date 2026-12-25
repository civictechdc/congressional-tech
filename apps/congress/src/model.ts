/** The records the pages are written from, in one shape whichever catalog they came from. */
export type Chamber = 'House' | 'Senate';

export interface Member { id: string; name: string; party: string; state: string; }

export interface Action { date: string; text: string; }

export interface TextVersion { code: string; name: string; date: string; url?: string; }

export interface Summary { text: string; date: string; version: string; }

export interface Lobbying { client: string; filings: number; latest: string; text: string; url?: string; }

export interface Bill {
  id: string;
  congress: number;
  type: string;
  number: number;
  title: string;
  /** Set when `title` is the short name instead. */
  officialTitle?: string;
  /** Set when the other chamber put different text under this number. */
  replaced?: boolean;
  /** Every title the bill has had, to check that a filing means this bill. */
  otherTitles: string[];
  introduced: string;
  sponsor?: Member;
  policyArea?: string;
  summary?: Summary;
  actions: Action[];
  cosponsors: Member[];
  versions: TextVersion[];
  /** Every group is counted, and the ones with the most filings are listed. */
  lobbying: { groups: number; list: Lobbying[] };
  costEstimates: { title: string; date: string; url?: string }[];
}

export interface Vote {
  id: string;
  chamber: Chamber;
  number: number;
  date: string;
  question: string;
  subject: string;
  result: string;
  yes: number;
  no: number;
  /** The share the chamber's rules asked for, as the record states it, such as "2/3". */
  required: string;
  billId?: string;
  url?: string;
}

export interface Witness {
  key: string;
  name: string;
  position?: string;
  organization?: string;
  documents: { kind: string; url: string }[];
}

export interface HearingDocument { title: string; kind: string; url: string; }

export interface Hearing {
  id: string;
  title: string;
  date: string;
  chamber?: string;
  type: string;
  status: string;
  start?: string;
  place?: string;
  committees: string[];
  billIds: string[];
  witnesses: Witness[];
  documents: HearingDocument[];
  recordings: { url: string; name: string }[];
  /** What the archive says about each part: present, partial, unknown and so on. */
  coverage: Record<string, string>;
}

export interface SenatorVotes { states: Record<string, { name: string; votes: string[] }[]>; voteIds: string[]; }

export interface Records {
  congress: number;
  /** The newest date found in the records themselves. */
  asOf: string;
  releases: { catalog: string; id: string }[];
  bills: Bill[];
  votes: Vote[];
  hearings: Hearing[];
  senators: SenatorVotes;
}
