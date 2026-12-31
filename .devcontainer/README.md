# Development container

The container uses the Ubuntu 24.04 development base, Python 3.12.13, Node 22.23.5,
npm 11.19.1, Git and the GitHub CLI. The Node and Python features match
`.node-version` and `.python-version`; npm matches the site's `packageManager`.

VS Code runs `.devcontainer/post-create.sh` to verify Node/npm, sync the frozen
Python workspace, install the Poppler release pinned in `test-suites.toml`, run
baseline preparation, inventory and the base `doctor` check, and install the
site's frozen dependencies. Setup stops on any failure.

The first Poppler build needs network access and a C++ toolchain; the image
includes its build dependencies and compilation uses two parallel jobs. Later
setup runs reuse the tools only when all three reported versions match the pin.
Poppler lives under `~/.local/poppler`, which is on the VS Code remote PATH.

Open the repository in VS Code and choose **Dev Containers: Reopen in Container**.
After setup, `.venv/bin` contains the installed console scripts. From the
repository root, activate that environment:

```bash
source .venv/bin/activate
congress-meetings --help
congress-committees --help
house-meeting-records --help
senate-meeting-records --help
meeting-inventory --help
youtube-fetch --help
youtube-analyze --help
```

Help needs no credentials. Actual Congress.gov/GovInfo collection uses
`DATA_GOV_API_KEY`; see the [package credential instructions](../packages/congress_api/README.md#credentials-and-environment).
The production mirror writes native gzip JSONL:

```bash
congress-meetings --output-path output/congress_meetings.jsonl.gz
```

It retains incomplete work for retry. Source readers and inventory use explicit
state/input paths; follow the [weekly source-reader sequence](../docs/youtube-coverage/meeting-state.md)
and [offline requirements](../docs/congress-api-contracts.md#offline-behavior).

For YouTube, the bundled channel table is the default; pass `--tinydb_dir` to
choose cache storage. Use each command's help for credentials and output paths.

If console scripts are missing, rerun the post-create installation. The meeting
mirror also supports `python -m congress_api.meetings --help`; House/Senate reader
and inventory modules are console entry points, not module CLIs.

## Website and navigation

```bash
npm --prefix apps/site run dev
# http://localhost:4321/congressional-tech/
```

`ct-root`, `ct-site`, `ct-youtube`, and `ct-inflation` navigate to the repository,
Astro site, committee YouTube app, and inflation app respectively.

Port 4321 is forwarded for Astro. Run `bash .devcontainer/post-create.sh` again
after updating dependencies; rebuild the container when feature versions change.

## Native validation

Base setup does not install a DocSpec engine or qualify a native test lane. Obtain
the approved Linux binary matching this checkout's
[`model/docspec-runtime-pin.json`](../model/docspec-runtime-pin.json), then create
a local-only runtime using the [development guide](../docs/development.md):

```bash
.venv/bin/python scripts/dev.py write-local-runtime \
  --binary /path/to/pinned-linux/docspec \
  --limits .github/docspec-local-limits.json \
  --out .cache/local-runtime/runtime.json
export DOCSPEC_JOB_CONFIG="$PWD/.cache/local-runtime/runtime.json"
.venv/bin/python scripts/dev.py doctor --lane production-offline
```

The helper checks the committed binary pin and adds approved bytes to the shared
runtime store; it never overwrites an existing store entry. Do not use remote or
credential-bearing pipeline configuration for local tests. A macOS host binary
cannot serve as the container's Linux runtime.

Run tests through `.venv/bin/python scripts/dev.py test <lane>`, with the
[memory watchdog and headroom rules](../AGENTS.md#test-execution--local-runtime)
for full lanes and other heavy work. A successful base `doctor` is not native-lane
qualification.

## CI and troubleshooting

GitHub Actions installs its own prerequisites rather than running collection in
this container. [update-data.yml](../.github/workflows/update-data.yml) collects
committee data, [archive-jobs.yml](../.github/workflows/archive-jobs.yml) publishes
and maintains retained archive releases, and
[deploy-pages.yml](../.github/workflows/deploy-pages.yml) deploys the website.

Container settings live in `devcontainer.json`, OS dependencies in `Dockerfile`,
installation steps in `post-create.sh`, and navigation aliases in `bashrc`.
Rebuild the container after changing its base or features. For missing commands,
check setup output and `.venv/bin` on `PATH`. For a Node/npm mismatch, update the
feature pins and rebuild. For a missing native runtime, complete the explicit
setup above. For empty reports, check retained inputs and acquisition receipts
before refetching.

See [development and validation](../docs/development.md) for the shared suite
inventory and the separate native and frozen research lanes.
