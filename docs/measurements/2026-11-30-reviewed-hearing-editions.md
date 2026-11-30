# July 25, 2011 hearing editions

The House Veterans’ Affairs Subcommittee on Health heard five numbered bills and draft legislation on July 25, 2011. The GovInfo PDF and the recovered committee HTML identify the same hearing by date, subcommittee, agenda, and serial number 112–26. Both record the 4:10 p.m. opening in Cannon House Office Building, room 334. The Congressional Record independently confirms the subcommittee and agenda. [GovInfo package](https://www.govinfo.gov/app/details/CHRG-112hhrg68455) · [PDF cover and opening](https://www.govinfo.gov/content/pkg/CHRG-112hhrg68455/pdf/CHRG-112hhrg68455.pdf#page=1) · [Recovered HTML](https://civictechdc.github.io/congressional-tech/archive/?key=14946bc580b06c00) · [Congressional Record](https://www.govinfo.gov/content/pkg/CREC-2011-07-25/pdf/CREC-2011-07-25-pt1-PgD836-2.pdf)

The search export uses `hearing:CHRG-112hhrg68455` as the group ID. The published archive release `efd7973e200f05a15c5f9d732d343a3b2bab1ac88915d15b7053cba096d8943c` has no July 25 entry or matching transcript package in `meetings.parquet`. The printed hearing package identifies this historical event. The hearing pages already use the package ID to identify printed transcripts. [Hearing-page model](../../model/sql/entity-meetings.sql)

| Archive record | Edition | SHA-256 of the original bytes |
| --- | --- | --- |
| `d7137da7d1d792be` | GovInfo PDF | `d7137da7d1d792be2c27d04cd10f234ecaedadd1c61b3e902f6b340d8aa1aaea` |
| `14946bc580b06c00`, `0e998b2ff7be1827` | Committee HTML | `2e3ea7fb655973039a2f8963749052722c72ca688a25ca27ca33c6576bfea967` |

Both HTML keys trace to the same retained December 9, 2014 capture. Recovery receipts 5 and 6 in `receipts/documents/2026-10-16/corpus-recovery-6d304449841845d0be796a18ea21edff-000001.jsonl.gz` identify the same recovered committee URL and the same 386,893 bytes. The PDF served by GovInfo has the same digest as the publisher ZIP member selected by the archive. The two editions have distinct source links and editing or replacing either file changes its digest. [PDF](https://www.govinfo.gov/content/pkg/CHRG-112hhrg68455/pdf/CHRG-112hhrg68455.pdf) · [Retained HTML body](https://congressional-data.spicygov.ai/bodies/sha256/2e/2e3ea7fb655973039a2f8963749052722c72ca688a25ca27ca33c6576bfea967.gz)

## Search preparation

The `--hearing-editions` option prepares the `search-v4` dataset for a compatible SpicyEngine. The review matches the exact archive key, saved body digest, format, and published package ID where present. The PDF row links to the verified GovInfo PDF. The HTML row links to the archive record for that edition. As long as both HTML keys have separate archive rows, they share an edition ID and keep their individual record IDs. When the reviewed archive merge maps both links to one row, the prepared row lists its other key in `record_aliases`.

The archive-key match leaves other records independently searchable. In the bounded replay, `912385d77f54eb8a` is a different Veterans’ Affairs legislative hearing from May 3, 2011. The additional HTML record `b51df112a52b5493` has the same title and falls outside this three-key review. Both rows retain their selected text and have an empty group ID. [May 3 hearing package](https://www.govinfo.gov/app/details/CHRG-112hhrg67184)

## Historical citations

The historical SpicyEngine version is `d1eff98b67784318cd37a19d32c08492eec56112c012a675c323cffa194be621`. In its record readback, the two HTML keys have identical saved bytes, selected text and page offsets. The producer emits this version for the reviewed PDF and canonical HTML when the current text and ordered UTF-8 byte offsets match their historical digests. A changed text digest, changed body, missing page map or changed offsets suppress the historical version.

| Edition | Selected text SHA-256 | Page offset SHA-256 |
| --- | --- | --- |
| GovInfo PDF | `986427ec45e16aad5de233a3215739dedf9e5bd8b437f56faf373a92e146bef3` | `74b737e946acc91dfcc849ffbf62cd0956e8598aaaacc43b63234e1b5a7f6d75` |
| Committee HTML | `64f9b24dd6dbaf76279dd6b35708fa1cc42b61e96a6f6217a64e75bbdf7473cf` | `5feceb66ffc86f38d952786c6d696c79c2dbc239dd4e91b46729d73a27fb57e9` |

The page offset digest hashes the comma-separated decimal offsets in page order. The PDF map contains 92 offsets. Buerkle’s question about reconciling the two reporting systems appears on physical page 32, labeled 28 on the printed transcript. The committee HTML has one offset at zero. [GovInfo PDF page 32](https://www.govinfo.gov/content/pkg/CHRG-112hhrg68455/pdf/CHRG-112hhrg68455.pdf#page=32)
