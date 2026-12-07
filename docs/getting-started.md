# Getting started

**English** | [Français](../docs-fr/getting-started.md)

## Prerequisites

- Windows 10 or later, macOS 13 or later, or Linux (supported; the GitHub Actions CI workflow `.github/workflows/tests.yml` runs the test suite on Ubuntu, macOS, and Windows with Python 3.13 and 3.14, and no Windows or macOS result is claimed until CI has run). The `local` backend behaves the same on all three; the `slurm` backend requires Linux (see [Troubleshooting](troubleshooting.md#slurm-backend-on-windows-or-macos)). No administrator rights are needed, except on Windows without long paths, where a real eqasim run needs an administrator to enable them once (see [Short scratch on Windows](#short-scratch-on-windows)).
- Campaigns, scratch, and data on a local NTFS, APFS, ext4, or xfs disk, or on the cluster's shared filesystem. FAT/exFAT volumes and SMB shares are not supported for campaigns (not detected: eqasim-sa does not refuse them, so check where your paths live).
- Python 3.13 or later (declared range `>=3.13`), the Python of the eqasim environment.
- `uv` available. Git is not required by eqasim-sa (installing it from its Git URL needs Git; see [Install in the eqasim folder](#install-in-the-eqasim-folder) for the alternative).
- An eqasim folder (a clone, a copy, or an unpacked archive) containing its configuration file (by default `config.yml`), a `pyproject.toml`, and a `uv.lock`.
- An existing data directory without symbolic links for `init`.
- The synpp environment required by eqasim. `synpp` is not a Python dependency of `eqasim-sa`.

## Install uv without administrator rights

Linux and macOS:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

`uv` installs into your user profile and downloads Python itself when
needed. The command examples in this guide are the same in PowerShell, cmd,
Bash, and zsh; run them from the eqasim folder.

## Install in the eqasim folder

eqasim-sa is installed like synpp: as a dependency of your eqasim folder, in
the eqasim environment, and run from that folder. In the eqasim folder (here
`eqasim-france/`):

```
uv add --dev "eqasim-sa @ git+https://github.com/abdoulrazacsane/eqasim-sa@v0.6.0"
uv run eqasim-sa --version
```

The second command prints the installed version, `eqasim-sa 0.6.0`. `uv add`
records eqasim-sa among the development dependencies of the `pyproject.toml`
of the eqasim folder and installs the environment of that folder; its
`uv.lock` now records the exact eqasim-sa version, next to eqasim's own
dependencies, and synpp runs in the same environment. The first command needs
Git. Without Git, add the wheel attached to the release on the
[GitHub release page](https://github.com/abdoulrazacsane/eqasim-sa/releases) by
its URL (the same on every machine):

```
uv add --dev "eqasim-sa @ https://github.com/abdoulrazacsane/eqasim-sa/releases/download/v0.6.0/eqasim_sa-0.6.0-py3-none-any.whl"
```

Adding or updating eqasim-sa changes the `pyproject.toml` and `uv.lock` of the
eqasim folder. Both are part of the eqasim code fingerprint, and the
eqasim-sa version is part of the context, sealed in every plan: install
eqasim-sa before planning. After an eqasim-sa update, a plan sealed before
refuses to resume; plan again under a new campaign. This is intended: the
lockfile referenced in a meta-configuration is part of the sealed scientific
context.

## Write the project file

eqasim-sa reads `eqasim-sa.yml` in the eqasim folder as synpp reads
`config.yml`; the folder that contains it is the model root. Let `init`
create it: from the eqasim folder, without a project file,

```
uv run eqasim-sa init
```

writes `eqasim-sa.yml` from a commented template, prints the status
`projectFileCreated` and stops: no study is created and no data is hashed.
Each key of the file has a comment that explains it. Check the paths (the
template uses `../my-study` and `../eqasim-data`), then run
`uv run eqasim-sa init` again, as in the next section. You can also write the
file yourself; the minimum is:

```yaml
study: ../mon-analyse-sa
data_path: ../eqasim-data
```

`study` (required) is the study folder that `init` creates; its name,
`mon-analyse-sa`, is the project name that prefixes the campaign names.
`data_path` (required) is the eqasim input data. Three keys are optional:
`model_config` (default `config.yml`), `scratch` (default `<study>/scratch`),
and `invocation` (default `[uv, run, --locked, python, -m, synpp]`). Relative
paths are read from the folder of the file; `/` and `\` both work on Windows.
The [CLI reference](cli-reference.md#project-file-and-configuration-names)
gives every rule. Without a project file, `init` creates it as above; the
other commands explain that they run from the eqasim folder or take
`--config`, that `uv run eqasim-sa init` creates the file from the commented
template, and show the minimal file above.

The folders `eqasim-france/`, `eqasim-data/`, and `mon-analyse-sa/` side by
side under one root are only an example. Each can be anywhere, as long as they
are not nested in one another (`init` refuses a study inside the eqasim folder
or the reverse, a scratch inside the eqasim folder, and a study inside its
scratch): write absolute paths in `eqasim-sa.yml` when they are not
neighbours. `init` writes `data_path` and `scratch` into the starters
absolute when you wrote them absolute, otherwise relative to their `configs/`
folder (absolute on Windows when the folder is on another drive);
if you later move the study without those folders, edit the paths under the
"Machine-specific values" comment of each starter and update `eqasim-sa.yml`
to match.

## Initialize a project

From the eqasim folder:

```
uv run eqasim-sa init
```

`model_config` names the eqasim configuration of your study, relative to the
eqasim folder or absolute; it defaults to `config.yml`, the official
Île-de-France file. Work on a copy made in the eqasim folder, so that the
official files stay untouched: `cp config.yml my_config.yml` in general, or,
for Nantes, `cp config_nantes.yml config_nantes_sa.yml` (eqasim ships
`config_nantes.yml` itself; do not overwrite it; in cmd, write `copy` instead
of `cp`). Then add `model_config: my_config.yml` (or
`model_config: config_nantes_sa.yml`) to `eqasim-sa.yml` before `init`; the
starters contain `config: my_config.yml` (or `config: config_nantes_sa.yml`).

`init` is strictly an atomic template generator. It renders four YAML files, a
README, and a `manifest.json` containing the size and SHA-256 of every data
file. It does not start any subprocess, check the synpp environment, plan
anything, or run any pipeline stage.

```text
mon-analyse-sa/
├── .gitattributes
├── README.md
├── manifest.json
├── configs/
│   ├── 00-calibration.yml
│   ├── 01-grid.yml
│   ├── 02-discrete-oat.yml
│   └── 03-sobol.yml
├── campaigns/
└── scratch/
```

`init` also writes a `.gitattributes` that forces LF line endings for `*.yml`,
`*.yaml`, `*.json`, and `*.lock`, so that a Windows checkout with CRLF conversion
does not change sealed inputs. It never overwrites an existing `.gitattributes`;
a missing one is recreated and reported under `restored`.

An identical rerun returns `status: unchanged` without rehashing the data.
`uv run eqasim-sa init --regenerate-data-manifest` atomically replaces the local manifest but does
not modify the YAML files, plans, or results; it returns `status: initialized`.
Both work after you have planned, run, and analyzed the starters: before
writing anything, `init` accepts the generated files, the starters' campaign
folders (`campaigns/mon-analyse-sa-calibration`, `-grid`, `-discrete_oat`,
`-sobol`) with what eqasim-sa wrote in them (including `figures/`),
`configs/analyses/` for your analysis scripts, and your own configurations
(`.yml` files of `configs/`) with their campaign folders, which it leaves
untouched. An edited starter (for example
with `analyses` added) or README is kept as it is and listed in `kept`; a
missing one is recreated and listed in `restored`. Only a change of a value
that `init` fills in (`model.root`, `model.config`, `model.data_manifest`,
`execution.scratch`, `execution.invocation`,
`execution.machine_options.data_path`, `campaign`, `campaign_root`) is refused,
naming it: `init inputs changed: model.root in configs/01-grid.yml`, for
example after a change of `eqasim-sa.yml`. These
values are compared as written (after defaults), so an absolute `model.root`
pointing to the same folder counts as a change. A symbolic link, a file of
your own in a starter's campaign folder, or an entry of `configs/` that no
`NAME` designates (a `.yaml` file, `notes.txt`, ...) is refused too. The
[CLI reference](cli-reference.md#rerunning-init-on-an-existing-project) gives
the exact rules. You never need to rerun `init` to continue working.

After a change of the data tree, refresh the manifest with
`--regenerate-data-manifest`: an identical rerun does not rehash the data, so
only this option detects a data change. If the data changed, a campaign planned before
the regeneration no longer
matches its plan: `run` refuses to resume it with `data manifest changed since
plan (dataManifestSha256)`. Keep the old state and use new campaign roots or a
new project.

## Commands of the generated README

The generated README lists the commands of the workflow in the same form as
this guide, `uv run eqasim-sa <command> <NAME>`, identical in PowerShell, cmd,
Bash, and zsh, to run from the eqasim folder. `NAME` is a configuration of
`<study>/configs/`, with or without `.yml`: `01-grid` and `01-grid.yml` are the
same. A project file with another name or location is given with
`--config FILE` before the command
(`uv run eqasim-sa --config FILE plan 01-grid`).

## Short scratch on Windows

Windows limits paths to 260 characters unless long paths are enabled. eqasim's
own cache already creates relative paths of up to about 231 characters, so on
Windows without long paths no `execution.scratch` fits a real eqasim run: an
administrator must enable Windows long paths (`LongPathsEnabled`) once, outside
eqasim-sa, until eqasim creates shorter paths. Use a short scratch such as
`C:\esa`: write `scratch: C:\esa` in `eqasim-sa.yml` before `init`, which
then writes it into `execution.scratch` of every starter. For a study already
initialized, change it in `eqasim-sa.yml` and under the "Machine-specific
values" comment of each starter together: a rerun of `init` refuses a starter
whose `execution.scratch` no longer matches `eqasim-sa.yml` (`init inputs
changed: execution.scratch in configs/01-grid.yml`). Then run `check` before
`run`; it reports this case before any long run. See [Troubleshooting](troubleshooting.md#path_length-check-fails-on-windows).

## Read a generated configuration

Each file in `configs/` is short: the campaign name, the method and its seeds,
the parameter values to try, the files of each run to keep, the model outputs
to compare with reference data, and, under a comment line, the paths that
`init` filled in for this machine. The files to keep are every file eqasim's
`synthesis.output` stage writes with the eqasim configuration given by
`model_config` (its `output_formats` and `mode_choice`); every run copies
them into its archive, so remove the ones you do not need to save disk space,
the spatial files above all at high sampling rates.
Everything else takes a default value. The
[YAML reference](yaml-reference.md#a-first-file) reads the Grid starter line by
line. To see the complete configuration that eqasim-sa will use, with every
default written out:

```
uv run eqasim-sa show-config 01-grid
```

`show-config` prints YAML, not JSON. If the file is invalid, it prints the error
on standard error and exits with code 1.

## Prepare your eqasim configuration

The starters work with the official, unmodified eqasim. Before the first
`plan`, check two things in the eqasim configuration named by `model.config`:

- Its `run:` list must contain `analysis.synthesis.population`. The starters
  compare the `age`, `distance` and `nbr_vehicle` distributions with census and
  survey data, and these files are written by that eqasim stage. The official
  `config.yml` lists only `synthesis.output`; add the second stage:

  ```yaml
  run:
    - synthesis.output
    - analysis.synthesis.population
  ```

  eqasim-sa runs `run:` exactly as written. If the stage is missing, loading
  stops with `output 'age' is written by eqasim stage
  'analysis.synthesis.population', which is not in run: of ...`.
- Every parameter you vary must be written in its `config:` section. The
  starters vary only `sampling_rate`, which the official configuration
  contains. To vary another one, for example `matching_minimum_age`, write it in
  `config:` first.

Changing this file after a plan has been sealed changes the campaign identity:
make these edits before planning, or use a new campaign afterwards.

## First resource calibration

From the eqasim folder, seal and then run the calibration:

```
uv run eqasim-sa plan 00-calibration
uv run eqasim-sa run 00-calibration
```

The first `run` provides the observations required by `check` and `estimate`:
runtime, durable bytes, and maximum cache size. A static check can then be run,
but it is not a prerequisite for bootstrapping:

```
uv run eqasim-sa check 00-calibration
```

## First target

Once the calibration observations are available, follow this order:

```
uv run eqasim-sa plan 01-grid
uv run eqasim-sa check 01-grid
uv run eqasim-sa estimate 01-grid
uv run eqasim-sa run 01-grid
uv run eqasim-sa analyze 01-grid
```

Optionally, once `analyze` has published, draw the figures:

```
uv run eqasim-sa plot 01-grid
```

`plot` writes the PNG figures valid for the method, plus an index `figures.json`, to `figures/<generationId>/`; it does not touch `analysis/`. See [Figures](workflow-and-results.md#figures).

`check` without `--smoke` validates the meta-configuration, plan, environment,
and estimated space. `check --smoke` adds two actual temporary runs and should
therefore be reserved for explicit pipeline validation. It starts from the
configuration of the first run of the plan, with `execution.machine_options`
applied as for `run` (so `execution.machine_options.data_path` is used), then
forces `sampling_rate: 0.001` and the first two distinct seeds.

The provided templates are small demonstration campaigns. Their sizes are not a
scientific recommendation, and `init` deliberately generates no canonical
Morris starter. Consult [Parameters and methods](parameters-and-methods.md)
before expanding domains or authoring a study-specific scientific campaign.
Use the short guides for [Grid](what-when-how-grid.md),
[discrete OAT](what-when-how-discrete_oat.md),
[canonical Morris](what-when-how-canonical_morris.md), [demonstration Sobol](what-when-how-sobol.md),
and [multi-scramble Sobol](what-when-how-multiscramble_sobol.md) to choose the
correct method and claim boundary.

## First structured target

To compare named ordered `matching_attributes` lists, first write an active
list-valued key in your eqasim configuration, then derive a Grid configuration
under a new campaign/root. The
[structured-configurations tutorial](structured-configurations-tutorial.md)
covers the complete six-run workflow, plan metadata, analysis inspection, and
scientific-method boundaries. `init` does not modify the model YAML or generate
this target automatically.

## Minimum checkpoints for generated templates

The `plan` commands return a JSON object with `status`, `designPositions`, and
`uniqueRuns`. With the unmodified templates generated by `init`, verify:

| Stage | Minimum JSON on first execution | Expected files after `run`/`analyze` |
| --- | --- | --- |
| Calibration | `plan`: `created`, 3 positions, 3 unique runs; `run`: `completed`, 3 completed | `campaigns/mon-analyse-sa-calibration/plan.parquet`, 3 markers under `runs/`, 3 archives with thirteen files each with eqasim's default `output_formats` (`persons.csv`, ..., `vehicles.csv`, `activities_spatial.gpkg`, ..., `trips_spatial.gpkg`, `age.csv`, `distance.csv`, `nbr_vehicle.csv`) |
| Grid | `plan`: `created`, 4 positions, 4 unique runs; `run`: 4 completed; `analyze`: `completed` | `analysis-generation.json`; selected generation: `indicators.parquet`, `replication-dispersion.parquet`, `output-summary.parquet`, `level-summary.parquet`, `factor-variance-share.parquet`, `governed-report.json` |
| Discrete OAT | `plan`: `created`, 8 positions, 6 unique runs; `run`: 6 completed; `analyze`: sensitivity `discrete_oat` | `analysis-generation.json`; selected generation: `indicators.parquet`, `replication-dispersion.parquet`, `discrete-oat-effects.parquet`, `output-summary.parquet`, `governed-report.json` |
| Sobol | `plan`: `created`, 48 positions, 4 unique runs; `run`: 4 completed; `analyze`: sensitivity `sobol` | `analysis-generation.json`; selected generation: `indicators.parquet`, `sobol-indices.parquet`, `sobol-second-order.parquet`, `sobol-summary.parquet`, `output-summary.parquet`, `level-summary.parquet`, `factor-variance-share.parquet`, `governed-report.json` |

An identical rerun of `plan` returns `unchanged`. For an already complete
campaign, `run` returns `status: completed` and `total: 0`.

## Completion checklist

- The four plans match the expected cardinalities or your documented design.
- Every expected `runId` has a valid marker and a readable archive.
- `analyze` reports `status: completed` and the expected completion rate.
- The column names of the archived CSV files match the `category`, `simulated`, and `references` declarations under `outputs`.
- The Grid, discrete OAT, and Sobol demonstration outputs have been inspected, not merely created.
- The generated Sobol campaign is a noninferential demonstration. A scientific
  multi-scramble Sobol campaign must be authored separately; there is no starter.
- The model, data, lockfile, and `eqasim-sa` version are archived or traceable.

See also the [glossary](glossary.md).
