"""Names and affiliations in GPO witness lines and committee pages.

Read civil, clerical and military titles, suffixes and credentials, including
surname-first GPO lines. Return plain fields for the inventory and transcriber;
contents headings and offices are not names. No transcription dependency.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping

from spicy_docs_persons import SURNAME_PARTICLES, normalize_person_name

from .witness_credentials import (
    CIVIL_PREFIX,
    CREDENTIAL,
    MILITARY_RANK as MILITARY_RANK,
    MILITARY_RANK_PHRASE,
    MODS_CREDENTIAL,
    SUFFIX,
    TITLE,
    TITLE_PART as TITLE_PART,
    _BRANCH_ABBR,
    _BRANCH_FULL,
    _LEADING_SEG_CREDENTIAL,
    _MID_NAME_DEGREE_ROLE,
    _MODS_LEADING_SEG_CREDENTIAL,
    _ORG_NOUN,
    _PERSONAL_ROLE,
    _TOP_COMMA,
    _TRAILING_RET_PAREN,
    _is_mid_degree_role_tail,
    _is_organization_only,
    _pop_trailing_credentials_from_words,
    _split_witness_commas,
    peel_leading_position_credentials as peel_leading_position_credentials,
    split_rank_and_credentials as split_rank_and_credentials,
)

# The print also uses the Dutch particles ten and ter in surname-first lines.
_PARTICLES = "|".join(sorted(SURNAME_PARTICLES | {"ten", "ter"}))
PARTICLE_SURNAME = re.compile(rf"^(?:(?:{_PARTICLES}) )+[A-Z][\w'’-]*$")

## Degrees and licensures that may stand before the given name in surname-first GPO lines ("Woodruff, Ph.D., MPH, Tracey",
## "Lotzar, M.S.W., Eliyahu", "Claussen, CPA, Doug"); two-letter given-name initials ("J.H.", "T.J.") stay out.
DEGREE = re.compile(
    r"^(?:(?:Ph|PH|[Ee][Dd]|[Pp]sy|PSY|[Pp]harm|PHARM|[Ss][Cc])\.? ?D|[Dd][Rr]\.? ?P\.? ?H|D\.?P\.?H|D\.?D\.?S|D\.?M\.?D|D\.?V\.?M|V\.?M\.?D"
    r"|D\.?O|O\.?D|D\.?P\.?M|D\.?N\.?P|D\.?P\.?A|D\.?B\.?A|D\.?H\.?A|M\.?D|J\.?D|LL\.?[BM]|Esq"
    r"|M\.?P\.?H|M\.?S\.?P\.?H|M\.?H\.?S|M\.?H\.?A|M\.?B\.?A|M\.?P\.?A|M\.?P\.?P|M\.?S\.?W|M\.?S\.?N"
    r"|C\.?P\.?A|R\.?N)\.?$"
)

CONNECTIVE = {"and", "of", "for", "the", "to", "in", "on", "from", "by", "with", "at"}

## a post rather than a person ("State Director"), a name GPO ran together with the post ("Byrum, John Executive
##  Director"), or a document listed among the witnesses ("Printed Hearing Record") holds a noun of office or of paper
NOT_A_NAME = {
    "director", "manager", "officer", "president", "secretary", "administrator", "commissioner", "commissioners",
    "chairman", "chairwoman", "counsel", "attorney", "founder", "owner", "executive", "specialist", "professional",
    "coordinator", "advocate", "advocacy", "superintendent", "treasurer", "record", "testimony", "statement",
    "hearing", "panel", "witnesses",
}


def is_name(text: str) -> bool:
    """Could this be a person's name? GPO's witness lines include contents lines ("Answers to questions from
    the following ...") and the broken-off end of a position ("Security Officer and Security Services
    Administrator"); neither is two to six capitalised words without a connective, a noun of office or paper, or a digit."""
    words = [w.strip(",.-/").lower() for w in text.split()]
    return (
        2 <= len(words) <= 6
        and text[:1].isupper()
        and not any(c.isdigit() for c in text)
        and not (CONNECTIVE | NOT_A_NAME) & set(words)
    )


## GPO's footnote marker, "\1\" or "\*\", set after the item it annotates (a contents label, a name, a position)
FOOTNOTE = re.compile(r"\s*\\(?:\d+|\*)\\")

## a contents label GPO sets before a witness's name ("Prepared statement", "Submitted questions:", "Additional
##  information from", "Response to question submitted for the record by"), ended by its footnote marker, a dot leader
##  and page, or nothing at all; a page can carry GPO's character-entity residue ("60<greek-l>", "00 deg.")
ANSWER_WORDS = (
    r"(?:answers? to (?:submitted |additional )?questions|submitted questions"
    r"|responses? to (?:(?:submitted |additional |written )?questions|question submitted for the record))"
)
LABEL_WORDS = (
    r"(?:(?:supplement to |joint )?(?:opening |prepared |written )?statements?(?: and attachments)?(?: \d+)?(?: of)?"
    r"|" + ANSWER_WORDS
    + r"|additional (?:information|materials?)(?: supplied)?(?: (?:submitted )?for the record)?)"
)
LABEL_END = r"(?:\s*\\(?:\d+|\*)\\)*(?:\s*\.{3,}\s*(?:[\d\-]+\S*(?: deg\.)?)?)?"
CONTENTS_LABEL = re.compile(
    r"^\s*" + LABEL_WORDS + r":?(?:(?:\s*\\(?:\d+|\*)\\)+" + LABEL_END + r"|\s*\.{3,}\s*(?:[\d\-]+\S*(?: deg\.)?)?)\s*",
    re.I,
)
## the same label with no marker, before a name: "Prepared statement Erik D. Olson", "Submitted questions: Avalos, ...",
## "Answers to Submitted Questions, Mr. Jeff Hopkins", "Response to question submitted for the record by Jeanine Derby"
UNMARKED_LABEL = re.compile(
    r"^\s*(?:" + ANSWER_WORDS + LABEL_END + r",|" + LABEL_WORDS + LABEL_END + r"(?::|\s+(?:from|with|by))?)\s+(?=[A-Z])",
    re.I,
)
## a name that is still a contents label once read: the line names an entry, not a person
LABEL_NAME = re.compile(r"^\W*" + LABEL_WORDS + r"\b", re.I)

## GPO's footnote text, which runs on into the next witness's line ("... is available at http://...pdf. \2\ Mr. Peress
##  did not answer ... by the time of publication. David Mallino, ..."): a line holding it names, at most, whoever
##  follows its last sentence; one holding nothing after it names no one
FOOTNOTE_TEXT = re.compile(
    r"(?:has|have|are|is) been retained in|retained in the files|(?:is|are) available (?:at|as part)"
    r"|by the time of (?:publication|printing)|^\W*time of (?:publication|printing)",
    re.I,
)
FOOTNOTE_END = re.compile(
    r"(?:\.pdf|EventID=\d+|time of (?:publication|printing))\.\s+|retained in the files of the Committee\s+",
    re.I,
)

## a dot leader and the page list after it ("........ 62-75 ", "..... 102-115, 115-123 ", "....... 39,40 ")
LEADER = re.compile(r"\s*\.{4,}\s*(?:\d+(?:-\d+)?(?:,\s*\d+(?:-\d+)?)*,?)?\s*")
## the items a leader can end: a contents label or entry, never a witness's position
ENTRY_WORDS = re.compile(
    r"^\W*(?:" + LABEL_WORDS + r"|insert for the record|letters?\b|response|charts?\b|slides?\b|articles?\b)",
    re.I,
)


def split_leaders(text: str, *, mods_mode: bool = False) -> str:
    """GPO's dot leader separates two items on one line: a name from its position ("Kay E. Brown...... Director,
    ..."), a witness's line from its contents entry ("..., Department of Energy...... Insert for the record"), or a
    contents entry and its pages from the next witness's line ("Slides...... 62-75 Hines, William H., ..."). Keep
    the witness: the first item when it is a name, else the last item written as a witness line (a name and a
    position, so a bare Member's name between two entries is not one); a line of entries keeps its first."""
    items = [item.strip(" ,") for item in LEADER.split(text) if item.strip(" ,")]
    if len(items) <= 1:
        return items[0] if items else ""
    if not ENTRY_WORDS.match(items[0]) and is_name(_name_of(items[0], mods_mode=mods_mode)):
        return ", ".join([items[0], *(item for item in items[1:] if not ENTRY_WORDS.match(item))])
    people = [item for item in items[1:] if "," in item and not ENTRY_WORDS.match(item) and is_name(_name_of(item, mods_mode=mods_mode))]
    return people[-1] if people else items[0]


def drop_footnote_text(text: str) -> str:
    """The line after GPO's footnote text, or "" when footnote text runs to its end."""
    if not FOOTNOTE_TEXT.search(text):
        return text
    ends = list(FOOTNOTE_END.finditer(text))
    rest = text[ends[-1].end() :] if ends else ""
    return "" if FOOTNOTE_TEXT.search(rest) else rest


_PAGE_TOC_PREFIX = re.compile(r"^\s*Page\s+")
_GPO_BROKEN_NICKNAME_COMMA = re.compile(
    r"``([A-Za-z][A-Za-z.'-]{0,20})\s+([A-Z][A-Za-z.'-]+),\s*''\s*"
)
# A surname-first entry can put the field delimiter inside the nickname.
# Only move that comma after a printed surname and given names. A quoted
# document title later in the entry must keep its punctuation.
_GPO_SURNAME_NICKNAME = re.compile(
    r"^([A-Z][\w’'. -]{0,50},\s+(?:(?:Jr|Sr)\.,\s+)?(?:[A-Z][\w’'.-]*\s+){1,5})"
    r"``([A-Za-z][A-Za-z.'-]{0,20}),\s*''(?=\s+\S)"
)
_MODS_SURNAME_NICKNAME = re.compile(
    r"^([A-Z][\w’'. -]{0,50},\s+(?:(?:Jr|Sr)\.,\s+)?(?:[A-Z][\w’'.-]*\s+){1,5})"
    r"""(?:(?P<gpo>``)|")(?P<nick>[A-Za-z][A-Za-z.'-]{0,20}),\s*(?(gpo)''|")(?=\s+\S)"""
)
_GPO_PAIR_NICKNAME = re.compile(r"``([^`'\"\r\n]{1,30})''")
_HTML_ENTITY_RE = re.compile(r"&(?:[A-Za-z]{2,12}|#\d{2,5}|#x[0-9A-Fa-f]{2,5});")
_NOMINATION_TO_BE_RE = re.compile(
    r"^(?:Nomination\s+of\s+)?(.+?)\s+(to\s+be\s+(?:a\s+|an\s+|the\s+)?[A-Za-z].*)$",
    re.I,
)
_MODS_NOMINATION_TO_BE_RE = re.compile(
    r"^(?:Nomination\s+of\s+)?(.+?)\s+((?:Nominated\s+)?to\s+be\s+(?:a\s+|an\s+|the\s+)?[A-Za-z].*)$",
    re.I,
)
_NOMINATION_CONTENTS_TAIL = re.compile(
    r"(?<! for)(?<! of)[:;]?\s+(?:Testimony|Prepared statement|Biographical and professional information)$"
)
_ACCOMPANIED_SEMI_RE = re.compile(r"^([^;]+?)\s*;\s*accompanied\s+by\b.*$", re.I)
_TRAILING_BARE_ROLE_RE = re.compile(
    r"^(.+?)\s+(Secretary|Administrator|Commissioner|Director|Chairman|Chairwoman|Governor|Mayor|Ambassador)$"
)
_MODS_TRAILING_BARE_ROLE_RE = re.compile(
    r"^(.+?)\s+((?:Acting (?:Assistant )?)?(?:Secretary|Administrator|Commissioner|Director|"
    r"Chairman|Chairwoman|Governor|Mayor|Ambassador))$"
)


def _decode_html_entities(text: str) -> str:
    """Decode GPO/HTML named character entities (`H&oslash;eg` -> `Høeg`) without touching plain ampersands."""
    if "&" not in text or not _HTML_ENTITY_RE.search(text):
        return text
    return html.unescape(text)


def _normalize_gpo_nicknames(text: str, *, mods_mode: bool = False) -> str:
    """Normalize GPO LaTeX-style double-backtick nicknames (` ``Mel'' `) and repair comma-before-quote splits."""
    if "``" not in text and ('"' not in text or not mods_mode):
        return text
    text = _GPO_BROKEN_NICKNAME_COMMA.sub(r'"\1" \2, ', text)
    if not mods_mode:
        text = _GPO_SURNAME_NICKNAME.sub(r'\1"\2",', text)
    elif match := _MODS_SURNAME_NICKNAME.match(text):
        # A title after a role (e.g. Editor "Science,") keeps its punctuation.
        given = TITLE.sub("", match[1].split(",", 1)[1].strip() + " ")
        if not _PERSONAL_ROLE.search(given):
            text = f'{match[1]}"{match["nick"]}",{text[match.end():]}'
    return _GPO_PAIR_NICKNAME.sub(r'"\1"', text)


def _strip_page_toc_prefix(text: str) -> str:
    """Drop GPO's leading 'Page ' table-of-contents column header without stripping real 'Page <Surname>' names."""
    m = _PAGE_TOC_PREFIX.match(text)
    if not m:
        return text
    after = text[m.end() :]
    if not after:
        return text
    if (
        TITLE.match(after)
        or re.match(r"^(?:The\s+)?Hon(?:orable|\.)\b", after, re.I)
        or re.match(r"^(?:Hearing|Field\s+hearing)\s+held\s+on\b", after, re.I)
    ):
        return after
    head, sep, tail = after.partition(",")
    head_words = head.split()
    if len(head_words) >= 2 and not re.fullmatch(r"[A-Z]\.?", head_words[0]):
        return after
    if len(head_words) == 1 and sep:
        seg1 = tail.partition(",")[0].strip()
        if (
            seg1
            and not any(ch.isdigit() for ch in seg1)
            and not _PERSONAL_ROLE.search(seg1)
            and not _is_organization_only(seg1)
            and (
                TITLE.match(seg1 + " ")
                or is_name(f"{TITLE.sub('', seg1 + ' ').strip()} {head_words[0]}")
            )
        ):
            return after
    return text


def strip_contents_markers(text: str, *, mods_mode: bool = False) -> str:
    """A GPO line without footnote text, contents labels and footnote markers: "Prepared statement \\1\\ Answers to
    submitted questions\\2\\ John Bozzella, ..." is John Bozzella's line. A label with no marker is dropped only
    when a name follows it, so "Prepared statement on H.R. 841" stays as GPO wrote it."""
    text = drop_footnote_text(text)
    text = _strip_page_toc_prefix(text)
    while label := CONTENTS_LABEL.match(text):
        text = text[label.end() :]
    if (label := UNMARKED_LABEL.match(text)) and is_name(_name_of(text[label.end() :], mods_mode=mods_mode)):
        text = text[label.end() :]
    return split_leaders(FOOTNOTE.sub("", text), mods_mode=mods_mode).strip()


def _name_of(text: str, *, mods_mode: bool = False) -> str:
    return witness(text, mods_mode=mods_mode)["name"]


def _extract_rank_from_prefix(prefix: str, remainder: str, *, min_name_words: int) -> tuple[str, str]:
    """Extract a military rank and any attached `(Ret.)` from a matched title prefix when `remainder` names a person."""
    p = re.sub(r"\s+", " ", prefix.strip())
    ret_cred = ""
    if ret_m := re.search(
        r"\s*((?:" + _BRANCH_ABBR + r"\s+)?[(\[](?:(?:" + _BRANCH_ABBR + r"),?\s+)?(?:[Rr]et(?:ired)?\.?|RET)[)\]])$",
        p,
    ):
        ret_cred = ret_m.group(1).strip()
        p = p[: ret_m.start()].strip()
    if dr_m := re.search(r"\s*[(\[]Dr\.?[)\]]$", p, re.I):
        p = p[: dr_m.start()].strip()
    # Strip leading civil courtesy ("The Honorable Lieutenant General ...") before checking for a military rank.
    while cm := CIVIL_PREFIX.match(p + " "):
        p = (p + " ")[cm.end() :].strip()
    if not p:
        return "", ret_cred
    if re.fullmatch(MILITARY_RANK_PHRASE, p):
        parts = [s.strip() for s in _TOP_COMMA.split(remainder) if s.strip()]
        first_seg = parts[0] if parts else ""
        first_seg_clean = re.sub(r"\s*[(\[][^)\]]*[)\]]?$", "", first_seg).strip()
        ambiguous = p in ("General", "Major", "Captain", "Commander")
        needed = min_name_words if ambiguous else 1
        if (len(first_seg_clean.split()) >= needed or (len(parts) >= 2 and len(first_seg_clean.split()) == 1)) and not (
            p in ("General", "Major") and _ORG_NOUN.search(first_seg_clean)
        ):
            return p, ret_cred
    return "", ret_cred


def witness(text: str, *, mods_mode: bool = False) -> dict:
    """A witness from GPO's line for them. GPO writes the line three ways: "Mr. Nels Leader, Vice President,
    Bread Alone Bakery", "Richard J. Powell, Executive Director, ClearPath", and surname first, "Campbell, Jr.,
    J.H., President and CEO, Associated Grocers". A name written in order has at least two words before the
    first comma, so a single word there (or a lower-case particle surname, "van Welie, Gordon") is a surname,
    alone or with its suffix ("Chodak III, Dr. Paul"). Military ranks and credentials are returned verbatim in
    `rank` and `credentials` (owner decision 2026-11-10, ct-17op).

    Pass `mods_mode=True` (or call `parse_mods_witness`) to enable GovInfo MODS-only rules without shifting
    default callers such as `senate_page`.
    """
    credential_re = MODS_CREDENTIAL if mods_mode else CREDENTIAL
    leading_seg_credential_re = _MODS_LEADING_SEG_CREDENTIAL if mods_mode else _LEADING_SEG_CREDENTIAL
    nomination_to_be_re = _MODS_NOMINATION_TO_BE_RE if mods_mode else _NOMINATION_TO_BE_RE
    trailing_bare_role_re = _MODS_TRAILING_BARE_ROLE_RE if mods_mode else _TRAILING_BARE_ROLE_RE

    text = _decode_html_entities(text)
    text = strip_contents_markers(text, mods_mode=mods_mode)
    text = _normalize_gpo_nicknames(text, mods_mode=mods_mode)
    text = re.sub(
        r"^\s*(?:(?:opening |prepared |written )?(?:statements?|testimony|remarks) (?:of|by|from)|accompanied by:?|witness(?:es)?:?|panel \w+:?)\s+",
        "",
        text.strip(),
        flags=re.I,
    )
    # Strip bill parentheticals ("Gary Kennedy (H.R. 1963)") and former markers ("(Fmr.)"), keeping retirement
    # parentheticals ("(Ret.)", "(USA, Ret.)") so they land in `credentials` rather than disappearing.
    text = re.sub(r"\s*\([^)]*\d[^)]*\)|\s*[(\[](?:\w+ )?(?:fmr|former)\.?[)\]]", "", text, flags=re.I)

    rank = ""
    pre_creds: list[str] = []
    post_creds: list[str] = []

    title = TITLE.match(text)
    after_title = text[title.end() if title else 0 :]
    if title:
        rank, title_ret = _extract_rank_from_prefix(title.group(0), after_title, min_name_words=2)
        if title_ret:
            pre_creds.append(title_ret)

    parts = _split_witness_commas(after_title)
    name, rest = (parts[0] if parts else ""), parts[1:]
    # Strip "; Accompanied by ..." from the name segment ("Tyler Lybert; Accompanied by Ashleigh Nowakowski, ...").
    if acc_m := _ACCOMPANIED_SEMI_RE.match(name):
        cand_acc = acc_m.group(1).strip()
        if is_name(cand_acc):
            name = cand_acc
    # Split GPO nomination lines ("Nomination of L. Tammy Duckworth to be Assistant Secretary, ..." /
    # "Peter R. Orszag to be Director, Office of Management and Budget").
    if nom_m := nomination_to_be_re.match(name):
        nom_head = nom_m.group(1).strip()
        nom_head_clean = TITLE.sub("", nom_head + " ").strip()
        if is_name(nom_head_clean) and not _is_organization_only(nom_head_clean):
            if not title and (nom_title := TITLE.match(nom_head + " ")):
                title = nom_title
                n_rank, n_ret = _extract_rank_from_prefix(nom_title.group(0), nom_head_clean, min_name_words=2)
                if n_rank and not rank:
                    rank = n_rank
                if n_ret:
                    pre_creds.append(n_ret)
            name = nom_head_clean
            office = nom_m.group(2).strip()
            # Contents labels describe the entry, not the agency.
            if mods_mode and rest:
                rest[-1] = _NOMINATION_CONTENTS_TAIL.sub("", rest[-1])
            rest = [office, *rest]
    # Split a stray comma between middle initial and surname ("Mark A, Morgan, Acting Commissioner, ..."),
    # never touching role words ("Chuck D, Founder, Rapstation.com").
    name_words = name.split()
    if (
        len(name_words) == 2
        and re.fullmatch(r"[A-Z][a-z'’-]{1,20}", name_words[0])
        and re.fullmatch(r"[A-Z]\.?", name_words[1])
        and len(rest) >= 2
        and re.fullmatch(r"[A-Z][a-z'’-]{2,24}", rest[0])
        and rest[0].lower() not in NOT_A_NAME
        and not _PERSONAL_ROLE.fullmatch(rest[0])
        and not _is_organization_only(rest[0])
        and not credential_re.match(rest[0])
        and not SUFFIX.match(rest[0])
    ):
        mi = name_words[1] if name_words[1].endswith(".") else f"{name_words[1]}."
        name = f"{name_words[0]} {mi} {rest.pop(0)}"
    # Peel a bare trailing title run directly onto a full name before an organization ("John F. Kelly Secretary, U.S. Department of Homeland Security").
    if rest and _is_organization_only(rest[0]) and (tr_m := trailing_bare_role_re.match(name)):
        tr_head = tr_m.group(1).strip()
        if is_name(tr_head):
            name = tr_head
            if mods_mode and rest[-1] == "Testimony":
                rest.pop()
            rest = [tr_m.group(2).strip(), *rest]
    # A missing comma before a suffix or degree ("Osterholm Ph.D., M.P.H., Michael T.").
    words = name.split()
    if len(words) == 2 and (SUFFIX.match(words[1]) or (rest and DEGREE.match(words[1]))):
        name, rest = words[0], [words[1], *rest]
    elif (mid_m := _MID_NAME_DEGREE_ROLE.match(name)) and _is_mid_degree_role_tail(mid_m.group(3), credential_re=credential_re):
        # "Jason Fichtner Ph.D. Senior Research Fellow, Mercatus Center" / "William H. Janes (U.S. Army, Ret.) Director"
        name = mid_m.group(1).strip()
        rest = [mid_m.group(2).strip(), mid_m.group(3).strip(), *rest]

    is_particle_surname = bool(
        name
        and " " in name
        and PARTICLE_SURNAME.match(name)
        and rest
        and not _is_organization_only(rest[0])
        and rest[0].strip(",.-/").lower() not in NOT_A_NAME
    )
    is_leading_acronym = bool(
        re.fullmatch(r"[A-Z]{2,6}", name)
        and rest
        and any(c.islower() for c in rest[0])
        and (" " in rest[0] or rest[0].lower() == "resolution")
    )
    if name and (" " not in name or is_particle_surname) and rest and not is_leading_acronym:
        suffix = rest.pop(0) if SUFFIX.match(rest[0]) else ""
        if rest and _TRAILING_RET_PAREN.fullmatch(rest[0]):
            pre_creds.append(rest.pop(0).strip())  # "Priddy, (Ret.), COL Ronald N., ..."
        ## "Woodruff, Ph.D., MPH, Tracey" / "Acheson, M.D., F.R.C.P., David W.K.": degrees (and >=3-letter dotted
        ## fellowships right after a degree) stand before the given name; 2-letter initials ("J.H.", "D.C.") are the given name.
        after = next(
            (
                i
                for i, s in enumerate(rest)
                if not (
                    credential_re.match(s)
                    or re.fullmatch(r"(?:[A-Z]\.){3,6}(?:-[A-Z]\.?)*", s)
                    or (
                        i > 0
                        and re.fullmatch(r"[A-Z]\.[A-Z]\.", s)
                        and i + 1 < len(rest)
                        and is_name(f"{TITLE.sub('', rest[i + 1] + ' ').strip()} {name}")
                    )
                )
            ),
            None,
        )
        is_pre_given_cred = bool(
            rest
            and (
                DEGREE.match(rest[0])
                or (
                    (
                        credential_re.match(rest[0])
                        or re.fullmatch(r"(?:[A-Z]\.){3,6}(?:-[A-Z]\.?)*", rest[0])
                    )
                    and after is not None
                    and after >= 1
                    and not _is_organization_only(rest[after])
                    and not _PERSONAL_ROLE.search(rest[after])
                    and (
                        is_name(f"{TITLE.sub('', rest[after] + ' ').strip()} {name}")
                        or (
                            TITLE.fullmatch(rest[after] + " ")
                            and after + 1 < len(rest)
                            and is_name(f"{rest[after + 1]} {name}")
                        )
                    )
                )
            )
        )
        if is_pre_given_cred:
            if (
                after
                and TITLE.fullmatch(rest[after] + " ")
                and after + 1 < len(rest)
                and is_name(f"{rest[after + 1]} {name}")
            ):
                # "Quarles, Ph.D., Hon., Ryan F., Commissioner..."
                pre_creds.extend(rest[:after])
                rest = [f"{rest[after]} {rest[after + 1]}", *rest[after + 2 :]]
                given_raw = rest.pop(0)
            elif after and is_name(f"{TITLE.sub('', rest[after] + ' ').strip()} {name}"):
                pre_creds.extend(rest[:after])
                rest = rest[after:]
                given_raw = rest.pop(0) if rest else ""
            elif after and after > 1 and is_name(f"{TITLE.sub('', rest[after - 1] + ' ').strip()} {name}"):
                pre_creds.extend(rest[: after - 1])
                rest = rest[after - 1 :]
                given_raw = rest.pop(0) if rest else ""
            elif after and _is_organization_only(rest[after]):
                # Mononymous entry with degree + organization ("Ellenbogen, Ph.D., Science Museum of Minnesota")
                pre_creds.extend(rest[:after])
                rest = rest[after:]
                given_raw = ""
            else:
                given_raw = rest.pop(0) if rest else ""
        else:
            given_raw = rest.pop(0) if rest else ""
        if given_raw:
            if not title and (given_title := TITLE.match(given_raw + " ")):
                title = given_title
                g_after = (given_raw + " ")[given_title.end() :].strip()
                g_rank, g_ret = _extract_rank_from_prefix(given_title.group(0), g_after, min_name_words=1)
                if g_rank:
                    rank = g_rank
                if g_ret:
                    pre_creds.append(g_ret)
            given_clean = TITLE.sub("", given_raw + " ").strip()
            if ret_m := _TRAILING_RET_PAREN.search(given_clean):
                post_creds.append(ret_m.group(1).strip())
                given_clean = given_clean[: ret_m.start()].strip()
            given = given_clean.split()
            given_space_creds = _pop_trailing_credentials_from_words(given, min_words=1, credential_re=credential_re)
            if given_space_creds:
                post_creds = [" ".join(given_space_creds), *post_creds]
            if given and SUFFIX.match(given[-1]):
                suffix = given.pop()  # "Mehan, G. Tracy III"
            if not suffix and rest and SUFFIX.match(rest[0]):
                suffix = rest.pop(0)  # "Jacoby, GEN Charles H., Jr., USA"
            name = " ".join(filter(None, [*given, name, suffix]))
        else:
            name = " ".join(filter(None, [name, suffix]))
    elif rest and SUFFIX.match(rest[0]):
        name = f"{name} {rest.pop(0)}"

    # Capture trailing retirement parenthetical on `name` before stripping non-credential parentheticals
    # ("Elton John (Via Videoconference)", "Tom Malinowski [D-NJ]", "Lorne W. Craner (former Assistant Secretary").
    name_ret = ""
    if ret_m := _TRAILING_RET_PAREN.search(name):
        name_ret = ret_m.group(1).strip()
        name = name[: ret_m.start()].rstrip()
    name = re.sub(r"\s*[(\[][^)\]]*[)\]]?$", "", name)

    words = name.split()
    space_creds = _pop_trailing_credentials_from_words(words, min_words=2, credential_re=credential_re)
    name = " ".join(words)
    if space_creds and name_ret and re.fullmatch(_BRANCH_ABBR, space_creds[-1]):
        post_creds.append(" ".join(space_creds) + " " + name_ret)
    else:
        if space_creds:
            post_creds.append(" ".join(space_creds))
        if name_ret:
            post_creds.append(name_ret)

    # Degrees and service-branch credentials immediately follow the name (comma-separated, or space/semicolon-separated
    # before a role or parenthetical when not followed by `Candidate` / `Student`, e.g. "Ph.D. Director", "JD (Minority Witness)").
    while rest:
        if (
            len(rest) >= 2
            and re.fullmatch(_BRANCH_ABBR + r"|" + _BRANCH_FULL, rest[0])
            and re.fullmatch(r"[Rr]et(?:ired)?\.?|RET", rest[1])
        ):
            post_creds.append(f"{rest[0]}, {rest[1]}")
            rest = rest[2:]
            continue
        if (
            rest[0] == "D.C."
            and len(rest) >= 2
            and len(name.split()) >= 2
            and not _is_organization_only(name)
            and _PERSONAL_ROLE.search(rest[1])
        ):
            post_creds.append("D.C.")
            rest.pop(0)
            continue
        s0 = rest[0].rstrip(".") if rest[0].endswith("..") else rest[0]
        if (
            not rank
            and len(name.split()) >= 2
            and not _is_organization_only(name)
            and re.fullmatch(MILITARY_RANK_PHRASE, s0)
            and (
                s0.isupper()
                or "." in s0
                or (
                    len(rest) >= 2
                    and bool(
                        re.match(
                            r"^(?:" + _BRANCH_ABBR + r"|" + _BRANCH_FULL + r"|[(\[](?:[Rr]et|[A-Z]))",
                            rest[1],
                        )
                    )
                )
            )
        ):
            rank = s0
            rest.pop(0)
            continue
        if credential_re.match(s0):
            post_creds.append(s0)
            rest.pop(0)
            continue
        if lead_m := leading_seg_credential_re.match(rest[0]):
            cred_tok = lead_m.group(1).strip()
            rem_seg = rest[0][lead_m.end() :].strip()
            post_creds.append(cred_tok)
            if rem_seg:
                rest[0] = rem_seg
            else:
                rest.pop(0)
            continue
        break

    # Strip retirement parentheticals inside remaining affiliation segments ("Director, on behalf of (Ret.) :").
    rest = [re.sub(r"\s*[(\[](?:\w+ )?ret(?:ired)?\.?[)\]]", "", s, flags=re.I).strip() for s in rest]
    rest = [s for s in rest if s]

    credentials = ", ".join([*pre_creds, *post_creds])
    honorific = title.group(1) if title else ""
    if len(rest) == 1 and (is_name(name) or (name.isupper() and is_name(name.title()))) and _is_organization_only(rest[0]):
        position, organization = "", rest[0]
    else:
        position, organization = (rest[0] if rest else ""), ", ".join(rest[1:])
    return {
        "name": name,
        "honorific": honorific if honorific in ("Mr.", "Ms.", "Mrs.", "Dr.") else "",
        "rank": rank,
        "credentials": credentials,
        "position": position,
        "organization": organization,
    }


def parse_mods_witness(text: str) -> dict:
    """Parse a GovInfo MODS witness line with MODS-specific normalization rules."""
    return witness(text, mods_mode=True)


def person_key(name: str) -> str:
    """'Hon. Ben Cline' -> 'cline-ben'; 'Mr. Dunham' -> 'dunham'."""
    # Keep presentation fields verbatim. Only the participant slug uses the
    # library's folded name, without titles, generational suffixes or degrees.
    parsed = normalize_person_name(name)
    family = "-".join(parsed.family_tokens)
    if not family:
        return "unknown"
    return f"{family}-{parsed.first}" if parsed.first else family


def printed_name_key(name: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """Deduplicate printed entries without dropping conflicting initials or suffixes."""
    parsed = normalize_person_name(name)
    return parsed.given_tokens, parsed.family_tokens, parsed.suffix


def unused_key(participants: Mapping[str, object], name: str) -> str:
    """A slug is a display key. A collision cannot override an abstention."""
    base = person_key(name)
    key = base
    ordinal = 1
    while key in participants:
        ordinal += 1
        key = f"{base}-{ordinal}"
    return key
