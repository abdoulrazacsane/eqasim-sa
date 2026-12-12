# Contributing to eqasim-sa

[Français](CONTRIBUTING-fr.md)

Thank you for improving `eqasim-sa`. Before starting a substantial change,
describe the problem and the proposed behavior in an issue or discussion so the
scope and scientific implications can be agreed upon.

By submitting a contribution, you agree that it may be distributed under the
project's [GNU General Public License version 2.0 only](LICENSE).

## Development setup

The project requires Python 3.13 or later and is tested with 3.13 and 3.14.
Clone the repository and install its locked development environment from the
repository root:

```
git clone https://github.com/abdoulrazacsane/eqasim-sa.git
cd eqasim-sa
uv sync --locked --extra test
uv run --locked --extra test pytest
```

This development environment is separate from a user installation, where
eqasim-sa is a dependency of the eqasim folder
(`uv add --dev "eqasim-sa @ git+https://github.com/abdoulrazacsane/eqasim-sa@v0.6.0"`,
see the [README](README.md#install)).

To try your working copy on a real model, add it to the eqasim folder as an
editable development dependency, from that folder:
`uv add --dev --editable <path to eqasim-sa>`, then
`uv run eqasim-sa --version`. Like any installation of eqasim-sa, this changes
the `pyproject.toml` and the `uv.lock` of the eqasim folder.

Keep generated files, virtual environments, credentials, local datasets, and
campaign outputs out of commits. Do not add real eqasim data or configuration
containing private paths or secrets.

## Making a change

- Keep changes focused and add regression tests for behavior changes.
- Preserve deterministic plans, immutable run archives and published analysis
  generations, and fail-closed validation at trust boundaries.
- Treat changes to plan identities, schemas, stochastic designs, estimands, or
  claim authorization as compatibility changes. Document them in both `docs/`
  and `docs-fr/` and add an entry to `CHANGELOG.md`.
- Keep the English and French user documentation aligned when behavior or
  terminology changes.

The [development guide](docs/development-guide.md) describes the architecture,
test strategy, package boundary, and project invariants in more detail.

## Validation

Run the checks that apply to your change: at least the tests and the lint
check below (unused imports and variables, redefinitions). The test suite runs
in a few minutes. The GitHub Actions CI workflow
`.github/workflows/tests.yml` runs it on Ubuntu,
macOS, and Windows with Python 3.13 and 3.14, and no Windows or macOS result
is claimed until CI has run.

```
uv run --locked --extra test pytest
uvx ruff@0.17.7 check src tests protocols --select F401,F841,F811 --no-cache
```

Before proposing a release, run the complete baseline:

```
uv lock --check
uv run --locked --extra test pytest
uvx ruff@0.17.7 check src tests protocols --select F401,F841,F811 --no-cache
git diff --check
uv build
uv run --locked python .github/scripts/verify_release_wheel.py dist/eqasim_sa-0.6.0-py3-none-any.whl
```

Inspect the newly built archives. Existing files in `build/` or `dist/` are not
evidence for the current source tree.

Releases are published on GitHub only. Pushing a tag `vX.Y.Z` (matching the
`version` in `pyproject.toml`) starts `.github/workflows/release.yml`, which
checks the lockfile, runs the tests, builds the wheel and the sdist, runs the
wheel check above, and creates the GitHub release with both archives attached.

## Proposing the change

Explain the user-visible behavior, compatibility impact, scientific assumptions,
and validation performed. Include a small reproducible example when the change
affects the CLI or a campaign configuration. Never include credentials, private
data, or machine-specific paths in an issue, patch, test fixture, or log.
