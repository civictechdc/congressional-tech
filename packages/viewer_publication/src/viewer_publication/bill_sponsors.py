"""Bind a dated video label to its named sponsor and newly introduced measure."""

from collections import defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

import pyarrow.parquet as pq
from house_naming.values import date_to_congress_constitutional
from spicy_docs_citations.bill_context import bill_spans
from spicy_docs_citations.catalog_members import checked_rows

from viewer_publication.member_mentions import load_index


class BillSponsors:
    def __init__(self, manifest_path):
        path = Path(manifest_path)
        manifest = json.loads(path.read_text())
        self.as_of = date.fromisoformat(manifest["roster_as_of"])
        roster = manifest["legislators"]
        self.members, files, matcher = load_index(
            [path.parent / entry["path"] for entry in roster], self.as_of
        )
        checksums = [entry["sha256"] for entry in roster]
        if not roster or [row["sha256"] for row in files] != checksums or matcher != manifest["matcher"]:
            raise ValueError("Legislator roster or matcher differs from its selected edition")
        bills = manifest["bills"]
        self.by_id = defaultdict(set)
        for row in checked_rows(path.parent / bills["path"], bills["sha256"],
                                ("bill_id", "sponsor_bioguide_id", "introduced_date"), pq.ParquetFile):
            if row["introduced_date"] and row["sponsor_bioguide_id"]:
                day = date.fromisoformat(str(row["introduced_date"]))
                self.by_id[row["bill_id"]].add((row["sponsor_bioguide_id"], day))
        self.digest = sha256(json.dumps(
            ["ct-video-sponsor-v1", bills["sha256"], checksums, matcher, self.as_of.isoformat()],
            sort_keys=True).encode()).hexdigest()

    def occurrences(self, source):
        day = source.document_date
        if (source.table != "videos" or source.path not in {"title", "source_description"}
                or not day or day > self.as_of or not source.title):
            return ()
        candidates = list(bill_spans(source.title))
        if len(candidates) != 1:
            return ()
        start, end, kind, number = candidates[0]
        prefix = source.title[:start]
        attrib = re.fullmatch(r"((?:Rep\.|Sen\.|Representative|Senator)\s+[^\n]{3,80}?)\s+on\s+", prefix, re.I)
        if not attrib or source.title[end:].strip() not in {"", "."}:
            return ()
        named = list(self.members.scan(attrib[1], as_of=day.isoformat()))
        if (len(named) != 1 or named[0].rule != "full_name" or not named[0].bioguide
                or named[0].start != 0 or named[0].end != len(attrib[1])):
            return ()
        identifier = f"{date_to_congress_constitutional(day)}-{kind}-{number}"
        sponsors = self.by_id.get(identifier, ())
        if len(sponsors) != 1:
            return ()
        sponsor, introduced = next(iter(sponsors))
        if sponsor != named[0].bioguide or not 0 <= (day - introduced).days <= 2:
            return ()
        if source.path == "source_description":
            # Keep the same speaker and a single unqualified measure in this
            # independent field. Historical comparisons are not speaker attribution.
            people = list(self.members.scan(source.text, as_of=day.isoformat(), require_congressional_title=True))
            if (not people or any(p.bioguide != sponsor for p in people)
                    or re.search(r"\b(?:congress|previous|last year|formerly|former)\b", source.text, re.I)):
                return ()
        spans = list(bill_spans(source.text))
        if len(spans) != 1 or spans[0][2:] != (kind, number):
            return ()
        start, end, _, _ = spans[0]
        return (dict(cited_reference=f"bill_number:{identifier}", source_field="body",
                     matched_text=source.text[start:end], span_start=start, span_end=end,
                     bill_identity_proof=True),)
