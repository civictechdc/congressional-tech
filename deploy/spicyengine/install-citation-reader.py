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
    from spicy_docs_citations import law_key_from_package_id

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
    ]))
    _, citations = read_batch(
        "12 U.S.C. 5511(c)(3); H.R. 02438, 117th Cong.; Public Law 111–148; 12 CFR 1070.41(b); "
        "37 Stat. 736, chapter 141; 81 Fed. Reg. 78701."
    )
    if tuple((c.kind, c.target_key) for c in citations) != (
        ("usc_section", "12-5511(c)(3)"),
        ("bill_number", "117-hr-2438"),
        ("public_law", "111-public-148"),
        ("cfr_section", "12-1070.41(b)"),
        ("statutes_at_large", "37-736"),
        ("federal_register_cite", "81-78701"),
    ):
        raise RuntimeError("Installed citation reader did not reproduce the pinned legislative rules")
    if law_key_from_package_id("PLAW-111publ148") != "111-public-148":
        raise RuntimeError("Installed citation reader did not reproduce the publisher's native law identity")


if __name__ == "__main__":
    install(Path(sys.argv[1]).resolve())
