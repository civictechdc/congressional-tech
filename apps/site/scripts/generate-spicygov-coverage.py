"""Build the positive SpicyGov profile index from two retained publications.

Run with the repository .venv, --archive pointing to a CT archive release and
--inputs to a retained SpicyGov publication.v2.json, explorer-metadata.v1.json
and the Parquets named in KEYS. Use --check for a read-only release gate.
No network or mutable "latest" data participates in the build.
"""

import argparse
import base64
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import struct

import duckdb

OUTPUT = Path(__file__).resolve().parents[1] / "src/data"
KEYS = {
    "committees": ["system_code"],
    "committee_meetings": ["congress", "chamber", "event_id"],
    "roll_call_votes": ["vote_id"],
    "agency_stats": ["agency_code"],
    "fec_candidate_history": ["candidate_id", "cycle"],
    "cbo_cost_estimates": ["bill_id", "publication_id"],
    "nominations": ["congress", "citation", "update_date", "source_revision_sha256"],
}


def checked(path, size, sha):
    with path.open("rb") as stream:
        if (
            path.stat().st_size != size
            or hashlib.file_digest(stream, "sha256").hexdigest() != sha
        ):
            raise ValueError(f"Publication digest mismatch for {path}")
    return str(path)


def inputs(db, archive, inputs):
    manifest = json.loads((archive / "manifest.json").read_bytes())
    files = {row["name"]: row for row in manifest["files"]}
    for name in ("committees", "meetings", "roll_call_votes", "bills", "nominations"):
        row = files[name + ".parquet"]
        path = checked(archive / row["name"], row["size"], row["sha256"])
        db.read_parquet(path).create_view("ct_" + name)

    publication = json.loads((inputs / "publication.v2.json").read_bytes())
    metadata = json.loads((inputs / "explorer-metadata.v1.json").read_bytes())
    pinned = {}
    for name, columns in KEYS.items():
        filename = name + ".parquet"
        (family,) = [
            k for k, v in publication["families"].items() if filename in v["tables"]
        ]
        source = publication["families"][family]
        identity = metadata["tables"][name]["recordIdentity"]
        if (
            source["artifactDigest"] != metadata["publication"]["families"][family]
            or identity["basis"] != "declared_main_key"
            or identity["columns"] != columns
        ):
            raise ValueError(
                f"Changed SpicyGov publication or key definition for {name}"
            )
        table = source["tables"][filename]
        sha = table["sha256"].removeprefix("sha256:")
        path = checked(inputs / filename, table["byteSize"], sha)
        db.read_parquet(path).create_view(name)
        if db.sql(
            f"select 1 from {name} group by {', '.join(columns)} having count(*) > 1 limit 1"
        ).fetchone():
            raise ValueError(f"Duplicate SpicyGov key in {name}")
        pinned[name] = {"prefix": source["prefix"], "sha256": sha}
    return pinned


def bitmaps(rows):
    # Store one bit per actual number, including holes inside a session.
    groups = defaultdict(list)
    for prefix, number in rows:
        if not re.fullmatch("[1-9][0-9]*", number):
            raise ValueError(f"Noncanonical key {prefix}-{number}")
        groups[prefix].append(int(number))
    result = {}
    for prefix, numbers in groups.items():
        start = min(numbers)
        if max(numbers) - start > 1_000_000:
            raise ValueError(f"Unexpectedly sparse group {prefix}")
        bits = bytearray((max(numbers) - start) // 8 + 1)
        for n in numbers:
            offset = n - start
            bits[offset // 8] |= 1 << (offset % 8)
        result[prefix] = [start, bits.hex()]
    return result


def build(db, pinned):
    # Campaign pages group all published cycles. The complete membership index
    # is build-only, separate from the small browser-side coverage data.
    build_only = ("fec_candidate_history", "agency_stats")
    suffixes = defaultdict(list)
    for (candidate,) in db.sql(
        "select distinct candidate_id from fec_candidate_history order by candidate_id"
    ).fetchall():
        if not candidate or not re.fullmatch("[A-Z][A-Z0-9]{8}", candidate):
            raise ValueError(f"Invalid FEC candidate key {candidate!r}")
        suffixes[candidate[:4]].append(candidate[4:])
    if not suffixes:
        raise ValueError("Empty FEC candidate history")
    agencies = [
        r[0]
        for r in db.sql(
            "select agency_code from agency_stats order by agency_code"
        ).fetchall()
    ]
    if not agencies or not all(
        code and re.fullmatch("[A-Z0-9-]+", code) for code in agencies
    ):
        raise ValueError("Empty or invalid SpicyGov agency codes")
    identifiers = {
        "sources": {name: pinned[name] for name in build_only},
        "agencies": agencies,
        "candidateSuffixes": {
            prefix: " ".join(values) for prefix, values in suffixes.items()
        },
    }
    coverage = {
        "sources": {name: pin for name, pin in pinned.items() if name not in build_only}
    }
    coverage["committees"] = [
        r[0]
        for r in db.sql("""
        select system_code from committees join ct_committees using(system_code) order by 1
    """).fetchall()
    ]
    coverage["meetings"] = bitmaps(
        db.sql("""
        select g.congress || '-' || g.chamber, g.event_id
        from committee_meetings g join ct_meetings c
          on g.congress=c.congress::varchar and g.event_id=c.event_id::varchar
         and (g.chamber=c.chamber or
              (g.chamber='nochamber' and c.chamber is null and c.chamber_basis='source_chamber_unknown'))
    """).fetchall()
    )
    votes = db.sql(
        "select vote_id from roll_call_votes join ct_roll_call_votes using(vote_id)"
    ).fetchall()
    coverage["votes"] = bitmaps(vote.rsplit("-", 1) for (vote,) in votes)

    # A publication may cover different bills. Keep the complete pair in sorted
    # order within each Congress and bill type, a 16-bit bill number and 32-bit publication ID.
    groups = defaultdict(list)
    for bill, publication in db.sql("""
        with estimates as (select bill_id, unnest(cbo_estimates) estimate from ct_bills)
        select distinct g.bill_id, g.publication_id from cbo_cost_estimates g join estimates c
          on g.bill_id=c.bill_id and g.publication_id=c.estimate.publication_id
    """).fetchall():
        prefix, number = bill.rsplit("-", 1)
        if str(int(number)) != number or str(int(publication)) != publication:
            raise ValueError(f"Noncanonical CBO key {bill}, {publication}")
        groups[prefix].append((int(number), int(publication)))
    coverage["estimates"] = {
        prefix: base64.b64encode(
            b"".join(struct.pack(">HI", *pair) for pair in sorted(pairs))
        ).decode()
        for prefix, pairs in groups.items()
    }

    # A nomination ID alone can select multiple revisions. Never choose the
    # latest one implicitly. The timestamp must identify one published revision.
    nominations = {}
    for key, date, congress, citation, digest in db.sql("""
        select g.nomination_id, g.update_date, g.congress, g.citation, g.source_revision_sha256
        from nominations g join ct_nominations c on g.nomination_id=c.nomination_id
         and g.update_date=c.source_updated_at
        qualify count(*) over (partition by g.nomination_id, g.update_date)=1
    """).fetchall():
        if key != congress + "-pn-" + citation.removeprefix(
            "PN"
        ) or not citation.startswith("PN"):
            raise ValueError(f"Unrecognized nomination citation {citation}")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid nomination revision {key}")
        nominations[f"{key}|{date}"] = digest[7:]
    return {
        OUTPUT / "spicygov-coverage.json": coverage,
        OUTPUT / "spicygov-nomination-keys.json": nominations,
        Path(__file__).with_name("spicygov-identifiers.json"): identifiers,
    }


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--archive", required=True, type=Path)
    args.add_argument("--inputs", required=True, type=Path)
    args.add_argument("--check", action="store_true")
    options = args.parse_args()
    with duckdb.connect(config={"threads": 2, "memory_limit": "384MB"}) as db:
        pinned = inputs(db, options.archive, options.inputs)
        data = build(db, pinned)
    for path, index in data.items():
        text = json.dumps(index, sort_keys=True, indent=2) + "\n"
        if options.check:
            if not path.exists() or text != path.read_text():
                raise SystemExit(
                    f"Stale SpicyGov coverage in {path}. Regenerate without --check."
                )
        elif not path.exists() or text != path.read_text():
            path.write_text(text)
        print(path.name, len(text), "bytes")


if __name__ == "__main__":
    main()
