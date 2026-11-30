"""Reviewed historical transcript editions for the search export."""

PACKAGE_ID = "CHRG-112hhrg68455"
RESULT_GROUP = f"hearing:{PACKAGE_ID}"
PDF_KEY = "d7137da7d1d792be"
PDF_BODY = "d7137da7d1d792be2c27d04cd10f234ecaedadd1c61b3e902f6b340d8aa1aaea"
PDF_URL = f"https://www.govinfo.gov/content/pkg/{PACKAGE_ID}/pdf/{PACKAGE_ID}.pdf"
HTML_KEYS = ("14946bc580b06c00", "0e998b2ff7be1827")
HTML_BODY = "2e3ea7fb655973039a2f8963749052722c72ca688a25ca27ca33c6576bfea967"
ARCHIVE_RECORD = "https://civictechdc.github.io/congressional-tech/archive/?key="
HISTORICAL_VERSION = "d1eff98b67784318cd37a19d32c08492eec56112c012a675c323cffa194be621"
# Digests cover the UTF-8 text and the ordered page offsets as comma-separated decimal bytes.
HISTORICAL_CITATIONS = {
    PDF_KEY: (
        "986427ec45e16aad5de233a3215739dedf9e5bd8b437f56faf373a92e146bef3",
        "74b737e946acc91dfcc849ffbf62cd0956e8598aaaacc43b63234e1b5a7f6d75",
    ),
    HTML_KEYS[0]: (
        "64f9b24dd6dbaf76279dd6b35708fa1cc42b61e96a6f6217a64e75bbdf7473cf",
        "5feceb66ffc86f38d952786c6d696c79c2dbc239dd4e91b46729d73a27fb57e9",
    ),
}

FIELDS = dict(result_group="result_group", edition_id="edition_id", edition_label="edition_label",
              record_aliases="record_aliases", citation_versions="citation_versions")


def load(db, links):
    # See docs/measurements/2026-11-30-reviewed-hearing-editions.md for the publisher evidence.
    db.execute("""CREATE TEMP TABLE reviewed_edition_keys (
        link_key BLOB, saved_body BLOB, format VARCHAR, package_id VARCHAR,
        result_group VARCHAR, edition_id VARCHAR, edition_label VARCHAR, source_url VARCHAR,
        historical_text_sha VARCHAR, historical_pages_sha VARCHAR
    )""")
    editions = [
        (PDF_KEY, PDF_BODY, "pdf", PACKAGE_ID, RESULT_GROUP,
         f"govinfo:{PACKAGE_ID}:pdf", "GovInfo PDF", PDF_URL),
        *[(key, HTML_BODY, "html", None, RESULT_GROUP,
           f"committee-html:{HTML_BODY}", "Committee HTML", ARCHIVE_RECORD + key)
          for key in HTML_KEYS],
    ]
    db.executemany("INSERT INTO reviewed_edition_keys VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        (bytes.fromhex(key), bytes.fromhex(body), *edition, *HISTORICAL_CITATIONS.get(key, (None, None)))
        for key, body, *edition in editions
    ])
    if links is None:
        db.execute("CREATE TEMP TABLE edition_aliases (list_row BIGINT, record_aliases VARCHAR[])")
        return
    db.execute("""CREATE TEMP TABLE edition_aliases AS
        SELECT l.list_row, list(lower(hex(l.link_key)) ORDER BY l.link_key) AS record_aliases
        FROM read_parquet(?) AS l
        JOIN reviewed_edition_keys AS e ON l.link_key = e.link_key AND e.format = 'html'
        GROUP BY l.list_row
    """, [links])
