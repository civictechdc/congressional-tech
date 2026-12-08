# Congressional Tech

**Open-source tools for a more transparent Congress.**

A [Civic Tech DC](https://civictechdc.org) initiative, in partnership with the American Governance Institute, building small, practical tools that make congressional data and operations easier to find, track, and understand — for congressional staff and the public alike. Every proposal here started as a real request from people working in and around Congress.

**[Live site](https://civictechdc.github.io/congressional-tech/)** ·
[Congress Explorer](https://civictechdc.github.io/congressional-tech/archive/) ·
[AI assistant setup](apps/explorer_mcp/README.md) ·
[Contributing](CONTRIBUTING.md)

## What's in here

This is a [Turborepo](https://turborepo.com) monorepo using npm workspaces, in two layers.

### `apps/` — things you run or deploy

| App | What it is |
| --- | --- |
| **`site`** | The public website (Astro). Project catalog, proposals, and interactive dashboards. Deployed to GitHub Pages. |
| **`explorer_mcp`** | Congress Explorer research tools for AI assistants, with a separate Python environment and [setup guide](apps/explorer_mcp/README.md). |
| **`committee_youtube`** | CLI tools that scan congressional committee YouTube channels and flag videos missing the official Event ID that links them back to Congress.gov. |
| **`inflation_gsheets`** | Pulls inflation data (BLS CPI + FRED alternative measures) into CSVs that feed a Google Sheets inflation calculator. |

### `packages/` — shared Python libraries the apps build on

| Package | What it provides |
| --- | --- |
| **`congress_shared`** | Auth, config, and reference data shared across the tools. |
| **`congress_api`** | Production meeting mirror, GovInfo and committee-site capture, inventories and transcripts. Start with `congress-meetings`; TinyDB explore commands remain optional. |
| **`youtube_api`** | Fetch and analyze committee YouTube data. CLIs: `youtube-fetch`, `youtube-analyze`. |
| **`committee_meeting`** | Committee meeting metadata helpers. |
| **`corpus_recovery`** | Checks recovered committee documents and adds them to the raw archive. Commands are in [`scripts/corpus_recovery`](scripts/corpus_recovery/README.md). |
| **`viewer_publication`** | Publishes the public filename viewer without rewriting archive objects. Commands are in [`scripts/publication`](scripts/publication/README.md). |
| **`congress_docmeta`** | FRBR / ELI-DL-grounded metadata extraction (`DocMeta V7`), 3-family SOTA corpus factory, fast-ocr PDF rescue overlay, and `docmeta_v7` release contract ([package README](packages/congress_docmeta/README.md), [release contract](docs/plans/docmeta-v7-release-contract.md)). |
| **`news_lake`** | Political news lake: record contract, Iceberg storage boundary, and offline adapter/identity/analysis cores from the [design packet](packages/news_lake/docs/packet.md) (proposed; see `docs/adr/news-lake-contract.md`). |

## The project catalog

The work is grouped into five themes. The site renders proposals and working tools from Markdown in **[`apps/site/src/content/`](apps/site/src/content)**.

| # | Theme |
| --- | --- |
| I | Enhancing Congressional Data Accessibility & Usability |
| II | Workflow Efficiency Tools for Congressional Operations |
| III | Leveraging AI for Content Enhancement & Analysis |
| IV | Predictive & Analytical Tools for Legislative Insight |
| V | Basic Utility Tools |

Working tools include Congress Explorer, the Committee YouTube coverage dashboard
(I.2), and the Google Sheets inflation calculator (V.1).

## Sub-projects

Two sister tools built by [AgoraDMV](https://github.com/AgoraDMV), forked into this org and kept in sync with upstream daily:

- **[DeltaTrack](https://github.com/civictechdc/DeltaTrack)** — structurally diffs U.S. bill versions from GPO govinfo (added / removed / modified / moved sections), with an account-level old→new money table for appropriations. Local and zero-dependency, built for Hill staffers.
- **[BillTrax](https://github.com/civictechdc/BillTrax)** — a public legislative-intelligence platform: ingests Congress.gov data, structures bill text, tracks funding changes across versions, and adds AI summaries and topic tags.

## Getting started

Choose the setup for the part you want to change. Website content and repository
documentation do not need archive credentials or a native DocSpec runtime.

| Work | Requirements | Instructions |
| --- | --- | --- |
| Website and content | Node from [`.node-version`](.node-version), npm from [`apps/site/package.json`](apps/site/package.json) | Website quick start below |
| Python tools | Python from [`.python-version`](.python-version) and [`uv`](https://docs.astral.sh/uv/) | Python quick start below |
| Lake/model tests | The Python environment, pinned Poppler and a local DocSpec runtime | [Development guide](docs/development.md) and [repository constraints](AGENTS.md) |
| Congress Explorer MCP | Its own dependencies and client setup | [MCP guide](apps/explorer_mcp/README.md) |

### The website

```bash
# From the repository root, using the declared Node and npm versions:
npm --prefix apps/site ci --workspaces=false --engine-strict
npm --prefix apps/site run dev
# Open http://localhost:4321/congressional-tech/
npm --prefix apps/site run build
```

Content lives under `apps/site/src/content/` (themes, proposals, projects). Add or
edit a Markdown file there and preview the result locally.

### The Python tools

One locked environment installs the workspace Python packages:

```bash
uv sync --frozen
source .venv/bin/activate
congress-meetings --help
youtube-fetch --help
youtube-analyze --help
```

Other commands in [`scripts/`](scripts/README.md) publish the filename viewer, add recovered documents to the archive, query the National Archives Congressional Web Harvest, and measure local rebuilds. Those jobs are separate from the CLIs below.

Install the Poppler release pinned in `test-suites.toml` (Homebrew held with
`brew pin poppler` on macOS, `.github/scripts/install-poppler.sh` on Ubuntu). See the
[development guide](docs/development.md) for the local DocSpec configuration,
baseline preparation, test lanes and frozen research boundaries. `uv sync` alone
does not prepare the native test environment. The CLIs are then on your PATH:

```bash
youtube-fetch --help
youtube-analyze --help
congress-meetings --help
congress-committees --help
meeting-inventory --help
```

The weekly production sequence and saved-data formats are documented in
[congress-api](packages/congress_api/README.md) and its
[compatibility reference](docs/congress-api-contracts.md). Help does not require
credentials. The unused Congress exploration tools were
[retired after preserving their useful acquisition behavior](docs/legacy-congress-removal.md).

Inflation data:

```bash
# BLS CPI index grid -> src/data/historical-cpi.csv
python apps/inflation_gsheets/src/fetch-cpi-convert-csv.py

# BLS + FRED alternative measures (+ optional Adobe/PriceStats) as YoY% -> src/data/inflation-sources.csv
python apps/inflation_gsheets/src/fetch-inflation-sources.py --aggregate
```

### Dev container

VS Code container configuration is in [`.devcontainer/`](.devcontainer/README.md).
The pinned native prerequisites in the development guide still apply; container
bootstrap is not a substitute for a successful `doctor` check.

### Before submitting a change

Follow [CONTRIBUTING.md](CONTRIBUTING.md) for local checks, test expectations,
issue reports and pull requests. Documentation and configuration checks run in
their own lightweight CI job; application changes still use the existing suites.

## Automation

| Workflow | Cadence | What it does |
| --- | --- | --- |
| [Repository checks](.github/workflows/repository-checks.yml) | PRs and pushes to `main` | Checks changed documentation, JSON/YAML and GitHub configuration without archive credentials. |
| [Merge gate](.github/workflows/merge-gate.yml) | every PR | Required merge check; waits for the PR's other workflow runs. |
| [Explorer validation](.github/workflows/validate-explorer.yml) | relevant PRs, pushes to `main`, manual | Runs the archive, site and Python regression checks. |
| [MCP validation](.github/workflows/validate-congress-mcp.yml) | relevant PRs and pushes, manual | Validates the separately packaged Congress Explorer MCP. |
| [Capture archive sources](.github/workflows/capture-archive.yml) | daily when enabled, manual | Retains source evidence within configured budgets. |
| [Archive publication and maintenance](.github/workflows/archive-jobs.yml) | after capture, weekly maintenance, manual | Publishes verified releases, backfills and prunes retained releases. |
| [Deploy website](.github/workflows/deploy-pages.yml) | relevant pushes to `main`, after collection, manual | Builds the Astro site and deploys it to GitHub Pages. |
| [Update CPI](.github/workflows/bls-cpi-update.yml) | monthly, manual | Refreshes the CPI baseline and multi-source inflation table. |
| [Update committee data](.github/workflows/update-data.yml) | weekly, manual | Refreshes YouTube, GovInfo and committee-source data. |

Inspect an existing capture or rebuild run without changing it:

```bash
.venv/bin/python scripts/publication/pipeline_status.py --run RUN_ID
```

The [pipeline status guide](docs/pipeline-status.md) explains identity checks,
expired heartbeats, saved evidence and the separate publication-verification step.

## Contributing

Newcomers are welcome. Start with the [contribution guide](CONTRIBUTING.md),
browse [good first issues](https://github.com/civictechdc/congressional-tech/contribute),
or pick a proposal from the [catalog](https://civictechdc.github.io/congressional-tech/proposals/).

## License

Licensed under [Apache 2.0](LICENSE). Individual packages may carry additional
license files; check the package you are using.
