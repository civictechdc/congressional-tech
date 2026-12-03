"""Install the pinned reader without consulting a package index."""

from hashlib import file_digest, sha256
from importlib.metadata import version as package_version
from pathlib import Path
import subprocess
import sys
import tomllib
import zipfile


def install(checkout):
    lock = tomllib.loads((checkout / "uv.lock").read_text())
    reader, = (p for p in lock["package"] if p["name"] == "spicy-docs-citations")
    wheel, = reader["wheels"]
    archive = checkout / reader["source"]["path"]
    if archive.parent != checkout / "vendor" or archive.name != wheel["filename"]:
        raise ValueError("Citation reader wheel is not the locked vendored file")
    with archive.open("rb") as source:
        actual = file_digest(source, "sha256").hexdigest()
    if wheel["hash"] != f"sha256:{actual}":
        raise ValueError("Citation reader wheel does not match the locked SHA-256")
    subprocess.run([
        sys.executable, "-I", "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
        "--no-index", "--no-deps", "--no-cache-dir", "--force-reinstall", str(archive),
    ], check=True)

    from spicy_docs_citations import (
        canonical_federal_register_document_number,
        committee_report_key_from_govinfo_id,
        law_key_from_package_id,
        report_identity_from_source_url,
    )
    from spicy_docs_citations.engine_evidence import (
        BULK_CITATION_KINDS,
        ExtractionPolicy,
        extract_document_citation_evidence,
        policy_digest,
        project_passage_citations,
    )
    from viewer_publication.cited_authorities import kind_coverage, reader_version_for

    installed_version = package_version("spicy-docs-citations")
    if installed_version != reader["version"]:
        raise RuntimeError(f"Installed citation reader version {installed_version!r} differs from {reader['version']!r}")

    module_path = extract_document_citation_evidence.__module__.replace(".", "/")
    with zipfile.ZipFile(archive) as package:
        source_path = f"{module_path}.py"
        if source_path not in package.namelist():
            source_path = f"{module_path}/__init__.py"
        wheel_hash = sha256(package.read(source_path)).hexdigest()
    installed_source = Path(sys.modules[extract_document_citation_evidence.__module__].__file__).read_bytes()
    if sha256(installed_source).hexdigest() != wheel_hash:
        raise RuntimeError("Installed engine_evidence module bytes differ from the vendored wheel")

    digest = policy_digest(kinds=BULK_CITATION_KINDS, policy=ExtractionPolicy(rigor="balanced"))
    if reader_version_for(kinds=BULK_CITATION_KINDS) != f"{reader['version']}@{digest}":
        raise RuntimeError("Installed citation reader version digest disagrees with engine_evidence.policy_digest")
    if len(kind_coverage()) != len(BULK_CITATION_KINDS):
        raise RuntimeError("Kind coverage does not match BULK_CITATION_KINDS")

    sample = (
        "Executive Order 13747; Executive Order 14,110; 12 U.S.C. 5511(c)(3); H.R. 02438, 117th Cong.; Public Law 111–148; "
        "12 CFR 1070.41(b); 37 Stat. 736, chapter 141; 81 Fed. Reg. 78701; GAO-15-527; "
        "https://fas.org/sgp/crs/row/R43895.pdf; RIN 0945–AA10; RAMSEYER-R43895.xml; C:R43895.xml\n13GAO-04-394G.\n"
        "https://sgp.fas.org/crs/weapons/\nRL31675.pdf (accessed February 15, 2023).\n"
        "Relating to consideration of HOUSE REPORT\n117–152.\n"
        "FAR Case 2009-005. http://edocket.access.gpo.gov/2010/pdf/2010-\n8118.pdf. "
        "DODIG-2022-081. 33 U.S. 2283. 410 U.S. 113. "
        "Section 101 of the William M. (Mac) Thornberry National Defense Authorization Act for Fiscal Year 2021."
    )
    evidence = extract_document_citation_evidence({"body": sample}, kinds=BULK_CITATION_KINDS, rigor="balanced")
    expected_refs = {
        "executive_order:13747",
        "executive_order:14110",
        "usc_section:12-5511",
        "usc_section:12-5511(c)(3)",
        "bill_number:117-hr-2438",
        "public_law:111-public-148",
        "cfr_section:12-1070.41",
        "cfr_section:12-1070.41(b)",
        "statutes_at_large:37-736",
        "federal_register_cite:81-78701",
        "gao_product_id:GAO-15-527",
        "gao_product_id:GAO-04-394G",
        "crs_report_id:R43895",
        "crs_report_id:RL31675",
        "rin:0945-AA10",
        "committee_report:117-hrpt-152",
        "federal_register_document:2010-8118",
        "us_reports_cite:410-113",
        "act_relative:william m. (mac) thornberry national defense authorization act for fiscal year 2021:101",
    }
    if not expected_refs <= set(evidence.cited_references):
        raise RuntimeError(f"Installed citation reader missed expected references: {sorted(expected_refs - set(evidence.cited_references))}")
    for refused in ("federal_register_document:2009-005", "docket_number:DODIG-2022-081", "us_reports_cite:33-2283"):
        if refused in evidence.cited_references:
            raise RuntimeError(f"Installed citation reader emitted a refused citation: {refused}")

    projected = project_passage_citations(evidence, [("body", 0, 46), ("body", 47, 69)])
    if projected != [
        ["executive_order:13747", "executive_order:14110"],
        ["usc_section:12-5511", "usc_section:12-5511(c)(3)"],
    ]:
        raise RuntimeError(f"Installed passage projection returned unexpected selectors: {projected!r}")

    if law_key_from_package_id("PLAW-111publ148") != "111-public-148":
        raise RuntimeError("Installed citation reader did not reproduce the publisher's native law identity")
    gao = report_identity_from_source_url("https://files.gao.gov/assets/gao-15-527.pdf")
    crs = report_identity_from_source_url(
        "https://www.congress.gov/crs_external_products/R/PDF/R43895/R43895.6.pdf"
    )
    if (gao is None or (gao.kind, gao.target_key, gao.rendition) != ("gao_product_id", "GAO-15-527", "pdf")
            or crs is None or (crs.kind, crs.target_key, crs.rendition, crs.rendition_version)
            != ("crs_report_id", "R43895", "pdf", 6)):
        raise RuntimeError("Installed citation reader did not identify the selected publisher PDF editions")
    if canonical_federal_register_document_number("2010-8118") != "2010-8118":
        raise RuntimeError("Installed citation reader did not preserve Federal Register document normalization")
    if committee_report_key_from_govinfo_id("CRPT-117hrpt153") != "117-hrpt-153":
        raise RuntimeError("Installed citation reader did not preserve committee report source identity")


if __name__ == "__main__":
    install(Path(sys.argv[1]).resolve())
