"""Bind a GPO print's attributions to its roster and witness list."""

from __future__ import annotations

import re

from spicy_docs_persons import LinkStatus, fold_text

from congress_api.matching import speaker_names as names
from congress_api.models.transcription import Person, Transcript
from congress_api.parsers.gpo_text import ROLE_WORDS, WITNESS_TITLES

# The parser ends the tail just before "presiding". Work back from there
# so a building abbreviation in parentheses cannot be mistaken for the chair.
_PRESIDING_NAME = re.compile(
    r"(?:^|,|\b(?=(?:Hon\.|Honorable|Senator|Representative|Chairman|Chairwoman)\s))\s*"
    r"(?P<name>[^,()\[\]]+?(?:,\s*(?:Jr|Sr|II|III|IV)\.?)?)"
    r"\s*(?:\[[^\]]*\]|\([^)]*\)|,\s*(?:(?:acting|vice)\s+)?"
    r"(?:chair(?:man|woman|person)?|ranking member)(?:\s+of [^,]+)?)?\s*,?\s*$",
    re.I,
)


def bind_gpo_transcript(transcript: Transcript) -> Transcript:
    """Replace printed labels with participant keys, preserving unresolved speakers separately."""
    binding = (transcript.__pydantic_extra__ or {}).get("speaker_binding")
    if not binding:
        return transcript
    bound = Transcript.model_validate(transcript.model_dump(exclude={"speaker_binding"}))
    header, participants = bound.header, bound.participants
    header.present = list(binding["caller_present"])
    titles = set(binding["titles"]) | ROLE_WORDS.keys() | WITNESS_TITLES
    members = {key: person for key, person in participants.items() if person.role in names.MEMBER_ROLES}
    supplied = names.SpeakerRoster(members, as_of=header.date)
    subcommittee = set()
    for row in binding["roster"]:
        name = row["name"]
        match = supplied.resolve(name, role="member")
        if row["state"] and (match.status == LinkStatus.AMBIGUOUS or
                             (match.entity_id and participants[match.entity_id].state)):
            match = supplied.resolve(name, role="member", state=row["state"])
        key = match.entity_id
        if key is None:
            key = names.unused_key(participants, name)
            participants[key] = Person(name=name, role=row["role"], surname=names.surname(name))
        person = participants[key]
        person.state = person.state or row["state"]
        if row["role"] != "member":
            person.role = row["role"]
        if row["key"] in binding["subcommittee_keys"]:
            subcommittee.add(key)

    # Only the printed attendance list may supplement the supplied roster.
    # Unresolved speech labels and ambiguous attendance entries stay outside it.
    listed = participants.copy()
    roster = names.SpeakerRoster(listed, as_of=header.date)
    unresolved: dict[tuple[str, str | None], str] = {}

    def resolve(reference: str, role_hint: str = "") -> str:
        words = reference.split()
        if header.presiding and all(w.rstrip(".").lower() in ROLE_WORDS.keys() | {"the", "vice", "acting"} for w in words):
            return header.presiding
        first = words[0].rstrip(".").lower() if len(words) > 1 else ""
        title = first if first in titles else ""
        name = " ".join(words[1:]) if title else reference
        role = role_hint or ROLE_WORDS.get(title)
        result = roster.resolve(reference, role="member" if role else None,
                                prefer=subcommittee | set(header.present))
        if result.status == LinkStatus.MATCHED:
            key = result.entity_id
        else:
            # Repeated unknown labels can share a placeholder, never a roster identity.
            label = (fold_text(name), result.reason)
            if label not in unresolved:
                key = names.unused_key(participants, name)
                unresolved[label] = key
                participants[key] = Person(name=name, role=role or "unknown", surname=names.surname(name))
            key = unresolved[label]
            if role_hint == "member" and result.reason == "unknown_person":
                listed[key] = participants[key]
        person = participants[key]
        if title in ("mr", "ms", "mrs", "miss", "dr", "senator") and not person.honorific:
            person.honorific = title.capitalize() + ("." if title != "senator" else "")
        if role in ("chair", "ranking_member") and person.role in ("member", "unknown"):
            person.role = role
        return key

    # Resolve the whole presiding name. Choosing the first surname in the
    # convening sentence misattributes every later "The Chairman" on a tie.
    tail = binding.get("convening_tail") or ""
    phrase = _PRESIDING_NAME.search(tail)
    if phrase:
        presiding = roster.resolve(phrase["name"].strip(), role="member", prefer=subcommittee)
        if presiding.status == LinkStatus.MATCHED:
            header.presiding = presiding.entity_id
            participants[header.presiding].role = "chair"

    for op in binding["ops"]:
        if op["op"] == "present":
            header.present = [resolve(name, role_hint="member") for name in op["names"]]
            roster = names.SpeakerRoster(listed, as_of=header.date)
        elif op["op"] == "turn":
            key = resolve(op["reference"])
            bound.turns[op["index"]].speaker = key
            if op["statement"] and participants[key].role == "unknown":
                participants[key].role = "witness"
        elif op["op"] == "insert":
            result = roster.resolve(op["reference"], prefer=subcommittee | set(header.present))
            bound.inserts[op["index"]].for_person = result.entity_id or ""
    return bound
