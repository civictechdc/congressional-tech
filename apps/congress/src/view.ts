/** The records with the lookups and standings that more than one page needs. */
import { billLabel, standingOf, wasHeld, type Standing } from './facts.ts';
import type { Bill, Hearing, Records, Vote, Witness } from './model.ts';

export interface View {
  records: Records;
  bills: ReadonlyMap<string, Bill>;
  hearings: ReadonlyMap<string, Hearing>;
  votes: ReadonlyMap<string, Vote>;
  votesOf: ReadonlyMap<string, Vote[]>;
  hearingsOf: ReadonlyMap<string, Hearing[]>;
  standings: ReadonlyMap<string, Standing>;
}

function groupBy<T>(items: readonly T[], keys: (item: T) => readonly string[]): Map<string, T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    for (const key of new Set(keys(item))) {
      const group = groups.get(key);
      if (group) group.push(item); else groups.set(key, [item]);
    }
  }
  return groups;
}

export function viewOf(records: Records): View {
  const votesOf = groupBy(records.votes, (v) => (v.billId ? [v.billId] : []));
  return {
    records,
    bills: new Map(records.bills.map((b) => [b.id, b])),
    hearings: new Map(records.hearings.map((h) => [h.id, h])),
    votes: new Map(records.votes.map((v) => [v.id, v])),
    votesOf,
    hearingsOf: groupBy(records.hearings.filter(wasHeld), (h) => h.billIds),
    standings: new Map(records.bills.map((b) => [b.id, standingOf(b, votesOf.get(b.id))])),
  };
}

/** A person's title and group, once when the record gives the same words for both. */
export const roleOf = (w: Witness): string => [...new Set([w.position, w.organization].filter(Boolean))].join(', ');

export const nameOf = (view: View, id?: string): string | undefined => {
  const bill = id ? view.bills.get(id) : undefined;
  return bill && `${bill.title} (${billLabel(bill)})`;
};
