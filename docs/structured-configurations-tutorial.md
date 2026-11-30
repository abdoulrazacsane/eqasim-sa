# Named structured configurations tutorial

**English** | [Français](../docs-fr/structured-configurations-tutorial.md)

This tutorial compares three ordered `config.matching_attributes` lists in a
small Grid campaign. It is an end-to-end demonstration of configuration,
execution, storage, and analysis plumbing. It is not a scientific campaign and
does not support inferential or decision claims.

## 1. Prepare the eqasim configuration before initialization

Work on a copy of the official Nantes configuration `config_nantes.yml`, which
eqasim ships, placed in the eqasim folder, so that the official file stays
untouched. Run every command of this tutorial from the eqasim folder
`eqasim-france/`, where eqasim-sa is installed (see
[Getting started](getting-started.md#install-in-the-eqasim-folder)), next to
`eqasim-data/`. The copy, in Bash, zsh, or PowerShell (in cmd, `copy` instead
of `cp`):

```
cp config_nantes.yml config_nantes_sa.yml
```

In `config_nantes_sa.yml`, write `config.matching_attributes` as a list of strings,
and make sure `run:` contains `analysis.synthesis.population`, which writes the
`age`, `distance`, and `nbr_vehicle` outputs compared by the starters:

```yaml
run:
  - synthesis.output
  - analysis.synthesis.population
config:
  matching_attributes:
    - sex
    - any_cars
    - age_class
    - socioprofessional_class
    - departement_id
```

Keep the other keys of the copy as they are. Do this before `init` or any
`plan`. Git is not required. The content of this file, like the eqasim code, is
part of the campaign identity: changing it after a plan has been sealed requires
a new project or, at minimum, a new `campaign` (and so a new, empty campaign
folder). Never place a changed context over an existing campaign.

## 2. Initialize or enter a generated project

Write the project file `eqasim-sa.yml` in the eqasim folder with this
configuration; `model_config` is read from the eqasim folder:

```yaml
study: ../matching-structures
data_path: ../eqasim-data
model_config: config_nantes_sa.yml
```

Then initialize the study `../matching-structures`:

```
uv run eqasim-sa init
```

The generated files then contain `config: "config_nantes_sa.yml"` under `model`.
An existing generated project is also usable if its `model.config` names this
configuration, `eqasim-sa.yml` names that study, and no campaign root is being
reused after the context change.

The target references resource calibration. If it has not already been run:

```
uv run eqasim-sa plan 00-calibration
uv run eqasim-sa run 00-calibration
```

## 3. Derive a separate Grid target

Keep the generated starter intact: copy `configs/01-grid.yml` of the study to
`configs/04-structured-grid.yml`, with your file manager or, in Bash, zsh, or
PowerShell (in cmd, `copy` with `\` instead of `/`):

```
cp ../matching-structures/configs/01-grid.yml ../matching-structures/configs/04-structured-grid.yml
```

In `configs/04-structured-grid.yml`, make these exact replacements:

1. Replace the value of `campaign:` with `matching-structures-grid-structured`.
   The campaign folder follows by default:
   `campaigns/matching-structures-grid-structured/`.
2. Replace the complete `parameters:` block, up to but not including
   `outputs:`, with the block below.

```yaml
# structured-grid-tutorial-replacement
campaign: matching-structures-grid-structured
parameters:
  matching_attributes:
    configurations:
      default: [sex, any_cars, age_class, socioprofessional_class, departement_id]
      reduced: [sex, age_class, socioprofessional_class]
      age_priority: [age_class, any_cars, sex, socioprofessional_class, departement_id]
```

The `campaign` line replaces the existing top-level line; do not insert a
second copy. The `parameters` block replaces the starter factor
(`sampling_rate`). Keep all
other blocks from `01-grid.yml` unchanged, including:

- `method: grid` and the two replication seeds `[1201, 1202]`;
- the `outputs`: the population files kept with each run, and the three
  distributions that give by default the age/INSEE, distance/HTS, and
  number-of-vehicles/HTS indicators;
- the `calibration.meta_configs` block;
- the `model` and `execution` blocks, including `machine_options`.

`uv run eqasim-sa show-config 04-structured-grid` prints the resulting
configuration with every default written out.

This copy is not a starter: `init` does not know it, and the comment block it
inherits from `01-grid.yml` ("eqasim-sa init fills in campaign ...") no longer
applies to it. A later rerun of `init` on the project accepts it and its
campaign folder as they are: it neither reads nor modifies them. You never need to rerun `init` to continue: `plan`,
`run`, `check`, `estimate`, `analyze`, and `plot` do not depend on it (see
[Rerunning `init`](cli-reference.md#rerunning-init-on-an-existing-project)).

There are `3 configurations × 2 replication seeds = 6` design positions and,
because all three ordered payloads differ, 6 expected unique runs. The
`age_priority` variant uses the same EDGT/census columns as the default but
changes their relaxation priority; it does not assume an unavailable field.

## 4. Plan, check, estimate, run, and analyze

```
uv run eqasim-sa plan 04-structured-grid
uv run eqasim-sa check 04-structured-grid
uv run eqasim-sa estimate 04-structured-grid
uv run eqasim-sa run 04-structured-grid
uv run eqasim-sa analyze 04-structured-grid
uv run eqasim-sa plot 04-structured-grid
```

On first planning, verify `designPositions: 6` and `uniqueRuns: 6`. `estimate`,
and the `diskSpace` item of `check`, need at least one complete run in the
referenced calibration: without a calibration plan they report
`campaign matching-structures-calibration has no plan yet: run plan first`,
and without a completed calibration run
`no completed calibration run yet: run the calibration campaign
matching-structures-calibration first`.

`plot` draws `output-summary` only: `grid-response` needs a numeric parameter
for its x axis, and the labels of a named configuration are not numbers, so it
is listed under `skipped` in `figures.json`.

## 5. Inspect the sealed plan with PyArrow

Save this script as `inspect_plan.py` next to the study and the eqasim folder
(not inside the eqasim folder, whose `*.py` files are part of the eqasim code
fingerprint), then run it from the eqasim folder with
`uv run python ../inspect_plan.py`. It uses PyArrow, installed with eqasim-sa,
and the standard library, not pandas:

```python
import json
import pyarrow.parquet as pq

path = "../matching-structures/campaigns/matching-structures-grid-structured/plan.parquet"
plan = pq.read_table(path)
metadata = dict(plan.schema.metadata or {})

assert metadata[b"planSchemaVersion"] == b"3"
assert metadata[b"structuredFactorsVersion"] == b"1"
raw = metadata[b"structuredFactors"]
structured = json.loads(raw)
canonical = json.dumps(
    {name: structured[name] for name in sorted(structured)},
    separators=(",", ":"),
    ensure_ascii=False,
).encode("utf-8")
assert raw == canonical

print(plan.select(["runId", "seed", "matching_attributes"]).to_pylist())
print(json.dumps(structured, indent=2, ensure_ascii=False))
```

The `matching_attributes` plan column contains the labels `default`, `reduced`,
and `age_priority` for readability. The canonical `structuredFactors` metadata binds
those labels to the exact ordered lists. Labels are not execution values:
`runId` is computed from the fully resolved configuration, including the ordered
list, and the simulator receives that list through its per-run YAML snapshot.
It is deliberately not passed as a scalar `--matching_attributes` CLI option.

Order has model meaning: eqasim matching relaxes the last matching attribute
first. Reordering one payload therefore changes both behavior and `runId`.

## 6. Join indicators to readable aliases

The generation selected by `analysis-generation.json` contains
`indicators.parquet`, with `runId`, indicator name, and value. Resolve its
published path and join the aliases from the plan without pandas. Save this
script as `join_indicators.py` next to `inspect_plan.py` and run it with
`uv run python ../join_indicators.py`:

```python
import json
from pathlib import Path

import pyarrow.parquet as pq

root = Path("../matching-structures/campaigns/matching-structures-grid-structured")
manifest = json.loads((root / "analysis-generation.json").read_text())
plan = pq.read_table(root / "plan.parquet").select(
    ["runId", "seed", "matching_attributes"]
)
indicators = pq.read_table(root / manifest["outputs"]["indicators"]["path"])
joined = indicators.join(plan, keys="runId", join_type="left outer")
order = [
    ("matching_attributes", "ascending"),
    ("seed", "ascending"),
    ("indicator", "ascending"),
]
print(joined.sort_by(order).to_pylist())
```

Interpret the analysis files narrowly:

- `replication-dispersion.parquet` groups each named configuration and indicator
  across the two seeds and reports mean, standard deviation, CV, and a simple
  normal interval.
- `output-summary.parquet` summarizes all planned indicator observations; it is
  descriptive, not a structured-factor effect estimate.
- `governed-report.json` records this campaign as
  `demonstration_noninferential`, with no authorized claim.

These are demonstration comparisons. Grid does not estimate first-order or
total-order variance shares and cannot establish factor prioritization or factor
fixing. A per-configuration `matched_counts` diagnostic is recommended before
interpreting matching changes, but eqasim-sa does not currently compute or
archive `matched_counts`; arrange that evidence in the model workflow separately.

## 7. Scientific multi-scramble parameter fragment

For a separately authored scientific FP/FF campaign, a structured factor may be
used with `method: multiscramble_sobol`. The following is only a parameter
fragment, not a complete scientific charter or a runnable meta-configuration:

```yaml
parameters:
  matching_attributes:
    configurations:
      default: [sex, any_cars, age_class, socioprofessional_class, departement_id]
      reduced: [sex, age_class, socioprofessional_class]
      age_priority: [age_class, any_cars, sex, socioprofessional_class, departement_id]
    distribution:
      family: discrete_uniform
      transform: identity
      provenance: Study justification for equal probability over three named matching structures
experiment:
  method: multiscramble_sobol
  seeds: [44011, 44012, 44013, 44014]
  seeds_provenance: Declared finite simulator-seed nuisance support
```

The finite seed support is written in `experiment.seeds`, never under
`parameters`; `seeds_provenance` states where it comes from. The fragment
omits the other required experiment keys (`base_sample_sizes`,
`scramble_seeds`).

Here `discrete_uniform` assigns equal probability to the three labels; it does
not assign probability independently to attributes inside a list. The finite
seed support is a non-actionable nuisance factor and does not represent
unrestricted intrinsic simulator noise. A real campaign still needs the full
scientific decision, uncertainty, estimand, budget, convergence, robustness,
stochastic `finite_seed_factor`, independent-scramble, and provenance contract.
Do not fabricate these fields from this fragment. See the
[YAML reference](yaml-reference.md),
[parameters and methods](parameters-and-methods.md#named-structured-list-factors),
and the study-authored [Nantes protocol](../protocols/nantes-scientific/README.md).

## Refusals and safe recovery

- `discrete_oat` and `canonical_morris` both reject structured factors.
  They cannot treat named lists as ordered numeric trajectory levels. Use Grid
  for a demonstration or a fully governed multi-scramble Sobol campaign when
  its probability model is defensible.
- Configuration keys must be exactly `configurations` for a demonstration, or
  `configurations` plus `distribution` for a scientific campaign.
- Every payload must be a non-empty ordered list of unique, non-empty strings.
  Labels must be non-empty, and payloads must be distinct; aliases are rejected.
- The base value in your eqasim configuration must already be a list of
  strings. eqasim-sa will not create or convert the model key.
- Schema-v3 metadata is sealed and canonical. Never edit labels, rows,
  `structuredFactors`, versions, `runId`, or completion markers by hand;
  validation rejects missing, reordered, aliased, or noncanonical metadata.
- Any design, payload, eqasim code, data manifest, lockfile, or package-version
  change requires a new campaign name (and so a new campaign folder). Preserve old plans as immutable
  provenance rather than repairing them in place.

See [Troubleshooting](troubleshooting.md#named-structured-factor-errors) for the
corresponding error families.
