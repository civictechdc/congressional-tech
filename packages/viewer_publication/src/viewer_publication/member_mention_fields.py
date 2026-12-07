"""Literal additional prose bindings for the published archive schema."""

from dataclasses import dataclass
from datetime import date, datetime
import re


@dataclass(frozen=True)
class Field:
    path: str
    day: str | None = None
    item: str | None = None


FIELDS = {
    "bill_actions": (
        Field("action_text", "action_date"),
    ),
    "bills": (
        Field("latest_action_text", "latest_action_date"),
        Field("related_bills[].title", item="bill_id"),
        Field("cbo_estimates[].description", "date", "publication_id"),
        Field("floor_votes[].question", "date", "vote_id"),
        Field("amendments[].purpose", item="amendment_id"),
        Field("amendments[].latest_action_text", "latest_action_date", "amendment_id"),
        Field("committee_activities[].activity", "date", "system_code"),
    ),
    "nominations": (
        Field("latest_action_text", "latest_action_date"),
        Field("committee_activities[].activities[].name", "date"),
        Field("floor_votes[].question", "date", "vote_id"),
    ),
    "roll_call_votes": (
        Field("question"), Field("vote_desc"), Field("vote_question_text"), Field("vote_title"),
        Field("documents[].name", item="number"), Field("documents[].short_title", item="number"),
        Field("documents[].title", item="number"), Field("amendments[].purpose", item="number"),
        Field("amendments[].to_document_short_title", item="to_document_number"),
        Field("bill_references[].full_action_name", "date", "bill_id"),
    ),
}
KEYS = {
    "bill_actions": ("bill_id", "action_index"),
    "bills": ("bill_id",),
    "nominations": ("nomination_id",),
    "roll_call_votes": ("vote_id",),
}
UNCERTAIN_VOTE_DATE = "conflicting_native_vote_dates"


def calendar_day(value):
    """Read a literal day or full timestamp while preserving its stated calendar day."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|[T ])", value):
        return None
    try:
        return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value).date()
    except ValueError:
        return None


def required_columns(table, bindings):
    columns = {*KEYS[table]}
    for binding in bindings:
        parts = binding.path.split(".")
        columns.add(parts[0].removesuffix("[]"))
        if len(parts) == 1 and binding.day is not None:
            columns.add(binding.day)
    if table in {"bill_actions", "roll_call_votes"}:
        columns.update(("source_generation", "source_reference"))
    if table == "roll_call_votes":
        columns.update(("congress", "vote_day", "vote_date"))
    return sorted(columns)


def values(row, path):
    """Yield exact nested array locations and the containing object for a registered field."""
    parts = path.split(".")
    objects = [(row, "", None)]
    for part in parts[:-1]:
        name = part.removesuffix("[]")
        objects = [
            (item, f"{prefix}{name}[{i}].", i)
            for container, prefix, _ in objects
            for i, item in enumerate(container.get(name) or ())
            if item is not None
        ]
    name = parts[-1]
    for container, prefix, ordinal in objects:
        yield container, f"{prefix}{name}", ordinal, container.get(name)


def vote_day(row):
    day = calendar_day(row["vote_day"])
    recorded = calendar_day(row["vote_date"])
    if day and recorded and day != recorded:
        return None, UNCERTAIN_VOTE_DATE
    if day:
        return day, "roll_call_votes.vote_day"
    if recorded:
        return recorded, "roll_call_votes.vote_date"
    return None, None


def action_date(table, row, container, binding):
    if binding.day:
        day = calendar_day(container.get(binding.day))
        path = binding.path.rpartition(".")[0]
        prefix = f"{table}.{path}." if path else f"{table}."
        return (day, prefix + binding.day) if day is not None else (None, None)
    if table == "roll_call_votes":
        return vote_day(row)
    return None, None


def source_identity(table, row):
    parts = [row[key] for key in KEYS[table]]
    if any(part is None or part == "" for part in parts):
        raise ValueError(f"Missing identity for {table} member-mention source")
    record_id = ":".join(str(part) for part in parts)
    congress = row.get("congress") or (str(parts[0]).split("-", 1)[0] if table != "roll_call_votes" else None)
    return record_id, int(congress) if isinstance(congress, str) and congress.isdecimal() else None
