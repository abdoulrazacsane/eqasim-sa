# CLI Reference

[English](cli-reference.md) | [Français](../docs-fr/cli-reference.md)

When a public subcommand reaches its application-level processing, it normally
writes a JSON object to standard output, on a single line with sorted keys (the
same formatting for every command). Warnings, notably about Sobol capacity,
are written to standard error. `--help` and omitting the subcommand display text,
not JSON. An `argparse` syntax error displays usage information and returns 2. An
interrupt may terminate with 130 without guaranteeing that a complete JSON object
has been written. `show-config` and `plot` are the exceptions: `show-config`
prints YAML, never JSON; `plot` prints JSON on success but writes its errors as
plain text on standard error.

`eqasim-sa --version` prints the installed version as plain text (for example
`eqasim-sa 0.6.0`) and returns 0.

eqasim-sa is installed in the environment of the eqasim folder and run from
it, so every example below is written as `uv run eqasim-sa <command> <NAME>`,
run from the eqasim folder; the commands are the same in PowerShell, cmd,
Bash, and zsh.

## Project file and configuration names

```text
eqasim-sa [--config FILE] COMMAND [options] [NAME]
```

Every public command reads the project file `eqasim-sa.yml` of the current
directory, which must be the eqasim folder (the model root), as synpp reads
`config.yml`. The global option `--config FILE`, written before the command,
names another project file (`uv run eqasim-sa --config FILE plan 01-grid`).
There is no search in parent folders. `--version`, `--help`, the `--help` of a
command, and `eqasim-sa` without a command need no project file. Without one,
`init` creates it from a commented template (see [`init`](#init)); every other
command fails with `project file not found: eqasim-sa.yml in the current
directory. Run eqasim-sa from your eqasim folder, the folder that contains
eqasim-sa.yml, or pass --config FILE before the command. uv run eqasim-sa init
creates it from a commented template.`, followed by a minimal file. With
`--config FILE`, the message says `at the path given with --config` and names
`uv run eqasim-sa --config FILE init`.

```yaml
study: ../my-study          # required
data_path: ../eqasim-data   # required
model_config: config.yml    # optional
scratch: ../scratch         # optional
invocation: [uv, run, --locked, python, -m, synpp]   # optional
```

| Key | Required | Default | Contract |
| --- | --- | --- | --- |
| `study` | yes | none | study folder (`configs/`, `campaigns/`, `manifest.json`, README), created by `init`; its name is the project name, the prefix of the campaign names: one safe path segment of 1 to 64 letters, digits, `.`, `_`, and `-`, starting with a letter or a digit |
| `data_path` | yes | none | eqasim input data tree, hashed into `manifest.json` |
| `model_config` | no | `config.yml` | eqasim configuration, relative to the eqasim folder or absolute; written as `model.config` in the starters and named in the generated README |
| `scratch` | no | `<study>/scratch` | local scratch space, created if absent |
| `invocation` | no | `[uv, run, --locked, python, -m, synpp]` | the synpp command, a non-empty list of non-empty strings, one argument per item |

The folder that contains the project file is the model root (`model.root` of
the starters). `study`, `data_path`, and `scratch` are strings; relative ones
are read from that folder, absolute ones are kept (`/` and `\` both work on
Windows). `init` writes `data_path` and `scratch` into the starters in the
form you chose: absolute when written absolute (on Windows, a path that starts
with a drive, `\`, or `/`), otherwise relative to `configs/` (absolute too on
Windows when the folder is on another drive). The study and the scratch must lie outside the eqasim folder. The
file is read as UTF-8 (a byte order mark is accepted). An unknown key (the
message lists the allowed keys), a missing required key, a value of the wrong
type, a YAML error, a duplicate key, a document that is not a mapping, or a
study folder name that is not a safe project name is refused with a message
naming the key and the file, for example `missing required key 'data_path' in
project file eqasim-sa.yml`. `init` names a missing `model_config` the same
way: `key 'model_config' in project file eqasim-sa.yml: 'my_config.yml' is
<path>, which does not exist` (`is a symlink (name the file itself)` for a
symbolic link, `is not a regular file` for a folder): the value as written,
then the file read, resolved from the eqasim folder (shown as `<path>` on Linux
and macOS, since `init` redacts absolute paths).

`show-config`, `plan`, `check`, `estimate`, `run`, `analyze`, and `plot` take a
positional `NAME`: the name of a file of `<study>/configs/`, with or without
`.yml` (`01-grid` and `01-grid.yml` are the same file). `NAME` is a file name,
never a path: an absolute path, a name with `/` or `\`, an empty name, `.`, and
`..` are refused. An unknown name, including one that differs only by letter
case, is refused with the list of available configurations: `unknown
configuration '01-gird': no 01-gird.yml in <study>/configs; available
configurations: 00-calibration, 01-grid, 02-discrete-oat, 03-sobol`. Accented
letters match however the file name stores them: macOS often saves `é` as `e`
followed by an accent (a decomposed form), and `04-mobilité` typed in a
terminal still finds that file. Two files whose names differ only by this form
are refused as `ambiguous configuration`. Without a `configs/` folder, the
message asks to run `init` first. The meta-configuration
files themselves, and their relative paths (`model.root`,
`calibration.meta_configs`, `campaign_root`), are unchanged.

## `init`

```text
eqasim-sa init [--regenerate-data-manifest]
```

`init` takes every input from the project file: it creates the folder `study`,
writes `model_config`, `data_path`, `scratch`, and `invocation` into the
machine-specific values of the starters, and the folder of the project file as
`model.root`. Example, from the eqasim folder:

```
uv run eqasim-sa init
```

| Option | Required | Default | Contract |
| --- | --- | --- | --- |
| `--regenerate-data-manifest` | no | false | rehashes and replaces only `manifest.json` |

JSON statuses: `projectFileCreated`, `initialized`, `unchanged`, or `failed`.
Fields: `initVersion` (4), `projectName`, `projectFile`, `manifest`, `readme`,
`metaConfigs`, `restored`, `kept`, `next`, `elapsedSeconds`, `error`.
`projectFile` is the project file as given (`eqasim-sa.yml`, or the `FILE`
of `--config`). `elapsedSeconds` is the duration of the command, also in a
`failed` result. On a rerun, `restored` lists the generated files
that were missing and were recreated (`.gitattributes`, `README.md`, a
starter), and `kept` lists the edited starters and README that were kept as
they are (project-relative paths; both empty for a new project). No starter,
README or `.gitattributes` is ever overwritten.
The command is template-only: hashing the data is not a pipeline execution.

### Creating the project file

When the project file does not exist, `init` creates it from a commented
template and stops: it creates no study and hashes no data. The result has
the status `projectFileCreated`, returns 0, and `next` says what to do:

```json
{"elapsedSeconds": 0.002, "error": null, "initVersion": 4, "kept": [], "manifest": null, "metaConfigs": {"calibration": null, "discrete_oat": null, "grid": null, "sobol": null}, "next": "check the paths in eqasim-sa.yml, then run again: uv run eqasim-sa init", "projectFile": "eqasim-sa.yml", "projectName": null, "readme": null, "restored": [], "status": "projectFileCreated"}
```

The template, UTF-8 with LF line endings, sets `study: ../my-study`,
`data_path: ../eqasim-data`, and `model_config: config.yml`, and shows
`scratch` and `invocation` as comments; each key has a comment that explains
it. Edit the values, then run `init` again: it then reads the file and
behaves as described below (`next` is `null` in every other result). The
creation never replaces anything: an entry that exists at that path (a file,
a folder, a symbolic link, even one whose target does not exist), or one that
appears while the file is written, is refused and left as it is. A missing
folder is refused too (`cannot create project file FILE: its folder FOLDER
does not exist; ...`): `init` creates no folder for the project file. A
write the system refuses (a folder you cannot write to, a read-only volume, a
file system without hard links) gives `cannot create project file FILE:
REASON`.
`init --regenerate-data-manifest` without a project file fails and asks to run
`init` without that option first.

### Rerunning `init` on an existing project

Rerunning `init` with the same project file returns `unchanged` without rehashing
the data. Before writing anything, it checks the project:

- at the top: only `manifest.json`, `README.md`, `.gitattributes`, `configs/`,
  `campaigns/`, and the scratch folder when it is inside the project;
- in `configs/`: the four starters, your own configurations, and,
  optionally, `configs/analyses/`, the folder of your analysis scripts
  (regular files and subfolders, no symbolic link; their content is not read).
  Your own configurations are the `.yml` files that a `NAME` designates (for
  example `configs/04-grid-spy.yml`, a copy of `01-grid.yml`): `init` neither
  reads nor modifies them. Like the starters, each must be a regular file of
  yours: not a symbolic link, a folder, or a file with a second hard link,
  because `plan` and `run` seal what they read there. Any other entry (a
  `.yaml` file, `notes.txt`, a hidden file such as `.04-grid.yml`, a folder)
  is refused: no `NAME` can designate it, so it is usually a misnamed
  configuration that no command would ever read;
- the starters: an edited starter is kept as it is and listed in `kept`, as
  long as the values `init` fills in are still those `init` would write:
  `model.root`, `model.config`, `model.data_manifest`, `execution.scratch`,
  `execution.invocation` (absent means the default), and
  `execution.machine_options.data_path`, plus `campaign` and `campaign_root`
  (absent means `../campaigns/<campaign>`). These values are compared as
  written, once the defaults are applied, not as resolved paths: an absolute
  `model.root` that points to the same folder is a change. Adding `analyses`, indicators, or
  changing `workers` or `seeds` is therefore accepted. If one of these values
  differs, the rerun stops with `init inputs changed: <key> in
  configs/<file>`, for example `init inputs changed: model.root in
  configs/01-grid.yml`: this happens when a key of the project file
  (`data_path`, `model_config`, `scratch`, `invocation`), or the location of
  the project file itself, differs from the first `init`, or when you edited
  that value. A starter that cannot be read as YAML stops the rerun with `init
  cannot parse configs/<file>: <error>`, where `<error>` is the YAML parser's
  error class (`ParserError`, `ScannerError`, ...), the line and column when the
  parser gives them, and its cause (for example `ParserError at line 9, column
  11: expected ',' or ']', but got '<stream end>'`). An edited `README.md` is kept and listed
  in `kept`. A missing starter or README is recreated and listed in
  `restored`;
- in `campaigns/`: folders only. The campaign folders of the four starters,
  named after their `campaign` (`<project>-calibration`, `<project>-grid`,
  `<project>-discrete_oat`, and `<project>-sobol`), may hold only what `plan`,
  `run`, `analyze`, and `plot` write there: `plan.parquet`, `runs/`,
  `archives/`, `logs/`, `.eqasim-sa/`, `analysis/`, `analyses-cache/`,
  `figures/`, and `analysis-generation.json`. Any other folder, such as the
  campaign of one of your configurations (`<project>-grid-spy`), is accepted
  as it is: `init` neither reads nor writes inside it, and `plan`, `run`, and
  `analyze` check it against its configuration;
- in the scratch: under `esa/`, one folder per campaign (the starters' and
  yours), holding only the worker folders that `run` creates.

Anything else stops the rerun with `foreign content in init project: <entry>`,
`foreign content in init campaign <campaign>: <entry>` (the entry is relative
to that starter campaign folder), or `foreign content in init scratch`: a
symbolic link (for example `foreign content in init project:
configs/analyses/link.py`), a file directly in `campaigns/`, a file of your own
inside a starter campaign folder, or an entry of `configs/` that no `NAME`
designates (`foreign content in init project: configs/notes.txt (configs/
holds the .yml configurations and the analyses folder)`). The
starters are compared before the campaign folders, so a renamed `campaign` is
reported as `init inputs changed: campaign in ...`. Rerunning `init` is never
required to continue: `plan`, `run`, `check`, `estimate`, and `analyze` do not
depend on it.

What an interrupted command leaves is not foreign content. The rerun accepts
and keeps it: `.t<8 hex>` files in the study folder, in `configs/`, and, like
`.b<8 hex>` files, in `logs/`, `.eqasim-sa/transactions/`, and
`analysis/staging/` of the starters' campaigns; the `.s<runId>-<8 hex>/` and
`.b<runId>-<8 hex>/` folders of `archives/`; the `<32 hex>/` folders of
`analysis/staging/`; and the hidden leftovers of `figures/` and
`analyses-cache/`. A starter campaign whose first `plan` was interrupted, with
only `.eqasim-sa/` in it, is accepted too. `init` repairs none of this: run the
interrupted command again (see
[Idempotence and Recovery](workflow-and-results.md#idempotence-and-recovery)).
A file with one of these names that has a hard link elsewhere is refused.
Rerun `init` when no other command of the study is running: the files that such
a command is writing can make it refuse for a moment, but nothing is lost and
running it again works.

The files that the macOS Finder and the Windows Explorer write into a folder
you open are not content: `.DS_Store`, `._<name>` (written next to each file
on a volume that is neither APFS nor HFS+), `Thumbs.db`, and `desktop.ini`
(these two in any letter case). When they are regular files, the rerun
ignores them in every folder it checks (the study folder, `configs/`,
`campaigns/`, the starters' campaign folders, `figures/`, and the scratch) and
leaves them as they are; `plan`, `run`, `check`, `estimate`, and `analyze`
ignore them too in a campaign folder (`runs/`, `archives/<runId>/`,
`analysis/`). An `archives/<runId>/` folder may be opened at any time, also
while `analyze` or `check` is running: what these commands check there is
that the folder is the same and holds the same archived files, not the
folder's modification time, which Finder changes. The Finder and Explorer files are never read,
hashed, or copied: the archived files and
the analysis outputs are still verified against the sha256 that their
completion marker or manifest records, and an output archived as `Thumbs.db`
is still verified. A symbolic link or a folder with one of these names is
refused as before, and so is any entry eqasim-sa does not write inside the
hidden `.eqasim-sa/` folder of a campaign, which holds its technical state;
the message names that entry (`.eqasim-sa/.DS_Store`): delete only that file,
never the folder (see
[Troubleshooting](troubleshooting.md#campaign-technical-directory-contains-foreign-state-eqasim-sa-or-foreign-content-in-init-campaign--eqasim-sa)).
The data folder is the exception: `manifest.json` hashes every one of its
files (see
[`data tree contains an extra file: .DS_Store`](troubleshooting.md#data-tree-contains-an-extra-file-ds_store)).

After a change of the data tree, refresh `manifest.json` with
`--regenerate-data-manifest`. A rerun without this option does not hash the
data again: it returns `unchanged` even if the data changed, so only
`--regenerate-data-manifest` detects a data change. With this option, the project must pass the same checks (kept
starters included); then only `manifest.json` is replaced and the status is
`initialized`. Plans and results are not rewritten. If the data changed, a
campaign planned before refuses to resume: `run` stops with `data manifest
changed since plan (dataManifestSha256)`.

## `show-config`

```text
eqasim-sa show-config NAME
```

Prints the complete meta-configuration, with every default value applied (see
[Defaults and `show-config`](yaml-reference.md#defaults-and-show-config)). The
file is validated as for `plan` (eqasim folder and configuration found, factors
present in the model configuration), but the scratch and data directories need not exist and
no `execution` block is required.
`execution.python` is written when it derives from `execution.invocation` (see
the table of defaults).

On success, the resolved YAML is written to standard output and the exit code is
0. Paths are printed as written in the file, so the output is itself a valid
meta-configuration. On an invalid file, the error message alone is written to
standard error, nothing is written to standard output, and the exit code is 1.
Unlike the other subcommands, there is no JSON envelope.

## `plan`

```text
eqasim-sa plan NAME
```

Seals the deterministic design in `<campaign_root>/plan.parquet`. An identical
rerun returns `unchanged`; a different plan under the same root fails. JSON
fields: `status` (`created`, `unchanged`, or `failed`), `path`,
`designPositions`, `uniqueRuns`, `contextHash`, `error`. In a `failed` result,
`path` and `contextHash` are `null` and both counts are 0.

## `check`

```text
eqasim-sa check [--calibration NAME ...] [--smoke] NAME
```

`--calibration NAME` names a resource-calibration configuration of
`<study>/configs/`, resolved like `NAME`. It is repeatable and is appended to
the paths from the YAML `calibration` block; duplicates are removed while
preserving order. Example: `uv run eqasim-sa check 01-grid --calibration
00-calibration`.

Without `--smoke`, the checks are, in this order:

| Check | Verification | Statuses |
| --- | --- | --- |
| `metaConfig` | YAML, eqasim code fingerprint and context, factors, declared outputs, and paths | `passed`, `failed` |
| `sealedPlan` | equality of the plan with the recomputed design | `passed`, `failed` |
| `uniqueConfigSeedPairs` | no Grid duplicates; sealed validation for discrete OAT, canonical Morris, and Sobol | `passed`, `failed` |
| `eqasimEnvironment` | when `execution.invocation` ends with `-m synpp`, the invocation with those two elements replaced by `-c "import synpp"` must exit 0; otherwise the probe is skipped, with `note: synpp probe skipped: invocation does not end with -m synpp` | `passed`, `skipped`, `failed` |
| `backend` | the `slurm` backend runs only on Linux | `passed`, `failed` |
| `path_length` | estimated longest path below `execution.scratch`: eqasim-sa's worker layout, the `check --smoke` layout, and 240 characters for eqasim's own cache. The limit is 260 on Windows (passes above it when Windows long paths are enabled, otherwise fails and says how short `execution.scratch` must be), 1024 on macOS and 4096 on Linux (a `warning` above it). The estimate is in `note` when the item passes, in `error` otherwise | `passed`, `warning`, `failed` |
| `same_machine` | the completed runs of the campaign were executed on this machine with the same executable, environment variables, model configuration, process count, and eqasim-sa installation (see [Troubleshooting](troubleshooting.md#campaign-runs-were-executed-on-another-machine)). `skipped` before any completed run, for an empty plan, and for the `slurm` backend (compared on the compute node); `note` says which | `passed`, `skipped`, `failed` |
| `diskSpace` | durable and scratch space based on available observations | `passed`, `failed` |

`backend`, `path_length`, and `same_machine` appear only when the
meta-configuration loads and has an `execution` block; `same_machine` also
needs a valid `sealedPlan`. `--smoke` adds a ninth item, `smoke` (`passed` or
`failed`).

Each item is `{name, status, error}`, plus `note` for some. `error` is set only
when the status is `failed` or `warning`, and is `null` otherwise; `note`
carries information for `passed` and `skipped` items. Only `failed` makes the
overall status `invalid`; `warning` and `skipped` keep it `valid`.

The static check has an overall budget of 55 seconds, and the environment probe
uses at most 20 seconds of that budget.

`--smoke` is not static. If the preceding checks pass, it executes two real,
temporary eqasim runs with the first two distinct seeds and
`sampling_rate: 0.001`, validates their markers and that every declared output
file was archived, then deletes
the temporary directory. That directory is `<execution.scratch>/.smoke-<8 hex>/`,
so the `path_length` estimate covers the smoke runs too. It requires
`sampling_rate` and two distinct explicit seeds (otherwise: `smoke requires
sampling_rate and two distinct explicit seeds`). Its starting configuration is
that of the first run of the plan, with `execution.machine_options` applied as
for `run`: `execution.machine_options.data_path` is therefore the data folder
the smoke runs read. The indicators that read an
[analysis output](analysis-scripts.md) are skipped, since `check` never runs
analysis scripts.

JSON fields: `status` (`valid` or `invalid`), `checkVersion`,
`elapsedSeconds`, `checks`, the disk measurements below, then `error`.
`elapsedSeconds` is the duration of the whole command, smoke runs included.

| Field | Meaning |
| --- | --- |
| `estimatedDiskBytes` | durable size of the whole campaign, as `estimatedDiskBytes` of `estimate`: size of `plan.parquet` plus the number of unique runs of the plan, completed ones included, times the mean durable size of an observed run |
| `requiredDiskBytes` | what is left to write: `estimatedDiskBytes` minus what the campaign already holds (its `plan.parquet` and, for each completed run, its marker and archived files), at least 0. It is therefore smaller than `estimatedDiskBytes` as soon as the plan is written |
| `freeDiskBytes` | free space on the file system of the campaign folder (or of its nearest existing parent) |
| `missingDiskBytes` | `requiredDiskBytes` minus `freeDiskBytes`, at least 0 |
| `estimatedScratchBytes` | `execution.workers` times the largest observed worker cache |
| `freeScratchBytes` | free space on the file system of `execution.scratch` |
| `missingScratchBytes` | `estimatedScratchBytes` minus the free scratch space, at least 0; when the scratch and the campaign share a file system, the free space left after `requiredDiskBytes` is used |

All seven are `null` when they cannot be computed, for example before any
completed run (`diskSpace` then fails with `no completed calibration run yet:
run ... first`, see [Troubleshooting](troubleshooting.md#no-completed-calibration-run-yet-run--first)). Before `plan`, `sealedPlan` and `diskSpace` fail with
`campaign <campaign> has no plan yet: run plan first`; `diskSpace` gives the
same message, naming the calibration campaign, when a calibration
meta-configuration has not been planned. `estimate` stops with the same
message.

## `estimate`

```text
eqasim-sa estimate [--calibration NAME ...] NAME
```

`--calibration NAME` works as for `check`.

Requires a target plan, an `execution` block, and at least one completed run from
the target or calibration campaigns. For each observation, `duration` and
`scratchBytes` come from the marker, while durable bytes are measured from
the marker and every file in the archive. The calculation uses mean
duration and durable size, and the maximum cache size per worker.

JSON fields: `status`, `estimateVersion`, `method`, `formula`,
`formulaInputs`, `designPositions`, `runs`, `calibrationRuns`,
`meanDurationSeconds`, `meanDurableBytesPerRun`, `estimatedComputeHours`,
`estimatedDiskBytes`, `workers`, `observedScratchBytesPerWorker`,
`estimatedScratchBytes`, `error`.

`calibrationRuns` is the number of observations behind the means: every
completed run of the calibration campaigns **and of the target campaign
itself** (each campaign folder counted once). It is not only the runs of the
calibration campaigns: after some target runs complete, it grows and the means
include them. `runs` is the number of unique runs of the target plan,
completed ones included; `estimatedComputeHours` (`runs` times the mean
duration) and `estimatedDiskBytes` (size of `plan.parquet` plus `runs` times
the mean durable size) cover the whole campaign, not only what remains. For
the space still needed, see `requiredDiskBytes` of `check`.

`formula` gives the number of design positions for the method, and
`formulaInputs` its values; `designPositions` equals the formula evaluated on
them:

| Method | `formula` | `formulaInputs` |
| --- | --- | --- |
| Grid | `R*prod(L)` | `R`: number of seeds; `L`: number of values of each parameter, e.g. `{"R": 2, "L": {"sampling_rate": 2}}` |
| Discrete OAT, canonical Morris | `T(D+1)R` | `D`: parameters; `T`: trajectories; `R`: seeds |
| Sobol | `N(2D+2)` | `D`: parameters plus the seed; `N`: base sample size |
| Multi-scramble Sobol | `S*N(2D+2)` | `D`: parameters plus the seed; `N`: largest base sample size; `S`: scramble seeds |

Both are `null` only in a `failed` result. A `failed` result computes nothing:
every field other than `status`, `estimateVersion`, and `error` is `null`
(never `0`).

## `run`

```text
eqasim-sa run NAME
```

Requires `execution` and a sealed plan. Executes only `runId` values without a
valid marker. A second `run` started on the same campaign while the first is
active does not fail: it waits for the worker slots and runs held by the first,
and never executes a `runId` twice (a run completed meanwhile counts as
`skipped`). JSON fields: `status` (`completed`, or `failed` when at least one
run failed), `total`, `completed`, `skipped`, `failed`, `failures` (one
`{runId, error}` per failed run), `error`. When everything is already
complete, `total` is 0. The exit code is 1 whenever `status` is `failed`.

## `analyze`

```text
eqasim-sa analyze [--descriptive-only] NAME
```

Recomputes indicators from the archived output files and atomically publishes
analysis outputs. The output columns (`category`, `simulated`, `references`)
and the indicators are read from the current meta-configuration, so they can be
corrected after the runs. The [analysis scripts](analysis-scripts.md) read by
indicators run here, on copies of the archived files, with a cache under
`analyses-cache/`. JSON fields, the same on success and on failure: `status`,
`outputs`, `runs`, `indicators`, `values`, `completionRate`, `expected`,
`completed`, `missing`, `failed`, `sensitivityMethod`, `inferenceStatus`,
`analyses`, `warnings`, `error`. `outputs` maps each published role to the
absolute path of its file in `analysis/generations/<generationId>/` of the
campaign; for instance, with an illustrative campaign folder `/data/campaign`,
`{"indicators":
"/data/campaign/analysis/generations/<id>/indicators.parquet", "sensitivity":
"/data/campaign/analysis/generations/<id>/sobol-indices.parquet"}`, where `<id>`
stands for the generation identifier. It lists the roles of
`analysis-generation.json`, so a role that does not apply to the method, or
that was not published, is absent. It is `{}` in a failed result, and `error`
is `null` otherwise.
`warnings` lists altered analysis cache entries that were removed and
recomputed (empty otherwise). `analyses` maps each analysis read by an
indicator to `{"computed": n, "cached": m}`: the number of runs whose result
was computed by running the script, and the number read back from
`analyses-cache/`. After editing one script, only that analysis has
`computed` results. It is `{}` when no indicator reads an analysis output.
In a failed result, `analyses` is `{}` and `warnings` is `[]`.
The roles `rankReversals`, `noiseFloor`, and `replicationAllocation` are
specific to `canonical_morris` (the last one to a pilot; it is absent in
production); `byScramble` and `diagnostics` are specific to
`multiscramble_sobol`; `convergence` is used by both.

`inferenceStatus` is `incomplete_noninferential` when runs are missing or
failed, `demonstration_noninferential` for Grid, discrete OAT, and Sobol,
`pilot_only` for a canonical Morris pilot, and `conditional` or `unstable`
(convergence criteria met or not) for canonical Morris production and
multi-scramble Sobol.

`--descriptive-only` ignores `analysis.completeness_threshold` and publishes
only descriptive outputs of the completed runs, even an incomplete or empty
campaign: `indicators.parquet`, `output-summary.parquet`,
`governed-report.json`, and `replication-dispersion.parquet` when seeds are
replications. No sensitivity table is published (`sensitivityMethod` is
`null`, and `outputs` has no `sensitivity`), and `inferenceStatus` is `descriptive_noninferential`, or
`incomplete_noninferential` when runs are missing.

## `plot`

```text
eqasim-sa plot [--figure FIGURE ...] NAME
```

Draws the figures valid for the published analysis generation into
`figures/<generationId>/` (PNG files and `figures.json`), after verifying the
sha256 of every published output it reads. It requires a previous `analyze` and writes
nothing under `analysis/`. `--figure` is repeatable and restricts the drawing to
the named figures (`uv run eqasim-sa plot 01-grid --figure <figure>`); a figure that is not valid for the campaign's method and
published tables is an error that lists the valid figures. The directory of the
generation is rebuilt as a whole on each run. See
[Figures](workflow-and-results.md#figures) for the figure names and their
validity. Stdout is a JSON object with `status`, `generationId`, `directory`,
`figures` and `skipped`. On error, the message goes to stderr, nothing is
written to stdout, and the exit code is 1.

## Exit Codes

| Code | Meaning |
| ---: | --- |
| 0 | success, help without a command, project file created by `init`, configuration shown, unchanged plan, or run already complete |
| 1 | failed validation (including an invalid file for `show-config`), missing (except for `init`) or invalid project file, unknown configuration name, application failure, at least one failed run, or a Python older than 3.13 |
| 2 | invalid CLI arguments reported by `argparse` (including the options removed in 0.5.0, such as `--meta-config`) |
| 130 | keyboard interrupt handled at the application level |

Application errors are normally encoded in JSON; `show-config` and `plot` write
them as plain text on standard error. `init` and `check` redact
absolute paths from their messages; this guarantee is not applied uniformly to
the other commands.
