---
id: wi-bymr
status: open
deps: []
links: []
created: 2026-12-21T14:28:26Z
type: task
priority: 2
assignee: mikewolfd
tags: [witness-identity, archive-release]
---
# Review 8 held unsafe.csv witness links in appearance-overrides registry

Protects witness profiles from disputed identity merges by keeping 8 unsafe.csv links quarantined until each is checked against original hearing documents.

## Held Entries (model/registries/appearance-overrides.json, status: held_pending_identity_review)
- 381f94d48c6b66a3
- dddd62258658d749
- 4551eac432f86f47
- 5d0839f1a358d9a7
- 787d274561b52463
- 6516949ffc1421bc
- 83d653e82f4fadc4
- 817d4f8315328fef

## Acceptance Criteria
- Visually inspect each held record against retained original publisher evidence (recording path, checksum, locator, and findings).
- Promote verified entries to status=active or document explicit exclusion, leaving uncorroborated rows excluded.
- Re-run tests covering model/registries/appearance-overrides.json and verify zero lost witness or person keys.

