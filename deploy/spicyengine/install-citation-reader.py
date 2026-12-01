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
    with zipfile.ZipFile(archive) as package:
        module_hash = sha256(package.read("spicy_docs_citations/__init__.py")).hexdigest()

    subprocess.run([
        sys.executable, "-I", "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
        "--no-index", "--no-deps", "--no-cache-dir", "--force-reinstall", str(archive),
    ], check=True)

    from viewer_publication.cited_authorities import reader as installed_reader

    version, read = installed_reader()
    hit, = read("Executive Order 13747")
    if (version != f"{reader['version']}@sha256:{module_hash}" or hit.number != "13747"
            or hit.matched_text != "Executive Order 13747" or not hit.target_resolved):
        raise RuntimeError("Installed citation reader did not reproduce the pinned rule")


if __name__ == "__main__":
    install(Path(sys.argv[1]).resolve())
