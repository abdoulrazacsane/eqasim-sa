# Nantes Scientific Protocol Ledger

This folder is an example scientific campaign: a canonical Morris screening
followed by multi-scramble Sobol factor prioritization and factor fixing, as
one study (Nantes) wrote it. Use it as a model for authoring your own
scientific protocol; it is not part of the installed package.

These study-authored files are not `eqasim-sa init` templates. They declare
intended campaigns but make no execution, planning, simulation, or analysis
claim. Every phase has an immutable campaign name and a distinct root.

| Phase | File | Gate | Structural positions | Budget |
| --- | --- | --- | ---: | ---: |
| Canonical Morris pilot | `01-canonical-morris-pilot.yml` | Machine paths | `24 * (2 + 1) * 2 = 144` | 1600 less 10% reserve = 1440 |
| Canonical Morris production | `02-canonical-morris-production.yml` | Valid pilot root with a recommended allocation | `24 * (2 + 1) * R`; at `R <= 20`, at most 1440 | 1600 less 10% reserve = 1440 |
| Factor prioritization | `03-multiscramble-fp.yml` | Complete, converged conditional screening root | `4 * 32 * (2 * 3 + 2) = 1024` | 1280 less 20% reserve = 1024 |
| Factor fixing | `04-multiscramble-ff.yml` | Complete, converged conditional screening root | `4 * 64 * (2 * 3 + 2) = 2048` | 2560 less 20% reserve = 2048 |

The pilot and production use the same 24-trajectory geometry. The pilot's two
replications provide the variance evidence used to choose only `R` in `[2, 20]`;
its `replication-allocation.json` does not provide production seeds. The
preregistered production seed pool is `[45001, ..., 45020]`, and production uses
exactly its first `R` seeds.

Both numerical factors, `matching_minimum_observations` and
`matching_minimum_age`, are conservatively retained in FP and FF because
screening cannot justify fixing a factor. The third Sobol dimension is the
finite simulator-seed nuisance. FP and FF are blocked until a valid production
screening root supplies complete, converged conditional evidence for both
retained factors.

## Platforms

The protocol is rendered and run the same way on Windows, macOS, and Linux. The
`eqasim-sa` commands are the same in a POSIX shell, PowerShell and cmd. The
rendering examples below are Bash; on Windows, run them from Git Bash, or write
the same command on one line with absolute paths in PowerShell or cmd. On
Windows, `execution.scratch` must be very short (for example `C:\esa`), and
because eqasim's own cache creates relative paths of up to 231 characters,
Nantes cannot fit in 260 characters unless Windows long paths
(`LongPathsEnabled`) are enabled by an administrator once; `check` fails early
with an explanation otherwise. A campaign runs on a single machine; render the
machine paths again on each machine that runs or analyzes it. See
[Troubleshooting](../../docs/troubleshooting.md#path_length-check-fails-on-windows).

## Rendering

`render_protocol.py` is the only documented rendering path. It structurally
loads and dumps YAML, requires every machine path, and refuses to overwrite an
existing output. The examples assume the layout of the
[getting-started guide](../../docs/getting-started.md): `$ROOT` contains
`eqasim-france/` (the eqasim folder, with its `eqasim-sa.yml` and eqasim-sa
installed in its environment), `eqasim-data/`, the study `my-study/` written by
`eqasim-sa init`, and this source tree `eqasim-sa/` at the installed version.
Run them from the eqasim folder, whose environment provides the modules the
renderer imports.

`eqasim-sa` names a configuration by its file name in `<study>/configs/`, so
render every phase into that folder: the output file name, without `.yml`, is
the `NAME` given to `check`, `plan`, `run` and `analyze`. Use an absolute,
phase-specific `--campaign-root`:

```bash
ROOT="$(cd .. && pwd -P)"
uv run python "$ROOT/eqasim-sa/protocols/nantes-scientific/render_protocol.py" \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/01-canonical-morris-pilot.yml" \
  "$ROOT/my-study/configs/canonical-morris-pilot.yml" \
  --model-config "$ROOT/eqasim-france/config_nantes_sa.yml" \
  --model-root "$ROOT/eqasim-france" \
  --data-manifest "$ROOT/my-study/manifest.json" \
  --lockfile "$ROOT/eqasim-france/uv.lock" \
  --scratch "$ROOT/my-study/scratch" \
  --data-path "$ROOT/eqasim-data" \
  --campaign-root "$ROOT/my-study/campaigns/canonical-morris-pilot"
```

For production, add the pilot campaign root; the renderer reads and hashes the
allocation itself and derives `R` and the first `R` preregistered seeds:

```bash
uv run python "$ROOT/eqasim-sa/protocols/nantes-scientific/render_protocol.py" \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/02-canonical-morris-production.yml" \
  "$ROOT/my-study/configs/canonical-morris-production.yml" \
  --model-config "$ROOT/eqasim-france/config_nantes_sa.yml" \
  --model-root "$ROOT/eqasim-france" --data-manifest "$ROOT/my-study/manifest.json" \
  --lockfile "$ROOT/eqasim-france/uv.lock" --scratch "$ROOT/my-study/scratch" \
  --data-path "$ROOT/eqasim-data" \
  --campaign-root "$ROOT/my-study/campaigns/canonical-morris-production" \
  --pilot-campaign-root "$ROOT/my-study/campaigns/canonical-morris-pilot"
```

For FP, use the production screening campaign as evidence; FF uses the same
command with template `04-multiscramble-ff.yml` and its own output
(`configs/multiscramble-ff.yml`) and root:

```bash
uv run python "$ROOT/eqasim-sa/protocols/nantes-scientific/render_protocol.py" \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/03-multiscramble-fp.yml" \
  "$ROOT/my-study/configs/multiscramble-fp.yml" \
  --model-config "$ROOT/eqasim-france/config_nantes_sa.yml" \
  --model-root "$ROOT/eqasim-france" --data-manifest "$ROOT/my-study/manifest.json" \
  --lockfile "$ROOT/eqasim-france/uv.lock" --scratch "$ROOT/my-study/scratch" \
  --data-path "$ROOT/eqasim-data" \
  --campaign-root "$ROOT/my-study/campaigns/multiscramble-fp" \
  --screening-campaign-root "$ROOT/my-study/campaigns/canonical-morris-production"
```

The renderer verifies the manifest path and SHA-256 rather than accepting a
caller-supplied digest. Each upstream root must contain a regular, non-symlink
`plan.parquet` whose canonical Morris design and context descriptor match this
protocol and the current model, manifest, lockfile, and `eqasim-sa` version. It
rejects symlink traversal, malformed evidence, capped or infeasible allocations,
out-of-range `R`, incomplete or unconverged screening, unresolved markers, and
model configurations that contradict these exact fixed values:
`sampling_rate: 0.001`, `income_assignation_method: uniform`,
`hts: edgt_44`, and `departments: [44]`.

The renderer does not edit your eqasim configuration. The configuration passed
as `--model-config` must be your own copy of the Nantes configuration, here
`config_nantes_sa.yml` in the eqasim folder, created from the official
`config_nantes.yml` that eqasim ships, without overwriting it:
`cp config_nantes.yml config_nantes_sa.yml`. It must
contain the values fixed by the protocol (above) and the parameters the
protocol varies (`matching_minimum_observations`, `matching_minimum_age`), and
its `run:` list must include `analysis.synthesis.population` so that the
`age`, `distance` and `nbr_vehicle` outputs are written. The official
`config.yml` does not set these by default; add them to your copy.

The FP/FF gate deliberately permits a **conditional follow-up analysis**, not a
final claim. It requires `claimAuthorized: false`, pending robustness with a
nonempty set of pending checks, and the `robustness_pending` reason code. A later
governed decision still requires robustness and claim authorization.

After rendering, `check` and `plan` remain explicit future operations, run
from the eqasim folder with the configuration name, for example:

```
uv run eqasim-sa plan canonical-morris-pilot
uv run eqasim-sa check canonical-morris-pilot --calibration 00-calibration
uv run eqasim-sa estimate canonical-morris-pilot --calibration 00-calibration
uv run eqasim-sa run canonical-morris-pilot
uv run eqasim-sa analyze canonical-morris-pilot
```

Rendering itself satisfies no stopping criterion and claims no execution. Human review must link declared robustness evidence before any
governed report can authorize a claim.

## Source Provenance

Concrete eqasim-france source identifiers for this protocol are:

- Model configuration: your copy of the Nantes eqasim configuration
- Matched population: `eqasim-france/synthesis/population/matched.py`
- Analysis outputs: `eqasim-france/analysis/synthesis/population.py`

The generated plan context seals the eqasim-france source fingerprint and data
manifest digest; these path identifiers do not replace those immutable seals.

## Protocol Role Inventory

The protocol-level roles below are more expressive than the YAML inventory,
whose schema can encode only `varied`, `fixed`, or `excluded`. In YAML,
stochastic integration is represented through `charter.stochastic`, while
robustness-only candidates appear as fixed or excluded plus an explicit
robustness check.

| Candidate | Protocol role | Concrete source path | Rationale |
| --- | --- | --- | --- |
| `matching_minimum_observations` | varied | your Nantes eqasim configuration; `eqasim-france/synthesis/population/matched.py` | Actionable numerical threshold screened on `[5, 20, 50]` and retained for FP/FF. |
| `matching_minimum_age` | varied | your Nantes eqasim configuration; `eqasim-france/synthesis/population/matched.py` | Actionable numerical threshold screened on `[0, 5, 12]` and retained for FP/FF. |
| `sampling_rate` | fixed | your Nantes eqasim configuration | Sealed at `0.001`; alternative rates are numerical robustness checks, not attribution factors. |
| Simulator `random_seed` / `seed` | stochastic | your Nantes eqasim configuration; `charter.stochastic` and `experiment.seeds` in these protocol files | Morris integrates a conditional mean with CRN; Sobol uses a declared finite non-actionable nuisance support. |
| `processes` / process count | robustness-only | your Nantes eqasim configuration; `execution.machine_options.processes` in these protocol files | Sealed to one for campaigns; separate identical-seed runs must test process-count determinism. |
| `income_assignation_method` | robustness-only | your Nantes eqasim configuration; `eqasim-france/synthesis/population/income/uniform.py` | Uniform assignment is sealed; alternative income models are structural checks. |
| INSEE RP 2022 age reference | fixed | `eqasim-france/data/census/`; `eqasim-france/analysis/reference/census/sociodemographics.py` | Declared primary age reference for Loire-Atlantique; other years or sources are data-reference robustness. |
| `hts: edgt_44` and EDGT data | fixed | your Nantes eqasim configuration; `eqasim-france/data/hts/edgt_44/` | Declared secondary distance and vehicle-count reference; alternative surveys are robustness-only. |
| Population projection model | robustness-only | `eqasim-france/synthesis/population/projection/reweighted.py`; `eqasim-france/synthesis/population/projection/ipu.py` | Projection alternatives alter model structure and are not mixed into primary attribution. |
| Home-location model | robustness-only | `eqasim-france/synthesis/population/spatial/home/locations.py`; `eqasim-france/synthesis/locations/output/home.py` | Location alternatives are structural checks requiring separate campaigns. |
| Education-location model | robustness-only | `eqasim-france/synthesis/locations/education.py`; `eqasim-france/synthesis/locations/output/education.py` | Education assignment alternatives are structural checks, not numerical factors. |
| Vehicle-generation model | robustness-only | `eqasim-france/synthesis/vehicles/vehicles.py`; `eqasim-france/synthesis/vehicles/cars/default.py` | Vehicle model alternatives are checked separately from matching-threshold attribution. |
| `mode_choice` and policy scenario | excluded | your Nantes eqasim configuration; `eqasim-france/matsim/` | Mode choice is disabled in the sealed synthesis baseline; policy or mode-choice scenarios require distinct confirmation campaigns. |
| Synthetic/HTS distance definition | robustness-only | `eqasim-france/analysis/synthesis/mode_distances.py`; `eqasim-france/analysis/reference/hts/mode_distances.py` | Synthetic Euclidean and survey routed distances are asymmetric and must be disclosed and checked separately. |
| Department/region geography | fixed | `departments`, `regions`, and `iris_path` in your Nantes eqasim configuration | Department 44 and its declared IRIS geography define the decision setting. |
| External geography/data paths | fixed | `data_path`, `gtfs_path`, `osm_path`, `ban_path`, `bdtopo_path`, `bpe_path`, and `iris_path` in your Nantes eqasim configuration; rendered `model.data_manifest` | Inputs are machine-specific but sealed by the data-manifest digest; changing them creates a different evidence context. |

## Scientific Contract

The primary quantity is total-variation distance for age classes
against INSEE RP 2022. Distance and vehicle-count TV against EDGT 44 are
secondary. Distance reporting must disclose synthetic Euclidean distance versus
survey routed-distance asymmetry.

Canonical Morris targets the conditional mean over simulator seeds and uses CRN
within each trajectory. Multi-scramble Sobol treats the declared finite seed
support as a non-actionable nuisance; it does not identify unrestricted
intrinsic simulator variance. FF uses total-order upper confidence bounds and a
provisional variance-share tolerance of `0.05`, including interactions.

The inventory records parameter, data, structural, scenario, and numerical
uncertainties. Structural, data-source, process-determinism, factor-support,
distance-definition, and scenario checks remain outside the primary
attribution design.
