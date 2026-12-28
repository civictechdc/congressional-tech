"""Canonical 13-table lookup key definitions shared without pulling heavy sidecar deps."""
from __future__ import annotations

from typing import Any

LOOKUP_KEYS: tuple[dict[str, Any], ...] = (
    {'dataset': 'members', 'fields': ['bioguide_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one Member of Congress by official Bioguide ID.'},
    {'dataset': 'people', 'fields': ['person_key'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one CT witness person grouping by person_key.'},
    {'dataset': 'people', 'fields': ['bioguide_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup a Member-linked CT witness person grouping by Bioguide ID.'},
    {'dataset': 'witnesses', 'fields': ['witness_key'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one hearing witness appearance record by witness_key.'},
    {'dataset': 'witnesses', 'fields': ['event_id'], 'cardinality': 'one-to-many', 'meaning': 'List witness appearances recorded for one committee meeting event_id.'},
    {'dataset': 'organizations', 'fields': ['org_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one CT witness organization profile by org_id.'},
    {'dataset': 'organization_ids', 'fields': ['scheme', 'value'], 'cardinality': 'one-to-many', 'meaning': 'Resolve an external organization identifier (UEI, EIN, CIK, ROR, Wikidata, LDA) to CT org_id.'},
    {'dataset': 'meetings', 'fields': ['event_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one congressional committee hearing/meeting by event_id.'},
    {'dataset': 'bills', 'fields': ['bill_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one referenced congressional bill profile by bill_id.'},
    {'dataset': 'bills', 'fields': ['sponsor_bioguide_id'], 'cardinality': 'one-to-many', 'meaning': 'List archive-referenced bills sponsored by a Member Bioguide ID.'},
    {'dataset': 'nominations', 'fields': ['nomination_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one archive-referenced Senate nomination by nomination_id.'},
    {'dataset': 'committees', 'fields': ['system_code'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one House, Senate, or Joint committee by system_code.'},
    {'dataset': 'rosters', 'fields': ['bioguide_id'], 'cardinality': 'one-to-many', 'meaning': 'List committee roster assignments for a Member Bioguide ID.'},
    {'dataset': 'rosters', 'fields': ['system_code'], 'cardinality': 'one-to-many', 'meaning': 'List committee seat assignments for a committee system_code.'},
    {'dataset': 'roll_call_votes', 'fields': ['vote_id'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one recorded House or Senate roll-call vote by vote_id.'},
    {'dataset': 'member_votes', 'fields': ['vote_id'], 'cardinality': 'one-to-many', 'meaning': 'List individual Member ballots cast on one roll-call vote_id.'},
    {'dataset': 'member_votes', 'fields': ['bioguide_id'], 'cardinality': 'one-to-many', 'meaning': 'List recorded roll-call ballots cast by one Member Bioguide ID.'},
    {'dataset': 'detail', 'fields': ['link_key'], 'cardinality': 'one-to-one', 'meaning': 'Lookup one archived document detail record by hex link_key.'},
)
