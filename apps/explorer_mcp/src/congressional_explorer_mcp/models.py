"""Queries use the release's identifiers; no legacy catalog identities."""
from typing import Any, Literal
import re
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

MAX_BYTES = 128 << 10


class ExplorerError(ValueError):
    pass


def exact_scalar(value, column_type, field):
    """Normalize integer spellings before SQL; never let a comparison round an ID."""
    bits = {'TINYINT': 8, 'SMALLINT': 16, 'INTEGER': 32, 'BIGINT': 64, 'HUGEINT': 128}.get(column_type.removeprefix('U'))
    if bits is not None:
        message = f'{field} requires a base-10 integer within {column_type} range; decimals, exponents and booleans are not accepted'
        if isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+', value.strip()):
            try:
                value = int(value.strip())
            except ValueError:
                raise ExplorerError(message) from None
        unsigned = column_type.startswith('U')
        lower, upper = (0, 2**bits) if unsigned else (-2**(bits-1), 2**(bits-1))
        if type(value) is not int or not lower <= value < upper:
            raise ExplorerError(message)
    elif column_type == 'VARCHAR':
        if not isinstance(value, str):
            raise ExplorerError(f'{field} requires text; preserve the published identifier or value exactly')
        name = field.split('.')[-1]
        if name in {'nomination_id', 'measure_key'}:
            lowered = value.strip().lower()
            compact_pn = re.fullmatch(r'([1-9][0-9]*)-pn([1-9][0-9]*(?:-[1-9][0-9]*)?)', lowered)
            return f'{compact_pn.group(1)}-pn-{compact_pn.group(2)}' if compact_pn else lowered
        if name in {'system_code', 'parent_system_code', 'committee_key', 'bill_id', 'witness_key', 'link_key', 'org_id', 'old_org_id', 'parent_org_id'}:
            return value.strip().lower()
        if name in {'bioguide_id', 'sponsor_bioguide_id', 'sponsor_bioguide'}:
            return value.strip().upper()
        if name in {'person_key', 'old_person_key'}:
            stripped = value.strip()
            if re.fullmatch(r'[a-zA-Z][0-9]{6}', stripped):
                return stripped.upper()
            if re.fullmatch(r'[a-fA-F0-9]{16}', stripped):
                return stripped.lower()
            return stripped
    elif column_type == 'BOOLEAN' and type(value) is not bool:
        raise ExplorerError(f'{field} requires a boolean (true or false)')
    return value


class Query(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Page(Query):
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=4096)

    @field_validator('limit', mode='before')
    @classmethod
    def _limit(cls, value):
        return exact_scalar(value, 'INTEGER', 'limit')


class DocumentSearch(Page):
    text: str = Field(default='', max_length=2000)
    congress: int | None = Field(default=None, ge=1, le=999)
    format: str | None = Field(default=None, min_length=1, max_length=64)
    document_kind: str | None = Field(default=None, min_length=1, max_length=64)
    committee_key: str | None = Field(default=None, min_length=1, max_length=64)
    meeting_key: StrictStr | StrictInt | None = None
    measure_key: str | None = Field(default=None, min_length=1, max_length=64)
    witness_key: str | None = Field(default=None, min_length=1, max_length=256)
    bioguide_id: str | None = Field(default=None, min_length=1, max_length=32)
    include_hidden: StrictBool = False
    sort: Literal['archive', 'recent', 'oldest'] = 'archive'
    include_suspect: StrictBool = False
    include_undated: StrictBool = False

    @field_validator('congress', mode='before')
    @classmethod
    def _congress(cls, value):
        return None if value is None else exact_scalar(value, 'SMALLINT', 'congress')

    @field_validator('meeting_key', mode='before')
    @classmethod
    def _meeting_key(cls, value):
        return None if value is None else str(exact_scalar(value, 'BIGINT', 'meeting_key'))

    @field_validator('committee_key', 'measure_key', 'witness_key', 'bioguide_id', mode='before')
    @classmethod
    def _keys(cls, value, info):
        return None if value is None else exact_scalar(value, 'VARCHAR', info.field_name)

    @field_validator('include_hidden', 'include_suspect', 'include_undated', mode='before')
    @classmethod
    def _include_hidden(cls, value, info):
        return exact_scalar(value, 'BOOLEAN', info.field_name)


class DocumentQuery(Page):
    link_key: str = Field(pattern='^[a-fA-F0-9]{16}$')
    release_id: str = Field(pattern='^[a-f0-9]{64}$')
    section: Literal['summary', 'sources', 'recoveries', 'text', 'page_metadata', 'selected_text'] = 'summary'
    query: StrictStr | None = Field(default=None, max_length=2000)
    page: int | None = Field(default=None, ge=1, le=100000)
    offset: int = Field(default=0, ge=0, le=100_000_000)
    max_chars: int = Field(default=8000, ge=1, le=65536)

    @field_validator('link_key', mode='after')
    @classmethod
    def _link_key(cls, value):
        return value.lower()

    @field_validator('page', mode='before')
    @classmethod
    def _page(cls, value):
        return None if value is None else exact_scalar(value, 'INTEGER', 'page')

    @field_validator('offset', mode='before')
    @classmethod
    def _offset(cls, value):
        return exact_scalar(value, 'INTEGER', 'offset')

    @field_validator('max_chars', mode='before')
    @classmethod
    def _max_chars(cls, value):
        return exact_scalar(value, 'INTEGER', 'max_chars')


class EntitySearch(Page):
    table: str
    text: str = Field(default='', max_length=2000)
    filters: dict[str, StrictStr | StrictInt | StrictBool] = Field(default_factory=dict, max_length=12)


class EntityQuery(Page):
    table: str
    id: StrictStr | StrictInt
    section: Literal['record', 'documents'] = 'record'
    mode: Literal['detail', 'summary'] = 'detail'
    fields: list[StrictStr] | None = Field(default=None, min_length=1, max_length=128)


class DocumentBatch(Query):
    items: list[DocumentQuery] = Field(min_length=1, max_length=10)


class TextSearch(Page):
    text: str = Field(min_length=1, max_length=2000)
    match: Literal['phrase', 'all', 'any'] = 'phrase'
    committee_key: str | None = Field(default=None, max_length=64)
    document_type: str | None = Field(default=None, max_length=128)
    witness_key: str | None = Field(default=None, max_length=256)
    speaker: str | None = Field(default=None, max_length=256)
    source_kind: Literal['document', 'caption'] | None = None
    date_from: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    date_to: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    include_suspect: StrictBool = False

    @field_validator('text')
    @classmethod
    def _text(cls, value):
        if not value.strip():
            raise ValueError('Search text must contain a word or phrase')
        return value

    @field_validator('date_from', 'date_to')
    @classmethod
    def _date(cls, value):
        if value is not None:
            from datetime import date
            date.fromisoformat(value)
        return value


class SqlQuery(Query):
    sql: str = Field(min_length=1, max_length=32768)
    parameters: list[Any] = Field(default_factory=list, max_length=100)
    limit: int = Field(default=100, ge=1, le=200)

    @field_validator('limit', mode='before')
    @classmethod
    def _limit(cls, value):
        return exact_scalar(value, 'INTEGER', 'limit')


class DatedPage(Page):
    since: str | None = None
    until: str | None = None
    chamber: Literal['house', 'senate', 'joint'] | None = None

    @field_validator('since', 'until')
    @classmethod
    def _iso_date(cls, value):
        from datetime import date
        if value is not None and (not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) or date.fromisoformat(value).isoformat() != value):
            raise ValueError('Use an ISO calendar date: YYYY-MM-DD')
        return value

    def window(self):
        if self.since and self.until and self.since >= self.until:
            raise ExplorerError('until must be later than since; since is inclusive and until is exclusive')
        return self


class BillActions(DatedPage):
    bill_id: str | None = Field(default=None, max_length=64)


class RollCalls(DatedPage):
    bill_id: str | None = Field(default=None, max_length=64)
    vote_id: str | None = Field(default=None, max_length=128)


class MemberBallots(DatedPage):
    vote_id: str | None = Field(default=None, max_length=128)
    member_key: str | None = Field(default=None, max_length=128)
    bioguide_id: str | None = Field(default=None, max_length=32)


class ActivityQuery(DatedPage):
    since: str
    committee: str | None = Field(default=None, max_length=256)
    topic: str | None = Field(default=None, max_length=256)


class ResearchQuery(DatedPage):
    name: Literal[
        'recent_bills',
        'pending_nominations',
        'hearings_by_committee',
        'legislation_by_subject',
        'organization_dossier',
        'accountability_documents',
    ]
    committee: str | None = Field(default=None, max_length=256)
    subject: str | None = Field(default=None, max_length=256)
    org_id: str | None = Field(default=None, max_length=256)
    churn_kind: Literal['all', 'removed', 'retired', 'recovered', 'multi_edition'] | None = None


class SpicyEntityQuery(Query):
    system: str = Field(min_length=1, max_length=64)
    identifier: str = Field(min_length=1, max_length=256)
    entity_kind: Literal['person', 'organization'] | None = None
    include_relationships: StrictBool = False
    limit: int = Field(default=5, ge=1, le=25)

    @field_validator('limit', mode='before')
    @classmethod
    def _limit(cls, value):
        return exact_scalar(value, 'INTEGER', 'limit')

    @field_validator('include_relationships', mode='before')
    @classmethod
    def _include_relationships(cls, value):
        return exact_scalar(value, 'BOOLEAN', 'include_relationships')


class EntityRelationshipsQuery(Query):
    entity_id: str | None = Field(default=None, min_length=1, max_length=256)
    system: str | None = Field(default=None, min_length=1, max_length=64)
    identifier: str | None = Field(default=None, min_length=1, max_length=256)
    entity_kind: Literal['person', 'organization'] | None = None
    relationship_type: str | None = Field(default=None, min_length=1, max_length=64)
    direction: Literal['all', 'outgoing', 'incoming'] = 'all'
    current_only: StrictBool = False
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)

    @field_validator('limit', 'offset', mode='before')
    @classmethod
    def _bounds(cls, value, info):
        return exact_scalar(value, 'INTEGER', info.field_name)

    @field_validator('current_only', mode='before')
    @classmethod
    def _current_only(cls, value):
        return exact_scalar(value, 'BOOLEAN', 'current_only')


class WitnessDisclosuresQuery(Query):
    witness_key: str | None = Field(default=None, min_length=1, max_length=256)
    entity_id: str | None = Field(default=None, min_length=1, max_length=256)
    query: str | None = Field(default=None, min_length=1, max_length=256)
    funder: str | None = Field(default=None, min_length=1, max_length=256)
    recipient: str | None = Field(default=None, min_length=1, max_length=256)
    disclosure_type: Literal['federal_grant_contract', 'foreign_gov_payment'] | None = None
    claim_type: Literal[
        'employment',
        'fiduciary',
        'represented_entity',
        'education',
        'military_rank',
        'bar_admission',
        'orcid',
    ] | None = None
    include: Literal['all', 'grants', 'career'] = 'all'
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)

    @field_validator('witness_key', mode='before')
    @classmethod
    def _witness_key(cls, value):
        return None if value is None else exact_scalar(value, 'VARCHAR', 'witness_key')

    @field_validator('limit', 'offset', mode='before')
    @classmethod
    def _bounds(cls, value, info):
        return exact_scalar(value, 'INTEGER', info.field_name)
