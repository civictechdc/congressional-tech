"""One public contact policy for document text, body exports and video search."""

from hashlib import sha256

# DataFusion uses Rust regexes without lookahead. Keep a Capitol phone
# followed by a period outside the mailbox, even in "225-0100.name@...".
SEPARATOR = r"[ .\u00a0‐‑–-]"
SEP = SEPARATOR + "?"
COUNTRY = rf"(?:\+?1{SEP})?"
HILL = rf"{COUNTRY}(?:\(202\)|202){SEP}22[4568]{SEP}\d{{4}}"
MAIL = (
    rf"(?i)({HILL}\.)?[a-z0-9_%+-][a-z0-9._%+-]*@"
    r"(?:(?:gmail|yahoo|hotmail|aol|outlook|icloud|protonmail|me|live|msn|ymail)\.com"
    r"|(?:comcast|verizon|sbcglobal|att|cox|earthlink)\.net|proton\.me)"
    # Honor trailing punctuation without matching a longer domain like gmail.com.gov.
    r"(--|\.\.|[.,]?(?:[^a-z0-9_.-]|$))"
)

# Exclude 202-224/225/226/228 even after a personal label.
OTHER_AREA = r"(?:[3-9]\d\d|2[1-9]\d|20[013-9])"
OTHER_EXCHANGE = r"(?:[013-9]\d\d|2[013-9]\d|22[0-379])"
PHONE = (
    rf"{COUNTRY}(?:(?:\({OTHER_AREA}\)|{OTHER_AREA}){SEP}\d{{3}}"
    rf"|(?:\(202\)|202){SEP}{OTHER_EXCHANGE}){SEP}\d{{4}}\b"
)

# Video descriptions also list public hotlines. Outside personal labels,
# omit 800, 833, 844, 855, 866, 877 and 888 from the eligible area codes.
NON_TOLL_8XX = r"8(?:[129]\d|0[1-9]|3[0-24-9]|4[0-35-9]|5[0-46-9]|6[0-57-9]|7[0-68-9]|8[0-79])"
VIDEO_AREA = rf"(?:[3-79]\d\d|2[1-9]\d|20[013-9]|{NON_TOLL_8XX})"
VIDEO_LABEL = r"(?i)(\b(?:phone|tel(?:ephone)?|call|fax)\b\s*[:.#-]?\s*)"


def _video_phone(*, labelled):
    # An unlabelled digit run can be a meeting ID. Require a parenthesized
    # area code or separators on both sides of the exchange.
    sep = SEP if labelled else SEPARATOR

    def number(area, exchange):
        return rf"(?:\({area}\){SEP}{exchange}{SEP}|{area}{sep}{exchange}{sep})"

    ordinary = number(VIDEO_AREA, r"[2-9]\d\d")
    district = number("202", r"(?:[3-9]\d\d|2[013-9]\d|22[0-379])")
    return rf"{COUNTRY}(?:{ordinary}|{district})\d{{4}}\b"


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
    value = _mask(value, MAIL, r'\1[email redacted]\2')
    if video:
        value = _mask(value, PERSONAL + PHONE, r'\1[phone redacted]')
        value = _mask(value, VIDEO_LABEL + _video_phone(labelled=True), r'\1[phone redacted]')
        return _mask(value, r'(^|[^\w+])' + _video_phone(labelled=False), r'\1[phone redacted]')
    value = _mask(value, HOME, r'\1[address redacted]\2\3\4\5\6\7\8')
    value = _mask(value, UNLABELLED, r'[address redacted]\1\2\3\4\5\6\7\8\9')
    value = _mask(value, PERSONAL + PHONE, r'\1[phone redacted]')
    return _mask(value, HOME_PHONE + PHONE, r'\1[phone redacted]')


# An unchanged lake snapshot does not make a pre-masking export reusable.
POLICY_SHA256 = sha256(public_text_sql('text').encode()).hexdigest()


def render_contacts(sql):
    return (sql.replace('{{PUBLIC_PAGE_TEXT}}', public_text_sql('coalesce(selected_text,text_head)'))
            .replace('{{PUBLIC_VIDEO_DESCRIPTION}}', public_text_sql("r.v['description']", video=True)))
