"""Install the pinned reader without consulting a package index."""

import subprocess
import sys
import tomllib
import zipfile
from hashlib import file_digest, sha256
from pathlib import Path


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

    from viewer_publication.cited_authorities import batch_reader, coverage, reader as installed_reader
    from spicy_docs_citations import (
        canonical_federal_register_document_number,
        committee_report_key_from_govinfo_id,
        law_key_from_package_id,
        report_identity_from_source_url,
    )

    version, read = installed_reader()
    module_path = read.__module__.replace(".", "/")
    with zipfile.ZipFile(archive) as package:
        source_path = f"{module_path}.py"
        if source_path not in package.namelist():
            source_path = f"{module_path}/__init__.py"
        module_hash = sha256(package.read(source_path)).hexdigest()
    hit, = read("Executive Order 13747")
    if (version != f"{reader['version']}@sha256:{module_hash}" or hit.number != "13747"
            or hit.matched_text != "Executive Order 13747" or not hit.target_resolved):
        raise RuntimeError("Installed citation reader did not reproduce the pinned rule")

    _, read_batch = batch_reader(coverage([
        "usc_section:12-5511", "bill_number:117-hr-2438", "public_law:111-public-148", "cfr_section:12-1070.41",
        "statutes_at_large:37-736", "federal_register_cite:81-78701",
        "gao_product_id:GAO-15-527", "gao_product_id:GAO-04-394G", "crs_report_id:R43895",
        "crs_report_id:RL31675", "rin:0945-AA10",
        "federal_register_document:2010-8118",
        "committee_report:117-hrpt-152",
    ]))
    _, citations = read_batch(
        "12 U.S.C. 5511(c)(3); H.R. 02438, 117th Cong.; Public Law 111–148; 12 CFR 1070.41(b); "
        "37 Stat. 736, chapter 141; 81 Fed. Reg. 78701; GAO-15-527; "
        "https://fas.org/sgp/crs/row/R43895.pdf; RIN 0945–AA10; RAMSEYER-R43895.xml; C:R43895.xml\n13GAO-04-394G."
        "\nhttps://sgp.fas.org/crs/weapons/\nRL31675.pdf (accessed February 15, 2023)."
    )
    if tuple((c.kind, c.target_key) for c in citations) != (
        ("usc_section", "12-5511(c)(3)"),
        ("bill_number", "117-hr-2438"),
        ("public_law", "111-public-148"),
        ("cfr_section", "12-1070.41(b)"),
        ("statutes_at_large", "37-736"),
        ("federal_register_cite", "81-78701"),
        ("gao_product_id", "GAO-15-527"),
        ("crs_report_id", "R43895"),
        ("rin", "0945-AA10"),
        ("crs_report_id", None),
        ("crs_report_id", None),
        ("gao_product_id", "GAO-04-394G"),
        ("crs_report_id", "RL31675"),
    ):
        raise RuntimeError("Installed citation reader did not reproduce the pinned legislative rules")
    if law_key_from_package_id("PLAW-111publ148") != "111-public-148":
        raise RuntimeError("Installed citation reader did not reproduce the publisher's native law identity")
    if ([item.refusal for item in citations[-4:-2]] != ["local_file_path"] * 2
            or [item.matched_text for item in citations[-2:]] != ["GAO-04-394G", "RL31675"]):
        raise RuntimeError("Installed citation reader did not preserve filename refusals and report spans")
    gao = report_identity_from_source_url("https://files.gao.gov/assets/gao-15-527.pdf")
    crs = report_identity_from_source_url(
        "https://www.congress.gov/crs_external_products/R/PDF/R43895/R43895.6.pdf"
    )
    if (gao is None or (gao.kind, gao.target_key, gao.rendition) != ("gao_product_id", "GAO-15-527", "pdf")
            or crs is None or (crs.kind, crs.target_key, crs.rendition, crs.rendition_version)
            != ("crs_report_id", "R43895", "pdf", 6)):
        raise RuntimeError("Installed citation reader did not identify the selected publisher PDF editions")
    _, register_hits = read_batch(
        "FAR Case 2009-005. Federal Register 75:70 (2010, April 13) pp. 19168-19179. "
        "http://edocket.access.gpo.gov/2010/pdf/2010-\n8118.pdf."
    )
    if (len(register_hits) != 1 or canonical_federal_register_document_number("2010-8118") != "2010-8118"
            or (register_hits[0].target_key, register_hits[0].matched_text, register_hits[0].publication_date,
                register_hits[0].publication_date_rule)
            != ("2010-8118", "2010-\n8118", "2010-04-13", "printed_citation_date")):
        raise RuntimeError("Installed citation reader did not preserve the Federal Register document and printed day")
    _, report_hits = read_batch("Relating to consideration of HOUSE REPORT\n117–152.\n\nVote 9 to 4.")
    if (len(report_hits) != 1
            or (report_hits[0].target_key, report_hits[0].matched_text) != ("117-hrpt-152", "HOUSE REPORT\n117–152")
            or committee_report_key_from_govinfo_id("CRPT-117hrpt153") != "117-hrpt-153"):
        raise RuntimeError("Installed citation reader did not preserve the committee report mention and source identity")


if __name__ == "__main__":
    install(Path(sys.argv[1]).resolve())
