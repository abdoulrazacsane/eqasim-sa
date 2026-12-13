# Changelog

## 0.7.0 - 2026-12-13

### Changed (breaking)

When upgrading:

- In a script that reads the JSON printed by `analyze`, read `outputs.<role>`
  instead of `path` and the `<role>Path` keys.
- Before you use `plot` or the Nantes protocol renderer on an analysis published
  by an earlier version: for `grid`, `discrete_oat` and `sobol`, rerun `analyze`;
  if the runs were made by eqasim-sa 0.5.0 or earlier, `analyze` refuses them:
  make a new plan in a new `campaign_root`. A `canonical_morris` or
  `multiscramble_sobol` campaign always needs a new plan, because its plan can
  only be analyzed by the `eqasim-sa` that made it.
- A constant indicator now stops `analyze` for `sobol` too. What to do is in
  [Demonstration Sobol](docs/what-when-how-sobol.md#5-read-the-results-without-overinterpreting-them).

In detail:

- With `sobol`, `analyze` detects an indicator whose `A` and `B` outputs are
  constant with an exact test, now shared with `multiscramble_sobol`, which
  already detected it. It stops with an error that names the indicator and
  publishes no table for any indicator. On a constant such as 0.1, rounding could
  leave a tiny non-zero variance: `sobol` then published indices equal to 0, or
  huge ones when only the hybrid outputs varied. To analyze the other indicators,
  leave the constant one out of `indicators` and rerun `analyze`, without a new
  plan or run; the primary indicator of a `multiscramble_sobol` campaign is
  sealed and needs a new campaign.
- A rerun of `init` refuses formats that nothing writes any more: result files
  directly in a campaign folder (`indicators.parquet`,
  `governed-report.json`...), `.eqasim-sa-plan-<hash>.lock` and
  `.eqasim-sa-campaign-<hash>.lock` files in `campaigns/`, and
  `.<runId>.parquet.<token>.tmp` and `.backup` files.
- `analysis-generation.json` is version 9: each output is described once, under
  `outputs.<role>` (`path`, `size`, `sha256`), and a role that was not published
  is absent. The duplicate root fields `<role>Path` and `<role>Sha256`
  (`indicators`, `dispersion`, `sensitivity`, `outputSummary`,
  `convergenceEvidence`, `governedReport`, `convergence`, `rankReversals`,
  `noiseFloor`, `replicationAllocation`, `byScramble`, `diagnostics`) are
  removed, as are `rankingPath` and `rankingSha256`, which repeated
  `sensitivity`. The published tables do not change. `plot` and the Nantes
  protocol renderer refuse a version 8 manifest.
- The JSON printed by `analyze` has one shape, on success and on failure:
  `status`, `outputs`, `runs`, `indicators`, `values`, `completionRate`,
  `expected`, `completed`, `missing`, `failed`, `sensitivityMethod`,
  `inferenceStatus`, `analyses`, `warnings`, `error`. `outputs` maps each
  published role to the absolute path of its file, and is `{}` on failure. It
  replaces `path` (role `indicators`) and every `<role>Path` key
  (`dispersion`, `sensitivity`, `convergence`, `rankReversals`, `byScramble`,
  `diagnostics`, `noiseFloor`, `replicationAllocation`, `outputSummary`,
  `convergenceEvidence`, `governedReport`); a role that does not apply is
  absent instead of `null`.

### Changed

- `canonical_morris` refuses more than 1024 `levels`, with "experiment.levels
  must be an even integer greater than or equal to 4 and at most 1024". SALib
  draws the level grid as floating-point numbers, and `plan` checks that every
  drawn point lies on it: from about 10,000 levels, whether a plan was accepted
  depended on its `design_seed` ("SALib Morris sample is not on the declared
  level grid"), and very large values stopped with a memory or index error that
  did not name `levels`. At 1024 levels, the rounding stays about ten times
  below the tolerance of that check.
- `run` now refuses at once, with "meta-config changed while preparing
  execution", a configuration that was changed while it was read and then changed
  back. With SLURM, the job was submitted, then refused by its worker.

#### Internal Python API (not public)

The Python modules are internal and may change without notice.

The command line refuses the edited plans below earlier, because they no longer
match the plan rebuilt from the configuration ("plan schema, metadata, context,
designId, factors, seed, or runId mismatch"). Only a direct call to the core
analysis reaches these checks:

- `analyze` refuses a `canonical_morris` plan that seals more than 1024 levels,
  with "canonical Morris candidate definition is invalid".
- `analyze` counts the rows of a `sobol` plan before it draws the sample again.
  A plan whose sealed sample size was changed to another power of two is
  refused at once with "Sobol plan cardinality is inconsistent", unless the new
  size breaks a cap: it is then refused with "Sobol N(2D+2) must fit in signed
  int64" or for the bootstrap work cap. A size that is not a power of two of
  at least 2 is still refused with "Sobol sealed design settings are invalid".
  Before, some of them were refused for a factor without effective contrast.
- `analyze` checks the columns of a `canonical_morris` plan and counts its rows
  before it selects the trajectories again, which may be long. A plan that has
  wrong columns or a wrong number of rows as well as wrong trajectories is now
  always refused for its columns, then for its number of rows; it was refused for
  its trajectories. The messages do not change.
- The settings of each method, their limits and their reading from a
  configuration are now next to the method. The command line keeps its messages,
  and the published analyses keep their identifiers. The Python modules do
  change:
  - `analyze` takes `method` and `options`, both required, instead of
    `bootstrap_resamples`, `confidence_level`, `convergence_checkpoints` and
    `screening_top_k`. `options` is the object of the method: `GridOptions`,
    `DiscreteOATOptions`, `SobolOptions`, `CanonicalMorrisOptions` or
    `MultiScrambleSobolOptions`. The object of another method is refused with
    "`<method>` analysis requires `<class>`".
  - `MetaConfig.method_config`, with `experiment` and `options`, replaces
    `trajectories`, `levels`, `candidate_trajectories`, `design_seed`,
    `base_sample_size`, `base_sample_sizes`, `scramble_seeds`,
    `bootstrap_resamples`, `confidence_level`, `convergence_checkpoints` and
    `screening_top_k`.
  - `engine_descriptor` becomes `morris_engine_descriptor` and
    `multiscramble_engine_descriptor`.
  - A setting outside its limits raises `SettingError`, a `ValueError` with the
    `field` and the `reason`.
- A design or an analysis built directly in Python is now refused with the text
  of the configuration, without the YAML path:
  - `canonical_morris`: "trajectories must be an integer at least 2" (was
    "canonical Morris trajectories must be at least 2");
    "candidate_trajectories must be an integer strictly greater than trajectories
    and at most 500" or "candidate_trajectories exceeds canonical candidate count
    `<count>`" (was one message, with the smaller of the two limits);
    "canonical_morris pilot replication seed count ..." and "canonical_morris
    production replication seed count ..." (was "canonical Morris pilot seed
    count ..." and "canonical Morris production seed count ...");
  - `sobol`: "seeds requires at least two values for sobol" (was "Sobol seed
    requires at least two distinct values"); "base_sample_size must be a power of
    two greater than or equal to 2" (was two messages);
  - `multiscramble_sobol`: "multi-scramble Sobol allocation exceeds ..." (was
    "multiscramble_sobol allocation exceeds ..."); "multiscramble_sobol
    practical_tolerance must be ..." (was "multi-scramble Sobol
    practical_tolerance must be ..."), also when a plan is read;
  - the options of an analysis, and those that a design seals:
    `bootstrap_resamples`, `confidence_level`,
    `convergence_checkpoints`, `screening_top_k` and "completeness_threshold must
    equal 1.0" no longer start with the name of the method; the messages on
    `convergence_checkpoints` and `screening_top_k` now end as in the
    configuration, with "ending at trajectories" and "no greater than factor
    count".
- When a design built directly in Python has several mistakes, another one may be
  reported first: the settings of a method are checked together, before the size
  of the design. The command line reports the same one as before.
- When a `discrete_oat` design has several invalid factors, another one may be
  reported first: the levels of every factor are now checked before any factor
  name. The messages do not change, nor does what the command line reports.
- When a `sobol` design has several mistakes, another one may be reported first:
  a design without any factor is refused before its seeds, context and outputs
  are checked, and a single seed after its context and outputs. The messages do
  not change, nor does what the command line reports.

### Fixed

- What an interrupted `plan`, `run`, or `analyze` leaves in the campaign folder
  is repaired when the same command is run again, except after a `run`
  interrupted while it submits to SLURM (see Limits). After a closed terminal
  or a `kill`, first stop the eqasim processes that a local `run` left running.
  `plan` completes a plan that was already visible, under the new lease
  `.eqasim-sa/locks/plan.lock`; `run` deletes the unfinished archive folders of
  its runs and puts a set-aside archive back when it is the only copy;
  `analyze` removes the work of interrupted analyses from `analysis/staging/`,
  which every later `analyze` refused before. What `analyze` did not write
  there is still refused and left untouched, and the message now names it.
- An archive is never destroyed before its replacement is published with its
  completion marker, even when a signal arrives in the middle. The folders used
  meanwhile in `archives/` now name their run: `.s<runId>-<8 hex>/` and
  `.b<runId>-<8 hex>/`.
- A rerun of `init` accepts what interrupted commands leave in the study and in
  the starters' campaigns, and names the entry when it refuses one.
- `ci95_low` and `ci95_high` of `replication-dispersion.parquet` use the Student
  quantile with `n - 1` degrees of freedom instead of 1.96. For normally
  distributed values, the previous interval covered the mean in about 70, 81 and
  88% of cases with 2, 3 or 5 seeds, instead of 95%; the new one is 6.5, 2.2 and
  1.4 times as wide, also on the `grid-response` figure. The other columns do
  not change.
- `analyze` refused every `sobol` campaign with a structured factor (named
  configurations), with `Sobol sealed role, designId, context or projected value
  is invalid`. It now accepts them. Plans do not change: for an existing
  campaign, rerun `analyze`, without a new plan or run. Runs made by eqasim-sa
  0.5.0 or earlier are still refused: make a new plan in a new `campaign_root`.
- The bootstrap of `sobol` skips every constant resample. Because of rounding,
  some were kept, with indices equal to 0 or huge, and distorted the intervals of
  `sobol-indices.parquet`, `sobol-second-order.parquet` and
  `sobol-summary.parquet`. Results without a constant resample are unchanged.
  The intervals are therefore conditional on an output that varies: when
  `bootstrap_attempts` is well above `bootstrap_resamples` in
  `sobol-indices.parquet`, few rows carry the variation, and a narrow interval
  must not be read as precision.

### Documentation

- The public interface is now stated in the release compatibility page: the
  command line and its JSON, the YAML files, and the published file formats.
  The Python modules are internal and may change without notice.
- The development guide lists what a new sensitivity method touches.

### Limits

- Archive folders left by an interrupted run of 0.6.0 or earlier
  (`archives/.s<8 hex>/` and `archives/.b<8 hex>/`) are not repaired, and a
  rerun of `init` refuses them.
- The recovery does not cover a power loss, nor a network filesystem whose
  locks are not shared between the nodes that use the campaign.
- A `run` interrupted while it submits to SLURM, from the start of the
  submission intent to the end of the job journal, can need a person: every
  later `run` then refuses to submit until the scheduler has been checked. The
  troubleshooting guide gives the steps.

## 0.6.0 - 2026-12-07

### Added

- `morris-plane` draws the reference lines sigma/mu* = 0.1 and 0.5 and the
  cone sigma = mu*·sqrt(r)/2 (r = published `trajectories`; omitted with a
  note when r differs between factors of an indicator; stopped at the top of
  the diagonal when steeper than it), next to sigma = mu*.
- `canonical-morris-ranking.parquet` gains a last column,
  `sigma_over_mu_star` (`sigma / mu_star`, nullable: null when `sigma` is
  absent or `mu_star` is 0). `canonical-morris-convergence.parquet` is
  unchanged.
- `method: sobol` publishes two new tables from the same bootstrap resamples
  as `sobol-indices.parquet`, which is unchanged:
  `sobol-second-order.parquet` (role `secondOrder`: second-order index of
  every pair of factors per indicator, symmetric Saltelli (2002) estimator
  using the published first-order indices, with its bootstrap interval) and
  `sobol-summary.parquet` (role `sobolSummary`: sum of first-order indices per
  indicator, with its bootstrap interval). The second-order table is not
  published when D(D−1)/2 · N · (B+1) exceeds the 50,000,000-cell bootstrap
  work cap; the analysis still succeeds. Negative indices are published as
  they are.
- `analyze` publishes `level-summary.parquet` and
  `factor-variance-share.parquet` for `grid`, `sobol` and `multiscramble_sobol`:
  per-level summaries and the main-effect variance share (eta squared) of each
  factor, with a bootstrap interval for `sobol` only. eta squared is null when
  the observed values are all equal or fewer than two levels are observed. Both
  are sealed in the analysis manifest.
- `plot` draws a `by-level` figure for `grid`, `sobol` and `multiscramble_sobol`:
  one box per level of each factor (published quantiles and mean) with the
  factor's eta squared in the panel title. It is refused for `discrete_oat` and
  `canonical_morris`, absent from generations without the level tables, and
  skipped when no factor level is published.

## 0.5.1 - 2026-12-07

### Fixed (breaking)

- A campaign could be resumed with another `processes` value, and two runs
  with the same `runId` could then hold different populations. eqasim's
  statistical matching splits the population into one chunk per process, each
  with its own random stream: with the same seed, `processes: 1` and
  `processes: 4` match 1397 of 1488 persons to another survey person (Nantes,
  `sampling_rate: 0.001`). Execution evidence (schema 5, domain
  `eqasim-sa:execution-evidence:v5`) now records `processes`; `run` and the
  `same_machine` item of `check` refuse a campaign whose runs used another
  value (`process count changed`), and a scientific analysis requires the same
  value in every selected run. `processes` still does not enter the `runId`.
  Choose it before the first run. Campaigns whose runs carry schema 4 evidence
  are refused: prepare a new campaign.

## 0.5.0 - 2026-11-30

eqasim-sa is now used like synpp: it is installed as a dependency of the eqasim
folder and run from that folder. This release breaks the command line; there is
no compatibility layer for the old options.

### Changed (breaking)

- New project file `eqasim-sa.yml`, in the eqasim folder (the model root). It
  is to eqasim-sa what `config.yml` is to synpp:

  ```yaml
  study: ../my-study          # required; the study folder
  data_path: ../eqasim-data   # required; the eqasim input data
  model_config: config.yml    # optional; default config.yml
  scratch: ../scratch         # optional; default <study>/scratch
  invocation: [uv, run, --locked, python, -m, synpp]   # optional; this default
  ```

  Relative paths are read from the folder of the file (`/` and `\` both work
  on Windows); `model_config` is read from the eqasim folder, which is that
  same folder. The study folder name is the project name, the prefix of the
  campaign names, and must be a safe name (1 to 64 letters, digits, `.`, `_`
  and `-`, starting with a letter or a digit). An unknown key, a missing required key or a value of the wrong
  type is refused with a message naming the key and the file. Every command
  reads `./eqasim-sa.yml` from the current directory, or the file given with
  the new global option `--config FILE` (before the command). There is no
  search in parent folders. Without a project file, a command explains that it
  must run from the eqasim folder or receive `--config`, that
  `uv run eqasim-sa init` creates the file from a commented template, and
  shows a minimal file. `--version` and `--help` need no project file.
- Without a project file (`./eqasim-sa.yml`, or the file of `--config`),
  `init` creates it from a commented template and stops: no study is created
  and no data is hashed. The result has the new status `projectFileCreated`
  (exit code 0) and says what to do next: check the paths, then run
  `uv run eqasim-sa init` again, which reads the file and initializes the
  study as before. The template (UTF-8, LF, `/` in paths) explains every key
  and loads as is (`study: ../my-study`, `data_path: ../eqasim-data`,
  `model_config: config.yml`; `scratch` and `invocation` commented out). It
  ships in the wheel as `eqasim_sa/templates/project-file/eqasim-sa.yml`,
  apart from the starters. The creation never replaces anything: an existing
  entry at that path (file, folder, symbolic link, even dangling) or one that
  appears meanwhile is refused and kept, and a missing parent folder is
  refused (`cannot create project file ...: its folder ... does not exist`),
  and a write the system refuses names the project file (`cannot create
  project file ...: Permission denied`). A link whose target does not exist
  gets the same refusal from every command, never the advice to run `init`.
  `init --regenerate-data-manifest` without a project file fails and asks to
  run `init` without that option first. The template header says to run
  `init` again the same way, with `--config FILE` when the file was created
  through it, and the `init` command shown in `next` and in the messages puts
  a path between double quotes when it holds anything other than letters,
  digits, `.`, `_`, `-` and `/` (plus `\` and `:` on Windows).
- The JSON result of `init` is version 4 (`initVersion: 4`): it gains
  `projectFile`, the project file as given, and `next`, the next step after
  `projectFileCreated` (`null` otherwise).
- `init` takes every input from the project file. Its options
  `--project-name`, `--directory`, `--model-root`, `--model-config`,
  `--data-path`, `--scratch` and `--invocation` are removed; only
  `--regenerate-data-manifest` remains. A rerun works as before (unchanged,
  restored, kept, refusals): a value of the project file that the starters
  record differently is refused (`init inputs changed: <key> in
  configs/<file>`). The study and the scratch must lie outside the eqasim
  folder. A missing `model_config` names the value as written and the project
  file: `key 'model_config' in project file eqasim-sa.yml: 'my_config.yml' is
  <path>, which does not exist` (was `model-config must be a regular
  non-symlink file`).
- `init` writes `data_path` and `scratch` into the starters absolute when
  `eqasim-sa.yml` gives them absolute (on Windows, a path that starts with a
  drive, `\` or `/`), instead of a long `../../..` path; relative ones stay
  relative to `configs/` (absolute on Windows when the folder is on another
  drive, as before). A rerun compares them in that form: the same folder
  written relative after absolute, or the reverse, is refused (`init inputs
  changed: ...`).
- `show-config`, `plan`, `run`, `check`, `estimate`, `analyze` and `plot` take
  the configuration as a positional `NAME`, a file of `<study>/configs/` given
  with or without `.yml` (`01-grid` or `01-grid.yml`), instead of
  `--meta-config PATH`. An absolute path, a folder, `..` or an unknown name is
  refused; the message shows the name as typed, between single quotes
  (`configuration 'a\b' must be ...`), and lists the available
  configurations. Accented letters match whichever Unicode form the file
  name stores (macOS often saves them decomposed), and the file is read under
  its name on disk; two names that differ only by that form are refused
  (`ambiguous configuration`). The
  `--calibration-meta-config PATH` option of `check` and `estimate` becomes
  `--calibration NAME` (same resolution, repeatable). The meta-configuration
  files themselves, and their relative paths, are unchanged.
- The README written by `init` shows the new commands, the same in a POSIX
  shell, PowerShell and cmd, run from the eqasim folder:

  ```
  uv add --dev "eqasim-sa @ git+https://github.com/abdoulrazacsane/eqasim-sa@v0.5.0"
  uv run eqasim-sa init
  uv run eqasim-sa plan 00-calibration
  uv run eqasim-sa run 00-calibration
  uv run eqasim-sa plan 01-grid
  uv run eqasim-sa check 01-grid
  uv run eqasim-sa estimate 01-grid
  uv run eqasim-sa run 01-grid
  uv run eqasim-sa analyze 01-grid
  uv run eqasim-sa plot 01-grid
  ```

  The starters' comment above the machine-specific values now names
  `eqasim-sa.yml`; a rerun of `init` on a study created by 0.4 therefore lists
  the starters in `kept`.
- Runtime dependencies are compatible ranges instead of exact pins, so that
  eqasim-sa installs next to the eqasim folder's own numpy and pandas:
  `numpy>=2.3.5,<3`, `pandas>=2.3.3,<4`, `pyarrow>=23.0.1`,
  `PyYAML>=6.0.3,<7`, `submitit>=1.5.4,<2`, `matplotlib>=3.10.8,<4`,
  `scipy>=1.17.1,<2`. The lower bounds are the versions of the lock file.
  SALib stays pinned (`SALib==1.5.2`): the Morris and Sobol numerical contract
  requires exactly that version, and a range would let uv install SALib 1.6.0
  in the eqasim folder, which every `canonical_morris` and
  `multiscramble_sobol` plan and analysis would then refuse.
- Python 3.13 or later (`requires-python = ">=3.13"`, was `>=3.13,<3.14`),
  because uv refuses to add a dependency whose Python range is narrower than
  the project's. The launcher accepts any Python from 3.13 on.
- Execution evidence (schema 4, domain `eqasim-sa:execution-evidence:v4`) no
  longer records the names of the environment variables passed to eqasim
  (`environmentVariables`). The names could reveal the tools installed or the
  credentials present, and they were copied into `captured-run-set.json`. The
  environment is still covered by `environmentSha256`, one digest of all names
  and values, so a resume or a scientific analysis still refuses runs made in
  another environment; the `same_machine` refusal now says only
  `environment differs`, without naming the variables. Campaigns whose runs
  carry schema 3 evidence are refused: prepare a new campaign.

### Changed

- A rerun of `init` accepts the user's own configurations and their campaigns
  and leaves them untouched: every `.yml` file of `configs/` (the files a
  `NAME` designates, for example a copy of `01-grid.yml`), every folder under
  `campaigns/`, and the campaign folders of any safe name under
  `<scratch>/esa/`. Before, it refused them
  (`foreign content in init project: configs/04-grid-spy.yml`,
  `foreign content in init project: campaigns/<folder>`,
  `foreign content in init scratch`), so that, with `NAME` naming only files
  of `configs/`, the first configuration of one's own made every later rerun
  fail. Still refused, because they are unsafe or cannot be a configuration: a
  symbolic link; a configuration that is not a regular file of the user (a
  folder, a file with a second hard link), since `plan` and `run` seal what
  they read there; a file directly in `campaigns/`; anything inside a
  starter's campaign folder that `plan`, `run`, `analyze` and `plot` do not
  write; and an entry of `configs/` that no `NAME` can designate (another
  extension such as `.yaml`, a hidden file, a folder other than `analyses/`),
  now reported as `foreign content in init project: configs/<entry>
  (configs/ holds the .yml configurations and the analyses folder)`.
- The files that the macOS Finder and the Windows Explorer write into a folder
  the user opens are ignored and left as they are: `.DS_Store`, `._<name>`
  (AppleDouble files, on volumes that are neither APFS nor HFS+), `Thumbs.db`
  and `desktop.ini` (these two in any letter case), when they are regular
  files. Before, opening `configs/` in Finder made every later rerun of `init`
  fail (`foreign content in init project: configs/.DS_Store`), and so did the
  study folder, `campaigns/`, a starter's campaign folder or its `runs/`,
  `archives/`, `logs/`, `analysis/`, `analyses-cache/` and `figures/`
  folders, and the scratch; a study folder holding only such a file could not
  receive a new study. Opening `runs/` or an `archives/<runId>/` folder also
  stopped `run`, `check`, `estimate` and `analyze` (`invalid completion marker
  names: ['.DS_Store']`, `archive inventory does not match artifact
  manifest`), opening `analysis/` stopped `analyze` (`analysis generation has
  an invalid inventory`), and a campaign folder without a plan stopped `plan`
  (`campaign_root contains durable state without a plan`). An
  `archives/<runId>/` folder may also be opened while `analyze` or `check`
  runs: they check that the archive folder is the same folder holding the
  same archived files, no longer its modification and change times, which
  Finder updates when it writes a `.DS_Store` (before, `analyze` failed with
  `selected analysis archive changed: <archive>` when that happened at any
  time of the analysis, and `check` with `campaign snapshot changed while
  measuring disk space`). These files are
  never read, hashed or copied, and nothing sealed changes: archived files
  and analysis outputs are verified by their recorded sha256 as before, and
  an output archived as `Thumbs.db` or `desktop.ini` is still verified. Still
  refused: a symbolic link or a folder with one of these names, and anything
  eqasim-sa does not write in the hidden `.eqasim-sa/` folder of a campaign;
  the message now names that entry, so that only that file is deleted, never
  the folder: `foreign content in init campaign <campaign>:
  .eqasim-sa/.DS_Store` (was `...: .eqasim-sa` for a file directly in that
  folder) and `campaign technical directory contains foreign state:
  .eqasim-sa/.DS_Store` from `plan` (was without the entry; likewise `campaign
  transaction directory contains foreign state: .eqasim-sa/transactions/<entry>`).
  The troubleshooting guide has a new entry for these messages.
- The eqasim code fingerprint (`eqasimSourceSha256`) leaves out the files of
  Finder and Explorer, in particular the AppleDouble `._<name>.py` and
  `._<name>.java` files that macOS writes next to a source file on a volume
  that is neither APFS nor HFS+ (exFAT, FAT, some network shares) when Finder
  opens or tags it. Before, such a file counted as code, so opening an eqasim
  file from Finder after `plan` made the runs of that campaign fail with
  `eqasim source changed after context sealing`. A campaign planned while
  such a file was in the eqasim folder no longer matches its sealed
  fingerprint: plan it again under a new campaign name.
  The data folder is unchanged, because `manifest.json` seals each of its
  files: a `.DS_Store` written there after `init` still stops `run` with
  `data tree contains an extra file: .DS_Store` (see the troubleshooting
  guide).

### Fixed

- The data-manifest digest refuses JSON nested deeper than 500 levels on every
  Python version. Python 3.14 parses documents that earlier versions refused
  with a recursion error, so the refusal no longer depends on the interpreter.
- The execution evidence of a run accepts the executable recorded by the
  machine that ran it, whatever machine reads it. With Python 3.13 or later on
  Windows, a POSIX path such as `/usr/bin/python3` is no longer absolute, so
  the completion markers of a campaign run on Linux or macOS were refused as
  invalid when the campaign was read on Windows. A POSIX root path or a fully
  qualified Windows path (`C:\...` or `\\server\share\...`) is now accepted on
  every system; a bare name, `C:python` or `\python` is still refused.
- `eqasim-sa fake-run` finds its pipeline on Windows when the virtual
  environment's `Scripts` folder is not on `PATH`. It looked next to Python for
  `eqasim-sa-fake-pipeline` without the `.exe` suffix that Windows console
  scripts carry, so running `.venv\Scripts\eqasim-sa.exe fake-run` directly
  failed with `installed eqasim-sa-fake-pipeline not found`.
- Interrupting a run on Windows now waits until the descendants of the
  simulation have really exited. A Windows job counts a process as gone as soon
  as it leaves the job, before it has finished exiting and released its files,
  so eqasim-sa could go on to clean the scratch while a killed process still
  held files in it. eqasim-sa now holds a handle on each process of the job
  before terminating it, and on each process still listed right after (one
  started just before the termination), and waits for each of them; a process
  still running 60 s later stops the run with `process tree state is unknown`.
  One narrow case remains: a process started between the listing and the
  termination that has already left the job when it is listed again is only
  known to have left the job.
- Interrupting a run on macOS no longer fails with `[Errno 1] Operation not
  permitted` instead of stopping as interrupted. macOS refuses to signal a
  process group whose only members are zombies (an eqasim process that has
  exited but is not yet reaped), and eqasim-sa took that refusal for an error.
  It now waits for such a group to empty; a group still there 60 s after
  `SIGKILL` stops the run with `process tree state is unknown`.

## 0.4.4 - 2026-11-25

### Fixed

- On Windows, `init` (and every other file stability check) no longer fails
  with `data entry changed while opening: <file>`. Windows updates a file's
  change time (`st_ctime`) when the file is merely opened or read, so the path
  and the opened handle reported different values for an unchanged file. The
  change time is no longer compared on Windows; volume, file id, size and
  modification time still are. Nothing changes on Linux and macOS.
- `run` works with synpp 1.7.0, which the official eqasim-france now requires
  (`synpp>=1.7.0`). synpp 1.7.0 reads a configuration override as
  `--config KEY VALUE` and refuses the `--KEY VALUE` form of synpp 1.6, so
  every run failed with `RuntimeError: Config path already provided`. Before
  executing, eqasim-sa now asks the model's interpreter for its synpp version
  and writes the overrides in the form that version reads: `--config KEY VALUE`
  from 1.7.0 on, `--KEY VALUE` before. Both versions convert the value to the
  type already written in `config:`, so a run sets the same configuration
  either way. An `execution.invocation` that does not end with `-m synpp`
  cannot be asked and is assumed to run synpp 1.7.0 or later.

## 0.4.3 - 2026-11-24

### Changed

- The starters written by `init` declare every output eqasim's
  `synthesis.output` stage writes for the eqasim configuration given with
  `--model-config`: the six CSV tables (`persons`, `households`, `activities`,
  `trips`, `vehicle_types`, `vehicles`) when `output_formats` contains `csv`,
  the six `<table>_parquet` when it contains `parquet`, the four
  `<table>_spatial` when it contains `gpkg` or `geoparquet` (eqasim's default
  `output_formats` is `[csv, gpkg]`), and `legs` and `pt_legs` when
  `mode_choice` is true; then, as before, `age`, `distance` and `nbr_vehicle`.
  Before, they declared only `persons`, `households`, `trips`, `activities` and
  `activities_spatial`. A comment above `outputs` names the `output_formats`
  and `mode_choice` used. Every declared file is archived for every run, and
  the spatial files are large at high sampling rates: remove the outputs you
  do not need. A rerun of `init` after a change of `output_formats` or
  `mode_choice` keeps the existing starters and lists them in `kept`.

### Documentation

- New guide "Archiving the output of another pipeline step" (English and
  French), linked from the documentation index, the YAML reference and the
  analysis-script guide: to keep the result of an eqasim step that writes
  nothing to `output_path` (for example `synthesis.population.enriched`), add
  a small export stage of your own to the eqasim folder and to `run:`, and
  declare its file under `outputs`. eqasim-sa itself is unchanged: it still
  archives only declared files of `output_path` and never reads the synpp
  cache.

## 0.4.2 - 2026-11-24

### Added

- Every file eqasim's `synthesis.output` stage writes is a known output, with
  its default `file`: `persons_parquet`, ..., `vehicles_parquet`
  (`{prefix}<table>.parquet`, needs `parquet` in `output_formats`);
  `activities_spatial`, `homes_spatial`, `commutes_spatial`, `trips_spatial`
  (`{prefix}<table>.gpkg` when `output_formats` contains `gpkg`, otherwise
  `{prefix}<table>.geoparquet`); `legs` and `pt_legs` (`{prefix}<name>.csv`,
  separator `;`, written only when `mode_choice` is true). Loading refuses a
  spatial output when `output_formats` has neither `gpkg` nor `geoparquet`
  (`output 'homes_spatial' needs gpkg or geoparquet in output_formats of ...;
  add one`), `legs` or `pt_legs` without `mode_choice` (`output 'legs' is
  written only when mode_choice is true in ...`), and a `.parquet` or
  `.geoparquet` file whose format is missing from `output_formats`.
- `show-config` follows each output `file` with a comment naming the file for
  the eqasim `output_prefix` (`file: '{prefix}persons.csv'  #
  nantes_persons.csv`); the printed file still loads to the same campaign.
- Analysis scripts may take `.parquet` and `.geoparquet` inputs, copied
  unchanged.

### Changed

- BREAKING: `separator` applies only to `.csv` files. It is no longer filled in
  nor printed by `show-config` for another file, and declaring it on one stops
  loading with `separator applies only to .csv files (output '<name>')`. The
  sealed declaration of a non-CSV output is unchanged, so existing plans keep
  their identity.
- Without `output_formats` in the eqasim configuration, eqasim-sa now checks
  outputs against eqasim's default `[csv, gpkg]` (before, nothing was checked).
- The starters declare `activities_spatial: {}` instead of its explicit file.
- Installation is documented from a clone of the repository (or the "Source
  code" archive of a release) with `uv sync --locked`, which installs exactly
  the versions of `uv.lock`. `uv tool install` is no longer documented.
- On a Python other than 3.13, `eqasim-sa` now tells to run
  `uv sync --locked --python 3.13` in the eqasim-sa folder.

### Removed

- Releases no longer carry `constraints.txt`.

## 0.4.1 - 2026-11-24

### Added

- The `eqasim-sa` command first checks that it runs on Python 3.13. Started
  from another Python (for example a uv tool environment whose interpreter
  link now points to another version), it prints `eqasim-sa requires Python
  3.13, but this environment runs Python X.Y.Z (...)` with the reinstall
  command and exits with code 1, instead of failing inside a compiled
  dependency (`No module named 'pyarrow.lib'`).
- Each GitHub release carries `constraints.txt`, the runtime dependency
  versions of `uv.lock`; `uv tool install --constraints <url> ...` installs
  exactly the tested versions.

### Changed

- The `test` extra declares `cloudpickle` and `pillow`, which the tests import
  directly, at the versions already locked.

## 0.4.0 - 2026-11-23

Entries marked BREAKING change a file format, an identity, a JSON field, or a
message that scripts may rely on. Plans, markers, archives, and analyses
written by earlier versions are not read: plan and run the campaigns again.

### Added

- `eqasim-sa plot --meta-config PATH [--figure NAME ...]` draws, from the
  published analysis generation and after checking the sha256 of every
  published output it reads, only the figures valid for the campaign's method
  and its published tables (`output-summary`, `grid-response`, `oat-effects`,
  `sobol-indices`, `morris-plane`, `morris-convergence`,
  `morris-rank-reversals`, `morris-noise-floor`, `multiscramble-indices`,
  `multiscramble-convergence`, `multiscramble-by-scramble`). It writes PNG
  files and `figures.json` to `figures/<generationId>/` in the campaign folder;
  the figures are not part of the sealed generation and nothing is written
  under `analysis/`. Figure text is in English, the inference status is
  stamped on each figure, and long axis labels are wrapped inside the axes.
  An error is printed on standard error, without a JSON envelope.
- Analysis scripts: a new optional `analyses` block declares Python scripts
  (`script`, relative to the meta-configuration or absolute; `inputs`, archived
  `.csv` or `.gpkg` outputs; optional `category`, `simulated`, `references`)
  whose `compute(files, parameters)` returns a `pandas.DataFrame`. The table is
  an analysis output that `tv_distance`, `share`, and `value` read like an
  output. `analyze` runs the scripts read by indicators, after the runs and
  without eqasim, synpp, cache, or data, with eqasim's interpreter (new
  `execution.python`; by default `execution.invocation` without its final
  `-m synpp`, or `uv run --locked python` without an `execution` block), on
  copies of the archived files, `execution.workers` at a time. Results are
  cached in `analyses-cache/` under a fingerprint of the script, the inputs,
  the run parameters, and the Python environment (versions of Python, pandas,
  numpy, pyarrow, geopandas, shapely, and pyogrio, and the eqasim lockfile);
  an altered cache entry is recomputed and reported in the new `warnings`
  field of the `analyze` result. A script error fails the whole analysis and
  its log is kept in `analyses-cache/logs/`. Scripts can be added after the
  runs, for example on another computer after copying the campaign folder
  back. A `primary_indicator` cannot read an analysis output, and default
  indicators ignore them. `check` does not run scripts: its smoke runs skip
  the indicators that read analysis outputs. See `docs/analysis-scripts.md`.
- `analyze` result: new `analyses` field, `{name: {"computed": n, "cached":
  m}}` per analysis read by an indicator, also present with `warnings` in a
  failed result.
- `eqasim-sa show-config META_CONFIG` validates a meta-configuration and
  prints it as YAML with every default applied (paths as written, and
  `execution.python` when it derives from `execution.invocation`). An invalid
  file prints the error on standard error and exits with code 1, without a
  JSON envelope.
- `eqasim-sa --version` (prints `unknown` when the package metadata is
  missing).
- `check` items `backend`, `path_length` (uses the real campaign name, reads
  `LongPathsEnabled` read-only on Windows, and suggests a shorter scratch only
  when one would fit), and `same_machine`. `check` now has nine items.
- Platform layer for Windows 10+, macOS 13+, and Linux with Python 3.13 via uv
  and no administrator rights (locks, atomic replace, fsync, links,
  process-tree supervision with a Windows Job Object, explicit UTF-8 text
  I/O). The test suite has been run on Linux only; Windows and macOS
  verification is pending until the CI workflow has run. A CI
  workflow runs the tests on Ubuntu, macOS, and Windows. The `slurm` backend
  remains Linux only and is refused early by `check` and `run` elsewhere. On
  Windows without long paths no scratch fits eqasim's own cache, so a real
  eqasim run needs an administrator to enable `LongPathsEnabled` once; `check`
  reports it before any run.
- Named structured-list factors for Grid, demonstration Sobol, and
  multi-scramble Sobol: plans store readable labels while the resolved ordered
  lists determine `runId` and the execution snapshot; aliases and malformed
  payloads are refused. A plan with structured factors has plan schema v3 and
  seals `structuredFactorsVersion: 1` and `structuredFactors`. Discrete OAT
  and canonical Morris refuse structured factors (their nominal order has no
  adjacent or probability-space meaning).
- The project is distributed under GPL-2.0-only, with contribution guidance in
  English and French.
- Releases are published on GitHub only: pushing a `v*` tag runs
  `.github/workflows/release.yml` (lockfile check, tests, build, wheel content
  check) and creates the GitHub release with the wheel and the sdist attached.

### Changed

- BREAKING: eqasim-sa runs the official, unmodified eqasim and no longer needs
  Git. `model.root` is any eqasim folder (clone, copy, or archive); eqasim-sa
  never calls `git`. The eqasim code is identified by a content fingerprint
  (`*.py`, `*.java`, `pom.xml`, `pyproject.toml`, `uv.lock` under
  `model.root`, LF-normalized; hidden folders, `__pycache__`, virtual and conda
  environments, the eqasim `working_directory` and `output_path`, and links
  are ignored), checked again before every run. `model.config` is required and
  read relative to `model.root` (or absolute); `init --model-config` defaults
  to `config.yml`. synpp runs the `run:` list of the eqasim configuration
  unchanged; a known output left at its default file whose stage is missing
  from `run:` is refused at load time (add `analysis.synthesis.population` to
  the official `config.yml` for `age`, `distance`, `nbr_vehicle`, ...). The
  synpp probe of `check` runs the invocation with `-m synpp` replaced by
  `-c "import synpp"`.
- BREAKING: simplified meta-configuration format; files in the previous format
  are refused, and an unknown key error lists the keys allowed at its level.
  Root keys are `campaign`, `campaign_root`, `charter`, `model`, `experiment`,
  `parameters`, `analysis`, `outputs`, `analyses`, `indicators`, `execution`,
  and `calibration`. `model` holds `root`, `config`, `data_manifest`, and an
  optional `lockfile`. Simulation seeds are always written in
  `experiment.seeds` (replications for Grid, discrete OAT, and canonical
  Morris; the support of the `seed` factor for Sobol and multi-scramble Sobol,
  which also requires `experiment.seeds_provenance`); a `seed` parameter is
  refused. A parameter may be a plain list (`sampling_rate: [0.001, 0.002]`);
  a scientific charter still requires `values` with `distribution`.
  Infrastructure options live in `execution.machine_options`. Defaults:
  `campaign_root` `../campaigns/<campaign>`, `model.lockfile`
  `<model.root>/uv.lock`, `design_seed` derived from the campaign name,
  `completeness_threshold` `1.0`, `bootstrap_resamples` 999 and
  `confidence_level` 0.95 for the methods that use them, and, when `execution`
  is present, `backend` local, `workers` 1, and the `uv run --locked python -m
  synpp` invocation. The `init` starters use these defaults and are much
  shorter.
- BREAKING: `outputs` replaces `artifacts`. At least one output is required;
  each accepts `file`, `separator`, `category`, `simulated`, and `references`,
  with defaults for the twelve known eqasim outputs. Each declared file is
  archived byte for byte as `<name><suffix>` with its `sourcePath` in the run
  manifest; only the name, `file`, and `separator` are sealed in the plan
  (`outputsDeclaration`). CSV outputs are read as text (a first column with an
  empty header is dropped) and numbers are parsed explicitly.
- BREAKING: indicators are `tv_distance`, `share` (`share(output, category)`),
  and `value` (`value(output, column[, column=value])`); each `indicators`
  entry has one key. `share.category` and `where` values must be quoted YAML
  strings. Without an `indicators` block, `tv_distance` is computed for every
  output that has references, against each of them. Custom indicator plugins
  are removed: compute custom quantities in an analysis script or in an eqasim
  analysis stage read with `value`.
- BREAKING: the plan seals the eqasim configuration as `modelDocument` (its
  canonical form without the machine-only keys and `random_seed`). `analyze`
  checks the meta-configuration against the sealed plan, so editing the eqasim
  code, configuration, or `uv.lock` after the runs does not block it, while
  `run` refuses to resume with a message naming what changed (`eqasim config
  changed since plan`). Editing a machine-only key such as `data_path` or
  `processes` changes neither the plan nor the resumption.
- BREAKING: identity and file versions. Context descriptor key
  `eqasimSourceSha256` (domain `eqasim-sa:context:v3`) replaces the eqasim
  commit; execution evidence uses `modelSourceSha256` (schema 3, domain
  `eqasim-sa:execution-evidence:v3`); indicator definitions use domain
  `eqasim-sa:indicator-definition:v4` (an analysis output is described by
  `{name, analysis, inputs, separator}`); the software identity domain is
  `v2`; the analysis manifest is version 8 with `provenance.analyses` and
  `provenance.analysisEnvironments`; `captured-run-set.json` is schema
  version 2 with per-run `analyses` records; analysis results use the
  fingerprint domain `eqasim-sa:analysis-result:v1`. Identities no longer
  depend on line endings (CRLF normalized to LF for the lockfile, the data
  manifest, and the software and indicator identities), and `init` writes a
  `.gitattributes`.
- BREAKING: every command prints its JSON response on one line with sorted
  keys.
- BREAKING: `check` items set `error` only for `failed` and `warning`;
  `passed` and `skipped` items explain themselves in `note` (`path_length`
  gives its estimate there, `same_machine` its skip reason). With `--smoke`,
  `elapsedSeconds` is the duration of the whole command, smoke runs included.
- BREAKING: a failed `estimate` reports `null`, not `0`, for
  `designPositions`, `runs`, `calibrationRuns`, `estimatedDiskBytes`, and
  `estimatedScratchBytes`. Grid now fills `formula` (`R*prod(L)`) and
  `formulaInputs` (`{"R": seeds, "L": {parameter: number of values}}`) like
  the other methods; both are `null` only in a failed result.
- BREAKING: `estimate` and the `diskSpace` item of `check` without any
  completed calibration run say `no completed calibration run yet: run
  campaign <campaign> first` when no calibration is referenced, or `... run
  the calibration campaign <campaign> first` (`one of the calibration
  campaigns ...` when several are referenced).
- BREAKING: plain `method: sobol` remains a noninferential demonstration (the
  generated `03-sobol.yml`); its inference status is renamed
  `legacy_noninferential` -> `demonstration_noninferential`, and "historical
  Sobol" is now "demonstration Sobol" in the documentation.
- Rerunning `init` on a project, even after plans, runs, analyses, and
  figures, returns `unchanged`. Only the values `init` fills in a starter are
  compared, textually (`model.root`, `model.config`, `model.data_manifest`,
  `execution.scratch`, `execution.invocation`,
  `execution.machine_options.data_path`, `campaign`, `campaign_root`); a
  difference is refused with `init inputs changed: <key> in configs/<file>`.
  Otherwise an edited starter or README is kept and listed in the new `kept`
  field; a missing one is recreated, once every check has passed, and listed
  in `restored`. A rerun accepts the starters' campaign folders and their
  content (archives following the outputs of the starters as they are on
  disk, `figures/`), `configs/analyses/` (files and subfolders, no symbolic
  links, content not read), and the `collected/` folder a failed run leaves in
  its scratch attempt; any other entry in `configs/` or `campaigns/` is refused, for
  example `foreign content in init campaign <campaign>: <entry>`.
  `--regenerate-data-manifest` passes the same checks, then replaces only
  `manifest.json`.
- `init`: on Windows, a model, data, or scratch folder on another drive is
  written as an absolute path in the starters. The generated README names the
  actual `--model-config`, states the starters' `workers: 2`, and explains
  which machine-specific values a rerun compares and how to move a project to
  another machine. The comment above the machine block of each starter says
  which values `init` fills in, and that `workers` and
  `machine_options.processes` may be changed freely.
- Worker layout shortened to `<scratch>/esa/<campaign>/w<slot>/c<12 hex>/`.
  Windows reserved names, trailing dots or spaces, case-only collisions, and
  campaign names over 64 characters are refused on every operating system.
- `run` refuses to resume a campaign whose completed runs carry different
  execution evidence. `same_machine` names the environment variables added or
  removed since the first runs (names only, never values), or says `same
  variable names, some values differ`.
- `VIRTUAL_ENV` (eqasim-sa's own environment) is no longer passed to eqasim,
  the synpp probe, analysis scripts, or the analysis interpreter probe, and is
  no longer part of the `same_machine` environment identity, so uv no longer
  warns that it does not match eqasim's `.venv`.
- Clearer errors:
  - a missing file is named instead of a raw `[Errno 2]` error by every
    command that reads a meta-configuration: `meta-config not found: <path>`
    (as given on the command line), `model.config not found: <value> (a
    relative path is read from model.root)`, and likewise `model.root`,
    `model.data_manifest`, `model.lockfile`, and `calibration meta-config`;
  - a meta-configuration, a calibration meta-configuration, or an eqasim
    configuration that is not valid YAML stops with `cannot parse meta-config
    <path>: <error>` (or `model.config`, `calibration meta-config`), and
    `init` with `init cannot parse configs/<file>: <error>`, the error giving
    its line, column, and cause (`ParserError at line 9, column 11: expected
    ',' or ']', but got '<stream end>'`);
  - `check` and `estimate` before `plan` say `campaign <campaign> has no plan
    yet: run plan first`.
- BREAKING: errors about a declared output say `output '<name>'` instead of
  `artifact '<name>'` (for example `output 'age' is missing declared column
  'x'`), and archive integrity errors say `archived file` instead of
  `archive artifact`.
- The internal `fake-run` and `eqasim-run` commands no longer appear in
  `eqasim-sa --help`; they are documented in the development guide only.
  `init --help` no longer mentions Nantes.

### Removed

- BREAKING: all backward compatibility with earlier formats: legacy scientific
  plans (`canonical_morris` and `multiscramble_sobol` design v1 and v2; only
  design v3 is read); plans, markers, and archives that identify eqasim by its
  commit (`eqasimCommit`, `modelCommit`) or archive outputs as Parquet;
  completion markers without a version or at v1 (only v2 markers bound to an
  archive manifest); execution evidence schema v1; the SLURM active-job
  journal v1 and the `<campaign>/.submitit` directory; the
  `.eqasim-sa-analysis` analysis state directory (only `analysis/` remains);
  flat analysis outputs at the campaign root; analysis manifest v6 (only
  immutable generations are read); the tolerance of `init` for `.submitit`,
  `.eqasim-sa-tmp`, and `.eqasim-sa-run-locks` in a campaign; and the
  `charter.legacy` flag (a missing charter still means a demonstration
  charter).
- `verify_release_wheel.py` at the repository root (now
  `.github/scripts/verify_release_wheel.py`, run by the release workflow) and
  the release-evidence and platform-verification pages.
- BREAKING: `method: morris` ("historical Morris") and its
  `morris-ranking.parquet` output; a configuration using it is refused. Use
  `discrete_oat` (adjacent-level demonstration) or `canonical_morris`
  (scientific screening).

### Fixed

- Commands could hang at exit after printing their result; Arrow reads
  (Parquet and CSV) no longer use worker threads.
- A failed `init` reports the real `elapsedSeconds`.

### Documentation

- English and French guides updated for all the changes above, including a
  guide to writing analysis scripts, the figures, the real scratch layout,
  the nine `check` items, what can be deleted and when, and the rules of an
  `init` rerun.

## 0.3.0 - 2026-08-21

- Keeps `init` demonstration-only. Its calibration, Grid, discrete OAT, and
  single-scramble Sobol starters validate plumbing but support no inferential or
  decision claim.
- Keeps historical `method: morris` and `method: sobol` plans readable as
  demonstration or legacy noninferential provenance. This release performs no
  semantic migration and adds no compatibility shim.
- Supports scientific canonical Morris only for screening, using plan schema v2
  and canonical Morris design metadata v1.
- Supports scientific multi-scramble Sobol only for factor prioritization (FP)
  or factor fixing (FF), using plan schema v2 and multi-scramble Sobol design
  metadata v1 with independent scrambles.
- Publishes analysis manifest v6, explicit inference statuses, convergence
  evidence, and governed reports. Scientific evidence remains conditional on
  declared stopping and robustness work; this release never auto-authorizes a
  claim.
- Documents and tests exact method, objective, stochastic, charter, schema, and
  package boundaries in English and French.
- Keeps `protocols/nantes-scientific/` as repository-only protocol material.
  Fake/test-harness rendering and refusal checks are not evidence that any real
  Nantes campaign was planned, simulated, analyzed, or executed.

There is no semantic migration from historical plans to scientific plans and no
claim that the Nantes protocol has been executed.
