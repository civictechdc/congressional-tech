"""C3 baseline arm: deterministic sentence cues over the same texts (the recall floor, not a candidate).

The pc-contract §7 rule: a sentence with "served as", "joined", "prior to"-style cues, or a CV line that
opens with a year range, is taken as stating a role. Its organisations are the capitalised runs after
"at/of/for/with/joined". It linked 9 of 30 real career moves in pc-09; here it is scored on the same gold.
"""

from __future__ import annotations

import re

CUE_RE = re.compile(
    r"\b(?:served as|serves as|serving as|joined|prior to|previously|formerly|before joining|worked (?:at|for|as)|"
    r"was (?:named|appointed|elected)|began (?:his|her|their) career|spent \w+ years)\b", re.IGNORECASE)
CV_LINE_RE = re.compile(r"^\s*(?:19|20)\d{2}\s*[-–—]\s*(?:(?:19|20)\d{2}|present|current)\b", re.I | re.M)
ORG_RE = re.compile(
    r"\b(?:at|of|for|with|joined|to)\s+(?:the\s+)?((?:[A-Z][\w&.'’-]*|of|and|for|the|on|&)(?:\s+(?:[A-Z][\w&.'’-]*|of|and|for|the|on|&))*)")
SENT_RE = re.compile(r"[^.!?]+(?:[.!?]|$)")  # sentences may wrap lines; CV lines are matched separately
LINE_RE = re.compile(r"[^\n]+")


def cue_roles(text: str) -> list[dict]:
    """One row per cue sentence or CV line: its char span and the organisation-like runs inside it."""
    out = []
    units = [m for m in SENT_RE.finditer(text) if CUE_RE.search(m.group(0))]
    units += [m for m in LINE_RE.finditer(text) if CV_LINE_RE.match(m.group(0))]
    for m in units:
        s = m.group(0)
        orgs = [o.strip(" ,.") for o in ORG_RE.findall(s) if o and o[0].isupper()]
        out.append({"start": m.start(), "end": m.end(), "sentence": s.strip(), "organizations": orgs})
    return out
