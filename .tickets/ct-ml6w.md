---
id: ct-ml6w
status: open
deps: []
links: [ct-wxn9]
created: 2026-12-05T18:00:15Z
type: task
priority: 3
assignee: mikewolfd
parent: cbwt-816w
tags: [archive-release, body-text]
---
# Qualify search text for retained spreadsheet and presentation originals

The retained originals review of archive 30c1526a9692 identified 25 spreadsheet and presentation bodies whose historical format or file labels pointed at Word. Source package bytes identify 12 PPTX, four PPT, three XLSX and six XLS originals. All 25 original digests verified. The Word reader recorded an explicit format refusal for each, and a second plan scheduled zero repeat Word attempts. Per-file keys are recorded in model/jobs/inputs/body-text-selection-v16/scope-outcomes.json.gz.

## Acceptance Criteria

Confirm the supported spreadsheet and presentation text and citation rules against retained original bytes. Record any unreadable or unsupported file explicitly. Verify a real visible slide or cell phrase resolves to the original document with stable links before proposing a scoped search selection.


## Notes

**2026-12-05T18:00:55Z**

The frozen byte sniffer in congress_api/retention/sniff.py records doc for legacy Office compound files, Rich Text Format and recognized file wrappers. It records docx for broadly recognized Office ZIP packages. These historical codes do not identify an Office family or MIME type by themselves. Word text checks the exact WordprocessingML main relationship and content type for DOCX, and checks the root WordDocument and table streams or the Rich Text Format signature for the older doc route. To align public archive MIME and format with those bytes in a later release, qualify a separately versioned sniff change against the affected exact originals and review saved-body, link-key and citation parity before switching the archive profile. That archive-label revision is separate from Word body-text selection.

**2026-12-05T18:34:40Z**

Frozen archive 30c1526a9692 also retains three Office alternates whose historical labels say Word: Beckerman's presentation ec89d48b7cf13c1326e8bc2eb2b47e1bf2d8a3bb7ab2a0a0e3e71da8204f80be is PPTX, and the lendingrates.xls and lendingrates_talfonly.xls alternates ee65981f787902b20f95dc58620715e3a676d18490a24b2ae89224f65435c847 and 345907b4b75c45779acf1136fcca9c3ef05d8683c6816c3e64f03e4a9521bc8e are XLS. Publisher URLs and package signatures agree. See ct-wxn9 and .cache/archive-release/reviews/cbwt-816w/alternates/inputs in the main checkout.

**2026-12-05T18:38:16Z**

Exact SHA-256 reconciliation against inputs/source-map.json confirms zero overlap between the 25 primary originals and these three alternates. The 28 distinct retained non-Word Office originals comprise 13 PPTX, four PPT, eight XLS, and three XLSX.
