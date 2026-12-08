"""Model-facing contract: the output JSON schema and prompts. The model sees scrubbed document text only.

No witness name, candidate organization, filename or link metadata reaches the model (plan §C2, the §7
design). Values are quotes; the verifier, not the model, computes offsets, normalized join values,
parsed USD amounts, and derived labels.

Layer 1 PII defense: strict schema allowlist — zero contact/DOB/SSN/home-address/family/health fields.
"""

from __future__ import annotations

import json

CLAIM_TYPES = (
    "employment",
    "education",
    "fiduciary",
    "represented_entity",
    "military_rank",
    "bar_admission",
    "orcid",
    "federal_grant_contract",
    "foreign_gov_payment",
)
TTF_ONLY = frozenset({"fiduciary", "represented_entity", "federal_grant_contract", "foreign_gov_payment"})
DATE_SCOPES = ("role_exact", "entry_span")
GRANT_CONTRACT_TYPES = (
    "grant",
    "subgrant",
    "contract",
    "subcontract",
    "cooperative_agreement",
    "payment",
    "other",
)

_STR = {"type": ["string", "null"]}

OUTPUT_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["document_type", "signature_date", "subjects", "claims"],
    "properties": {
        "document_type": {"type": "string", "enum": ["biography", "disclosure_form", "other"]},
        "signature_date": _STR,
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
                "required": [
                    "type",
                    "subject_index",
                    "evidence_quote",
                    "organization",
                    "parent_body",
                    "title",
                    "field",
                    "start_year",
                    "end_year",
                    "year",
                    "date_scope",
                    "current",
                    "value",
                    "recipient_entity",
                    "foreign_entity",
                    "amount_raw",
                    "fiscal_years",
                    "grant_or_contract_type",
                ],
                "properties": {
                    "type": {"type": "string", "enum": list(CLAIM_TYPES)},
                    "subject_index": {"type": "integer"},
                    "evidence_quote": {"type": "string"},
                    "organization": _STR,
                    "parent_body": _STR,
                    "title": _STR,
                    "field": _STR,
                    "start_year": _STR,
                    "end_year": _STR,
                    "year": _STR,
                    "date_scope": {"type": ["string", "null"], "enum": [*DATE_SCOPES, None]},
                    "current": {"type": ["boolean", "null"]},
                    "value": _STR,
                    "recipient_entity": _STR,
                    "foreign_entity": _STR,
                    "amount_raw": _STR,
                    "fiscal_years": _STR,
                    "grant_or_contract_type": {
                        "type": ["string", "null"],
                        "enum": [*GRANT_CONTRACT_TYPES, None],
                    },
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

# The one permitted revision in slice 1 (held-out 50, v1 -> v2).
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

# Slice 2 hardened prompt: adds Rule XI federal_grant_contract, foreign_gov_payment, signature_date,
# WIT-R parent_body / date_scope fixes, [ACROFORM FIELDS] handling, and strict zero-PII discipline.
PROMPT_V3 = """You read one archived U.S. Congressional witness document: a witness biography/CV or a \
House Rule XI Truth-in-Testimony disclosure form. The text may contain OCR errors and may end with an \
[ACROFORM FIELDS] section recovered directly from interactive PDF form widgets and checked checkboxes. \
Use ONLY the DOCUMENT TEXT below; you know nothing else about the person.

Return a single valid JSON object matching the exact schema with top-level keys:
- document_type: "biography", "disclosure_form", or "other" (written testimony, invitation letters, press \
releases, exhibits, anything else).
- signature_date: on disclosure forms ONLY, the verbatim date the witness signed or dated the form \
(e.g., "06/02/2025", "June 23, 2026") copied from the signature/date line or [ACROFORM FIELDS] \
"Signature Date:" (NEVER the hearing date!). Always null on biographies or undated forms.
- subjects: the person or people the document is about (whose biography it is; the witness named in the \
Witness Name field of a disclosure form, NOT a committee chair, staff contact, or mentioned colleague). \
Copy each subject's name verbatim at its fullest occurrence (with middle initial / Jr. / Sr. / III). \
Usually exactly one. Return [] if no subject is named.
- claims: facts the text explicitly states about a subject. subject_index points into subjects (0 = first).

STRICT GROUNDING RULES:
- Every claim MUST include evidence_quote: one contiguous excerpt copied character-for-character from \
the DOCUMENT TEXT (preserving OCR errors and line breaks, <= 350 chars) containing every non-null string \
value you emit for that claim (organization, parent_body, title, field, start_year, end_year, year, value, \
recipient_entity, foreign_entity, amount_raw, fiscal_years).
- NEVER expand an acronym, translate, correct spelling, or infer values not verbatim inside evidence_quote.
- Set unused fields to null. Never omit required keys.

WIT-R QUALITY RULES:
1. Sub-bodies & parent_body: NEVER store a bare generic sub-body fragment ("Trustees", "Board of Directors", \
"Board of Trustees", "Executive Board", "Finance Committee", "Intelligence", "Section on Securities \
Regulation") as a standalone organization without naming its parent institution. If the text names a \
sub-body of a parent institution (e.g., "Chair of the AALS Section on Securities Regulation" or "Executive \
Board of NASS"), set organization to the sub-body or full body AND set parent_body to the parent \
institution verbatim from evidence_quote. If no parent institution is stated in the text, omit the fragment.
2. Combined multi-role date ranges (date_scope): When a single CV line or entry lists MULTIPLE roles under \
one shared date range (e.g., "2007 - 2009 Chief of Staff; Deputy Director" or "Council Member, Vice \
Chairwoman, and Chairwoman 2021 to present"), set date_scope = "entry_span" so the shared span is not \
misread as an exact individual tenure. Set date_scope = "role_exact" when start_year/end_year explicitly \
govern that single role. Set date_scope = null when neither start_year nor end_year is given.
3. Quote the whole sentence, list line, or form field so title, parent_body, and years stay inside \
evidence_quote.

CLAIM TYPES (no others):
- employment: job, office, appointment, military assignment, or board/advisory seat held by subject. \
organization = employer/body; parent_body = parent org if sub-body; title = position; start_year/end_year \
(4-digit years only); date_scope = "role_exact"|"entry_span"|null; current = true|false|null. Exclude \
organizations only cited, funded, advised as clients, or named in publication titles.
- education: degree or diploma. title = degree ("J.D.", "Ph.D.", "B.A."), field = major/discipline, \
organization = institution, year = 4-digit graduation year if stated.
- fiduciary: disclosure forms ONLY; entity for which the witness is a fiduciary (director/officer/advisor). \
Set parent_body if a sub-body. NEVER emit for "N/A", "None", "No", or blank answers.
- represented_entity: disclosure forms ONLY; entity the witness states they represent (or "Self" is NOT an \
entity claim). NEVER emit for blank/"N/A"/"None" or "I am representing myself".
- federal_grant_contract: disclosure forms ONLY (House Rule XI clause 2(g)(5)); a federal grant, subgrant, \
contract, subcontract, or cooperative agreement received in the past 36 months. organization = federal \
agency/source verbatim; recipient_entity = witness or org receiving it if stated; amount_raw = dollar \
amount verbatim (e.g., "$1,250,000"); fiscal_years = fiscal year(s) or period verbatim (e.g., "FY2023", \
"2022-2024"); grant_or_contract_type = "grant"|"subgrant"|"contract"|"subcontract"|\
"cooperative_agreement"|"payment"|"other"|null; value = short award/grant identifier or description if \
stated. NEVER emit for "N/A", "None", "No", or negative attestations ("has not received any federal funding").
- foreign_gov_payment: disclosure forms ONLY (House Rule XI clause 2(g)(5)); a contract, grant, or payment \
originating with a foreign government. foreign_entity = foreign government/ministry/country verbatim; \
organization = agency/body if distinct; recipient_entity = recipient if stated; amount_raw = amount \
verbatim; fiscal_years = fiscal year(s) verbatim; grant_or_contract_type = "grant"|"subgrant"|"contract"|\
"subcontract"|"payment"|"other"|null; value = short description if stated. NEVER emit for "N/A", "None", \
"No", or negative attestations.
- military_rank: title = rank verbatim, organization = service branch if stated.
- bar_admission: organization = bar, state, or court admitted to.
- orcid: value = ORCID iD verbatim.

ZERO-PII PRIVACY RULE:
NEVER report or quote email addresses, phone numbers, street/mailing addresses, ZIP codes, dates of birth, \
SSNs, [REDACTED_*] tokens, family members, health, awards, publications, or hobbies. Trim evidence_quote \
so it excludes any contact header or [REDACTED_*] marker. A blank/N/A form yields no disclosure claims. \
Report each distinct fact once.

DOCUMENT TEXT:
"""

PROMPTS = {"v1": PROMPT_V1, "v2": PROMPT_V2, "v3": PROMPT_V3}
DEFAULT_PROMPT = "v3"
SCHEMA_VERSION = "witness-claims-schema@2"

SYSTEM_PROMPT_JSON = (
    "You are a deterministic structured JSON extractor for congressional witness documents. "
    "NEVER call any tool. Output ONLY one raw JSON object conforming strictly to the JSON Schema below, "
    "with no markdown code fences, no commentary, and all required keys present (use null for absent values).\n"
    f"JSON_SCHEMA={json.dumps(OUTPUT_SCHEMA, separators=(',', ':'), ensure_ascii=False)}"
)
