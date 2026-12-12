# Troubleshooting

[Français](../docs-fr/troubleshooting.md)

## `project file not found: ...`

Cause: the command did not find the project file: `eqasim-sa.yml` in the
current directory, or the file given with `--config`. eqasim-sa does not search
parent folders. Remedy: run the command from the eqasim folder, the folder that
contains `eqasim-sa.yml`, or pass `--config FILE` before the command
(`uv run eqasim-sa --config FILE plan 01-grid`). If the file does not exist yet,
run `uv run eqasim-sa init` from the eqasim folder (or
`uv run eqasim-sa --config FILE init`): it creates the file from a commented
template and stops with the status `projectFileCreated`; check the paths in
it, then run `init` again. You can also write it yourself; a minimal one is:

```yaml
study: ../my-study
data_path: ../eqasim-data
```

`init --regenerate-data-manifest` never creates the file: without one, it
fails and asks to run `init` without that option first. `--version` and
`--help` work without a project file.

## `cannot create project file ...` and `project file ... is a symbolic link`

Cause: `init` found no project file to read and could not create it from the
template, because:

- the folder of the file does not exist (`cannot create project file
  FILE: its folder FOLDER does not exist; ...`) or is not a folder (`... is
  not a folder`): `init` creates no folder for the project file;
- the path is a symbolic link whose target does not exist (`project file
  FILE is a symbolic link whose target does not exist; init never replaces
  it`);
- a file appeared at that path while `init` was writing it (`project file
  FILE appeared while init was creating it; init never replaces it`);
- the system refused the write (`cannot create project file FILE: Permission
  denied`, `Read-only file system`, `Operation not supported`, ...): a folder
  you cannot write to, a read-only volume, or a file system without hard
  links (exFAT, some network shares), which the exclusive creation needs.

Nothing is replaced or removed. Remedy: create the folder, remove the link
(or make it point to an existing file), or give another file with
`--config FILE`; after a file appeared, run `init` again to use it; after a
refused write, write the file yourself (see the minimal one above) or give a
file on another volume with `--config FILE`. Every other command, and
`init --regenerate-data-manifest`, gives the same message for a link whose
target does not exist, not `project file not found`. A folder
at the path of the project file gives `project file FILE must be a regular
file`: rename or remove that folder.

## `unknown key '...' in project file ...` and other project-file errors

Cause: `eqasim-sa.yml` has a key other than `study`, `data_path`,
`model_config`, `scratch`, and `invocation` (the message lists them), lacks a
required key (`missing required key 'study' in project file eqasim-sa.yml`),
has a value of the wrong type (`key 'invocation' in project file ... must be a
non-empty list of non-empty strings`), is not valid YAML, or names a study
folder that is not a safe project name (`key 'study' in project file ...:
project name ... must be one safe path segment of 1 to 64 characters`).
Remedy: correct the named key, as described in the
[CLI reference](cli-reference.md#project-file-and-configuration-names).

## `unknown configuration '...'`

Cause: the `NAME` given to a command is not a file of `<study>/configs/`.
`NAME` is a file name, with or without `.yml`, with its exact case: `01-grid`
or `01-grid.yml`, not `configs/01-grid.yml`, not an absolute path, and not a
path with `..`. The message lists the available configurations. Remedy: give
one of them. Accents never cause this error: `04-mobilité` finds the file
whether its name stores `é` as one character or, as macOS often does, as `e`
followed by an accent. `ambiguous configuration '...'` means that two files of
`configs/` have names that differ only by this form: keep one of them. `the study has no configs folder` means that `init` has not been
run for the study of `eqasim-sa.yml`: run `uv run eqasim-sa init` first.

## The options `--meta-config`, `--project-name`, `--model-root` are refused

Cause: these options were removed in 0.5.0, and `argparse` refuses them with
exit code 2. Remedy: write the values of the old `init` options in
`eqasim-sa.yml` and name the configuration as a positional `NAME`:
`uv run eqasim-sa plan 01-grid` instead of `--meta-config configs/01-grid.yml`,
and `--calibration 00-calibration` instead of `--calibration-meta-config`.
See the [CLI reference](cli-reference.md).

## `eqasim-sa requires Python 3.13 or later, but this environment runs Python ...` or `No module named 'pyarrow.lib'`

The interpreter of the environment that runs eqasim-sa (the environment of your
eqasim folder) is older than Python 3.13, or is not the Python the packages
were installed for. This happens when the link `.venv/bin/python`
(or `.venv\Scripts\python.exe`) points to another Python after the
installation, for example after the Python versions managed by uv were
reinstalled. Since 0.4.1, eqasim-sa reports it with the first message;
version 0.4.0 fails inside pyarrow with the second one. In the eqasim
folder, recreate the environment with Python 3.13 or later, for example:

```
uv sync --locked --python 3.13
```

## `model.config not found: ... (a relative path is read from model.root)`

Cause: a relative `model.config` is read from the eqasim folder (`model.root`),
not from the directory of the meta-configuration. A path such as
`../../eqasim-france/config.yml`, written relative to `configs/`, therefore
points to the wrong place. Remedy: write the path relative to `model.root`
(`config: config.yml`, or `config: my_config.yml` for a copy next to it), or
an absolute path. The message shows the value as written in the
meta-configuration.

## `meta-config not found: ...` and other missing files

Every command that reads a meta-configuration names the missing file:
`meta-config not found: <path>` for the configuration file itself (a `NAME`
that is not in `<study>/configs/` is refused before, see
[`unknown configuration`](#unknown-configuration-)), and `model.root`, `model.data_manifest`, `model.lockfile`, or
`calibration meta-config not found: <value> (a relative path is read from the
meta-config folder)` for a path written in it. Remedy: check the path from the
folder named in the message. A file that is not valid YAML stops with `cannot
parse meta-config <path>: <error>` (or `cannot parse model.config <value>:`,
`cannot parse calibration meta-config <value>:`), where `<error>` gives the
parser's error class (`ParserError`, `ScannerError`, ...), the line, the column,
and the cause.

## `no eqasim source files found under ...`

Cause: `model.root` contains no `*.py`, `*.java`, `pom.xml`, `pyproject.toml`
or `uv.lock` outside the ignored folders, so it is probably not the eqasim
folder. Remedy: point `model.root` at the folder that contains eqasim's code and
its `config.yml`.

## `eqasim source changed after context sealing`

Cause: an eqasim code file under `model.root` (`*.py`, `*.java`, `pom.xml`,
`pyproject.toml`, `uv.lock`) was added, removed, or edited after the campaign
was planned. The code is part of the campaign identity, and every run checks its
fingerprint before starting. Remedy: restore the code as it was when the plan was
sealed, or plan a new campaign with the new code. Adding or updating eqasim-sa
with `uv add` edits the `pyproject.toml` and `uv.lock` of the eqasim folder, so
it has the same effect: install eqasim-sa before planning, and plan again after
an update. Files written in the eqasim
`working_directory` and `output_path`, and in virtual or conda environments,
are ignored. If another tool writes code files inside the eqasim folder, move
its output elsewhere.

## Campaign identity changes after running eqasim with another configuration

Cause: only the `working_directory` and `output_path` of the configuration named
by `model.config` are left out of the eqasim code fingerprint. A synpp cache
written inside the eqasim folder by another configuration (for example a copy
with a different `working_directory`) is fingerprinted like the code: its
`matsim.*` stages clone Java projects with `*.java` and `pom.xml` files. The
campaign identity then changes, so `plan` reports a different plan and a
running campaign stops with `eqasim source changed after context sealing`.
Remedy: keep `working_directory` outside the eqasim folder, or use the same
`working_directory` in every configuration you run from that folder.

## `eqasim source contains a file name that is not valid UTF-8: ...`

Cause: a code file under `model.root` has a name whose bytes are not valid
UTF-8 (possible on Linux), so its path cannot enter the fingerprint. Remedy:
rename or remove that file; the message shows the name with the invalid bytes
escaped.

## `eqasim source changed since plan (eqasimSourceSha256)` and similar

Cause: when a campaign is resumed or read (`run`, `check`, `estimate`, `analyze`), the plan recomputed from the
current inputs is compared with the sealed `plan.parquet`. The message names
what differs: `eqasim source` (`eqasimSourceSha256`), `data manifest`
(`dataManifestSha256`), `lockfile` (`lockfileSha256`), `eqasim-sa version`
(`eqasimSaVersion`), the eqasim configuration (`eqasim config changed since
plan`: a key other than `data_path`, `processes`, the binaries, `java_memory`,
`output_path`, `working_directory`, or `random_seed` was edited), or an output
(`output 'age' changed since plan: file`, `... separator`, `output '...' added
since plan`, `output '...' removed since plan`). `analyze` compares only the
meta-configuration with the plan: changes to the eqasim code, configuration,
`uv.lock`, or data manifest after the runs do not block it. Remedy: restore
what changed, or plan a new campaign. `plan.parquet has no sealed
modelDocument; plan a new campaign` means the plan was made by an earlier
eqasim-sa version.

## `model config changed after context sealing`

Cause: the eqasim configuration named by `model.config` was edited during the
campaign. Remedy: restore it, or plan a new campaign with the edited file.

## `output '...' is written by eqasim stage '...', which is not in run: of ...`

Cause: a known output (for example `age`, `distance`, or `nbr_vehicle`) keeps
its default file, but the eqasim stage that writes it is not in the `run:` list
of your eqasim configuration. eqasim-sa runs `run:` exactly as written and does
not add stages. Remedy: add the named stage, usually
`analysis.synthesis.population`, to `run:` in your copy of the configuration,
before planning. See [What eqasim runs](yaml-reference.md#what-eqasim-runs).

## `output '...' is not a known eqasim output; declare its file`

Cause: an output name outside the known eqasim outputs has no `file`.
Remedy: add `file`, relative to eqasim's output folder, for example
`file: "analysis_population/{prefix}summary.csv"`, and, for a `.csv` file,
`separator` if it is not a comma. Check the spelling first: every file of
eqasim's `synthesis.output` stage has a known name (`persons_parquet`,
`homes_spatial`, `legs`, ...). See
[Known outputs](yaml-reference.md#known-outputs-and-their-files).

## `output '...' is a ... file but output_formats of ... is [...]; add ... to output_formats`

Cause: eqasim writes this file only when `output_formats`, in the `config:`
section of your eqasim configuration, lists its format (`csv`, `parquet`,
`gpkg` or `geoparquet`); without `output_formats`, eqasim writes `csv` and
`gpkg` only. Remedy: add the named format to `output_formats` in your copy of
the eqasim configuration, or remove the output.

## `output '...' needs gpkg or geoparquet in output_formats of ...; add one`

Cause: a spatial output (`activities_spatial`, `homes_spatial`,
`commutes_spatial`, `trips_spatial`) is declared without `file`, and
`output_formats` of your eqasim configuration lists neither `gpkg` nor
`geoparquet`, so eqasim writes no spatial file. Remedy: add `gpkg` (or
`geoparquet`) to `output_formats`, or remove the output.

## `output '...' is written only when mode_choice is true in ...`

Cause: `legs` and `pt_legs` are copied by eqasim from the MATSim mode choice,
which runs only when `mode_choice` is true in the `config:` section of your
eqasim configuration. Remedy: set `mode_choice: true` (MATSim then runs inside
every run, which needs Java and much more time), or remove the output.

## `separator applies only to .csv files (output '...')`

Cause: `separator` is declared on an output whose `file` is not a `.csv` file
(for example `persons_parquet` or `homes_spatial`); such a file has no column
separator. Remedy: remove `separator` from that output.

## `eqasim did not write declared output '...' (expected ...)`

Cause: a run finished but the declared file is not in eqasim's output folder.
Typical reasons: the stage that writes it is not in `run:`, the `file` path is
misspelled, or `{prefix}` does not match the `output_prefix` of your eqasim
configuration. Remedy: read `logs/<runId>.log`, correct the eqasim
configuration or the `file` declaration (a new campaign is needed if the plan
was already sealed), and run again.

## `share category must be a quoted string` or `where values must be quoted strings`

Cause: YAML reads `category: 0`, `category: True`, or `zone: 44` as a number or
a boolean, while class labels and table cells are compared as text. Remedy:
write them between quotes: `category: "0"`, `category: "True"`,
`where: {zone: "44"}`.

## `output '...' is missing declared column '...'` or `column '...' must be numeric`

Cause: a `category`, `simulated`, reference, `value` column, or `where` column
does not exactly match the CSV header, or a column used as a number contains
text. Remedy: print the first line of the archived file
(`head -n 1 archives/<runId>/age.csv`), correct the column names under
`outputs` or `indicators`, and rerun `analyze`. These keys are not sealed in the
plan, so no run needs to be repeated.

## `init` rerun: `init inputs changed: ...` or `foreign content in init project: ...`

Cause: rerunning `init` on an existing project (identical rerun or
`--regenerate-data-manifest`) keeps edited starters and README, but refuses
what it cannot take over (see
[Rerunning `init`](cli-reference.md#rerunning-init-on-an-existing-project)).
The message names it: `init inputs changed: model.root in configs/01-grid.yml`
when a value that `init` fills in (`model.root`, `model.config`,
`model.data_manifest`, `execution.scratch`, `execution.invocation`,
`execution.machine_options.data_path`, `campaign`, `campaign_root`) differs
from what this `init` would write, because a value of `eqasim-sa.yml` (or its
location) differs from the first `init` or because the value was edited (values are compared as written, so
an equivalent absolute `model.root` is a change); `init cannot parse
configs/<file>: ParserError at line 9, column 11: expected ',' or ']', but got
'<stream end>'` for a starter that is not valid YAML (the class may also be
`ScannerError`, depending on where the parser stops); `foreign content in init project:
configs/notes.txt (configs/ holds the .yml configurations and the analyses
folder)` for an entry of `configs/` that no `NAME` designates (a `.yaml` file,
a hidden file, a folder; the `.DS_Store`, `._<name>`, `Thumbs.db`, and
`desktop.ini` files that Finder and Explorer write are ignored, here and in
every other folder of the study, see
[Rerunning `init`](cli-reference.md#rerunning-init-on-an-existing-project)); `foreign content in init project:
configs/04-grid-spy.yml` for a configuration that is a symbolic link, a folder,
or a file with a second hard link; `foreign content in init project:
campaigns/<name>` for a file or a symbolic link directly in `campaigns/`;
`foreign content in init campaign <campaign>: notes.txt` for a file of your
own inside a starter's campaign folder; `foreign content in init project:
configs/analyses/link.py` for a symbolic link among your analysis scripts;
`foreign content in init project: scratch` when the first `init` put the
scratch in the project (the default) and `scratch` in `eqasim-sa.yml` now names
another folder. Nothing is written. Remedy: the rerun is never needed to
continue working; `plan`, `run`, `check`, `estimate`, and `analyze` keep
working (except `plan` for a file directly in `.eqasim-sa/`, see the next
section). To
rerun it anyway, restore in `eqasim-sa.yml` the values of the first
`init`, restore the named value,
and move the named file out of the project, or rename it (`04-grid.yaml` to
`04-grid.yml`). Your own `.yml` configurations and their campaign folders are
accepted: they never need to move. When the named entry starts with
`.eqasim-sa/`, never move that folder: see the next section.

## `campaign technical directory contains foreign state: .eqasim-sa/...` or `foreign content in init campaign ...: .eqasim-sa/...`

Cause: the hidden `.eqasim-sa/` folder of a campaign holds its technical state
(the `locks/` of `plan`, `run`, and `analyze`, the `transactions/` of `plan`
and `run`, and the `slurm/` folder), and it accepts nothing else, not even the
files of Finder and Explorer. With hidden files shown (Cmd+Shift+. in the macOS
Finder), opening `.eqasim-sa/` or one of its folders writes a `.DS_Store` there
(`Thumbs.db` or `desktop.ini` with the Windows Explorer, `._<name>` on a volume
that is neither APFS nor HFS+). `plan` then stops with `campaign technical
directory contains foreign state: .eqasim-sa/.DS_Store` (for a file directly in
`.eqasim-sa/`) and a rerun of `init` with `foreign content in init campaign
<campaign>: .eqasim-sa/.DS_Store` (or `.eqasim-sa/locks/.DS_Store`). `run`,
`check`, `estimate`, `analyze`, and `plot` are not affected. Remedy: delete
only the named file, for example `rm campaigns/<campaign>/.eqasim-sa/.DS_Store`
(in PowerShell, `Remove-Item -Force
campaigns\<campaign>\.eqasim-sa\Thumbs.db`), then run the command again. Never
move, rename, or delete the `.eqasim-sa/` folder itself or its `locks/` and
`transactions/` folders: they hold the state that lets an interrupted `run`,
`plan`, or `analyze` recover. The `.t<8 hex>` files of `transactions/` are
harmless leftovers of interrupted commands: leave them there. Any other file
that is not one of these metadata files was put there by someone else: identify
it before deleting it.

## A command was killed or interrupted

Cause: Ctrl+C, a closed terminal, a killed process, or a SLURM job that reached
its time limit. Remedy: run the same command again; `plan`, `run`, `analyze`,
`plot`, and `init` repair or ignore what they left. After a closed terminal or
a `kill` on Linux or macOS, first stop the eqasim processes that a local `run`
left running: the commands are in [Idempotence and
Recovery](workflow-and-results.md#idempotence-and-recovery). Four messages need
you:

- `analysis staging must be empty before publication: analysis/staging/<entry>
  was not written by analyze`: the named file or folder is not a leftover of
  `analyze`, which has not touched it. Move it out of the campaign, then run
  `analyze` again.
- `a SLURM submission started without a recoverable job journal; inspect the
  scheduler before removing the submission intent`, or `SLURM state has
  ambiguous interrupted publications`: `run` was interrupted while it submitted
  its jobs, and the next one does not know whether SLURM received them. Follow
  these steps in order:
  1. List your jobs with `squeue --me`. A job belongs to this campaign when the
     `StdOut` path shown by `scontrol show job <jobId>` is under the campaign's
     `.eqasim-sa/slurm/submitit/`. Cancel these jobs (`scancel <jobId>`) or
     wait until they end, and check that none is left in the list. With the
     second message and no `submission-intent.json` in `.eqasim-sa/slurm/`, the
     interrupted `run` had not submitted anything yet.
  2. In the campaign's `.eqasim-sa/slurm/`, delete the hidden `.t<8 hex>` file
     if there is one, and `submission-intent.json` if there is one. Delete
     nothing else there, in particular not `active-jobs.json`.
  3. Run `run` again: it keeps the completed runs and submits the others.
- `foreign content in init campaign <campaign>: archives/.b<8 hex>` (or
  `.s<8 hex>`): eqasim-sa 0.6.0 or earlier was interrupted while archiving a
  run. These folders do not name their run and are not repaired. The other
  commands ignore them. A `.b<8 hex>/` folder can hold the only copy of a run's
  archive: look at it before moving it out of the campaign.

## `plan differs; choose a new campaign_root`

Cause: the design, parameters, context, package version, or indicator
requirements differ under a root that has already been sealed. Remedy: give the
campaign a new `campaign` name (with the default `campaign_root`, this also gives
it a new folder), or set a new `campaign_root`. Do not replace `plan.parquet`.
Renaming a campaign also changes its default `design_seed`.

## `plan publication remains visible without a proven commit`

Cause: `plan.parquet` is in place, but another process, normally a `plan` of the
same campaign, has not finished publishing it: it still holds `plan.lock` after
the 5 seconds that your command waited. Publishing normally takes a fraction of
a second, so that process is probably suspended (with Ctrl+Z, for example) or
its disk is very slow. A `plan` that was killed does not cause this message: the
operating system releases its lock, and the next command completes the plan.
Remedy: find that process, let it finish (`fg` resumes a command suspended with
Ctrl+Z) or stop it, then run your command again; if the plan is then missing,
run `plan` again. Delete neither `plan.parquet` nor anything in `.eqasim-sa/`.

## `campaign_root contains durable state without a plan`

Cause: residual state or unrelated content exists in the root. Remedy: identify
its provenance. For a new study, choose an empty root. Do not create a plan over
existing state. The `.DS_Store`, `._<name>`, `Thumbs.db`, and `desktop.ini`
files of Finder and Explorer are not state: they are ignored.

## `data tree contains an extra file: .DS_Store`

Cause: a file appeared in the data folder (`data_path`) after `init` hashed it
into `manifest.json`, typically the `.DS_Store` that the macOS Finder writes
into a folder you open (`Thumbs.db` or `desktop.ini` for the Windows
Explorer). Unlike the study folders, the data folder is sealed file by file:
its hash is part of every campaign's identity, so `run` stops before
executing. Remedy: delete that file; nothing else changes. If
`manifest.json` itself lists such a file (it was there at `init`) and the
message is `data tree content does not match manifest: .DS_Store` or `data
tree is missing manifest file: .DS_Store`, put the data folder back as it was
hashed, or rerun `init --regenerate-data-manifest`, after which a campaign
planned before refuses to resume (see
[Rerunning `init`](cli-reference.md#rerunning-init-on-an-existing-project)).
Avoid opening the data folder in Finder or Explorer.

## `campaign <campaign> has no plan yet: run plan first`

Cause: `check` or `estimate` was run on a meta-configuration (target or
calibration) whose campaign has no `plan.parquet` yet. Remedy: run `plan` on
the meta-configuration of the named campaign, then `check` or `estimate` again.

## `no completed calibration run yet: run ... first`

Cause: `estimate`, or the `diskSpace` item of `check`, found no completed run to
measure, neither in the calibration campaigns (those of
`calibration.meta_configs` and of `--calibration`) nor in the
campaign itself. The message says what to run:

- `run campaign <campaign> first`: no calibration campaign is referenced, so the
  campaign's own completed runs are measured. This is the case of the
  calibration starter `configs/00-calibration.yml` itself.
- `run the calibration campaign <campaign> first` (or `run one of the
  calibration campaigns <a>, <b> first`): the referenced calibration has no
  completed run yet; one completed run in any of them is enough.

Remedy: run `plan`, then `run` on the named campaign. Then run `check` and
`estimate` again (after `plan` for a target that has none yet).

## `unknown factor` or `reserved or infrastructure factor`

Cause: the name is absent from the eqasim `config:` block, is a dedicated option,
belongs to infrastructure, or is a reserved column. Remedy: use an active
scientific key; place only permitted environment options in
`execution.machine_options`.

## `... keys must be among ...`

Cause: a key is misspelled, misplaced, or does not belong to the chosen method
(for example `bootstrap_resamples` in a Grid `analysis` block). The message lists
the keys allowed at that level; `missing required` names a required key that is
absent and `unknown` names the key that is refused. Remedy: correct the key as
described in the [YAML reference](yaml-reference.md). Once the file loads,
`uv run eqasim-sa show-config NAME` prints the complete configuration that
eqasim-sa uses.

## `declare simulation seeds in experiment.seeds, not parameters.seed`

Cause: a parameter named `seed` is declared under `parameters`. Remedy: move the
values to `experiment.seeds`. For Sobol and multi-scramble Sobol, they become
the `seed` factor; for the other methods, they are replications.

## `factor ... requires a distribution under a scientific charter`

Cause: a parameter uses the short form `name: [a, b]` (or `values` alone) in a
campaign with `charter.status: scientific`. Remedy: use the long form with
`values` and `distribution`, as described in the
[YAML reference](yaml-reference.md#under-a-scientific-charter). For
multi-scramble Sobol, the seed factor also needs `experiment.seeds_provenance`.

## Type error in `parameters`

Common causes: a boolean, `null`, mixed levels, a non-finite float, or an
incorrectly ordered discrete-OAT domain. Remedy: keep the type
homogeneous and numbers finite. Where a float is required, such as a charter
`threshold` or `reserve_fraction`, write a decimal point (`1.0`, not `1`);
`analysis.completeness_threshold` alone also accepts `0` and `1`.

## Named structured factor errors

- `factor 'matching_attributes' must contain exactly ...`: a demonstration
  declaration has exactly `configurations`; a scientific declaration has exactly
  `configurations` and `distribution`. Do not combine `values` with
  `configurations`.
- `unknown factor` or `model config value must be a list of strings`: the sealed
  model YAML must already contain active `config.matching_attributes` as a list
  of strings. Write it in your eqasim configuration before planning; eqasim-sa
  does not create or coerce the key.
- `must be a non-empty ordered list...`, `distinct payloads`, or `payload
  aliases`: every configuration payload must be a non-empty list of unique,
  non-empty strings, and no two labels may resolve to the same ordered list.
  Labels must also be non-empty strings without NUL.
- `does not support structured factors`: `discrete_oat` and
  `canonical_morris` both refuse named structured payloads. Use Grid for a
  demonstration, or a fully chartered `multiscramble_sobol` design where equal
  label probabilities are scientifically justified.
- `structured plan metadata ...`, `mismatch`, or `unknown label`: schema-v3
  `structuredFactorsVersion` and canonical `structuredFactors` metadata are
  sealed together with labels and run identities. Preserve the damaged state for
  diagnosis and create a plan under a new root; never edit `plan.parquet`.
- No `--matching_attributes` appears in the model command: this is intentional.
  Composite values are written into the per-run YAML snapshot and are not passed
  through synpp's scalar CLI transport. Inspect the failed attempt's `config.yml`
  rather than adding a manual list-valued CLI override.

The complete safe workflow is in the
[structured-configurations tutorial](structured-configurations-tutorial.md).

## `canonical_morris requires charter.status scientific`

Cause: canonical Morris was configured as a demonstration or without a charter.
Remedy: do not adapt the generated discrete-OAT starter mechanically. Author a
study-specific scientific charter, parameter distributions, budget, stopping
criteria, and robustness checks as described in the [YAML reference](yaml-reference.md#canonical-morris).

## Missing or incompatible `stochastic` block

Every scientific charter requires one exact mode. Canonical Morris requires
`conditional_mean`, CRN `within_trajectory`, and an allocation; multi-scramble
Sobol requires `finite_seed_factor` with no allocation. A pilot has null selected
replications/provenance and at least its declared minimum seeds. Production has
non-empty pilot provenance and exactly its selected seed count. Do not repair a
pilot by adding seeds or changing phase in place: choose a new campaign root.

## `capped` or `infeasible` replication allocation

`capped` means the MCSE formula needs more than `maximum_replications`; it is not
evidence that the capped value meets target. `infeasible` means even the selected
structural `T*(D+1)*R` positions exceed the non-reserve budget. Revise the
declared precision, cap, design, or budget in a new campaign; never silently
lower the requirement or rely on deduplicated runs.

## Canonical Morris objective, dependence, or budget error

Canonical Morris accepts only objective `screening`, independent parameter
dependence, and a complete scientific contract. Its structural design positions,
without run-ID deduplication, must fit within
`floor(maximum_runs * (1 - reserve_fraction))`; the reserve is not available to
the initial plan. It also enforces at most 500 candidates and a deterministic
distance-computation budget. Reduce the design or increase a scientifically
justified declared budget; do not relabel FP or FF as screening.

## Canonical Morris checkpoint or bootstrap error

Use at least 100 bootstrap resamples. Checkpoints must be sorted, unique integers
of at least 2 and must end at `trajectories`; `screening_top_k` cannot exceed the
number of factors. These diagnostics do not themselves certify charter stopping
or robustness.

## `unsupported experiment.method`

The supported methods are `grid`, `discrete_oat`, `canonical_morris`, `sobol`,
and `multiscramble_sobol`. Use `discrete_oat` for an adjacent-level
demonstration, or author a study-specific `canonical_morris`
scientific-screening campaign.

## `duplicate canonical configuration and seed pair`

Cause: several Grid positions resolve to the same configuration and seed pair,
often because levels are duplicated. Remedy: deduplicate the domains or make the
configurations genuinely distinct.

## `campaign completeness ... is below threshold`

Cause: markers are missing or failure logs are present. Remedy: inspect
`logs/<runId>.log`, fix the pipeline, and rerun `run`. Do not create a marker
manually. To look at the completed runs meanwhile, `analyze --descriptive-only`
publishes their descriptive outputs without sensitivity tables (see
[`analyze`](cli-reference.md#analyze)).

## `invalid completion marker`

Cause: the file was created manually, is truncated, has the wrong schema or
context, uses incorrect compression, or contains inconsistent content. Remedy:
preserve the state for diagnosis, then rebuild the run through the normal
workflow in a clean root. Manual editing makes the completeness evidence
unreliable.

## A second `run` seems to hang

Cause: another `run` on the same campaign is active. There is no error message:
the second `run` waits for the worker slots and the runs that the first one
holds, then skips the runs completed meanwhile (`skipped`). Remedy: let the
first one finish, or stop the second one with Ctrl+C. After a crash, the locks
are released automatically by the operating system; do not delete lock files
while an execution is in progress.

## `static check time budget exhausted`

Cause: the eqasim code fingerprint (then reported as `model source fingerprint
time budget exhausted`), plan/manifest reads, the synpp probe, or disk
measurement took longer than the 55-second budget. Remedy: check network storage, control-file
sizes, and environment startup time.

## `synpp environment probe failed`

Cause: the invocation ends with `-m synpp` but its interpreter cannot start or
cannot `import synpp` (the probe runs the invocation with `-m synpp` replaced by
`-c "import synpp"` and requires exit code 0; no synpp output is read).
Remedy: run that command in `model.root`, then check the environment and
versions. The static probe does not run a complete simulation. When the
invocation does not end with `-m synpp`, the check has `status: skipped` and a
`note`; it does not make the result invalid.

## `check --smoke` failure

Cause: fewer than two distinct seeds or no `sampling_rate` (`smoke requires
sampling_rate and two distinct explicit seeds`), a failure in the real
pipeline, a declared output file that was not written. Remedy: satisfy the
smoke contract and read the returned details. Caution: this option runs two
temporary simulations at `sampling_rate: 0.001`; it consumes compute resources
and accesses real data. The smoke runs use the configuration of the first run
of the plan with `execution.machine_options` applied, as `run` does: the data
folder they read is `execution.machine_options.data_path` when it is set. The smoke runs skip the indicators that read an
[analysis output](analysis-scripts.md): `check` never runs analysis scripts, so
a broken script appears only at `analyze`.

## Insufficient disk or scratch space

Cause: `missingDiskBytes` or `missingScratchBytes` is positive; the
`diskSpace` item of `check` then fails with `insufficient disk space: durable
missing N bytes; scratch missing M bytes`. Remedy: increase
the quota, move `campaign_root` or `execution.scratch`, or reduce
`execution.workers`. Estimated scratch space is the maximum observed per worker
multiplied by the number of workers.

## `meta-config changed while preparing execution`

Cause: the YAML changed during `run`, or between submission and the SLURM job.
Remedy: stop concurrent editors/generators and rerun with a stable file. After a
design or context change, choose a new root.

## Constant or numerically unrepresentable Sobol variance

For demonstration `sobol`, all indicator values may be constant or bootstrap
resamples may be degenerate. Check the indicator, domains, `N`, and effective
run diversity. Do not conceal the statistical error. To analyze the other
indicators, see
[Demonstration Sobol](what-when-how-sobol.md#5-read-the-results-without-overinterpreting-them).

For `multiscramble_sobol`, nonpositive output variance or an ineffective A/B
projected contrast at any scramble and checkpoint is fatal. Increase the first
declared base sample size or revise the scientifically justified support; no
scramble is dropped and no row bootstrap fallback is used.

The analyzer can also report `scaling erased base variance`, `output variance
exceeds float64 range`, or `output variance is below float64 range`. These errors
mean that finite values cannot support both the Sobol calculation and a variance
in the original squared units at `float64` precision. Inspect the indicator's
units and dynamic range, then rerun only after a scientifically justified
reformulation or unit change. Never clip extreme values or ignore a failed
scramble to obtain a report; publication is transactional and no partial Sobol
tables are valid.

The finite seed support is always a non-actionable nuisance. A null seed rank or
FF tolerance is intentional; its reported Sobol indices are diagnostics, not an
instruction to control seeds and not an estimate of unrestricted intrinsic noise.

## `path_length` check fails on Windows

Cause: `check` estimates the longest path eqasim will create as the length of
`execution.scratch`, plus the worker prefix for this campaign
(`esa/<campaign>/w<slot>/a<12 hex>/`, with the real campaign name and a 4-digit
slot, or the `check --smoke` layout `.smoke-<8 hex>/s/esa/smoke/w<slot>/a<12 hex>/`
when that one is longer), plus a budget of 240 characters for eqasim's own relative paths. That
budget was measured on a real Nantes run: eqasim's cache creates relative paths of
up to 231 characters (the extracted IGN IRIS archive in `data.spatial.iris`).

With that budget, the worker prefix and eqasim's cache already exceed 260
characters on their own, so **no `execution.scratch` can fit** on Windows without
long paths, even a drive root such as `C:\`. The error then reads `estimated path
length N exceeds the Windows limit of 260 characters; no execution.scratch can
fit...`. `check` fails early, before any long run, rather than in the middle of
the pipeline.

Remedy: this is the one case that needs an administrator. Either an administrator
enables Windows long paths (`LongPathsEnabled`) once, outside eqasim-sa, or an
upstream eqasim change (extracting the IRIS archive into a shorter directory)
removes the need. `check` reads that registry value, read-only, and passes when it
is enabled; eqasim-sa never changes it. If a future eqasim needs a smaller budget,
`check` instead names the longest `execution.scratch` that fits (`choose an
execution.scratch of at most N characters`); put the scratch on a short path such
as `C:\esa` in that case, by writing `scratch: C:\esa` in `eqasim-sa.yml` and,
for a study already initialized, the same value under the "Machine-specific
values" comment of each starter (a rerun of `init` refuses a starter whose
`execution.scratch` differs from `eqasim-sa.yml`: `init inputs changed:
execution.scratch in configs/<file>`). On Linux and macOS the limits are 4096 and 1024
characters and `check` only warns.

## Campaign or output name refused

Campaign names are limited to 64 characters. On every operating system, eqasim-sa
refuses the Windows reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`,
`LPT1`-`LPT9`, with or without an extension, any case), names ending in a dot or a
space, and names that differ only by case. This keeps a campaign created on Linux
transferable to Windows and macOS. Rename the campaign, output, or indicator.

## Line endings and `.gitattributes`

Copying or checking out files on Windows may convert LF to CRLF. eqasim-sa hashes
text inputs after normalizing CRLF to LF, so a CRLF copy produces the same
identities as on the cluster: the eqasim code fingerprint
(`eqasimSourceSha256`), the `uv.lock` hash (`lockfileSha256`), the canonical JSON
form of the data manifest (`dataManifestSha256`), the `eqasim-sa` software
identity, and the built-in indicator definitions. The eqasim configuration in
the execution evidence (`model_config_sha256`) is the hash of its sealed form
(`modelDocument`), independent of line endings and formatting. Data files are still hashed byte
for byte. `init` also writes a `.gitattributes` (never overwriting yours) forcing
LF for YAML, JSON, and `*.lock` files. If `check` reports a mismatch after a
transfer, compare the files on both machines before suspecting the data.

## SLURM backend on Windows or macOS

The `slurm` backend requires Linux. `check` reports the `backend` item as failed
with `the slurm backend requires Linux; run eqasim-sa on the cluster`, and `run`
refuses with the same message. Prepare the study on your PC, copy it to the
cluster with `scp`, `sftp`, or any copy tool, render the machine paths again (the
`__MACHINE_*__` markers of `protocols/*/` with `render_protocol.py`, or edit the
YAML paths), and run `plan`, `check`, and `run` on the cluster, from an eqasim
folder where eqasim-sa is installed and whose `eqasim-sa.yml` names the copied
study. The PC never submits jobs.

## `campaign runs were executed on another machine`

Full message: `campaign runs were executed on another machine or with other
inputs: <causes> (differing: ...); prepare a new campaign on this machine`.
Cause: completed runs of the campaign carry execution evidence (executable path and
hash, child environment, invocation, model config, process count, `eqasim-sa` identity) that
differs from this machine. A campaign runs entirely on one machine, so `run`
refuses to resume it and `check` reports the `same_machine` item as failed. The
message names each cause in plain words, followed by the `differing` fields:

| Cause | Fields | Typical reason |
| --- | --- | --- |
| `executable differs` | `executable_sha256`, `invocation` | another machine, or the eqasim environment was reinstalled or moved |
| `environment differs` | `environment_sha256` | another machine, or a different shell environment (virtual environment, `PATH`, other variables) |
| `model configuration changed` | `model_config_sha256` | the eqasim `model.config` file was edited since the first runs (machine-only keys such as `data_path` excepted) |
| `process count changed` | `processes` | `machine_options.processes` (or `processes` in the eqasim config) differs from the first runs; eqasim's population depends on it |
| `eqasim-sa installation changed` | `eqasim_sa_sha256` | `eqasim-sa` was updated or reinstalled |

`environment differs` does not say which variable changed. The runs record
neither the names nor the values of the environment variables, which may
reveal the tools installed or hold secrets: they keep only one digest of all
names and values. Comparing the output of `env` in the shell that started the
campaign and in the current one shows the difference (often `PATH`).

Remedy: prepare a new campaign (new `campaign_root`) on this machine, or restore
what changed. For the `slurm` backend, `same_machine` is skipped on the
submitting host and enforced inside the Slurm job.

### Resuming from another shell or IDE

The machine identity includes the environment variables of the process that
runs eqasim-sa: both their names and their values. `VIRTUAL_ENV` does not
count: eqasim-sa removes it from the environment of eqasim and of analysis
scripts, because it names the environment eqasim-sa runs in. Every other variable
counts except these per-session ones: `DISPLAY`, `HOSTNAME`, `ITERM_SESSION_ID`, `OLDPWD`, `PWD`, `SECURITYSESSIONID`, `SHLVL`, `SSH_AUTH_SOCK`, `SSH_CLIENT`, `SSH_CONNECTION`, `SSH_TTY`, `TEMP`, `TERM_PROGRAM_VERSION`, `TERM_SESSION_ID`, `TMP`, `TMPDIR`, `WINDOWID`, `WT_PROFILE_ID`, `WT_SESSION`, `XDG_SESSION_ID`, `XDG_VTNR`, `_`, and every variable whose name starts with
`SLURM_` or `SUBMITIT_`. Opening a new terminal of the same kind therefore does
not trigger the refusal, but resuming `run` from a different environment may:
another `PATH` (activating or deactivating a virtual environment changes
it), or an IDE terminal that adds its own variables (for example
`TERM_PROGRAM` or `VSCODE_*`) where the campaign started in a plain terminal.

To resume consistently:

- start and resume a campaign from the same kind of terminal (the same plain
  terminal application, or the same IDE), with the same virtual environment
  activated or none;
- launch eqasim-sa with the same command each time, for example the `SA`
  array of the generated README;
- before resuming, run `check` on the meta-configuration: its `same_machine`
  item tells, without running anything, whether `run` would accept to resume;
- to find the variable that differs, save the environment before the first
  `run` and compare it later: `env | sort > env-start.txt` then
  `env | sort | diff env-start.txt -` on Linux and macOS;
  `Get-ChildItem Env: | ForEach-Object { "$($_.Name)=$($_.Value)" } | Sort-Object | Set-Content env-start.txt`
  then
  `Compare-Object (Get-Content env-start.txt) (Get-ChildItem Env: | ForEach-Object { "$($_.Name)=$($_.Value)" } | Sort-Object)`
  in PowerShell on Windows.

## `analysis '...' failed for run ...`

Full message: `analysis '<name>' failed for run <runId>: <last line of the
error>`. Cause: the analysis script raised an error, or broke its contract, for
that run. Any script error stops the whole `analyze`, even with
`completeness_threshold` below 1. The complete error output, with the Python
traceback and anything the script printed, is in
`<campaign_root>/analyses-cache/logs/<name>-<runId>.log`. Frequent last lines:

| Last line | Cause and remedy |
| --- | --- |
| `TypeError: analysis script must define compute(files, parameters)` | the script has no `compute` function, or it is misspelled |
| `TypeError: compute must return a pandas.DataFrame, not ...` | return a `pandas.DataFrame`, not a dict, a list, or a number |
| `ValueError: compute must return a table with at least one column` | the returned table has no column |
| `ValueError: compute returned a duplicate column name: ...` or `compute must return non-empty text column names, not ...` | rename the columns: unique, non-empty strings |
| `ModuleNotFoundError: No module named ...` | a module missing from eqasim's environment, or a helper module placed next to the script: the script runs from a copy and cannot import it; copy the code into the script |
| `KeyError: ...` | a name absent from `files` (it must be listed in `inputs`) or a column absent from the file; check the separator (`;` for the population files) |

Remedy: try the script by hand on the archive of that run (see
[Trying a script by hand](analysis-scripts.md#trying-a-script-by-hand)), fix
it, and run `analyze` again; results already computed are reused.

## `analyses need execution.python because execution.invocation does not end with -m synpp`

Cause: the meta-configuration declares `analyses` and its
`execution.invocation` does not end with `-m synpp`, so eqasim-sa cannot
deduce which Python runs the scripts. Remedy: add `execution.python`, the
command of eqasim's interpreter, for example `python: [uv, run, --locked,
python]` or the path of the `python` of eqasim's virtual environment. See
[Which Python runs the script](analysis-scripts.md#which-python-runs-the-script).

## `analysis interpreter probe failed: ...`

Cause: before running any script, `analyze` starts the analysis interpreter
once to read the Python, pandas, numpy, pyarrow, geopandas, shapely, and pyogrio versions, and that start
failed; the message ends with the last line of its error output (for example
pandas missing, or `uv` unable to create eqasim's environment). Remedy: check
that the command of `execution.python` (or the default) works in the eqasim
folder, for example `uv run --locked python -c "import pandas"` from
`model.root`.

## Analysis declaration errors

These messages stop loading the meta-configuration; each names the analysis:

| Message | Remedy |
| --- | --- |
| `analysis 'commute' input 'trips_spatial' is not declared in outputs` | declare the output under `outputs`; after the runs, only already archived outputs can be read |
| `analysis 'commute' input 'mode_share' is an analysis; inputs must be outputs declared in outputs` | an analysis cannot read another analysis; read the archived outputs in one script |
| `analysis 'commute' input 'x' file '...' must be a .csv, .gpkg, .parquet or .geoparquet file` | scripts read `.csv`, `.gpkg`, `.parquet` and `.geoparquet` files only |
| `analysis 'commute' script '...' does not exist` | the path is relative to the YAML file (or absolute) |
| `analysis 'commute' script must be a .py file`, `... must be a regular file`, `... must not be a symlink` | point `script` at the `.py` file itself |
| `analysis name 'trips' is already an output name` | give the analysis another name |
| `analysis name 'logs' is reserved for the analyses cache logs` | give the analysis another name |
| `primary_indicator must not use analysis output 'commute'` | the primary indicator must read an archived output; keep the analysis indicator as a secondary indicator |

## `analysis cache entry ... was altered; it was removed and recomputed`

This is a warning in the `warnings` field of the `analyze` result, not an
error. Cause: a cached result under `analyses-cache/` no longer matched its
recorded SHA-256 (edited or damaged file). It was deleted and computed again
from the archives; the published analysis uses the recomputed result. Nothing
needs to be done; the whole `analyses-cache/` folder can be deleted when no
command is running.

## Analyzing on another machine

`analyze` does not need the data tree or the scratch, and never compares the
execution evidence with the analyzing machine. It needs: the campaign folder copied
back (`scp` or `sftp`), the meta-configuration with the machine paths edited
for that machine, the eqasim folder with eqasim-sa installed in its environment
and an `eqasim-sa.yml` whose `study` names the copied study (its code,
configuration, and `uv.lock` may differ from the runs: `analyze` checks the
meta-configuration against what `plan.parquet` sealed), and a data manifest
file (a small JSON file; the data tree itself is not needed). Run
`uv run eqasim-sa analyze NAME` from that eqasim folder.
`metaConfigSha256` is published provenance, not an equality constraint, so
different machine paths do not block analysis. With [analysis
scripts](analysis-scripts.md), it also needs the scripts and eqasim's Python
environment, which runs them (`uv run --locked` creates it on first use).

## Ctrl+C on Windows

The eqasim child process is started in its own process group inside a Windows Job
Object. When you press Ctrl+C, eqasim-sa's interrupt handling terminates the whole
process tree, so no descendant keeps files open in the scratch. The run is recorded
as interrupted and can be resumed with `run`.

## Unsupported filesystem

Keep `campaign_root`, `execution.scratch`, and the data on a local NTFS, APFS,
ext4, or xfs disk, or on the cluster's shared filesystem. FAT/exFAT volumes and SMB
shares are not supported for campaigns (locks and atomic publication are not
guaranteed). They are not detected either: eqasim-sa does not refuse them, so
verify where these paths live.

A campaign that several nodes use, with the SLURM backend or by hand, needs a
shared filesystem whose file locks are shared between the nodes; ask the
cluster's administrators. Without them, a command can delete the work of a live
command on another node, which it takes for a leftover. eqasim-sa does not
detect this either.

## Safety warnings

- Never modify `plan.parquet`.
- Never create, copy, or modify `runs/<runId>.parquet`.
- Do not delete locks, scratch space, or a campaign while a process or job is active.
- Do not reuse a root after changing the model, data, lockfile, or version.
- Never treat an archive alone as a complete run.

For definitions of marker, archive, scratch, and machine option, see the
[glossary](glossary.md).
