"""Zero-LLM, deterministic, fail-closed SpicyEntities organization cross-linker for Rule XI exports.

Resolves verbatim/normalized organization strings on public witness career claims
(``organization`` / ``normalized_organization``) and Rule XI grant disclosures
(``recipient_entity``) onto unique active publishable ``urn:spicyentities:catalog``
``org_id`` values (``org:<16-hex>``).

Precision and safety invariants (all fail-closed):
1. Strictly restricts targets to ``status = 'active' AND audience = 'publishable'``
   organizations in the supplied ``--spicyentities-cat`` catalog.
2. Handles standard and inverted federal agency names (e.g., ``Department of Energy``
   <-> ``Energy Department``), curated federal agency/sub-agency aliases, and safe
   parenthetical federal acronyms (e.g., ``Federal Emergency Management Agency (FEMA)``).
3. Strictly guards state/local agencies against federal agency conflation (e.g.,
   ``Virginia Department of Agriculture`` or ``Department of Transportation, Austin, TX``
   NEVER resolves to a ``federal_agencies`` org).
4. Safely strips trailing ``, City, ST`` / ``, Washington, DC`` / ``, State`` suffixes
   while protecting multi-campus universities (``University of X, <Campus>``), cities,
   counties, states, and short heads.
5. Breaks multi-SAM-UEI collisions ONLY when a unique authoritative organization exists
   in ``(sec, ipeds_unitid, fdic_cert, ror, ipeds_system)`` with zero gov ambiguity;
   ambiguous multi-SAM collisions without a unique authoritative org remain ``None``.
6. Blocks generic/placeholder strings, bare state names, semicolon multi-entity strings,
   and short single-token commercial/nonprofit acronyms (``< 2`` tokens and ``< 8`` chars).
7. Produces zero PII and keeps both ``spicyentities_org_id`` and
   ``spicyentities_org_match_tier`` nullable (both ``None`` whenever unmatched or when
   exported without ``--spicyentities-cat``).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import html
import json
from pathlib import Path
import re
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

import duckdb

SPICYENTITIES_ORG_ID_RE = re.compile(r"^org:[0-9a-f]{16}$")

SPICYENTITIES_ORG_MATCH_TIERS: tuple[str, ...] = (
    "federal_agency_exact",
    "federal_agency_loc_stripped",
    "gov_unique_exact",
    "gov_unique_loc_stripped",
    "authoritative_unique_exact",
    "authoritative_unique_loc_stripped",
    "publishable_unique_exact",
    "publishable_unique_loc_stripped",
)

AUTHORITATIVE_GOV_SYSTEMS: frozenset[str] = frozenset(
    {
        "federal_agencies",
        "house_committee",
        "courtlistener_court",
    }
)
AUTHORITATIVE_NON_SAM_SYSTEMS: frozenset[str] = frozenset(
    {
        "sec",
        "ipeds_unitid",
        "fdic_cert",
        "ror",
        "ipeds_system",
    }
)
ALLOWED_ORG_ANCHOR_SYSTEMS: frozenset[str] = (
    AUTHORITATIVE_GOV_SYSTEMS
    | AUTHORITATIVE_NON_SAM_SYSTEMS
    | frozenset({"sam", "wikidata_org", "ein", "lei", "fec_committee"})
)

_ORG_LEGAL_SUFFIXES: frozenset[str] = frozenset(
    {
        "the",
        "inc",
        "incorporated",
        "llc",
        "llp",
        "lp",
        "corp",
        "corporation",
        "company",
        "co",
        "ltd",
        "limited",
        "pllc",
        "pc",
        "pa",
        "na",
        "plc",
        "pbc",
        "dba",
    }
)

_US_STATE_POSTAL = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|"
    "NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC|PR|VI|GU|AS|MP"
)
_US_STATE_FULL = (
    r"Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|"
    r"Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|"
    r"Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New\s+Hampshire|New\s+Jersey|"
    r"New\s+Mexico|New\s+York|North\s+Carolina|North\s+Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    r"Rhode\s+Island|South\s+Carolina|South\s+Dakota|Tennessee|Texas|Utah|Vermont|Virginia|"
    r"Washington|West\s+Virginia|Wisconsin|Wyoming|District\s+of\s+Columbia|Puerto\s+Rico"
)

_STATE_OR_LOCAL_ENTITY_RE = re.compile(
    r"\b(?:"
    r"Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|"
    r"Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|"
    r"Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New\s+Hampshire|New\s+Jersey|"
    r"New\s+Mexico|New\s+York|North\s+Carolina|North\s+Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    r"Rhode\s+Island|South\s+Carolina|South\s+Dakota|Tennessee|Texas|Utah|Vermont|Virginia|"
    r"Washington|West\s+Virginia|Wisconsin|Wyoming|"
    r"State\s+of|Commonwealth\s+of|County\s+of|City\s+of|Town\s+of|Village\s+of|Parish\s+of|Borough\s+of"
    r")\b",
    re.I,
)
_FEDERAL_QUALIFIER_RE = re.compile(r"\b(?:u\.?s\.?|united\s+states|federal)\b", re.I)

_TRAILING_DC_RE = re.compile(
    r",\s*Washington\s*,?\s*(?:D\.?\s*C\.?|District\s+of\s+Columbia)\.?\s*$",
    re.I,
)
_TRAILING_CITY_STATE_POSTAL_RE = re.compile(
    rf",\s*[A-Z][A-Za-z.\-'\s]{{1,32}},\s*(?:{_US_STATE_POSTAL})\.?(?:\s*,?\s*(?:U\.?S\.?A\.?|United\s+States))?\s*$"
)
_TRAILING_CITY_STATE_FULL_RE = re.compile(
    rf",\s*[A-Z][A-Za-z.\-'\s]{{1,32}},\s*(?:{_US_STATE_FULL})\.?(?:\s*,?\s*(?:U\.?S\.?A\.?|United\s+States))?\s*$",
    re.I,
)
_TRAILING_FULL_STATE_ONLY_RE = re.compile(rf",\s*(?:{_US_STATE_FULL})\.?\s*$", re.I)
_TRAILING_CAMPUS_PROTECTED_RE = re.compile(
    r"^(?:the\s+)?(?:university\s+of|state\s+university|california\s+state\s+university|"
    r"university\s+system|city\s+of|county\s+of|town\s+of|village\s+of|state\s+of|commonwealth\s+of)\b",
    re.I,
)
# Protect local-government/district heads (e.g. "Clinton County, New York") so stripping ", State"
# never conflates identically named counties, cities, or school districts across states.
_TRAILING_LOCAL_GOV_HEAD_RE = re.compile(
    r"\b(?:county|city|town|township|village|borough|parish|municipality|"
    r"school\s+district|public\s+schools|unified\s+school\s+district|"
    r"police\s+department|sheriff(?:'s)?\s+office|fire\s+department|"
    r"water\s+district|housing\s+authority|transit\s+authority|port\s+authority)\s*$",
    re.I,
)
_HOUSE_COMMITTEE_CONTEXT_RE = re.compile(
    r"\b(?:committee|subcommittee|house|senate|congressional|commission|caucus|select)\b",
    re.I,
)
_CORPORATE_SUFFIX_RE = re.compile(
    r"\b(?:inc\.?|incorporated|corp\.?|corporation|l\.?l\.?c\.?|l\.?l\.?p\.?|l\.?p\.?|"
    r"ltd\.?|limited|co\.?|company|p\.?l\.?c\.?|gmbh|a\.?g\.?|s\.?a\.?|s\.?p\.?a\.?|"
    r"n\.?v\.?|b\.?v\.?|a/s|pllc|p\.?c\.?|holdings?|partners|enterprises)\b",
    re.I,
)
_STATUTORY_GOV_CORP_RE = re.compile(
    r"\b(?:federal\s+deposit\s+insurance\s+corporation|millennium\s+challenge\s+corporation|"
    r"corporation\s+for\s+public\s+broadcasting|legal\s+services\s+corporation|"
    r"pension\s+benefit\s+guaranty\s+corporation|securities\s+investor\s+protection\s+corporation|"
    r"national\s+railroad\s+passenger\s+corporation|federal\s+agricultural\s+mortgage\s+corporation|"
    r"overseas\s+private\s+investment\s+corporation|u\.?s\.?\s+international\s+development\s+finance\s+corporation)\b",
    re.I,
)
_GENERIC_LOCAL_DEPT_PREFIX_RE = re.compile(
    r"^(?:the\s+)?(?:department\s+of|office\s+of|division\s+of|bureau\s+of|board\s+of|"
    r"commission\s+(?:on|for|of)|emergency\s+management|police\s+department|fire\s+department|"
    r"sheriff(?:'s)?\s+office|public\s+works|parks\s+and\s+recreation|health\s+department|"
    r"school\s+district|metropolitan\s+police|chief\s+medical\s+examiner)\b",
    re.I,
)
_IPEDS_ACADEMIC_LABEL_RE = re.compile(
    r"\b(?:universit\w*|college|school|seminary|polytechnic|academy|conservatory|yeshiva|"
    r"institute\s+of\s+technology|tech|institute\s+of\s+\w+\s+\w+)\b",
    re.I,
)
_IPEDS_SUBPROGRAM_RE = re.compile(r"\b(?:dietetic\s+internship|residency\s+program|fellowship\s+program)\b", re.I)
_IPEDS_THINKTANK_COLLISION_NORMS: frozenset[str] = frozenset({"manhattan institute", "meridian institute"})
_STATE_GOV_NAME_RE = re.compile(rf"^(?:state|commonwealth)\s+of\s+(?:{_US_STATE_FULL})$", re.I)

# Curated unambiguous federal agency/sub-agency aliases -> canonical federal_agencies slug or courtlistener_court:<id>
FEDERAL_AGENCY_ALIASES: Mapping[str, str] = {
    # 15 Cabinet Departments + variants
    "department of agriculture": "agriculture-department",
    "u s department of agriculture": "agriculture-department",
    "united states department of agriculture": "agriculture-department",
    "usda": "agriculture-department",
    "department of commerce": "commerce-department",
    "u s department of commerce": "commerce-department",
    "united states department of commerce": "commerce-department",
    "department of defense": "defense-department",
    "u s department of defense": "defense-department",
    "united states department of defense": "defense-department",
    "dod": "defense-department",
    "pentagon": "defense-department",
    "joint chiefs of staff": "defense-department",
    "office of the secretary of defense": "defense-department",
    "national guard bureau": "defense-department",
    "department of education": "education-department",
    "u s department of education": "education-department",
    "united states department of education": "education-department",
    "federal student aid": "education-department",
    "office of elementary and secondary education": "education-department",
    "office of post secondary education": "education-department",
    "institute of education sciences": "education-department",
    "department of energy": "energy-department",
    "u s department of energy": "energy-department",
    "united states department of energy": "energy-department",
    "doe": "energy-department",
    "office of science": "energy-department",
    "office of fossil energy": "energy-department",
    "office of environmental management": "energy-department",
    "department of health and human services": "health-and-human-services-department",
    "department of health and human service": "health-and-human-services-department",
    "u s department of health and human services": "health-and-human-services-department",
    "u s department of health and human service": "health-and-human-services-department",
    "united states department of health and human services": "health-and-human-services-department",
    "hhs": "health-and-human-services-department",
    "department of homeland security": "homeland-security-department",
    "u s department of homeland security": "homeland-security-department",
    "united states department of homeland security": "homeland-security-department",
    "dhs": "homeland-security-department",
    "cybersecurity and infrastructure security agency": "homeland-security-department",
    "cisa": "homeland-security-department",
    "department of housing and urban development": "housing-and-urban-development-department",
    "u s department of housing and urban development": "housing-and-urban-development-department",
    "united states department of housing and urban development": "housing-and-urban-development-department",
    "hud": "housing-and-urban-development-department",
    "federal housing administration": "housing-and-urban-development-department",
    "department of the interior": "interior-department",
    "department of interior": "interior-department",
    "u s department of the interior": "interior-department",
    "u s department of interior": "interior-department",
    "united states department of the interior": "interior-department",
    "doi": "interior-department",
    "department of justice": "justice-department",
    "u s department of justice": "justice-department",
    "united states department of justice": "justice-department",
    "doj": "justice-department",
    "bureau of justice statistics": "justice-department",
    "national institute of justice": "justice-department",
    "office of justice programs": "justice-department",
    "department of labor": "labor-department",
    "u s department of labor": "labor-department",
    "united states department of labor": "labor-department",
    "dol": "labor-department",
    "department of state": "state-department",
    "u s department of state": "state-department",
    "united states department of state": "state-department",
    "department of transportation": "transportation-department",
    "u s department of transportation": "transportation-department",
    "united states department of transportation": "transportation-department",
    "dot": "transportation-department",
    "department of the treasury": "treasury-department",
    "department of treasury": "treasury-department",
    "u s department of the treasury": "treasury-department",
    "u s department of treasury": "treasury-department",
    "united states department of the treasury": "treasury-department",
    "financial crimes enforcement network": "treasury-department",
    "fincen": "treasury-department",
    "office of foreign assets control": "treasury-department",
    "ofac": "treasury-department",
    "department of veterans affairs": "veterans-affairs-department",
    "department of veteran affairs": "veterans-affairs-department",
    "u s department of veterans affairs": "veterans-affairs-department",
    "united states department of veterans affairs": "veterans-affairs-department",
    "veterans health administration": "veterans-affairs-department",
    "vha": "veterans-affairs-department",
    "veterans benefits administration": "veterans-affairs-department",
    "vba": "veterans-affairs-department",
    "national cemetery administration": "veterans-affairs-department",
    # Military services
    "u s army": "army-department",
    "united states army": "army-department",
    "department of the army": "army-department",
    "u s navy": "navy-department",
    "united states navy": "navy-department",
    "department of the navy": "navy-department",
    "u s marine corps": "navy-department",
    "united states marine corps": "navy-department",
    "u s air force": "air-force-department",
    "united states air force": "air-force-department",
    "department of the air force": "air-force-department",
    "u s space force": "air-force-department",
    "united states space force": "air-force-department",
    "space force": "air-force-department",
    "u s coast guard": "coast-guard",
    "united states coast guard": "coast-guard",
    "uscg": "coast-guard",
    "u s army corps of engineers": "engineers-corps",
    "united states army corps of engineers": "engineers-corps",
    "army corps of engineers": "engineers-corps",
    "usace": "engineers-corps",
    # Major independent agencies, bureaus, commissions & federal research/audit bodies
    "environmental protection agency": "environmental-protection-agency",
    "u s environmental protection agency": "environmental-protection-agency",
    "epa": "environmental-protection-agency",
    "food and drug administration": "food-and-drug-administration",
    "u s food and drug administration": "food-and-drug-administration",
    "fda": "food-and-drug-administration",
    "centers for disease control and prevention": "centers-for-disease-control-and-prevention",
    "cdc": "centers-for-disease-control-and-prevention",
    "national institutes of health": "national-institutes-of-health",
    "nih": "national-institutes-of-health",
    "national cancer institute": "national-institutes-of-health",
    "national institute of allergy and infectious diseases": "national-institutes-of-health",
    "niaid": "national-institutes-of-health",
    "national institute of mental health": "national-institutes-of-health",
    "national heart lung and blood institute": "national-institutes-of-health",
    "centers for medicare and medicaid services": "centers-for-medicare-medicaid-services",
    "centers for medicare medicaid services": "centers-for-medicare-medicaid-services",
    "cms": "centers-for-medicare-medicaid-services",
    "health resources and services administration": "health-resources-and-services-administration",
    "hrsa": "health-resources-and-services-administration",
    "administration for children and families": "children-and-families-administration",
    "agency for healthcare research and quality": "agency-for-healthcare-research-and-quality",
    "ahrq": "agency-for-healthcare-research-and-quality",
    "substance abuse and mental health services administration": "substance-abuse-and-mental-health-services-administration",
    "samhsa": "substance-abuse-and-mental-health-services-administration",
    "indian health service": "indian-health-service",
    "national aeronautics and space administration": "national-aeronautics-and-space-administration",
    "nasa": "national-aeronautics-and-space-administration",
    "national oceanic and atmospheric administration": "national-oceanic-and-atmospheric-administration",
    "noaa": "national-oceanic-and-atmospheric-administration",
    "national weather service": "national-oceanic-and-atmospheric-administration",
    "national marine fisheries service": "national-oceanic-and-atmospheric-administration",
    "national science foundation": "national-science-foundation",
    "nsf": "national-science-foundation",
    "federal aviation administration": "federal-aviation-administration",
    "faa": "federal-aviation-administration",
    "federal highway administration": "federal-highway-administration",
    "fhwa": "federal-highway-administration",
    "national highway traffic safety administration": "national-highway-traffic-safety-administration",
    "nhtsa": "national-highway-traffic-safety-administration",
    "federal motor carrier safety administration": "federal-motor-carrier-safety-administration",
    "fmcsa": "federal-motor-carrier-safety-administration",
    "federal railroad administration": "federal-railroad-administration",
    "maritime administration": "maritime-administration",
    "marad": "maritime-administration",
    "pipeline and hazardous materials safety administration": "pipeline-and-hazardous-materials-safety-administration",
    "phmsa": "pipeline-and-hazardous-materials-safety-administration",
    "federal bureau of investigation": "federal-bureau-of-investigation",
    "fbi": "federal-bureau-of-investigation",
    "drug enforcement administration": "drug-enforcement-administration",
    "dea": "drug-enforcement-administration",
    "bureau of alcohol tobacco firearms and explosives": "alcohol-tobacco-firearms-and-explosives-bureau",
    "bureau of alcohol tobacco and firearms": "alcohol-tobacco-firearms-and-explosives-bureau",
    "atf": "alcohol-tobacco-firearms-and-explosives-bureau",
    "federal bureau of prisons": "prisons-bureau",
    "bureau of prisons": "prisons-bureau",
    "u s secret service": "secret-service",
    "united states secret service": "secret-service",
    "secret service": "secret-service",
    "central intelligence agency": "central-intelligence-agency",
    "cia": "central-intelligence-agency",
    "national security agency": "national-security-agency-central-security-service",
    "nsa": "national-security-agency-central-security-service",
    "office of the director of national intelligence": "national-intelligence-office-of-the-national-director",
    "odni": "national-intelligence-office-of-the-national-director",
    "federal communications commission": "federal-communications-commission",
    "fcc": "federal-communications-commission",
    "federal trade commission": "federal-trade-commission",
    "ftc": "federal-trade-commission",
    "securities and exchange commission": "securities-and-exchange-commission",
    "u s securities and exchange commission": "securities-and-exchange-commission",
    "commodity futures trading commission": "commodity-futures-trading-commission",
    "cftc": "commodity-futures-trading-commission",
    "federal deposit insurance corporation": "federal-deposit-insurance-corporation",
    "fdic": "federal-deposit-insurance-corporation",
    "national credit union administration": "national-credit-union-administration",
    "ncua": "national-credit-union-administration",
    "office of the comptroller of the currency": "comptroller-of-the-currency",
    "comptroller of the currency": "comptroller-of-the-currency",
    "occ": "comptroller-of-the-currency",
    "federal emergency management agency": "federal-emergency-management-agency",
    "fema": "federal-emergency-management-agency",
    "federal energy regulatory commission": "federal-energy-regulatory-commission",
    "ferc": "federal-energy-regulatory-commission",
    "federal reserve": "federal-reserve-system",
    "federal reserve board": "federal-reserve-system",
    "board of governors of the federal reserve system": "federal-reserve-system",
    "government accountability office": "government-accountability-office",
    "u s government accountability office": "government-accountability-office",
    "united states government accountability office": "government-accountability-office",
    "general accounting office": "government-accountability-office",
    "u s general accounting office": "government-accountability-office",
    "gao": "government-accountability-office",
    "government printing office": "government-publishing-office",
    "u s government printing office": "government-publishing-office",
    "government publishing office": "government-publishing-office",
    "u s government publishing office": "government-publishing-office",
    "gpo": "government-publishing-office",
    "congressional budget office": "congressional-budget-office",
    "cbo": "congressional-budget-office",
    "library of congress": "library-of-congress",
    "congressional research service": "library-of-congress",
    "crs": "library-of-congress",
    "u s copyright office": "library-of-congress",
    "copyright office": "library-of-congress",
    "u s postal service": "postal-service",
    "united states postal service": "postal-service",
    "usps": "postal-service",
    "small business administration": "small-business-administration",
    "u s small business administration": "small-business-administration",
    "sba": "small-business-administration",
    "social security administration": "social-security-administration",
    "ssa": "social-security-administration",
    "internal revenue service": "internal-revenue-service",
    "irs": "internal-revenue-service",
    "general services administration": "general-services-administration",
    "gsa": "general-services-administration",
    "office of personnel management": "personnel-management-office",
    "u s office of personnel management": "personnel-management-office",
    "opm": "personnel-management-office",
    "office of management and budget": "management-and-budget-office",
    "omb": "management-and-budget-office",
    "consumer financial protection bureau": "consumer-financial-protection-bureau",
    "cfpb": "consumer-financial-protection-bureau",
    "office of the united states trade representative": "trade-representative-office-of-united-states",
    "office of the u s trade representative": "trade-representative-office-of-united-states",
    "ustr": "trade-representative-office-of-united-states",
    "u s customs and border protection": "u-s-customs-and-border-protection",
    "customs and border protection": "u-s-customs-and-border-protection",
    "cbp": "u-s-customs-and-border-protection",
    "u s immigration and customs enforcement": "u-s-immigration-and-customs-enforcement",
    "immigration and customs enforcement": "u-s-immigration-and-customs-enforcement",
    "transportation security administration": "transportation-security-administration",
    "tsa": "transportation-security-administration",
    "u s citizenship and immigration services": "u-s-citizenship-and-immigration-services",
    "uscis": "u-s-citizenship-and-immigration-services",
    "nuclear regulatory commission": "nuclear-regulatory-commission",
    "u s nuclear regulatory commission": "nuclear-regulatory-commission",
    "nrc": "nuclear-regulatory-commission",
    "national transportation safety board": "national-transportation-safety-board",
    "ntsb": "national-transportation-safety-board",
    "national labor relations board": "national-labor-relations-board",
    "nlrb": "national-labor-relations-board",
    "occupational safety and health administration": "occupational-safety-and-health-administration",
    "osha": "occupational-safety-and-health-administration",
    "mine safety and health administration": "mine-safety-and-health-administration",
    "msha": "mine-safety-and-health-administration",
    "bureau of labor statistics": "labor-statistics-bureau",
    "bls": "labor-statistics-bureau",
    "equal employment opportunity commission": "equal-employment-opportunity-commission",
    "eeoc": "equal-employment-opportunity-commission",
    "u s patent and trademark office": "patent-and-trademark-office",
    "united states patent and trademark office": "patent-and-trademark-office",
    "uspto": "patent-and-trademark-office",
    "national institute of standards and technology": "national-institute-of-standards-and-technology",
    "nist": "national-institute-of-standards-and-technology",
    "u s census bureau": "census-bureau",
    "united states census bureau": "census-bureau",
    "census bureau": "census-bureau",
    "bureau of the census": "census-bureau",
    "international trade administration": "international-trade-administration",
    "u s international trade commission": "international-trade-commission",
    "united states international trade commission": "international-trade-commission",
    "international trade commission": "international-trade-commission",
    "usitc": "international-trade-commission",
    "national nuclear security administration": "national-nuclear-security-administration",
    "nnsa": "national-nuclear-security-administration",
    "defense logistics agency": "defense-logistics-agency",
    "defense intelligence agency": "defense-intelligence-agency",
    "defense contract audit agency": "defense-contract-audit-agency",
    "dcaa": "defense-contract-audit-agency",
    "defense information systems agency": "defense-information-systems-agency",
    "disa": "defense-information-systems-agency",
    "national geospatial intelligence agency": "national-geospatial-intelligence-agency",
    "energy information administration": "energy-information-administration",
    "bureau of land management": "land-management-bureau",
    "blm": "land-management-bureau",
    "bureau of reclamation": "reclamation-bureau",
    "national park service": "national-park-service",
    "nps": "national-park-service",
    "u s fish and wildlife service": "fish-and-wildlife-service",
    "united states fish and wildlife service": "fish-and-wildlife-service",
    "fish and wildlife service": "fish-and-wildlife-service",
    "fws": "fish-and-wildlife-service",
    "u s geological survey": "geological-survey",
    "united states geological survey": "geological-survey",
    "geological survey": "geological-survey",
    "usgs": "geological-survey",
    "bureau of indian affairs": "indian-affairs-bureau",
    "bia": "indian-affairs-bureau",
    "forest service": "forest-service",
    "u s forest service": "forest-service",
    "united states forest service": "forest-service",
    "usda forest service": "forest-service",
    "usfs": "forest-service",
    "natural resources conservation service": "natural-resources-conservation-service",
    "nrcs": "natural-resources-conservation-service",
    "farm service agency": "farm-service-agency",
    "food safety and inspection service": "food-safety-and-inspection-service",
    "animal and plant health inspection service": "animal-and-plant-health-inspection-service",
    "aphis": "animal-and-plant-health-inspection-service",
    "food and nutrition service": "food-and-nutrition-service",
    "rural utilities service": "rural-utilities-service",
    "u s agency for international development": "agency-for-international-development",
    "united states agency for international development": "agency-for-international-development",
    "agency for international development": "agency-for-international-development",
    "usaid": "agency-for-international-development",
    "millennium challenge corporation": "millennium-challenge-corporation",
    "peace corps": "peace-corps",
    "export import bank of the united states": "export-import-bank",
    "export import bank": "export-import-bank",
    "ex im bank": "export-import-bank",
    "federal housing finance agency": "federal-housing-finance-agency",
    "fhfa": "federal-housing-finance-agency",
    "government national mortgage association": "government-national-mortgage-association",
    "ginnie mae": "government-national-mortgage-association",
    "federal election commission": "federal-election-commission",
    "fec": "federal-election-commission",
    "pension benefit guaranty corporation": "pension-benefit-guaranty-corporation",
    "pbgc": "pension-benefit-guaranty-corporation",
    "tennessee valley authority": "tennessee-valley-authority",
    "tva": "tennessee-valley-authority",
    "national railroad passenger corporation": "national-railroad-passenger-corporation",
    "amtrak": "national-railroad-passenger-corporation",
    "smithsonian institution": "smithsonian-institution",
    "consumer product safety commission": "consumer-product-safety-commission",
    "cpsc": "consumer-product-safety-commission",
    "national telecommunications and information administration": "national-telecommunications-and-information-administration",
    "ntia": "national-telecommunications-and-information-administration",
    "bureau of safety and environmental enforcement": "safety-and-environmental-enforcement-bureau",
    "bsee": "safety-and-environmental-enforcement-bureau",
    "bureau of ocean energy management": "ocean-energy-management-bureau",
    "boem": "ocean-energy-management-bureau",
    "federal law enforcement training centers": "federal-law-enforcement-training-centers",
    "fletc": "federal-law-enforcement-training-centers",
    "office of science and technology policy": "science-and-technology-policy-office",
    "ostp": "science-and-technology-policy-office",
    "office of national drug control policy": "office-of-national-drug-control-policy",
    "ondcp": "office-of-national-drug-control-policy",
    "surface transportation board": "surface-transportation-board",
    "u s marshals service": "united-states-marshals-service",
    "united states marshals service": "united-states-marshals-service",
    "u s mint": "united-states-mint",
    "united states mint": "united-states-mint",
    "u s sentencing commission": "united-states-sentencing-commission",
    "united states sentencing commission": "united-states-sentencing-commission",
    "national security council": "national-security-council",
    "council on environmental quality": "council-on-environmental-quality",
    "supreme court of the united states": "courtlistener_court:scotus",
    "u s supreme court": "courtlistener_court:scotus",
    "united states supreme court": "courtlistener_court:scotus",
    "united states tax court": "courtlistener_court:tax",
    "u s tax court": "courtlistener_court:tax",
    "united states court of federal claims": "courtlistener_court:uscfc",
    "u s court of federal claims": "courtlistener_court:uscfc",
    "united states court of international trade": "courtlistener_court:cit",
    "u s court of international trade": "courtlistener_court:cit",
}

SAFE_FEDERAL_ACRONYMS: frozenset[str] = frozenset(
    {
        "usda", "dod", "doe", "hhs", "dhs", "hud", "doi", "doj", "dol", "dot", "uscg",
        "epa", "fda", "cdc", "nih", "nasa", "noaa", "nsf", "faa", "fbi", "cia", "nsa",
        "odni", "fcc", "ftc", "fema", "ferc", "gao", "cbo", "usps", "sba", "ssa", "irs",
        "gsa", "opm", "omb", "cfpb", "ustr", "cbp", "tsa", "uscis", "nrc", "ntsb", "nlrb",
        "osha", "uspto", "nnsa", "samhsa", "fhfa", "gpo", "occ", "crs", "vha", "vba",
        "usace", "cms", "fhwa", "nhtsa", "fmcsa", "marad", "phmsa", "blm", "nps", "fws",
        "usgs", "bia", "usfs", "nrcs", "dea", "atf", "nist", "usitc", "fdic", "ncua",
        "cftc", "usaid", "cisa", "msha", "bls", "eeoc", "dcaa", "disa", "fec", "pbgc",
        "tva", "cpsc", "fincen", "ofac", "niaid", "hrsa", "ahrq", "aphis", "ntia", "bsee",
        "boem", "fletc", "ostp", "ondcp",
    }
)

GENERIC_ORG_BLOCKLIST: frozenset[str] = frozenset(
    {
        "none", "n a", "na", "self", "self employed", "myself", "personal", "private citizen",
        "citizen", "individual", "individual witness", "independent", "consultant", "attorney",
        "lawyer", "professor", "retired", "author", "journalist", "farmer", "rancher",
        "physician", "doctor", "veteran", "student", "parent", "resident", "homeowner",
        "small business owner", "business owner", "public", "witness", "panel", "other",
        "unknown", "various", "multiple", "see attached", "tbd", "not applicable",
        "none reported", "various clients", "various entities", "private", "employees",
        "members", "affiliates", "subsidiaries", "client", "registrant", "trust", "fund",
        "pac", "political action committee", "democratic party", "republican party",
        "u s house of representatives", "house of representatives", "u s senate",
        "united states senate", "united states house of representatives", "u s congress",
        "united states congress", "congress", "us congress", "house", "senate",
        "united states house committee", "united states senate committee",
        "united states congressional committee", "united states executive branch",
        "united states federal judiciary", "federal judiciary", "executive branch",
        "legislative branch", "judicial branch", "white house", "executive office of the president",
        "administration", "department", "office", "committee", "commission", "board",
        "council", "association", "foundation", "institute", "center", "society", "alliance",
        "coalition", "federation", "organization", "university", "college", "school",
        "hospital", "agency", "bureau", "service", "authority", "division", "section",
        "group", "partners", "holdings", "ventures", "capital", "international", "global",
        "national", "american", "federal", "state", "city", "county", "municipality",
        "government", "republic", "kingdom", "ministry", "embassy", "united states",
        "america", "u s government", "us government", "federal government",
        "state government", "local government", "to be introduced by",
    }
)


def normalize_org_label(text: str | None) -> str:
    """Canonical lowercase org comparison key stripping parentheticals and legal suffixes."""
    s = html.unescape(text or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"\([^)]*\)", " ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    toks = [t for t in s.split() if t not in _ORG_LEGAL_SUFFIXES]
    return " ".join(toks)


_BARE_STATE_NORMS: frozenset[str] = frozenset(
    normalize_org_label(s)
    for s in (
        "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut",
        "Delaware", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa",
        "Kansas", "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan",
        "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
        "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina",
        "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island",
        "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont",
        "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming",
        "District of Columbia", "Puerto Rico", "Washington DC", "Washington D C",
    )
)


def strip_trailing_location(raw: str) -> str | None:
    """Safely strip trailing `, City, ST` / `, Washington, DC` / `, State` on non-campus org names.

    Protects multi-campus university names (`University of X, <Campus>`), cities, counties,
    states, generic terms, and short single-word heads.
    """
    s = raw.strip(" ,;:")
    if not s or "," not in s or ";" in s:
        return None
    for pat in (
        _TRAILING_DC_RE,
        _TRAILING_CITY_STATE_POSTAL_RE,
        _TRAILING_CITY_STATE_FULL_RE,
    ):
        m = pat.search(s)
        if m:
            head = s[: m.start()].strip(" ,;:")
            if not head:
                return None
            if _TRAILING_CAMPUS_PROTECTED_RE.match(head) or _TRAILING_LOCAL_GOV_HEAD_RE.search(head):
                return None
            nk = normalize_org_label(head)
            if not nk or nk in GENERIC_ORG_BLOCKLIST or nk in _BARE_STATE_NORMS:
                return None
            if len(nk.split()) < 2 and not _CORPORATE_SUFFIX_RE.search(head):
                return None
            return head
    return None


def _is_state_or_local_entity(text: str) -> bool:
    """Return True when text signals a state or local government entity without a federal qualifier."""
    if not text:
        return False
    return bool(_STATE_OR_LOCAL_ENTITY_RE.search(text) and not _FEDERAL_QUALIFIER_RE.search(text))


def _is_state_or_local_ignoring_dc(text: str) -> bool:
    """Same as _is_state_or_local_entity, after stripping only a trailing `, Washington, D.C.` location."""
    if not text:
        return False
    cleaned = _TRAILING_DC_RE.sub("", text.strip(" ,;:")).strip(" ,;:")
    return _is_state_or_local_entity(cleaned)


@dataclass(frozen=True, slots=True)
class OrgTarget:
    org_id: str
    anchor_system: str
    anchor_identifier: str
    canonical_name: str
    org_kind: str


@dataclass(frozen=True, slots=True)
class OrgMatch:
    org_id: str
    match_tier: str
    anchor_system: str
    canonical_name: str


def _resolve_uri_path(root: Path, uri: str) -> Path:
    if uri.startswith("file://"):
        return Path(unquote(urlsplit(uri).path))
    return (root / uri).resolve()


def resolve_spicyentities_org_tables(
    spicyentities_cat: Path,
) -> tuple[Path, Path, Path | None] | None:
    """Resolve ``(organizations.parquet, entity-identifiers.parquet, entity-labels.parquet|None)``.

    Supports DDK catalog roots (``catalog.ddk.json`` or ``tables/linked/...`` /
    ``spicyentities-cat-data/tables/linked/...``) and published release directories
    (``organizations.parquet`` / ``entity_identifiers.parquet``).

    Raises ``FileNotFoundError`` if ``spicyentities_cat`` does not exist at all; returns
    ``None`` when a directory contains person-only minimal test tables without
    ``organizations.parquet``.
    """
    p = Path(spicyentities_cat).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"SpicyEntities catalog path does not exist: {spicyentities_cat}")

    # 1. Check catalog.ddk.json if present
    for cat_root in (p, p / "spicyentities-cat"):
        ddk_json = cat_root / "catalog.ddk.json"
        if ddk_json.is_file():
            doc = json.loads(ddk_json.read_text(encoding="utf-8"))
            by_alias: dict[str, Path] = {}
            for ds in doc.get("datasets", ()):
                alias = ds.get("alias")
                versions = ds.get("versions") or []
                if not alias or not versions:
                    continue
                reps = versions[0].get("representations") or []
                if not reps:
                    continue
                uri = reps[0].get("uri") or ""
                if uri:
                    resolved = _resolve_uri_path(cat_root.resolve(), uri)
                    if resolved.is_file():
                        by_alias[alias] = resolved
            if "linked/organizations" in by_alias and "linked/entity-identifiers" in by_alias:
                return (
                    by_alias["linked/organizations"],
                    by_alias["linked/entity-identifiers"],
                    by_alias.get("linked/entity-labels"),
                )

    # 2. Check standard DDK linked/ layouts and published flat release layouts
    candidate_triples = [
        (
            p / "tables" / "linked" / "organizations.parquet",
            p / "tables" / "linked" / "entity-identifiers.parquet",
            p / "tables" / "linked" / "entity-labels.parquet",
        ),
        (
            p / "spicyentities-cat-data" / "tables" / "linked" / "organizations.parquet",
            p / "spicyentities-cat-data" / "tables" / "linked" / "entity-identifiers.parquet",
            p / "spicyentities-cat-data" / "tables" / "linked" / "entity-labels.parquet",
        ),
        (
            p.resolve().parent / "data" / "tables" / "linked" / "organizations.parquet",
            p.resolve().parent / "data" / "tables" / "linked" / "entity-identifiers.parquet",
            p.resolve().parent / "data" / "tables" / "linked" / "entity-labels.parquet",
        ),
        (
            p.resolve() / "tables" / "linked" / "organizations.parquet",
            p.resolve() / "tables" / "linked" / "entity-identifiers.parquet",
            p.resolve() / "tables" / "linked" / "entity-labels.parquet",
        ),
        (
            p / "organizations.parquet",
            p / "entity_identifiers.parquet",
            p / "entity_labels.parquet",
        ),
    ]
    for org_p, id_p, lbl_p in candidate_triples:
        if org_p.is_file() and id_p.is_file():
            return org_p, id_p, (lbl_p if lbl_p.is_file() else None)
    return None


class SpicyEntitiesOrgLinker:
    """Fail-closed deterministic resolver from Rule XI org strings to active publishable org_ids."""

    def __init__(
        self,
        *,
        fed_by_slug: Mapping[str, OrgTarget],
        court_by_id: Mapping[str, OrgTarget],
        fed_alias_map: Mapping[str, OrgTarget],
        gov_unique_norm: Mapping[str, OrgTarget],
        auth_unique_norm: Mapping[str, OrgTarget],
        pub_unique_non_fec_norm: Mapping[str, OrgTarget],
        source_path: str | None = None,
    ) -> None:
        self.fed_by_slug = dict(fed_by_slug)
        self.court_by_id = dict(court_by_id)
        self.fed_alias_map = dict(fed_alias_map)
        self.gov_unique_norm = dict(gov_unique_norm)
        self.auth_unique_norm = dict(auth_unique_norm)
        self.pub_unique_non_fec_norm = dict(pub_unique_non_fec_norm)
        self.source_path = source_path

    @classmethod
    def from_catalog(
        cls,
        spicyentities_cat: Path,
        *,
        require_organizations: bool = True,
    ) -> "SpicyEntitiesOrgLinker | None":
        """Build an org index from a local read-only SpicyEntities catalog or release directory."""
        resolved = resolve_spicyentities_org_tables(spicyentities_cat)
        if resolved is None:
            if require_organizations:
                raise FileNotFoundError(
                    f"Could not resolve SpicyEntities organizations.parquet + entity-identifiers.parquet from {spicyentities_cat}"
                )
            return None

        org_path, id_path, lbl_path = resolved
        con = duckdb.connect(":memory:")
        try:
            con.execute("SET threads=2")
            con.execute("SET memory_limit='2GB'")

            id_cols = {
                str(r[0])
                for r in con.execute("DESCRIBE SELECT * FROM read_parquet($p)", {"p": str(id_path)}).fetchall()
            }
            valid_through_clause = "AND i.valid_through IS NULL" if "valid_through" in id_cols else ""
            is_primary_clause = "AND i.is_primary = true" if "is_primary" in id_cols else ""

            org_rows = con.execute(
                f"""
                SELECT o.org_id, i.source_system, i.source_identifier, o.canonical_name, o.org_kind
                FROM read_parquet($orgs) o
                JOIN read_parquet($ids) i
                  ON i.org_id = o.org_id {is_primary_clause} {valid_through_clause}
                WHERE o.status = 'active' AND o.audience = 'publishable'
                """,
                {"orgs": str(org_path), "ids": str(id_path)},
            ).fetchall()

            label_rows: list[tuple[Any, ...]] = []
            if lbl_path is not None:
                lbl_cols = {
                    str(r[0])
                    for r in con.execute("DESCRIBE SELECT * FROM read_parquet($p)", {"p": str(lbl_path)}).fetchall()
                }
                kind_expr = "l.label_kind" if "label_kind" in lbl_cols else "'alias'"
                entity_kind_clause = "l.entity_kind = 'organization' AND " if "entity_kind" in lbl_cols else ""
                label_rows = con.execute(
                    f"""
                    SELECT l.entity_id, l.label, {kind_expr}
                    FROM read_parquet($lbls) l
                    JOIN read_parquet($orgs) o ON o.org_id = l.entity_id
                    WHERE {entity_kind_clause} o.status = 'active' AND o.audience = 'publishable'
                    """,
                    {"lbls": str(lbl_path), "orgs": str(org_path)},
                ).fetchall()
        finally:
            con.close()

        # Prioritize authoritative anchor system if an active org has multiple primary identifier rows.
        sys_rank = {
            "federal_agencies": 0,
            "courtlistener_court": 1,
            "house_committee": 2,
            "ipeds_unitid": 3,
            "sec": 4,
            "fdic_cert": 5,
            "ror": 6,
            "ipeds_system": 7,
            "wikidata_org": 8,
            "lei": 9,
            "ein": 10,
            "sam": 11,
            "fec_committee": 12,
        }

        targets_by_oid: dict[str, OrgTarget] = {}
        fed_by_slug: dict[str, OrgTarget] = {}
        court_by_id: dict[str, OrgTarget] = {}

        for oid_raw, sys_raw, sid_raw, cname_raw, okind_raw in org_rows:
            oid = str(oid_raw or "").strip()
            sys_name = str(sys_raw or "").strip()
            sid = str(sid_raw or "").strip()
            cname = str(cname_raw or "").strip()
            okind = str(okind_raw or "").strip()
            if not SPICYENTITIES_ORG_ID_RE.fullmatch(oid):
                continue
            if sys_name not in ALLOWED_ORG_ANCHOR_SYSTEMS or not cname:
                continue
            tgt = OrgTarget(oid, sys_name, sid, cname, okind)
            prev = targets_by_oid.get(oid)
            if prev is None or sys_rank.get(sys_name, 99) < sys_rank.get(prev.anchor_system, 99):
                targets_by_oid[oid] = tgt
            if sys_name == "federal_agencies" and sid:
                fed_by_slug[sid] = tgt
            elif sys_name == "courtlistener_court" and sid:
                court_by_id[sid] = tgt

        # 1. Build federal agency standard + inverted name alias map
        fed_alias_candidates: dict[str, set[str]] = defaultdict(set)
        for slug, tgt in fed_by_slug.items():
            for raw_name in (tgt.canonical_name, slug.replace("-", " ")):
                k = normalize_org_label(raw_name)
                if len(k) < 4:
                    continue
                fed_alias_candidates[k].add(slug)
                for suf, pref in (
                    (" department", "department of "),
                    (" office", "office of "),
                    (" bureau", "bureau of "),
                ):
                    if k.endswith(suf) and len(k) > len(suf) + 2:
                        stem = k[: -len(suf)].strip()
                        for variant in (
                            f"{pref}{stem}",
                            f"u s {pref}{stem}",
                            f"united states {pref}{stem}",
                        ):
                            fed_alias_candidates[normalize_org_label(variant)].add(slug)
                for variant in (f"u s {k}", f"united states {k}"):
                    fed_alias_candidates[normalize_org_label(variant)].add(slug)

        fed_alias_map: dict[str, OrgTarget] = {
            k: fed_by_slug[next(iter(slugs))]
            for k, slugs in fed_alias_candidates.items()
            if len(slugs) == 1 and k not in GENERIC_ORG_BLOCKLIST and k not in _BARE_STATE_NORMS
        }

        for raw_alias, target_ref in FEDERAL_AGENCY_ALIASES.items():
            nk = normalize_org_label(raw_alias)
            if not nk:
                continue
            if target_ref.startswith("courtlistener_court:"):
                cid = target_ref.split(":", 1)[1]
                if cid in court_by_id:
                    fed_alias_map[nk] = court_by_id[cid]
            elif target_ref in fed_by_slug:
                fed_alias_map[nk] = fed_by_slug[target_ref]

        # 2. Index active publishable org names + non-short labels into precision tiers
        gov_oids: dict[str, set[str]] = defaultdict(set)
        auth_oids: dict[str, set[str]] = defaultdict(set)
        non_fec_oids: dict[str, set[str]] = defaultdict(set)

        def _index_name(
            oid: str,
            raw_name: str,
            *,
            is_canonical: bool = True,
            label_kind: str = "canonical",
        ) -> None:
            tgt = targets_by_oid[oid]
            k = normalize_org_label(raw_name)
            if not k or k in GENERIC_ORG_BLOCKLIST or k in _BARE_STATE_NORMS:
                return
            if label_kind == "short" and tgt.anchor_system not in AUTHORITATIVE_GOV_SYSTEMS:
                # Never allow short acronym labels to index commercial/SAM/non-gov entities.
                return
            if len(k) < 4:
                return
            # Precision guard 1: NEVER index SAM DBA/non-canonical labels (blocks franchisee/subsidiary/sub-unit DBAs).
            if tgt.anchor_system == "sam" and (not is_canonical or label_kind != "canonical"):
                return
            # Precision guard 2: For IPEDS, exclude hospital internships & trade-school think-tank homonyms,
            # and require academic keywords on non-canonical aliases (blocks bare city/county aliases).
            if tgt.anchor_system == "ipeds_unitid":
                if _IPEDS_SUBPROGRAM_RE.search(tgt.canonical_name):
                    return
                if k in _IPEDS_THINKTANK_COLLISION_NORMS:
                    return
                if not is_canonical or label_kind != "canonical":
                    if len(k.split()) < 2 or not _IPEDS_ACADEMIC_LABEL_RE.search(raw_name):
                        return
            # Precision guard 2b: Exclude bare "State of <US State>" from ipeds_system.
            if tgt.anchor_system == "ipeds_system" and _STATE_GOV_NAME_RE.match(raw_name.strip()):
                return
            # Precision guard 3: Require >= 2 tokens on non-canonical ROR aliases.
            if tgt.anchor_system == "ror" and (not is_canonical or label_kind != "canonical"):
                if len(k.split()) < 2:
                    return
            if tgt.anchor_system in AUTHORITATIVE_GOV_SYSTEMS:
                gov_oids[k].add(oid)
            if tgt.anchor_system in AUTHORITATIVE_NON_SAM_SYSTEMS:
                auth_oids[k].add(oid)
            if tgt.anchor_system != "fec_committee":
                non_fec_oids[k].add(oid)

        for oid, tgt in targets_by_oid.items():
            _index_name(oid, tgt.canonical_name, is_canonical=True, label_kind="canonical")
        for oid_raw, lbl_raw, lkind_raw in label_rows:
            oid = str(oid_raw or "").strip()
            if oid not in targets_by_oid:
                continue
            skind = str(lkind_raw or "").strip().lower()
            _index_name(oid, str(lbl_raw or ""), is_canonical=(skind == "canonical"), label_kind=skind)

        gov_unique_norm = {
            k: targets_by_oid[next(iter(oids))]
            for k, oids in gov_oids.items()
            if len(oids) == 1
        }
        # Breaks multi-SAM-UEI collisions when a unique authoritative non-SAM org exists with zero gov ambiguity.
        auth_unique_norm = {
            k: targets_by_oid[next(iter(oids))]
            for k, oids in auth_oids.items()
            if len(oids) == 1 and len(gov_oids.get(k, ())) == 0
        }
        pub_unique_non_fec_norm = {
            k: targets_by_oid[next(iter(oids))]
            for k, oids in non_fec_oids.items()
            if len(oids) == 1
        }

        return cls(
            fed_by_slug=fed_by_slug,
            court_by_id=court_by_id,
            fed_alias_map=fed_alias_map,
            gov_unique_norm=gov_unique_norm,
            auth_unique_norm=auth_unique_norm,
            pub_unique_non_fec_norm=pub_unique_non_fec_norm,
            source_path=str(spicyentities_cat),
        )

    def _resolve_single_string(self, raw_text: str) -> OrgMatch | None:
        raw = html.unescape(raw_text).strip(" ,;:")
        if not raw or ";" in raw:
            return None

        k = normalize_org_label(raw)
        if not k or k in GENERIC_ORG_BLOCKLIST or k in _BARE_STATE_NORMS:
            return None

        is_state_full = _is_state_or_local_entity(raw)
        is_state_ignoring_dc = _is_state_or_local_ignoring_dc(raw)

        # Build federal candidate keys (full normalized, U.S./US/United States variants, safe parenthetical acronyms)
        fed_candidates: list[str] = [k]
        if k.startswith("u s "):
            fed_candidates.extend(["united states " + k[4:], k[4:]])
        elif k.startswith("us "):
            fed_candidates.extend(["u s " + k[3:], "united states " + k[3:], k[3:]])
        elif k.startswith("united states "):
            fed_candidates.extend(["u s " + k[14:], k[14:]])

        for m in re.finditer(r"\(([A-Za-z][A-Za-z.\-/\s]{1,14})\)", raw):
            ac = normalize_org_label(m.group(1))
            if ac in SAFE_FEDERAL_ACRONYMS:
                fed_candidates.append(ac)

        # Tier 1: Federal agencies & federal courts on exact normalized string (strictly guarded against state entities
        # and corporate-suffixed commercial firms like "CMS Corporation" / "VHA Inc.")
        has_non_gov_corp_suffix = bool(
            _CORPORATE_SUFFIX_RE.search(raw) and not _STATUTORY_GOV_CORP_RE.search(raw)
        )
        if not is_state_full and not has_non_gov_corp_suffix:
            for ck in fed_candidates:
                if ck in self.fed_alias_map and (len(ck.split()) >= 2 or ck in SAFE_FEDERAL_ACRONYMS):
                    tgt = self.fed_alias_map[ck]
                    return OrgMatch(tgt.org_id, "federal_agency_exact", tgt.anchor_system, tgt.canonical_name)

        # Tier 2: Unique gov org (federal agencies, congressional committees, federal courts) on exact string
        for ck in fed_candidates:
            if len(ck.split()) < 2 and len(ck) < 8:
                continue
            if ck in self.gov_unique_norm:
                tgt = self.gov_unique_norm[ck]
                if is_state_full and tgt.anchor_system == "federal_agencies":
                    continue
                if tgt.anchor_system == "house_committee" and not _HOUSE_COMMITTEE_CONTEXT_RE.search(raw):
                    continue
                return OrgMatch(tgt.org_id, "gov_unique_exact", tgt.anchor_system, tgt.canonical_name)

        # Prepare exact + trailing-location-stripped candidates
        loc_head = strip_trailing_location(raw)
        candidates: list[tuple[str, str, bool]] = [(k, "exact", is_state_full)]
        if loc_head:
            hk = normalize_org_label(loc_head)
            if hk and hk != k and hk not in GENERIC_ORG_BLOCKLIST and hk not in _BARE_STATE_NORMS:
                # For federal-agency resolution after location strip, keep state guard unless only Washington, D.C. was stripped!
                candidates.append((hk, "loc_stripped", is_state_ignoring_dc))

        for ck, mode, block_federal in candidates:
            toks = ck.split()
            raw_for_mode = loc_head if mode == "loc_stripped" and loc_head else raw
            if len(toks) < 2 and len(ck) < 8:
                continue
            mode_has_non_gov_corp_suffix = bool(
                _CORPORATE_SUFFIX_RE.search(raw_for_mode) and not _STATUTORY_GOV_CORP_RE.search(raw_for_mode)
            )

            # Tier 1b / 2b: Federal agency / gov unique on trailing-location-stripped head
            if mode == "loc_stripped":
                loc_fed_keys = [ck]
                if ck.startswith("u s "):
                    loc_fed_keys.extend(["united states " + ck[4:], ck[4:]])
                elif ck.startswith("us "):
                    loc_fed_keys.extend(["u s " + ck[3:], "united states " + ck[3:], ck[3:]])
                elif ck.startswith("united states "):
                    loc_fed_keys.extend(["u s " + ck[14:], ck[14:]])

                if not block_federal and not mode_has_non_gov_corp_suffix:
                    for fk in loc_fed_keys:
                        if fk in self.fed_alias_map and (len(fk.split()) >= 2 or fk in SAFE_FEDERAL_ACRONYMS):
                            tgt = self.fed_alias_map[fk]
                            return OrgMatch(
                                tgt.org_id,
                                "federal_agency_loc_stripped",
                                tgt.anchor_system,
                                tgt.canonical_name,
                            )
                for fk in loc_fed_keys:
                    if len(fk.split()) < 2 and len(fk) < 8:
                        continue
                    if fk in self.gov_unique_norm:
                        tgt = self.gov_unique_norm[fk]
                        if (block_federal or mode_has_non_gov_corp_suffix) and tgt.anchor_system == "federal_agencies":
                            continue
                        if tgt.anchor_system == "house_committee" and not _HOUSE_COMMITTEE_CONTEXT_RE.search(raw):
                            continue
                        return OrgMatch(
                            tgt.org_id,
                            "gov_unique_loc_stripped",
                            tgt.anchor_system,
                            tgt.canonical_name,
                        )
                # Never strip `, City, ST` off a generic municipal/county department name onto a non-federal org
                if _GENERIC_LOCAL_DEPT_PREFIX_RE.match(raw_for_mode):
                    continue

            # Tier 3: Unique authoritative non-SAM org (`sec`, `ipeds_unitid`, `fdic_cert`, `ror`, `ipeds_system`)
            # Breaks multi-SAM-UEI collisions safely.
            if ck in self.auth_unique_norm:
                tgt = self.auth_unique_norm[ck]
                return OrgMatch(
                    tgt.org_id,
                    f"authoritative_unique_{mode}",
                    tgt.anchor_system,
                    tgt.canonical_name,
                )

            # Tier 4: Unique active publishable non-FEC org (typically unique `sam` / `wikidata_org` / `ein` / `lei`)
            if ck in self.pub_unique_non_fec_norm:
                tgt = self.pub_unique_non_fec_norm[ck]
                if tgt.anchor_system == "federal_agencies" and (block_federal or mode_has_non_gov_corp_suffix):
                    continue
                if tgt.anchor_system == "house_committee" and not _HOUSE_COMMITTEE_CONTEXT_RE.search(raw):
                    continue
                if toks[0] in {"state", "commonwealth"} and len(toks) <= 3 and tgt.anchor_system == "sam":
                    continue
                if tgt.anchor_system == "sam" and len(toks) < 2 and not _CORPORATE_SUFFIX_RE.search(raw_for_mode):
                    continue
                if tgt.anchor_system == "sam" and "*" in tgt.canonical_name and "*" not in raw_for_mode:
                    continue
                return OrgMatch(
                    tgt.org_id,
                    f"publishable_unique_{mode}",
                    tgt.anchor_system,
                    tgt.canonical_name,
                )

        return None

    def resolve_organization(
        self,
        organization: str | None,
        normalized_organization: str | None = None,
    ) -> OrgMatch | None:
        """Resolve a career claim's organization/normalized_organization onto a unique org_id."""
        # Prefer raw `organization` first so parenthetical acronyms like `(FEMA)` and `, City, ST`
        # remain intact; fall back to `normalized_organization` when distinct or when raw is absent.
        tried: set[str] = set()
        for raw in (organization, normalized_organization):
            if not isinstance(raw, str):
                continue
            cleaned = raw.strip()
            if not cleaned or cleaned in tried:
                continue
            tried.add(cleaned)
            match = self._resolve_single_string(cleaned)
            if match is not None:
                return match
        return None

    def resolve_recipient(self, recipient_entity: str | None) -> OrgMatch | None:
        """Resolve a Rule XI grant disclosure's `recipient_entity` onto a unique org_id."""
        if not isinstance(recipient_entity, str) or not recipient_entity.strip():
            return None
        return self._resolve_single_string(recipient_entity)
