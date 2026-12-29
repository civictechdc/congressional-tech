"""Source-reviewed MODS witness fields.

Each reading requires its package, one-based witness position, and the SHA-256
of the stripped original line. Each entry lists the fields it overrides.
`organization` is the organization the line lists with the person, including one
printed before the name; it states the listing, not a verified employer or a
represented party (owner decision, 2026-11-08, ct-rg34). Original bytes retain
that listing context, separate companions, and printed headings.
"""

import json
from importlib.resources import files


def _index[T](rows: list[tuple[str, int, str, T]]) -> dict[str, dict[int, tuple[str, T]]]:
    """Index the original reviewed readings without conflating absent and null fields."""
    by_package: dict[str, dict[int, tuple[str, T]]] = {}
    for package, position, digest, value in rows:
        entries = by_package.setdefault(package, {})
        if position in entries:
            raise ValueError(f"Duplicate reviewed MODS position {package} #{position}")
        entries[position] = digest, value
    return by_package


_reviewed = json.loads(files(__package__).joinpath("mods_person_fields.json").read_text(encoding="utf-8"))

# Reviewed lines that join several contents entries, bound the same way to a
# pattern matching the printed separator between them (regular expression,
# removed by the split). The first entry keeps the line's locator; the next read
# at `<locator>/part[2]`, `/part[3]` and on. A speaker's turn run in after the
# entries ("Mr. Yoder. We will call forward ...") is transcript and reads as no
# entry. CHRG-113shrg89525 (ct-79j1): the contents repeat Victor Joseph's entry
# without a page and run it into Michael K. Abbott's, whose testimony (p. 24) and
# prepared statement (p. 54) are printed. CHRG-112shrg25114 (ct-zs48 review r3):
# the heading "Responses to additional questions from: Senator Boxer Senator
# Inhofe" runs into witness Amy W. Larson's entry ("President and CEO, National
# Waterways Conference"), which the label skip had dropped; the asker rule reads
# "Senator Inhofe Larson" as one name, so only this split shows where her entry
# starts. Round 7 (the fifth review): four lines hide five witnesses behind
# another's entry, each with its own separator: Lisa M. Maatz and Deborah
# Jeffrey after Joseph Cohn's "Prepared statement of" leaders (CHRG-114hhrg20236
# #1), Pat Roberts after Charles Robb (CHRG-106shrg66376 #20), Art Kirkendoll
# after Lisa P. Jackson (CHRG-112hhrg74441 #4), Daniel B. Poneman after Neile L.
# Miller (CHRG-112hhrg76217 #1); and CHRG-115hhrg30357's six panel lines print
# each panel's names in capitals, then the chairman's turn (#4: John Pare, Greg
# Lambert, Kevin Kosar). Members run together under a question heading are the
# asker rule's (appearance_records._mods_askers_named). A separator must not hold
# a capturing group (re.split would return it as a part); use lookarounds or
# (?:...) (ct-gfo7 item 6).
MODS_JOINED_LINES: dict[str, dict[int, tuple[str, str]]] = _index(_reviewed["joined_lines"])

# The third review's rejected rows (owner decision 2026-11-10, "fix them in this branch now"): five people a line
# named inside heading or garbled text keep their rows, named with what the line states, typed as the rules type the
# line: Robert Raben ("Responses by Robert Raben, Assistant Attorney General to additional questions from Senator
# Smith"), Glenn Hamer ("Answer to submitted question \1\ Glenn Hamer, ..."), Kristine L. Svinicki ("Accompanied
# By:..... Svinicki, Hon. Kristine L., Commissioner Responses to ..."), Caroline Beteta ("Answers from Caroline Beteta,
# Interim CEO, Brand USA, Inc., to submitted questions") and Charles J. "Chuck" Fleischmann (a subcommittee's budget
# title run into his opening-statement entry; a Member's opening statement is a witness's under the rules, and its
# organization reads "opening statement", as Marcy Kaptur's on the next line does; round 7). Round 7: two lines open
# with GPO's note that an item is "not included in this hearing record but is available on the ... Web" and run it
# into the witness's own entry: Charles Pellicane (CHRG-118shrg54562 #4) and Serena McIlwain (CHRG-118shrg52811 #2,
# after the American Lung Association's "State of the Air, 2023 Report" and its link). Round 9 (the sixth review's
# rejection): Tom Daschle's letter under a "Letters:" heading (CHRG-106shrg71515 #10), the only line printing a
# heading of that word before a "Family, Hon." entry, typed member_statement by the rules.
MODS_PERSON_FIELDS: dict[str, dict[int, tuple[str, dict[str, str | None]]]] = _index(_reviewed["person_fields"])
del _reviewed
