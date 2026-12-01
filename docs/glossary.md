# Glossary

**English** | [Français](../docs-fr/glossary.md)

| Term | Definition |
| --- | --- |
| **Project file** | `eqasim-sa.yml`, in the eqasim folder (the model root): names the study folder, the data, and optionally the eqasim configuration, the scratch, and the synpp command. Every command reads it from the current directory or from `--config FILE`, as synpp reads `config.yml`. When it is absent, `init` creates it from a commented template. |
| **Study** | The folder named by `study` in the project file and created by `init`: `configs/`, `campaigns/`, `manifest.json`, README. Its name is the project name, the prefix of the campaign names. |
| **Meta-configuration** | The single YAML file that describes one campaign; omitted keys take default values, and `show-config` prints the complete resolved file. Commands name it by its file name in `<study>/configs/`, with or without `.yml`. |
| **Starter** | One of the four demonstration meta-configurations that `init` writes in `configs/` (`00-calibration.yml`, `01-grid.yml`, `02-discrete-oat.yml`, `03-sobol.yml`); French: *fichier de départ*. An edited starter is kept on an `init` rerun as long as the values `init` fills in are unchanged. |
| **Campaign** | Durable collection described by a meta-configuration and stored under its `campaign_root` folder, by default `../campaigns/<campaign>`. |
| **Target** | Campaign whose design is to be run and analyzed, as opposed to resource calibration. A generated target is still a demonstration unless it satisfies a scientific contract. |
| **Demonstration campaign** | Small campaign that validates configuration, execution, storage, and analysis plumbing; it cannot support inferential or decision claims. |
| **Scientific campaign** | Campaign with a declared decision setting, uncertainty model, estimand, budget, convergence criteria, and robustness checks. |
| **Screening** | Identifies factors that must remain under consideration; it neither estimates variance shares nor proves that a factor can be fixed. |
| **Factor prioritization (FP)** | Identifies which factor should be learned more accurately first to reduce expected output uncertainty. |
| **Factor fixing (FF)** | Identifies a factor that can be fixed within a declared practical tolerance, including all interactions. |
| **Discrete OAT** | `method: discrete_oat`; adjacent numeric levels and local normalized effects. It is a demonstration design, not canonical Morris. |
| **Canonical Morris** | `method: canonical_morris`; unit-probability trajectories with common Delta and declared transforms. Supported only for scientific screening. |
| **QMC scramble** | One independently randomized Sobol low-discrepancy sequence. Uncertainty evidence requires several independent scrambles, not row bootstrap within one scramble. |
| **Multi-scramble Sobol** | `method: multiscramble_sobol`; scientific FP/FF analysis using independent declared QMC scrambles and between-scramble Student-t uncertainty. |
| **Conditional mean** | Canonical-Morris target `E_seed[Y|X]`, estimated by at least two simulator-seed replications with CRN within each trajectory. |
| **Intrinsic variance / noise floor** | Pointwise unbiased variance across simulator-seed replications, in squared indicator units; it is reported descriptively and does not replace trajectory uncertainty. |
| **Pilot allocation** | Immutable canonical campaign that estimates a replication requirement and recommends a separate production campaign/root. |
| **Finite seed nuisance** | Finite support of the `seed` factor in multi-scramble Sobol, declared in `experiment.seeds` with `experiment.seeds_provenance`. Its indices are diagnostic, non-actionable, and do not identify unrestricted intrinsic noise. |
| **Resource calibration** | Preliminary campaign that measures runtime, durable bytes, and worker cache; it does not tune scientific parameters. |
| **Design / experimental design** | Rules for generating Grid, trajectory, or Sobol positions. The sealed file is `plan.parquet`. |
| **Design position** | Statistical row in the plan. Multiple positions may refer to the same run. |
| **`designId`** | Stable 32-character hexadecimal identifier for a design position. |
| **Run** | Unique execution of a resolved eqasim configuration with a seed. |
| **`runId`** | Stable 32-character hexadecimal identifier for the canonical configuration and seed. |
| **Seed** | Integer injected as `random_seed`, declared in `experiment.seeds`; depending on the method, it represents a replication or a Sobol factor named `seed`. |
| **Worker** | Local or SLURM slot that sequentially processes a batch of runs and owns its exclusive cache. |
| **Machine option** | Infrastructure value under `execution.machine_options`, applied only at execution time, outside the design and outside the `runId`. |
| **Output** | File written by eqasim for each run and kept by eqasim-sa, declared under `outputs` with its `file` and, for a `.csv` file, its `separator` (defaults exist for the known eqasim outputs: every file of eqasim's `synthesis.output` stage and the six `analysis_population` tables) and, for indicators, its class column (`category`), simulated column (`simulated`), and reference columns (`references`). |
| **Indicator** | Number computed from the outputs of one run, which the analysis studies: `tv_distance` (total variation distance between simulated and reference distributions), `share` (proportion of one class), or `value` (one number read in a table). |
| **Analysis script** | Python file declared under `analyses` whose `compute(files, parameters)` function turns the archived files of one run into a table, the *analysis output*, read by indicators like an output. `analyze` runs it with eqasim's interpreter and caches its results in `analyses-cache/`. |
| **Analysis generation** | The set of files published by one `analyze`, under `analysis/generations/<generationId>/`; `analysis-generation.json` at the campaign root names the selected generation. `plot` draws its figures under `figures/<generationId>/`. |
| **Backend** | Batch execution mechanism, `local` or `slurm`. |
| **eqasim code fingerprint** | SHA-256 of the eqasim code files (`*.py`, `*.java`, `pom.xml`, `pyproject.toml`, `uv.lock`, but not the AppleDouble `._<name>` files of macOS) under `model.root`, independent of Git; it identifies the eqasim code in the `contextHash`. |
| **`contextHash`** | Domain-separated SHA-256 of the eqasim code fingerprint, manifest, lockfile, and `eqasim-sa` version. |
| **Manifest** | `manifest.json`, a sorted inventory of data files with sizes and SHA-256 hashes, produced by `init`. |
| **Marker** | `runs/<runId>.parquet`, published last and the only recognized proof of completeness. |
| **Archive** | `archives/<runId>/` directory containing a byte-for-byte copy of every declared output file of the run, named `<output name><extension>`. |
| **Scratch** | Temporary storage for caches and worker attempts; it is disposable and does not prove completeness. |

See [Workflow and results](workflow-and-results.md) for the formats and
[Parameters and methods](parameters-and-methods.md) for their scientific role.
