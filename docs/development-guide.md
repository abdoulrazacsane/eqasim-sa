# Development Guide

**English** | [Français](../docs-fr/development-guide.md)

## Architecture

The package follows a ports, core, and adapters separation:

```text
eqasim-sa/
├── pyproject.toml
├── uv.lock
├── src/eqasim_sa/
│   ├── cli.py
│   ├── ports/
│   │   ├── backend.py
│   │   └── simulator.py
│   ├── core/
│   │   ├── plan.py
│   │   ├── run.py
│   │   ├── ledger.py
│   │   ├── charter.py
│   │   ├── campaign_folder.py     # names and inventory of a campaign folder
│   │   ├── campaign_snapshot.py
│   │   ├── analysis_outputs.py    # output roles and file names
│   │   ├── analysis_publication.py
│   │   ├── analyze.py
│   │   ├── analyses.py    # analysis-script declarations
│   │   ├── indicators/
│   │   ├── methods/       # per-method plans and analyses
│   │   └── figures/       # plot catalogue and rendering
│   ├── adapters/
│   │   ├── application.py
│   │   ├── meta_config.py
│   │   ├── meta_config_defaults.py
│   │   ├── method_config/    # the settings of each method
│   │   ├── planned_campaign.py  # configuration, design, sealed plan, runs
│   │   ├── project_file.py   # eqasim-sa.yml and configuration names
│   │   ├── project_init.py
│   │   ├── checks.py
│   │   ├── estimate.py
│   │   ├── analysis_execution.py
│   │   ├── analysis_runner.py
│   │   ├── plot.py
│   │   ├── data_manifest.py
│   │   ├── worker.py
│   │   ├── backends/
│   │   ├── eqasim/       # adapter, code fingerprint, output files, worker workspace
│   │   └── fake/
│   ├── utils/            # filesystem, platform, Arrow reads, names
│   └── templates/
└── tests/
```

`ports/` defines the backend and simulator protocols. `core/` owns identities,
designs, the ledger, and analyses without knowing about the CLI. `adapters/`
loads YAML, fingerprints the eqasim code, invokes synpp, copies the declared
output files, runs analysis scripts with eqasim's interpreter, manages
local/SLURM execution, and wires the application together. `cli.py` is limited to parsing and JSON
envelopes.

Filesystem responsibilities are deliberately deep: `utils/filesystem.py`
owns stable capture and crash-conscious file commits;
`campaign_snapshot.py` owns coherent plan/run/archive cuts;
`analysis_publication.py` owns immutable analysis generations; and
`adapters/eqasim/workspace.py` owns disposable worker slots and contextual
caches. Callers do not reproduce temporary-name, descriptor, rollback, or
workspace-inventory logic.

The name of a sensitivity method is written only in its module of
`core/methods/`, in its module of `adapters/method_config/`, in the lists of
what is published for it (`core/analysis_outputs.py`,
`core/figures/catalogue.py`), in the stopping metrics of `core/charter.py` and
in the starters of `adapters/project_init.py`; a test checks it. The limits of its settings are in
`core/methods/` (`experiment_limits`, `option_limits`): the configuration only
puts the YAML path before their messages. Elsewhere, use the registry
`core/methods/registry.py` and the attributes of the method.

`adapters/planned_campaign.py` opens a campaign for `plan`, `run`, `check`,
`estimate`, `analyze`, `plot` and the SLURM worker: `PlannedCampaign.open(path,
Use...)` reads the configuration with the options of that use, then `design`,
`specs()`, `pending()` and `require_same_machine()` read the rest when a command
asks for it. An object reads the sealed plan once: open another one when the plan
may have changed. No module of `adapters/` imports `application.py`, a test checks
it. In a test, `tests/meta_config_factory.py` gives a real `MetaConfig` without
any file. `tests/fixtures/command-outputs.json` holds what each command showed
before this module existed; never regenerate it to make a test pass.

```mermaid
flowchart TD
    CLI[cli.py] --> APP[adapters/application.py]
    APP --> OPEN[adapters/planned_campaign.py]
    SLURM --> OPEN
    OPEN --> META[adapters/meta_config.py]
    OPEN --> CORE
    META --> MC[adapters/method_config]
    MC --> CORE
    APP --> CORE[core plan/run/analyze/ledger]
    APP --> LOCAL[local backend]
    APP --> SLURM[SLURM backend]
    CORE --> PORTS[ports]
    EQ[eqasim adapter] --> PORTS
    FAKE[fake adapter] --> PORTS
```

## Declared dependencies

| Item | Version/constraint |
| --- | --- |
| Python | `>=3.13` |
| pyarrow | `>=23.0.1` |
| PyYAML | `>=6.0.3,<7` |
| submitit | `>=1.5.4,<2` |
| numpy | `>=2.3.5,<3` |
| pandas | `>=2.3.3,<4` |
| matplotlib | `>=3.10.8,<4` |
| scipy | `>=1.17.1,<2` |
| SALib | `==1.5.2` |
| pytest, optional dependency in the `test` extra | `9.0.2` |
| setuptools, build-system requirement only | `>=80` |

The eight libraries between pyarrow and SALib are runtime dependencies. Seven
are compatible ranges, not exact pins, so that eqasim-sa installs in the
environment of the eqasim folder next to eqasim's own numpy and pandas; the
lower bounds are the versions of eqasim-sa's `uv.lock`. SALib stays pinned to
1.5.2: the Morris and Sobol numerical contract (`core/sensitivity.py`) refuses
any other SALib version, and a range would let uv install a newer one (1.6.0)
in the eqasim folder. In a user installation,
the `uv.lock` of the eqasim folder records the exact versions, and that
lockfile is sealed in every plan. Pandas and Matplotlib are declared directly
because SALib imports them at runtime. `pytest` is
installed only with the `test` extra; `setuptools>=80` is used to build the
package through `setuptools.build_meta` and is not declared as a runtime
dependency. The package does not install synpp or eqasim. Current scientific
Morris and Sobol designs and analyses use the declared SALib boundary.

## Install and test

Contributors work in a clone of the repository, with its own locked
environment (users install eqasim-sa in their eqasim folder instead, see the
[README](../README.md#install)):

```
git clone https://github.com/abdoulrazacsane/eqasim-sa.git
cd eqasim-sa
uv sync --locked --extra test
uv lock --check
uv run --locked --extra test pytest
```

Useful targeted tests:

```
uv run --locked --extra test pytest tests/test_init.py
uv run --locked --extra test pytest tests/test_project_file.py
uv run --locked --extra test pytest tests/test_plan.py tests/test_check.py
uv run --locked --extra test pytest tests/test_analyze.py tests/test_distribution.py
```

Check the installed commands (`--help` and `--version` need no project file;
the other public commands read `eqasim-sa.yml`, see the
[CLI reference](cli-reference.md#project-file-and-configuration-names)):

```
uv run --locked eqasim-sa --help
uv run --locked eqasim-sa init --help
uv run --locked eqasim-sa-fake-pipeline --help
```

To try your working copy on a real model, add it from the eqasim folder as an
editable development dependency,
`uv add --dev --editable <path to eqasim-sa>`, then run
`uv run eqasim-sa ...` from that folder. Like any installation of eqasim-sa,
this changes the `pyproject.toml` and the `uv.lock` of the eqasim folder.

Build distributions from the current source:

```
uv build
```

Inspect and test the newly produced artifacts; do not assume that pre-existing
`build/` or `dist/` directories reflect the current source.

## Internal commands

`eqasim-sa` has two internal subcommands, used by the tests and to execute one
isolated run by hand. They are not part of the user workflow: they do not
appear in `eqasim-sa --help` or in the [CLI reference](cli-reference.md), and
they do not read the project file `eqasim-sa.yml`.

### `fake-run`

```text
eqasim-sa fake-run --campaign-root PATH --campaign NAME --config JSON \
  --seed INT --expected-context-hash HASH --current-context-hash HASH \
  --workdir PATH
```

`--config` identifies a JSON file. The run is executed by the
`eqasim-sa-fake-pipeline` script, searched next to the Python interpreter, then
on `PATH`. Response: `runId`, `status`, `error`.

### `eqasim-run`

```text
eqasim-sa eqasim-run --campaign-root PATH --campaign NAME \
  --config-yaml PATH --eqasim-root PATH --invocation-json JSON \
  --scratch PATH --seed INT --expected-context-hash HASH \
  --current-context-hash HASH --outputs-json JSON
```

`--invocation-json` must be a JSON array of strings. `--outputs-json` is a JSON
object mapping each declared output name to exactly
`{"file": ..., "separator": ...}` (the `file` may use `{prefix}`), for example
`{"age": {"file": "analysis_population/{prefix}age.csv", "separator": ","}}`;
the run archives exactly these files. Response: `runId`, `status`, `error`.

## Observed testing strategy

- Unit tests for identities, plans, the ledger, indicators, and statistics.
- Adversarial validation tests for Parquet plan and marker schemas, CSV output reading, paths, symbolic links, and atomic writes.
- CLI integration tests with a synpp spy executable.
- A fake pipeline for end-to-end runs and analyses.
- Metadata tests and commands from a built installation.
- The SLURM backend tested with Submitit doubles and reload contracts.
- Project-file and configuration-name tests (`tests/test_project_file.py`); the
  CLI tests write an `eqasim-sa.yml` with the `cli_project` helper of
  `tests/conftest.py`.
- Interruption, resumption, idempotency, and concurrency tests.
  `tests/crash_scan.py` (not on Windows) kills a command before each of its
  filesystem changes, then reports whether `init` accepts the campaign and
  whether the command, run again, gives the result of a run nobody stopped. To
  add a command, write its functions and one entry of `COMMANDS` in that file,
  then give the command and its minimum number of interruption points to a test
  of `tests/test_crash_recovery.py`.

The SLURM tests do not demonstrate operation on a real cluster. The GitHub
Actions CI workflow `.github/workflows/tests.yml` runs the suite on Ubuntu, macOS, and Windows with Python
3.13 and 3.14, and no
Windows or macOS result is claimed until CI has run. The Windows jobs first
enable long paths (`LongPathsEnabled` in the registry and git
`core.longpaths`), as a real eqasim run on Windows requires. Platform test
markers: `posix_only`, `windows_only`, and `linux_only` (slurm backend) are skipped
automatically elsewhere.

Durability note: on macOS, `os.fsync` flushes to the drive but does not force
`F_FULLFSYNC`, so a power loss may still lose the most recent writes held in the
drive cache. eqasim-sa does not issue `F_FULLFSYNC`; atomic publication (complete
or absent) is unaffected.

## Important invariants

- eqasim-sa never calls Git. The eqasim code fingerprint
  (`adapters/eqasim/source_fingerprint.py`) and the bytes of the model YAML are
  sealed in the context and checked again before every run.
- synpp receives the `run:` list of the model YAML unchanged.
- Declared output files are archived byte for byte; only their name, `file`, and
  `separator` are sealed in the plan.
- The plan is reproducible and immutable under a given root.
- The run marker is published after the archives and is the sole proof of completion.
- Plans and run markers are no-clobber publications; an existing marker is never replaced.
- Durable writes are atomic, and symbolic links are broadly rejected.
- Durable campaign coordination is confined to `.eqasim-sa/`; disposable attempts
  and contextual caches are confined to scratch.
- Machine options (`execution.machine_options`) do not modify `runId`.
- Named structured factors remain a separate label-to-list mapping across the
  adapter/core boundary: plans expose labels, resolution and `runId` use lists,
  and schema v3 seals the canonical mapping.
- Scientific designs use version v3; application preflight validates it.
- An analysis must not mutate its sources: indicators read read-only copies, and
  if a captured source (plan, run marker, archive) changes during `analyze`, the
  analysis fails with `selected analysis source changed: <path>` and publishes nothing;
  nothing is restored.
- Every Parquet read goes through `utils/arrow.py` (`read_parquet`, without
  Arrow threads) and CSV reads pass `use_threads=False`: a threaded read can
  hang the process at exit. `tests/test_arrow_threads.py` enforces it.

## Add a sensitivity method

A new method implements the `Method` protocol of `core/methods/method.py`. It
touches these places, and the name of the method appears nowhere else in
`src/` (see Architecture):

- `core/methods/<name>.py`: an object with every member of `Method`, and the
  functions `experiment_limits` and `option_limits`, plus `design_limits` for
  the limits that depend on the factors; they raise `SettingError`. Planning
  (`core/plan.py`) calls `check_factors`, then, after the checks common to
  every method, `check_settings`, `cost` for the caps on positions and cells,
  `validate`, `seal` and `positions`. `estimate` calls `cost`, then
  `check_cost`. `analyze` calls `validate_options`, then `open` once the common
  code has checked the plan file, then `tables` on the opened plan. Long
  planning code may go into a `<name>_plan.py` next to it. Import scipy and
  SALib inside the functions that use them: the registry must not load them.
- `core/methods/design.py`: the design dataclass, with its `method` field; add
  it to the `Design` union of `core/plan.py`.
- `core/methods/registry.py`: one instance in `METHODS`, in the order users
  read the methods.
- `adapters/method_config/<name>.py`: the keys, the parsing and the checks of
  its settings in a configuration (the `MethodSettings` protocol), registered in
  `METHOD_CONFIGS` of `adapters/method_config/__init__.py`.
- `core/analysis_outputs.py`: the file name of each role it publishes.
- `core/figures/catalogue.py`: its figures, each with a renderer registered in
  `RENDERERS` of `core/figures/plot.py`.
- A scientific method: its stopping metric in `STOPPING_METRICS` of
  `core/charter.py`; a new metric also needs its evaluation in
  `_convergence_evidence_table` of `core/reporting.py`.
- A method that publishes level tables (`levelSummary`, `varianceShare`): the
  roles of its base rows in `_BASE_ROLES` of `core/methods/levels.py`.
- A method with a starter: its configuration in `templates/` and its entry in
  `INIT_CONFIGS` of `adapters/project_init.py`.
- Tests: a case in `CASES` of `tests/method_references.py`, whose folder,
  written by `python -m tests.method_references <new folder>`, is copied once
  into `tests/fixtures/method-references/`; the other references are never
  regenerated. Also its entries in the tables of `tests/method_helpers.py` and
  `tests/test_methods.py`, and a `tests/test_method_<name>.py` with the
  messages of its refusals.
- Documentation: its settings in both YAML references (`docs/` and
  `docs-fr/`), and an entry in `CHANGELOG.md`.

## Add an indicator kind

The indicator kinds are `tv_distance`, `share`, and `value`, all built in. A user who needs another quantity writes an
[analysis script](analysis-scripts.md) (`analyses`) that returns a table read
by these kinds, or computes it in an eqasim analysis stage, declares the CSV
file under `outputs`, and reads it with `value`.

A new built-in kind is a change to eqasim-sa itself. Implement it in
`core/indicators/` (computation, canonical definition, and `KIND_VERSIONS`),
parse it in `adapters/meta_config.py` (`INDICATOR_KINDS`), and document it in
both YAML references. Changing the bytes of an existing definition requires a
new `eqasim-sa:indicator-definition` domain version. Add tests for parsing,
errors, computation on CSV text columns, and source purity.

## Distribution caveats

Setuptools discovers packages under `src` and includes `templates/*.yml` and
`templates/*.md`. The installed scripts are `eqasim-sa` and
`eqasim-sa-fake-pipeline`; the second one is kept because the internal
`fake-run` command and the distribution tests execute it as an installed
script. The declared Python support is intentionally narrow;
do not broaden it in the documentation without changing and testing the package
contract.
