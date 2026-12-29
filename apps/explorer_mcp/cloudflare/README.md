# Congress Explorer on Cloudflare

**MCP URL:** `https://congress-explorer-mcp.mdeeb.workers.dev/mcp`

**Authentication:** None.

[Deployment and verification record](../../../docs/measurements/congress-mcp-cloudflare-20261105.md).
[Version 0.6.1 release verification](../../../docs/measurements/congress-mcp-0.6.1-20261105.md).

The Worker serves eligible `POST /mcp` calls directly from the public R2 release.
It forwards other requests to the Python FastMCP and DuckDB server in Cloudflare
Containers. A browser MCP client needs only the URL. The hosted profile adds SereneDB’s read-only `search_docs`,
`read_section` and `docs_health` tools to the local research tools. The Worker
passes its configured `SPICYENGINE_ORIGIN` to the container. Each response must
identify the same immutable publication as Congress Explorer. During a release
mismatch, the archive search tools report the mismatch and the other research
tools continue serving their selected release. A local installation can opt in
with `CONGRESS_MCP_SEARCH_ORIGIN`. See [SereneDB’s native example](https://github.com/serenedb/serenedb/tree/28d42876076c4d9f047b88c50f76d9ef879cf3d1/apps/serene-docs-search/packages/mcp).

The endpoint is public and requires no authentication. It serves the public
archive only. A client sends tool arguments to Cloudflare; its AI provider also
receives tool results. Logs retain request and runtime diagnostics.

## Which calls can skip the container?

The Worker can answer single, stateless `tools/call` requests for the following tools.

- `get_overview` reads the release manifest and reports the configured search capabilities.
- `get_dataset_info` reads an individual published relationship, recipe or small JSON
  control such as `capture_scope`. It checks the file against the release checksum.
- `get_entity` can confirm a primary key when the caller selects only that field.
  For example, send `{"query":{"table":"members","id":"P000197","fields":["bioguide_id"]}}`.
  The exact index must return one matching key. A bounded Parquet footer read supplies
  the order of the omitted columns. This works for members, committees, bills,
  meetings, nominations, roll calls and organizations with supported key formats.
  For partial reads, the Worker compares the single-part ETag with the manifest's
  MD5. A multipart ETag covers the individual parts, so the container handles
  those lookups.

Initialization, tool listing, session requests, SQL, document and transcript reads,
full records, filters and missing objects go to the container. The SpicyEntities
tools need registry identities and relationships the archive graph does not contain.
The graph endpoints remain separate HTTP routes. For example, `POST /v1/resolve`
accepts `{"key":"bioguide:P000197"}` and `{"dataset":"members","key":"P000197"}`.

Check `X-Congress-Edge-Source` for `r2-range` or `container-fallback`,
`X-Congress-Release-Id` for the selected release, and `X-Congress-Subrequests` for
the R2 read count. MCP responses use `Cache-Control: no-store`.

Check the JSON-RPC `error` field even on HTTP 200. For dispatched MCP calls,
the Worker returns HTTP 200 for server errors (`-32000`). Invalid parameters
(`-32602`) return HTTP 200 on the 2025 protocols and HTTP 400 on `2026-07-28`.
The `/v1/*` routes keep their HTTP error statuses.

## Resources and behavior

- Two `basic` containers per release: 1 GiB memory and 1/4 vCPU each. Requests choose
  either replica; stateless HTTP does not require session affinity. The cap of four
  instances only covers the minutes after a release change, while the previous
  release's two replicas idle out.
- Containers stop after five idle minutes. Their disposable disks hold metadata,
  the release's SQLite text index, up to 128 MiB of extracted document text, and
  up to 512 MiB of DuckDB scratch space. Capacity must include the image and reserve.
- Each fresh container downloads and verifies the immutable release it is named
  after (see [Archive and software updates](#archive-and-software-updates)) and warms the DuckDB query worker and large Parquet tables
  (`member_votes`, `bill_actions`, `roll_call_votes`, `documents`, `meetings`)
  before opening its HTTP listener or reporting ready. Readiness allows up to
  90 seconds; cold connections are slower than warm connections. Clients should
  retry a temporary `503` using its `Retry-After` header.
- The gateway accepts at most 64 KiB per request. Cloudflare rate limiting allows
  approximately 60 requests per minute per client IP at each Cloudflare location.
  This is not a global quota; clients behind one proxy share an IP limit.
- The existing query process retains its 10-second query timeout, 512 MiB DuckDB
  memory limit, read-only file access, output limits, and bounded queue. Startup
  and `/ready` warm-up use a 60-second startup budget within the container's
  90-second port readiness allowance.
- Containers are usage-billed under the existing paid Cloudflare account.
  Instance count and idle shutdown bound resource use, not a monthly spend cap.
  See [Container pricing](https://developers.cloudflare.com/containers/platform/pricing/).

The root URL describes the service and the selected publication. `GET /ready`
opens and warms the selected worker, large Parquet tables, and text index, then
reports its software version and exact release ID. A starting or unusable
instance returns `503`. `smoke.py` checks readiness, actual MCP initialization
and data reads.

## Build and deploy

Use Node.js 22 and a running Docker daemon that can build `linux/amd64` images.
From this directory:

```sh
npm ci --workspaces=false
npm run types
npm run typecheck
npm test
npx wrangler whoami
npx wrangler deploy --dry-run --outdir dist
npm run deploy
```

`account_id` identifies the existing congressional-data Cloudflare account.
Wrangler uses an existing login or a scoped deployment credential; no credentials
are stored in this directory. On a fresh machine, run `npx wrangler login` first.
The Docker image builds from `apps/explorer_mcp`, uses its exact `uv.lock`, and
runs as an unprivileged user. Its base image is pinned by digest.

Wrangler prints the HTTPS Worker URL. Append `/mcp` when registering the server
in a remote MCP client. For ChatGPT, use its custom remote MCP/app configuration
with authentication set to **None**, subject to your account's available features
and workspace policy. This deployment does not register or publish an app in an
OpenAI directory.

Deployment may make the Worker live before the container image finishes rolling
out. Wait for `npx wrangler containers list --json` to show the application active,
then run this check from the repository root with the URL and the full release ID
the pointer names (`curl -fsS <ARCHIVE_POINTER> | jq -r .release_id`):

```sh
uv sync --locked --project apps/explorer_mcp
apps/explorer_mcp/.venv/bin/python apps/explorer_mcp/cloudflare/smoke.py \
  https://YOUR-WORKER.workers.dev/mcp --release-id FULL_RELEASE_ID --require-archive-search
```

The check verifies the research and archive tools, reopens a search result, exercises
available research paths, confirms the selected release, checks useful SQL errors,
rejects a write, and reads through two concurrent clients. Older fixtures retain
explicit unavailable results. For final release qualification, add
`--probe-plan plan.json --require-research`: the plan supplies retained `event_id`,
`document_reference` and `archive_query`; real cue, page and archive search citations must reopen.
Use that same plan for the installed CLI and desktop package checks.
The `Validate Congress MCP` workflow checks the gateway, generated types, image
build, and the Python tests; it does not automatically deploy.

## Local checks

`npm run dev` runs the Worker and container integration locally. Use its printed
URL with `smoke.py`. The container downloads the public pinned release, so this
integration check requires network access. The tests compare Worker responses with
real FastMCP HTTP and DuckDB results from the same local fixture. They use `uv`
and the MCP lockfile to create a temporary Python environment and remove it after
the comparison. To reuse an environment with those dependencies, set
`MCP_TEST_PYTHON` to its Python executable. When changing the hosted server
version, update the modern protocol server information in `src/edge_mcp.ts` too.

Before changing instance size or the 90-second startup allowance, measure the
actual candidate with `probe_startup.py` under the archive watchdog. It uses a
new durable data directory, runs the normal streamed-and-hashed `prepare`, waits
for `/ready`, and performs the HTTP smoke check. Its receipt distinguishes the
local source runtime from the actual hosted image; measure that image separately.
For example, from the repository root:

```sh
python3 scripts/archive_watchdog.py --rss-gb 2 --expect-gb 0.4 \
  --start-available-gb 6 --interval 0.2 --report DURABLE_WORK/startup-watchdog.json -- \
  apps/explorer_mcp/.venv/bin/python apps/explorer_mcp/cloudflare/probe_startup.py \
  --publication IMMUTABLE_MANIFEST --work DURABLE_WORK/fresh-start \
  --probe-plan plan.json --require-research
```

`probe_capacity.py` checks manifest asset bytes plus measured image bytes, the
body cache, query scratch and reserve against explicit disk, RSS and startup
limits. Supply byte values from the built image and its measured process tree;
a small fixture or an estimated index size does not qualify a hosted instance.

For the complete Python suite, run from the repository root through the checkout's
documented watchdog and test runner:

```sh
python3 scripts/archive_watchdog.py --rss-gb 2 --expect-gb 0.9 \
  --start-available-gb 6 --interval 0.2 -- \
  apps/explorer_mcp/.venv/bin/python scripts/dev.py test explorer-mcp -- -q
```

## Archive and software updates

The Worker follows the archive by itself (ct-pz32). `ARCHIVE_POINTER` in `wrangler.jsonc`
names the moving `viewer-publications/manifest.json` pointer; the Worker reads it at most once
a minute per isolate and turns its `release_id` into that release's immutable manifest URL.
Containers never see the pointer: each is named after one immutable manifest and started with
it, so replicas of a release agree and document references resolve to the same release. A
newly published release starts new containers within about a minute of the flip, with no
commit and no deploy; the old release's containers sleep after five idle minutes, and the
four-instance cap leaves room for both releases meanwhile. If the pointer cannot be read, an
isolate keeps serving the last release it resolved. `GET /` reports the selected manifest and
`GET /ready` the release a container serves; the archive publish workflow checks the latter
against the pointer after every run.

The data is not refreshed by a tool call. Software updates build from this checkout
and its pinned dependencies; they do not depend on the PyPI release. To reverse
a software update, restore the previous source and dependency pins, then redeploy and run
the same smoke check. The archive release is reversed at the pointer, not here. No archive data is mutated by deployment.

See [Cloudflare's deployment guide](https://developers.cloudflare.com/containers/guides/deploy/)
for image rollout details and `npx wrangler tail` for live diagnostics.
