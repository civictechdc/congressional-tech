"""Document-local evidence for an abbreviated Act in an archive section heading."""
from collections import defaultdict
from datetime import datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from lxml import etree

import pyarrow.parquet as pq

from spicy_docs_citations import normalize_popular_name

VERSION = "archive-section-heading-v3"
_HEADING = re.compile(
    r"(?m)^[ \t]*[A-Z]\.[ \t]+(?P<label>Section[ \t]+(?P<number>[1-9]\d*))[ \t]+"
    r"(?P<topic>[A-Za-z]{4,})(?:[ \t]+[A-Za-z-]+){0,5}[ \t]*\r?\n(?:[ \t]*\r?\n)+"
)
_ALIAS = re.compile(r'\([“"]?(?P<alias>[A-Z]{2,8})[”"]?\)')
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9’',.-]*")


def section_heading_occurrences(text, act_names):
    """Require the next paragraph to identify the same section, topic and defined Act."""
    if not act_names:
        return ()
    headings = list(_HEADING.finditer(text))
    if not headings:
        return ()
    definitions = {}
    for match in _ALIAS.finditer(text):
        # Match the longest exact native title ending immediately before the definition.
        tail = text[max(0, match.start() - 220):match.start()].rstrip()
        words = list(_WORD.finditer(tail))[-20:]
        name = next((key for word in words
                     if (key := normalize_popular_name(tail[word.start():])) in act_names), None)
        definitions.setdefault(match["alias"], []).append((match.start(), name))
    occurrences = []
    for heading in headings:
        paragraph = re.split(r"\r?\n[ \t]*\r?\n", text[heading.end():heading.end() + 600], maxsplit=1)[0]
        section = rf"(?i:section)\s+{heading['number']}"
        support = re.search(rf"\b([A-Z]{{2,8}})\s+{section}\s+(?i:{heading['topic']})\b", paragraph)
        if not support:
            continue
        alias = support[1]
        if not re.search(rf"\b{section}\s+of\s+the\s+{alias}\b", paragraph, re.I):
            continue
        names = definitions.get(alias, ())
        candidates = {name for _, name in names}
        if len(candidates) == 1 and None not in candidates and names[0][0] < heading.start():
            start, end = heading.span("label")
            occurrences.append(dict(cited_reference=f"act_relative:{candidates.pop()}:{heading['number']}",
                                    matched_text=text[start:end], span_start=start, span_end=end, source_field="body"))
    return tuple(occurrences)

_SECTION_HEADER = re.compile(r"(?m)^SEC\.\s+[0-9]+[A-Z]?\.[ \t]+")
_APPLICATION = re.compile(r"\bapplica(?:tion|-\s*tion)\s+under\s+(?P<label>section\s+(?P<section>[1-9]\d*)\((?P<sub>[a-z])\))(?![\w(])", re.I)
_NAMED_PIN = re.compile(r"\bsection\s+([1-9]\d*)\(([a-z])\)(?:\([A-Za-z0-9]+\))*\s+of\s+the\s+", re.I)
_AMEND = re.compile(r"\s*\([1-9]\d?\s+U\.\s*S\.\s*C\.[^()]{1,24}\)"
                    r"(?:,\s+as\s+amended\s+by\s+section\s+\d+,)?\s+is\s+(?:further\s+)?amended[—–:]", re.I)
_CODE_PARENT = re.compile(r"\s*\([1-9]\d?\s+U\.\s*S\.\s*C\.\s*\d", re.I)


def amendment_application_occurrences(text, act_names):
    """Bind a quoted application requirement to its amending Act and an independently printed pinpoint."""
    if not act_names or not _APPLICATION.search(text):
        return ()
    from spicy_docs_citations.grammars.act_relative import act_relative_key, find_act_relative_occurrences
    headers = list(_SECTION_HEADER.finditer(text))
    if not headers:
        return ()
    corroborated = {}
    for match in _NAMED_PIN.finditer(text):
        sample = text[match.start():match.end() + 180]
        for occurrence in find_act_relative_occurrences(sample, act_names=act_names):
            if occurrence.start == 0 and _CODE_PARENT.match(sample, occurrence.end):
                corroborated.setdefault((match[1], match[2].lower()), set()).add(occurrence.citation.act_key.replace(",", ""))
    result = []
    for i, header in enumerate(headers):
        stop = headers[i+1].start() if i+1 < len(headers) else len(text)
        body = text[header.end():stop]
        labels = list(_APPLICATION.finditer(body))
        # Only the leading, explicit amendment instruction scopes these quoted insertions.
        if not labels or len(body) > 18000:
            continue
        lead = body[:700]
        occurrences = find_act_relative_occurrences(lead, act_names=act_names)
        anchor = next((o for o in occurrences if o.start < 240 and _AMEND.match(lead, o.end)), None)
        if not anchor:
            continue
        for hit in labels:
            if hit.start() < anchor.end or re.match(r"\s+of\b", body[hit.end():], re.I):
                continue
            if corroborated.get((hit["section"], hit["sub"].lower())) != {anchor.citation.act_key.replace(",", "")}:
                continue
            # Existing law, not an application to a section created in the amending bill.
            between = body[anchor.end:hit.start()]
            if ('"' not in between or re.search(r"\b(?:of this Act|is amended by adding a new section)\b", between, re.I)):
                continue
            start, end = hit.span("label")
            key = act_relative_key(anchor.citation.act_key, hit["section"])
            exact = act_relative_key(anchor.citation.act_key, hit["section"], pinpoint=(hit["sub"].lower(),))
            result.append(dict(cited_reference="act_relative:"+key,
                               cited_reference_aliases=["act_relative:"+exact, "act_relative:"+anchor.citation.act_key],
                               matched_text=body[start:end], source_field="body",
                               span_start=header.end()+start, span_end=header.end()+end))
    return tuple(result)

_BARE_TITLE = re.compile(r"\b(?:amends?|requirements\s+of)\s+section\s+[0-9][\w()]*\s+of\s+title\s+[1-9]\d?\b", re.I)
_EXISTING = re.compile(r"\b(?:amends?|requirements\s+of)\s+$", re.I)


def repeated_code_occurrences(text):
    """A federal report can abbreviate an earlier printed Code coordinate in its amendment summary."""
    if not _BARE_TITLE.search(text):
        return ()
    from spicy_docs_citations.authority import find_usc_citations
    citations = find_usc_citations(text)
    proved = {(c.citation.usc_title, c.citation.usc_section) for c in citations
              if c.citation.usc_section and not c.refusal and (c.named_code_end or not c.title_form)}
    result = []
    for c in citations:
        a = c.citation
        if (not c.title_form or c.named_code_end or c.refusal or a.usc_section_end or
                (a.usc_title, a.usc_section) not in proved or not _EXISTING.search(text[max(0,c.start-40):c.start])):
            continue
        if not re.match(r"\s+(?:by|in any case)\b", text[c.end:c.end+22], re.I):
            continue
        base = f"usc_section:{a.usc_title}-{a.usc_section.lower()}"
        aliases = [base + "".join(f"({p})" for p in c.pinpoint)] if c.pinpoint else []
        result.append(dict(cited_reference=base, cited_reference_aliases=aliases, source_field="body",
                           span_start=c.start, span_end=c.end, matched_text=text[c.start:c.end]))
    return tuple(result)


def _space(text):
    return " ".join(text.split()).casefold()


_FORMAL_TITLE = re.compile(
    r'(?P<label>\bsection\s+(?P<section>[1-9]\d*[a-z]?)\s+of\s+the\s+Act\s+entitled\s+["“]'
    r'An\s+Act\s+to\s+(?:create|establish)\s+(?:(?:a|an|the)\s+)?(?P<subject>[^"”.,;]{6,150})'
    r'(?:,\s+and\s+for\s+other\s+purposes)?["”]),\s+approved\s+'
    r'(?P<date>[A-Z][a-z]+\s+\d{1,2},\s+\d{4})\s+\(\s*(?P<title>[1-9]\d?)\s+'
    r'U\.\s*S\.\s*C\.\s+(?P<code_section>[1-9]\d*[a-z]?)\s*\),?\s+is\s+amended\b', re.I,
)


class OriginalActSections:
    """Verify a formal Act title, its original approval date, and a directly printed Code location."""

    def __init__(self, manifest):
        from spicy_docs_citations.catalog_members import checked_rows
        path = Path(manifest)
        data = json.loads(path.read_text())
        names, sections = data["popular_names_xml"], data["act_sections"]
        names_file = path.parent / names["path"]
        with names_file.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != names["sha256"].removeprefix("sha256:"):
                raise ValueError("Popular-names XML does not match its selected digest")
            stream.seek(0)
            self.names = defaultdict(set)
            for _, node in etree.iterparse(stream, events=("end",), tag="div", html=True, no_network=True):
                if node.get("class") != "popular-name-table-entry":
                    continue
                heading = next((el for el in node if el.get("class") == "popular-name"), None)
                if heading is not None:
                    name = _space("".join(heading.itertext()))
                    for citation in node:
                        if (citation.get("content-type") == "cite" and citation.get("datekey")
                                and citation.get("t3searchkey")):
                            self.names[name, citation.get("datekey")].add(citation.get("t3searchkey"))
                node.clear()
        self.sections = defaultdict(set)
        for row in checked_rows(path.parent / sections["path"], sections["sha256"],
                                ("table3_key", "act_section", "usc_title", "usc_section", "status"), pq.ParquetFile):
            if (not row["status"] and row["act_section"] and row["usc_title"] and row["usc_section"]
                    and re.fullmatch(r"[1-9]\d*[a-z]?", row["usc_section"], re.I)):
                self.sections[row["table3_key"], row["act_section"].casefold()].add(
                    (row["usc_title"], row["usc_section"].casefold())
                )
        self.digest = sha256(json.dumps(["original-act-section-v1", names["sha256"], sections["sha256"]]).encode()).hexdigest()

    def occurrences(self, text):
        hits = []
        for match in _FORMAL_TITLE.finditer(text):
            try:
                approved = datetime.strptime(" ".join(match["date"].split()).title(), "%B %d, %Y").date()
            except ValueError:
                continue
            origins = self.names.get((_space(match["subject"]) + " act", approved.isoformat()), ())
            if len(origins) != 1:
                continue
            choices = self.sections.get((next(iter(origins)), match["section"].lower()), ())
            coordinate = match["title"], match["code_section"].lower()
            if choices == {coordinate}:
                a, b = match.span("label")
                hits.append(dict(cited_reference="usc_section:" + "-".join(coordinate),
                                 source_field="body", matched_text=text[a:b], span_start=a, span_end=b))
        return tuple(hits)


_INSERT_AFTER = re.compile(
    r"\bchapter\s+[1-9]\d*\s+of\s+title\s+(?P<title>[1-9]\d?),\s+United\s+States\s+Code,"
    r"\s+(?:as\s+amended\s+by\s+this\s+Act,\s+)?is\s+(?:further\s+)?amended\s+by\s+"
    r"inserting\s+after\s+(?P<label>section\s+(?P<sec>[1-9]\d*[a-z]?))\s+the\s+following\b", re.I,
)
_QUALIFIED_BILL_SECTION = re.compile(
    r"\b(?:given\s+(?:such|the)\s+term\s+under|(?:grant\s+)?program\s+established\s+under)\s+"
    r"(?P<label>section\s+(?P<sec>[1-9]\d*[a-z]?)(?P<sub>(?:\([a-z0-9]+\))*)"
    r"(?:\s+of\s+title\s+(?P<title>[1-9]\d?))?)(?![\w(])", re.I,
)
_CODE_DECLARATION = re.compile(r"\bsection\s+(?P<sec>[1-9]\d*[a-z]?)\s+of\s+title\s+"
                               r"(?P<title>[1-9]\d?),\s+United\s+States\s+Code,\s+is\s+amended\b", re.I)


def bill_amendment_occurrences(text):
    """Read explicit federal amendment instructions and same-coordinate definitions."""
    hits = []
    for m in _INSERT_AFTER.finditer(text):
        a, b = m.span("label")
        hits.append(dict(cited_reference=f"usc_section:{m['title']}-{m['sec'].lower()}",
                         source_field="body", matched_text=text[a:b], span_start=a, span_end=b))
    declarations = list(_CODE_DECLARATION.finditer(text))
    if not declarations:
        return tuple(hits)
    # Existing program text must identify its own subsection. A later amendment
    # of another section is never a basis to assign that provision to this program.
    native = None
    for m in _QUALIFIED_BILL_SECTION.finditer(text):
        a, b = m.span("label")
        if re.match(r"\s+of\b", text[b:b+12], re.I):
            continue
        matching = [d for d in declarations if d["sec"].lower() == m["sec"].lower()]
        titles = {d["title"] for d in matching}
        if len(titles) != 1:
            continue
        title, = titles
        if m["title"]:
            if m["title"] != title or not any(abs(d.start()- a) < 800 for d in matching):
                continue
        else:
            prior = next((d for d in reversed(declarations) if d.start() < a), None)
            if not m["sub"] or not prior or prior["title"] != title or a - prior.end() > 3500:
                continue
            if native is None:
                native = _space(text)
            if native.count(_space(m["label"])) < 2:
                continue
        key = f"usc_section:{title}-{m['sec'].lower()}"
        hits.append(dict(cited_reference=key, cited_reference_aliases=[key + m["sub"].lower()] if m["sub"] else [],
                         source_field="body", matched_text=text[a:b], span_start=a, span_end=b))
    return tuple(hits)
