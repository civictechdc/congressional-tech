# Contributing to Congressional Tech

Contributions to documentation, data quality, tools and the website are welcome.
Start with an [existing issue](https://github.com/civictechdc/congressional-tech/issues)
or [project proposal](https://civictechdc.github.io/congressional-tech/proposals/).
For a substantial feature, discuss the intended outcome in an issue before building.

## Choose your setup

Work from the repository root and read [AGENTS.md](AGENTS.md) for the constraints
that apply to the files you plan to change.

| Change | Start here |
| --- | --- |
| README, contribution docs, or GitHub configuration | Lightweight checks below; no archive runtime or credentials needed |
| Website content or components | [Website quick start](README.md#the-website), then `npm --prefix apps/site run build` |
| Maintained Python packages | [Python development guide](docs/development.md) |
| Congress Explorer MCP | [MCP development instructions](apps/explorer_mcp/README.md) and its separate environment |
| Native archive/model work | [Runtime and memory constraints](AGENTS.md), then the relevant test lanes |

Use the exact Node and Python versions declared in `.node-version` and
`.python-version`. The site's `packageManager` in `apps/site/package.json` declares
its npm version. Install site dependencies with
`npm --prefix apps/site ci --workspaces=false --engine-strict`.

For the root Python workspace, run `uv sync --frozen` in each checkout or worktree.
Do not reuse another checkout's `.venv` or inject its packages through `PYTHONPATH`.

## Run lightweight checks

Install [uv](https://docs.astral.sh/uv/) and use the repository's declared Node
version. The pinned [pre-commit](https://pre-commit.com/) configuration checks
Markdown style and local links, JSON/YAML syntax, merge-conflict markers, and GitHub workflow,
action and issue-form schemas. It does not rewrite source files.

For specific files, including changes not committed yet:

```bash
uvx --from pre-commit==4.7.0 pre-commit run --files README.md CONTRIBUTING.md
```

For a committed branch, compare against its base:

```bash
git fetch origin main
uvx --from pre-commit==4.7.0 pre-commit run --from-ref origin/main --to-ref HEAD
```

If your fork is `origin`, substitute the remote that points to
`civictechdc/congressional-tech`. The first run downloads isolated hook
environments; subsequent runs reuse them. Local checks and the
[Repository checks workflow](.github/workflows/repository-checks.yml) use the same
configuration. Markdown style checks cover contributor-facing root and `.github`
documentation; historical research documents are outside that style check.

## Verify behavior changes

Run the checks appropriate to the behavior you changed and report their results.
Documentation-only edits need a wording/link review and the lightweight checks;
they do not need a full archive rebuild.

For Python work, follow the [development guide](docs/development.md) to prepare
the pinned Poppler tools, baseline commit and local DocSpec configuration before
running `doctor` or tests. Use this checkout's
`.venv/bin/python scripts/dev.py test <lane>`. A focused `--path`, `-k`, smoke or
shard run is partial coverage; report it as such.

Run full lanes, native engine work, cargo builds and large scans under the
[memory watchdog](AGENTS.md#test-execution--local-runtime). Preserve reusable
evidence under the main checkout's `.cache/archive-release/`. For parser changes,
follow the byte-hash/version procedure before changing a pin or claiming equivalent
output.

For a bug fix, demonstrate the failing case and check that existing valid cases
still work. For visible changes, inspect the same records before and after at the
same window size and include screenshots using test data. State any native,
browser, live-data or other checks you could not run.

## Open a pull request

1. Fork the repository if you do not have write access, and create a topic branch.
2. Keep the change focused. Leave unrelated generated files, caches, credentials
   and scratch notes out of the diff.
3. Explain the problem, resulting behavior and verification. Link the relevant
   issues, using `Closes #123` only when the change fully resolves the issue.
4. For a personal-fork PR, consider enabling maintainer edits so maintainers can
   help update the branch. See [GitHub's illustrated instructions](https://docs.github.com/en/pull-requests/how-tos/work-with-forks/allowing-changes-to-a-pull-request-branch-created-from-a-fork).
5. Check CI and review feedback. Push follow-up commits and preserve published
   history unless a maintainer asks for a different approach.

The required `merge-gate` check waits for the PR's workflow runs. The lightweight
repository checks complement the existing application validation; they do not
replace it. A first-time fork contribution may need a maintainer to approve the
workflow run. A held run or missing checks is not evidence that CI passed.

## Report an issue

Use the available issue templates. Describe the affected tool or page, the
observed and expected behavior, reproducible steps, and relevant public sources
or logs. For a task or proposal, describe the intended outcome and what would
make it complete. Remove API keys and credentials before attaching logs.
