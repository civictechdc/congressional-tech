"""One public contact policy for document text, body exports and video search."""

from hashlib import sha256

# DataFusion uses Rust regexes. Require a real domain boundary, including in
# prose with trailing punctuation, so e.g. gmail.com.gov stays intact.
MAIL = (
    r"(?i)[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@"
    r"(?:(?:gmail|yahoo|hotmail|aol|outlook|icloud|protonmail|me|live|msn|ymail)\.com"
    r"|(?:comcast|verizon|sbcglobal|att|cox|earthlink)\.net|proton\.me)"
    r"(--|\.\.|[.,]?(?:[^a-z0-9_.-]|$))"
)

# Exclude 202-224/225/226/228 even after a "Mobile" label. Rust regexes
# have no lookahead, so spell out the other area codes and exchanges.
OTHER_AREA = r"(?:[3-9]\d\d|2[1-9]\d|20[013-9])"
OTHER_EXCHANGE = r"(?:[013-9]\d\d|2[013-9]\d|22[0-379])"
SEP = r"[ .\u00a0‐‑–-]?"
PHONE = (
    rf"(?:\+?1{SEP})?(?:(?:\({OTHER_AREA}\)|{OTHER_AREA}){SEP}\d{{3}}"
    rf"|(?:\(202\)|202){SEP}{OTHER_EXCHANGE}){SEP}\d{{4}}\b"
)
PERSONAL = (
    r"(?i)(\b(?:(?:home|personal)\s+(?:phone|tel(?:ephone)?|cell|mobile)"
    r"|(?:cell|mobile)(?:\s*phone)?|home\s*:)\s*[:.-]?\s*)"
)
CITY = r"([,\s]+[\p{L} .-]{1,40},?\s+[a-z]{2}\s+\d{5}(?:-\d{4})?)?"
HOME_PHONE = (
    rf"(?i)(\[address redacted\]{CITY}[\s,;|.-]*(?:(?:phone|tel(?:ephone)?)\s*[:.-]?\s*)?)"
)

# Keep line breaks in the text. Page starts are UTF-8 byte offsets after a
# newline. The label, city and adjacent contact can be on different lines.
STREET = r"street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|ct|way|place|pl|terrace|trail|circle|parkway|pkwy"
# Capture line breaks between the number, up to five words, and unit.
# Reinsert just those breaks after the marker for a wrapped street line.
SPACE = r"(?:[^\S\n]*(\n\s*)|[^\S\n]+)"
UNIT = r"[^\S\n]*(\n\s*)?#?[\w-]+"


def _street_name(initial):
    word = rf"\d*{initial}[\p{{L}}0-9.'-]*{SPACE}"
    return r"\b[0-9]{1,6}" + SPACE + word + rf"(?:{word})?" * 4


LABELLED_NAME = _street_name(r"\p{L}")
UNLABELLED_NAME = _street_name(r"(?-i:\p{Lu})")
HOME = (
    r"(?i)(\b(?:(?:home|residential|residence|personal|my)\s+(?:street\s+)?address\s*[:=-]?"
    r"|(?:home|residence|residential)\s*:)\s*|\[email redacted\][\s.,|;-]+(?:address:?\s*)?)"
    rf"{LABELLED_NAME}(?:{STREET}|court)\b\.?"
    rf"(?:[ ,]+(?:apt\.?|apartment|unit|#){UNIT})?"
)
# Without a label require an apartment or an adjacent personal mailbox.
# Exclude Court from the Unit branch to preserve numbered court units.
UNLABELLED = (
    rf"(?i){UNLABELLED_NAME}(?:(?:(?:{STREET})\b\.?[ ,]+unit"
    rf"|(?:{STREET}|court)\b\.?[ ,]+(?:apt\.?|apartment)){UNIT}"
    rf"|(?:{STREET}|court)\b\.?{CITY}([\s.,|;-]+\[email redacted\]))"
)


def _mask(value, pattern, replacement):
    pattern = pattern.replace("'", "''")
    return f"regexp_replace({value},'{pattern}','{replacement}','g')"


def public_text_sql(value, *, video=False):
    """Keep general office lines in documents. Video descriptions can list bare numbers."""
    value = _mask(value, MAIL, r'[email redacted]\1')
    if video:
        return _mask(value, r'(^|[^\w+])' + PHONE, r'\1[phone redacted]')
    value = _mask(value, HOME, r'\1[address redacted]\2\3\4\5\6\7\8')
    value = _mask(value, UNLABELLED, r'[address redacted]\1\2\3\4\5\6\7\8\9')
    value = _mask(value, PERSONAL + PHONE, r'\1[phone redacted]')
    return _mask(value, HOME_PHONE + PHONE, r'\1[phone redacted]')


# An unchanged lake snapshot does not make a pre-masking export reusable.
POLICY_SHA256 = sha256(public_text_sql('text').encode()).hexdigest()


def render_contacts(sql):
    return (sql.replace('{{PUBLIC_PAGE_TEXT}}', public_text_sql('coalesce(selected_text,text_head)'))
            .replace('{{PUBLIC_VIDEO_DESCRIPTION}}', public_text_sql("r.v['description']", video=True)))
