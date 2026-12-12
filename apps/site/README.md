# Congressional Tech website

The public Astro site contains the project catalog, proposals, Congress Explorer
and Committee YouTube coverage. React components provide the interactive views.
[GitHub Pages deployment](../../.github/workflows/deploy-pages.yml) publishes the
static build.

## Local setup

Use the exact Node version in [`.node-version`](../../.node-version) and the npm
version declared by `packageManager` in [this app's `package.json`](package.json).
Select those versions with your runtime manager before installing dependencies.
The [CI setup action](../../.github/actions/setup-node-project/action.yml) reads
the same declarations.

From the repository root:

```bash
cd apps/site
node --version
npm --version
node --print "require('./package.json').packageManager"
npm ci --workspaces=false --engine-strict --no-audit --no-fund
npm run dev
```

Open <http://localhost:4321/congressional-tech/>. The `/congressional-tech/` base
path is set in [`astro.config.mjs`](astro.config.mjs); keep it when checking local
routes and asset URLs. Use the URL printed by Astro if port 4321 is occupied.

The site has its own [`package-lock.json`](package-lock.json). The install command
uses that lock and excludes the repository's other npm workspaces. Rerun it after
switching branches or updating dependencies. Serving and building the site do
not require the archive engine; Explorer interactions read the public archive
over the network.

## Build and preview

Run these commands from `apps/site`:

```bash
npm run build
npm run preview
```

The build writes `dist/`. Preview serves that build at the URL Astro prints, with
the same `/congressional-tech/` base path. Stop the server with Ctrl+C.

## Checks before a PR

From `apps/site`, run the JavaScript tests and Astro/TypeScript diagnostics:

```bash
npm run test:explorer
npx --no-install astro check
npm run build
```

These are separate checks in [website CI](../../.github/workflows/validate-explorer.yml).
A successful build alone does not establish that the tests or diagnostics passed.

The generated Explorer types also depend on the Python model. From the repository
root, prepare this checkout's locked Python environment, then check the types:

```bash
uv sync --frozen
cd apps/site
npm run check:explorer-types
```

After an intentional model change, run `npm run generate:explorer-types` from
`apps/site` and inspect the generated diff. The
[generator](scripts/generate-explorer-types.mjs) reads `committee_meeting.Catalog`;
do not hand-edit `catalog.generated.d.ts`.

### Archive browser and native checks

`npm run contract:archive` needs explicit current and next release fixtures; it
is not a standalone smoke test. The
[built-site contract runner](../../.github/scripts/verify-archive-contract.py)
supplies the committed hand releases and also runs saved-file, heap and witness
browser checks. It needs a built site, the locked Python environment, and Chromium
installed through the site's pinned Playwright CLI:

```bash
# From the repository root, after the frozen site install.
node apps/site/node_modules/playwright/cli.js install --only-shell chromium
```

Follow the [local runtime and memory rules](../../AGENTS.md#test-execution--local-runtime)
and [Python/native validation guide](../../docs/development.md) for broader
archive/model work. Keep reusable fixtures and reports under the main checkout's
`.cache/archive-release/`. The JavaScript checks above do not qualify those lanes.

## Where to edit

| Change | Location |
| --- | --- |
| Routes and page entry points | [`src/pages/`](src/pages/) |
| Shared page structure and styles | [`src/layouts/`](src/layouts/), [`src/styles/`](src/styles/) |
| Project and proposal content | [`src/content/`](src/content/) |
| Explorer UI and data reader | [`src/components/explorer/archive/`](src/components/explorer/archive/), [`src/components/explorer/reader/`](src/components/explorer/reader/) |
| Static assets | [`public/`](public/) |

See the [repository overview](../../README.md) for the other apps and packages.
