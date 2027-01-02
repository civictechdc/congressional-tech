"""One public contact policy for document text, body exports and video search."""

from hashlib import sha256

# DataFusion uses Rust regexes without lookahead. Keep a Capitol phone
# followed by a period outside the mailbox, even in "225-0100.name@...".
SEPARATOR = r"[ .\u00a0‐‑–-]"
SEP = SEPARATOR + "?"
COUNTRY = rf"(?:\+?1{SEP})?"
HILL = rf"{COUNTRY}(?:\(202\)|202){SEP}22[4568]{SEP}\d{{4}}"
MAIL_DOMAINS = (
    r"(?:(?:gmail|yahoo|hotmail|aol|outlook|icloud|protonmail|me|live|msn|ymail)\.com"
    r"|(?:comcast|verizon|sbcglobal|att|cox|earthlink)\.net|proton\.me)"
)
MAIL = (
    rf"(?i)({HILL}\.)?[a-z0-9_%+-][a-z0-9._%+-]*@{MAIL_DOMAINS}"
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
# Exact 24 Unicode White_Space code points excluding U+000A (\n); matches the
# identical set of Unicode scalars as [^\S\n] while avoiding DataFusion's
# ~175-210 ms/batch Unicode negated-class compilation cliff in Rust regex.
HSPACE = r"[\t\x0b-\x0d \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"
# Capture line breaks between the number, up to five words, and unit.
# Reinsert just those breaks after the marker for a wrapped street line.
SPACE = rf"(?:{HSPACE}*(\n\s*)|{HSPACE}+)"
UNIT = rf"{HSPACE}*(\n\s*)?#?[\w-]+"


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

# Cheap, 100%-lossless necessary-condition prefilters (SIMD-friendly cues)
# so DataFusion skips all regexp_replace passes and per-batch regex compilation
# on non-matching batches while preserving bit-for-bit identical redaction.
_MAIL_CUE_PREFILTER = rf"@{MAIL_DOMAINS}"
_HOME_LABEL_PREFILTER = (
    r"\b(?:(?:home|residential|residence|personal|my)\s+(?:street\s+)?address"
    r"|(?:home|residence|residential)\s*:)"
)
_UNLABELLED_CUE_PREFILTER = (
    rf"(?:(?:{STREET})\b\.?[ ,]+unit|(?:{STREET}|court)\b\.?[ ,]+(?:apt|apartment))"
)
_PERSONAL_LABEL_PREFILTER = (
    r"\b(?:(?:home|personal)\s+(?:phone|tel(?:ephone)?|cell|mobile)"
    r"|(?:cell|mobile)(?:\s*phone)?|home\s*:)\s*[:.-]?\s*[+(1-9]"
)
_VIDEO_LABEL_PREFILTER = r"\b(?:phone|tel(?:ephone)?|call|fax)\b\s*[:.#-]?\s*[+(1-9]"
_VIDEO_UNLABELLED_PREFILTER = rf"(?:\([2-9]\d\d\){SEP}|[2-9]\d\d{SEPARATOR})[2-9]\d\d"
DOCUMENT_PREFILTER = (
    rf"(?i)(?:{_MAIL_CUE_PREFILTER}|{_HOME_LABEL_PREFILTER}|{_UNLABELLED_CUE_PREFILTER}"
    rf"|{_PERSONAL_LABEL_PREFILTER}|\[(?:email|address) redacted\])"
)
VIDEO_PREFILTER = (
    rf"(?i)(?:{_MAIL_CUE_PREFILTER}|{_PERSONAL_LABEL_PREFILTER}"
    rf"|{_VIDEO_LABEL_PREFILTER}|{_VIDEO_UNLABELLED_PREFILTER})"
)


def _mask(value, pattern, replacement):
    pattern = pattern.replace("'", "''")
    return f"regexp_replace({value},'{pattern}','{replacement}','g')"


def _prefilter(value, pattern):
    pattern = pattern.replace("'", "''")
    return f"regexp_like({value},'{pattern}')"


def public_text_sql(value, *, video=False):
    """Keep general office lines in documents. Video descriptions can list bare numbers."""
    prefilter = VIDEO_PREFILTER if video else DOCUMENT_PREFILTER
    masked = _mask(value, MAIL, r'\1[email redacted]\2')
    if video:
        masked = _mask(masked, PERSONAL + PHONE, r'\1[phone redacted]')
        masked = _mask(masked, VIDEO_LABEL + _video_phone(labelled=True), r'\1[phone redacted]')
        masked = _mask(masked, r'(^|[^\w+])' + _video_phone(labelled=False), r'\1[phone redacted]')
    else:
        masked = _mask(masked, HOME, r'\1[address redacted]\2\3\4\5\6\7\8')
        masked = _mask(masked, UNLABELLED, r'[address redacted]\1\2\3\4\5\6\7\8\9')
        masked = _mask(masked, PERSONAL + PHONE, r'\1[phone redacted]')
        masked = _mask(masked, HOME_PHONE + PHONE, r'\1[phone redacted]')
    return f"CASE WHEN {_prefilter(value, prefilter)} THEN {masked} ELSE {value} END"


# An unchanged lake snapshot does not make a pre-masking export reusable.
POLICY_SHA256 = sha256(public_text_sql('text').encode()).hexdigest()


def render_contacts(sql):
    return (sql.replace('{{PUBLIC_PAGE_TEXT}}', public_text_sql('coalesce(selected_text,text_head)'))
            .replace('{{PUBLIC_VIDEO_DESCRIPTION}}', public_text_sql("r.v['description']", video=True)))
