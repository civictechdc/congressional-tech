import {congressLabel, formatChamber, ordinal} from './archive-metadata.ts';

export function recordedCongresses(values: readonly unknown[]) {
  const numbers = [...new Set(values.map(Number).filter(n=>congressLabel(n)))].sort((a,b)=>b-a);
  const ranges: string[] = [];
  for (let i=0;i<numbers.length;i++) {
    const last = numbers[i];
    while (i+1<numbers.length && numbers[i+1]===numbers[i]-1) i++;
    const first = numbers[i];
    ranges.push(first===last ? congressLabel(first)! : ordinal(first)+'–'+ordinal(last)+' Congresses');
  }
  return ranges.join(', ');
}

type Term = {
  congress?: string | number; state?: string; district?: number | string; chamber?: string; party?: string;
  start_year?: string | number; start?: string; end_year?: string | number; end?: string;
};

export function serviceHistory(terms: readonly Term[]) {
  const groups = new Map<string,{description:string;congresses:number[];dates:string[]}>();
  for (const term of terms) {
    const district = term.district == null ? term.state : [term.state,term.district].filter(x=>x!=null).join('-');
    const chamber = formatChamber(term.chamber);
    const description = [chamber,term.party,district].filter(Boolean).join(' · ');
    const key = JSON.stringify([term.chamber,term.party,term.state,term.district]);
    const group = groups.get(key) ?? {description,congresses:[],dates:[]};
    if (congressLabel(term.congress)) group.congresses.push(Number(term.congress));
    else {
      const from=term.start_year||term.start, through=term.end_year||term.end;
      const date=from && through ? from+'–'+through : from ? 'From '+from : through ? 'Through '+through : 'Dates unavailable';
      if (!group.dates.includes(date)) group.dates.push(date);
    }
    groups.set(key,group);
  }
  return [...groups.values()].map(group=>({
    description:group.description,
    period:[recordedCongresses(group.congresses),...group.dates].filter(Boolean).join(', '),
  }));
}
