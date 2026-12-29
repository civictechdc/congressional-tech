#!/usr/bin/env python3
"""Build, dry-run, or publish CT `$0` R2-Range edge packs (edge graph + `ct_metadata` `FSHI0001`)."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PKG = _ROOT / 'packages/viewer_publication/src'
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))

from viewer_publication.archive_edge_fshi import main

if __name__ == '__main__':
    raise SystemExit(main())
