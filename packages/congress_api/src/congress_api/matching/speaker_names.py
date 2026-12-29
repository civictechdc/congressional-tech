"""Resolve printed names within one hearing. Keep the print's spelling for display."""

from __future__ import annotations

import re
from datetime import date

from spicy_docs_persons import (
    LinkStatus,
    MentionMatch,
    PersonMentionIndex,
    PersonRosterEntry,
    SUFFIXES as SUFFIXES,
    SURNAME_PARTICLES,
    fold_text,
    normalize_person_name,
)

from congress_api.models.transcription import Person
from congress_api.parsers.gpo_text import WITNESS_TITLES
from congress_api.parsers.witness_names import unused_key as unused_key

MEMBER_ROLES = {"member", "chair", "ranking_member"}
_NICKNAME = re.compile(r'(?<=\s)["“]([^"”]+)["”](?=\s)')
_LEADERSHIP = re.compile(r"\b(?:chair\w*|presiding)\b", re.I)


def tokens(name: str) -> list[str]:
    """Canonical name words without titles, credentials, suffixes or initials."""
    return [word for word in normalize_person_name(name).tokens if len(word) > 1 or not word.isalpha()]


def surname(name: str, titles: set[str] = frozenset()) -> str:
    """Keep printed surname spelling, including untitled compounds like Sheila Jackson Lee."""
    words = name.split()
    if words and words[0].rstrip(".").lower() in titles:
        words = words[1:]
    parsed = normalize_person_name(" ".join(words))
    if not parsed.last:
        return ""
    # Preserve an unhyphenated second surname when the print has no separate
    # family field. The normalizer reads "Jackson" in "Sheila Jackson Lee" as middle.
    family = parsed.family_tokens
    if parsed.first in SURNAME_PARTICLES and len(parsed.tokens) == 2:
        family = parsed.tokens
    elif not parsed.surname_first and parsed.middle and not _NICKNAME.search(name):
        family = (*[word for word in parsed.middle.split() if len(word) > 1], *family)
    target = "".join(family)
    printed = []
    if parsed.surname_first:
        words = name.split(",", 1)[0].split()
    for word in reversed(words):
        folded = re.sub(r"[\W_]", "", fold_text(word))
        if folded and target.endswith(folded):
            printed.append(word.strip(","))
            target = target[:-len(folded)]
            if not target:
                return " ".join(reversed(printed))
    return parsed.last


def _entry(key: str, person: Person) -> PersonRosterEntry:
    nickname = _NICKNAME.search(person.name)
    role = "member" if person.role in MEMBER_ROLES else person.role
    # The index infers presiding officers from titles. An outside board chair
    # cannot answer "The Chairman" on behalf of the hearing committee.
    titles = tuple(
        _LEADERSHIP.sub("", title).strip()
        for title in (person.honorific, getattr(person, "rank", ""), person.position) if title
    )
    return PersonRosterEntry(
        entity_id=key,
        full_name=_NICKNAME.sub("", person.name),
        nickname=nickname[1] if nickname else None,
        roles=(role,),
        titles=titles,
        state=person.state,
        is_chair=person.role == "chair",
        active_start=getattr(person, "active_start", None),
        active_end=getattr(person, "active_end", None),
    )


class SpeakerRoster:
    """Index the supplied participants once. Inferred speakers never enlarge the roster."""

    def __init__(self, participants: dict[str, Person], *, as_of: str | date | None):
        try:
            self.day = date.fromisoformat(as_of) if isinstance(as_of, str) and as_of else as_of or None
        except ValueError:
            self.day = None
        entries = [_entry(key, person) for key, person in participants.items() if person.role != "unknown"]
        # Legacy callers can supply an undated, single-print list. Never query a
        # service history without the hearing day, even if only one term is dated.
        if not self.day and any(e.active_start or e.active_end for e in entries):
            entries = []
        self.entries = {e.entity_id: e for e in entries}
        self.index = PersonMentionIndex(entries)
        self.members_only = bool(entries) and all(e.roles == ("member",) for e in entries)

    def resolve(
        self, reference: str, *, role: str | None = None, state: str | None = None, prefer=frozenset(),
    ) -> MentionMatch:
        # A role is positive evidence in the index. Do not let a model's
        # "witness" tag turn an unqualified surname into a confident match.
        if role != "member" and (role or self.members_only):
            parsed = normalize_person_name(reference)
            if not parsed.first and not parsed.detected_titles:
                role = None
            elif not role and self.members_only and not parsed.detected_titles:
                # In a members-only roll "Jackson Lee" can be a compound surname.
                role = "member"
        result = self.index.resolve_mention(reference, as_of=self.day, role=role, state=state)
        # A print may address a member as Judge or omit a secretary's office
        # from the witness list. Try the participant's actual hearing role
        # only when the title failed and the name leaves exactly one candidate.
        if role is None and result.reason == "role_mismatch":
            title, _, name = reference.partition(" ")
            if title.rstrip(".").lower() in WITNESS_TITLES:
                neutral = self.index.resolve_mention(name, as_of=self.day, state=state)
                if len(neutral.candidates) == 1:
                    hearing_role = self.entries[neutral.candidates[0]].roles[0]
                    if hearing_role in ("member", "witness"):
                        return self.index.resolve_mention(reference, as_of=self.day, role=hearing_role, state=state)

        # Explicit attendance supplies member evidence for a bare surname,
        # whether one member or several share it. A titled tie already has
        # that evidence. Never relax the score or margin for another rule.
        bare = result.rule == "bare_surname" and result.reason == "below_min_score"
        tied = result.rule == "title_surname" and result.reason == "tie"
        if prefer and result.status == LinkStatus.AMBIGUOUS and (bare or tied):
            preferred = {key for key in prefer.intersection(result.candidates)
                         if self.entries[key].roles == ("member",)}
            if len(preferred) == 1:
                scoped = PersonMentionIndex(self.entries[key] for key in preferred)
                return scoped.resolve_mention(reference, as_of=self.day, role="member" if bare else role, state=state)
        return result


def match(participants: dict[str, Person], reference: str, prefer: set[str] = frozenset()) -> str | None:
    """The participant key for a single-print roster, or None for AMBIGUOUS and NIL."""
    return SpeakerRoster(participants, as_of=None).resolve(reference, prefer=prefer).entity_id
