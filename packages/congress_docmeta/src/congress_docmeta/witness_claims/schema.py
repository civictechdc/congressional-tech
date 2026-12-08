"""Model-facing contract: the output JSON schema and the prompt. The model sees document text only.

No witness name, candidate organization, filename or link metadata reaches the model (plan §C2, the §7
design). Values are quotes; the verifier, not the model, computes offsets and derived labels.
"""

from __future__ import annotations

CLAIM_TYPES = ("employment", "education", "fiduciary", "represented_entity", "military_rank", "bar_admission",
               "orcid")
TTF_ONLY = frozenset({"fiduciary", "represented_entity"})

_STR = {"type": ["string", "null"]}

OUTPUT_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["document_type", "subjects", "claims"],
    "properties": {
        "document_type": {"type": "string", "enum": ["biography", "disclosure_form", "other"]},
        "subjects": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name_quote"],
                "properties": {"name_quote": {"type": "string"}},
            },
        },
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type", "subject_index", "evidence_quote", "organization", "title", "field",
                             "start_year", "end_year", "year", "current", "value"],
                "properties": {
                    "type": {"type": "string", "enum": list(CLAIM_TYPES)},
                    "subject_index": {"type": "integer"},
                    "evidence_quote": {"type": "string"},
                    "organization": _STR,
                    "title": _STR,
                    "field": _STR,
                    "start_year": _STR,
                    "end_year": _STR,
                    "year": _STR,
                    "current": {"type": ["boolean", "null"]},
                    "value": _STR,
                },
            },
        },
    },
}

PROMPT_V1 = """You read one archived U.S. House committee witness document: a witness biography or a \
Truth-in-Testimony disclosure form. The text may contain OCR errors. Use only the DOCUMENT TEXT below; you \
know nothing else about the person.

Return JSON with:
- document_type: "biography", "disclosure_form" or "other" (testimony, letters, anything else).
- subjects: the person or people the document is about (whose biography it is; the witness who fills in the \
form). Copy each subject's name exactly as written at its fullest occurrence, with any middle initial and \
suffix (Jr., Sr., III). Usually there is exactly one. People merely mentioned (a boss, co-author, spouse, \
someone introduced) are not subjects. If no subject is named, return an empty list.
- claims: facts the text states about a subject. subject_index points into subjects (0 = first).

Every claim needs evidence_quote: one contiguous excerpt copied character for character from the text \
(keep the OCR errors and line breaks as they are, at most 300 characters) that contains every value you give. \
Each value (organization, title, field, value, and each year) must be copied verbatim from inside \
evidence_quote. Never expand an acronym, translate, correct spelling or infer. Use null for anything the \
excerpt does not state.

Claim types (no others):
- employment: a job, office, appointment, military assignment or board/advisory seat the subject holds or \
held. organization = the employer or body as written; title = the position as written; start_year/end_year \
only as stated (four digits); current = true if the text presents it as present ("is", "currently", \
"serves"), false if past ("was", "previously", "served", a closed year range), null if unclear. An \
organization that is only cited, funded, advised as a client, written about, or named in a publication title \
is not employment.
- education: a degree or diploma. title = the degree as written (e.g. "J.D.", "B.A.", "Ph.D."), field = the \
subject as written, organization = the institution as written, year if stated.
- fiduciary: disclosure forms only; an entity the form says the witness is a fiduciary of. Never for \
"N/A", "None", "No" or a blank answer.
- represented_entity: disclosure forms only; an entity the witness says they represent.
- military_rank: title = the rank as written, organization = the service branch if stated.
- bar_admission: organization = the bar, state or court the subject is admitted to.
- orcid: value = the ORCID iD as written.

Do not report contact details (email, phone, address), birth dates or places, family members, health, \
awards, publications or hobbies. A blank form yields no claims. Report each distinct fact once.

DOCUMENT TEXT:
"""

# The one permitted revision (held-out 50, v1): evidence excerpts were often clipped list fragments without
# the title or years beside them, years stated in the excerpt were left null, and disclosure-form fields were
# read inconsistently. v2 adds only those instructions; it is frozen for the trial and plants.
PROMPT_V2 = PROMPT_V1.replace(
    "Report each distinct fact once.",
    "Report each distinct fact once.\n\n"
    "Excerpts: quote the whole sentence, list line or form field that states the fact, so the title and any "
    "years beside it are inside the excerpt; when several bodies share one list sentence, give each its own "
    "claim with that same excerpt. Whenever the excerpt states a year or year range for the fact, fill "
    "start_year/end_year (employment) or year (education).\n"
    "Disclosure forms: the subject is the name written in the witness-name field (not a signature line, "
    "chair or staff contact). The position/title field is an employment claim with current = true; give an "
    "organization only if the same field or the represented-entity field states it, and then quote both "
    "fields as one contiguous excerpt only if they are adjacent. Blank, \"N/A\" or \"None\" answers yield "
    "no claim.",
)
PROMPTS = {"v1": PROMPT_V1, "v2": PROMPT_V2}
SCHEMA_VERSION = "witness-claims-schema@1"
