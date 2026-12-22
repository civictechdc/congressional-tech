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


## Notes

**2026-12-22T04:46:33Z**

Original-source XML audit completed for all 8 held unsafe.csv entries against SHA-256-verified retained GovInfo MODS XML bodies (every body verified intact in immutable storage). All 8 overrides are factually corroborated by their original mods:witness elements:

1. 4551eac432f86f47 (CHRG-106hhrg68040, mods:witness[10], sha256=649acd1cfff643efe580cd2ab11c434da109104da92206ba3b3ea297eeb2ebf9): 'Rough Diamond Consultancy, J.F. ``Jack'\'''\'' Jolis' — org-first format; prior v67 profile person:b13990cfad098396 misnamed as organization.
2. 5d0839f1a358d9a7 (CHRG-110hhrg43055, mods:witness[8], sha256=cf398e013f9f25d142074318f765d3d7680dd9514a4c8115451c0b4b07d57cbe) and 787d274561b52463 (CHRG-111hhrg49920, mods:witness[7], sha256=872f03049d96a1173792637c727e65836462d581a636ba44596a09f98a66eb17): both read 'National Association for Uniformed Services, Richard A. ``Rick'\'''\'' Jones, Legislative Director' — org-first format; prior org-named person 73f25af0cf02e6dd needs withhold_organization_redirect before merging into Richard A. Jones (12c28b2a7dfca267).
3. 83d653e82f4fadc4 (CHRG-106hhrg58945, mods:witness[11]) and 6516949ffc1421bc (CHRG-106hhrg58945, mods:witness[13], sha256=ab94a3f34b4428a2c5cc27feecfbb43c5177aba86edee761b1afa91d0487c597): 'Employee Stock Ownership Plans Association, Delores L. ``Dee'\'''\'' Thomas' and 'Ewing & Thomas, Inc., Delores L. ``Dee'\'''\'' Thomas' — org-first format; needs withhold_organization_redirect alongside existing revision-hold on 6516949ffc1421bc.
4. 817d4f8315328fef (CHRG-111shrg47057, mods:witness[8], sha256=f3ca6911b08cd51825c3f5bd68535de16a4f5a790f84f6501c46dee9106bc0f3): concatenated nomination heading plus Senator Akaka (Tammy Duckworth's real appearance is mods:witness[12]); prior v67 person:32d3b5dcc84ce3a2 linked to witness[8].
5. 381f94d48c6b66a3 (CHRG-112hhrg75614, mods:witness[8], sha256=6f8fff9116b1fe664f888319536d466fbe736250d11eea692cfdf4d212307676): joined two witnesses (Dr. Nate Galbreath, SAPRO/DoD + Thomas Murphy, VA); held for prior v67 hold_organization_edge.
6. dddd62258658d749 (CHRG-110hhrg40396, mods:witness[5], sha256=a8f56e4e0febd928d59372b43f599e8fb754b729cf2b3364e04c8ac5038253cf): joined three witnesses (John J. Young Jr., Bill Greenwalt, Capt. Cloyes R. 'Red' Hoover, U.S. Navy); fixes false federal_agencies:navy-department edge on John J. Young Jr., held for prior v67 hold_organization_edge.

Disposition: Keep all 8 at status=held_pending_identity_review until coordinated with the next SpicyEntities/ownership-audit refresh (v68) so v67 attribution gates stay green. Model-side pre-inheritance hold guard in model/sql/witness-people.sql is landed in the post-cutover hardening PR so superseded children never inherit withheld assignments.
