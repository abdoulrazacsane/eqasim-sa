# Multi-scramble Sobol: prioritize factors or test factor fixing

**Practical case: deciding which matching setting to learn more accurately first.**

**English** | [Français](../docs-fr/what-when-how-multiscramble_sobol.md)

## At a glance

After Morris screening, suppose that two parameters remain uncertain:
`matching_minimum_observations` and `matching_minimum_age`. You no longer want
only to know whether they have an effect. You want to decide where to invest the
next data-collection or modeling effort.

**Factor prioritization** (FP) asks:

> Which factor should we learn more accurately first to reduce expected output uncertainty?

**Factor fixing** (FF) asks a different question:

> Does a factor's total effect, including interactions, remain below a declared practical tolerance?

Both objectives use multi-scramble Sobol, but they require separate charters,
budgets, and campaigns. This guide first walks through the FP case, then presents
the FF variant.

## Essential concepts

- The **first-order index** is the share of variation associated with the factor alone.
- The **total-order index** includes the factor and all its interactions.
- A **scramble** is an independent randomization of the Sobol sequence.
- A **checkpoint** is a sample size at which stability is assessed.
- An **actionable** factor can be the subject of a decision; the simulator seed cannot.

Several independent scrambles show how estimates change from one Sobol
randomization to another. Resampling rows from a single scramble does not provide
this evidence; this is why [demonstration Sobol](what-when-how-sobol.md) remains
non-inferential.

## Prerequisite: completed screening

The Nantes protocol permits FP or FF only after canonical Morris production that
is:

- complete;
- converged according to the declared criteria;
- assigned `conditional` status;
- supported by a sealed plan and a sealed governed report.

The renderer checks this gate. Do not replace the screening campaign with a
fictitious path, and do not remove a factor simply because its Morris rank seemed
low: screening never proves that a factor can be fixed.

The steps below assume that you completed the
[canonical Morris example](what-when-how-canonical_morris.md), that you run the
commands from the eqasim folder, that `$ROOT` is defined there as in the
canonical Morris example for the renderer's Bash snippets, and that
`mon-analyse-sa/` contains the manifest, scratch directory, and a complete
resource calibration.

## The end-to-end FP case

The complete case is in
[`03-multiscramble-fp.yml`](../protocols/nantes-scientific/03-multiscramble-fp.yml).
It is a concrete protocol, not a directly executable file: the renderer must
first replace its machine placeholders and record the screening provenance. This
guide does not claim that an actual Nantes campaign has already produced the
fictitious results shown below.

### 1. State the decision

The charter asks which of the two numerical settings should be learned more
accurately first to reduce variation in the age indicator:

```yaml
decision:
  claim: Prioritize which of the two declared Nantes numerical factors should be learned more accurately first
  use: diagnostic
  setting: Loire-Atlantique department 44 population synthesis using INSEE RP 2022 and EDGT 44
  objective: fp
  estimand: First-order Sobol variance shares for age total-variation distance over the two declared numerical factors and finite seed support
  primary_indicator: tv_distance(age, ref=INSEE)
```

An FP decision ranks actionable factors by their mean first-order index. It does
not yet say that a factor can be fixed.

### 2. Declare the factors, including simulator noise

```yaml
parameters:
  matching_minimum_observations:
    values: [5, 20, 50]
    distribution:
      family: discrete_uniform
      transform: identity
      provenance: Production screening report sha256:<actual screening digest>
  matching_minimum_age:
    values: [0, 5, 12]
    distribution:
      family: discrete_uniform
      transform: identity
      provenance: Production screening report sha256:<actual screening digest>
```

The simulator seed is the third factor, named `seed`. It is not declared under
`parameters` but with the experiment:

```yaml
experiment:
  seeds: [44011, 44012, 44013, 44014]
  seeds_provenance: Declared finite simulator-seed nuisance support; screening sha256:<actual screening digest>
```

Its distribution is implicitly `discrete_uniform` over these four seeds, and
`seeds_provenance` plays the role of its `provenance`.

The two matching settings are actionable. `seed` represents a source of random
variation needed for the calculation, but nobody will "learn the seed more
accurately." It therefore remains diagnostic and receives no actionable FP rank.

Every factor declared under `parameters` must already exist under `config:` in
your Nantes eqasim configuration; the seed factor needs no model key. Never declare
`random_seed` or `seed` under `parameters`.

The support and equal probabilities must be justified by the study. A convenient
list of values is not scientific evidence by itself.

### 3. Declare the primary indicator

As in canonical Morris, the protocol calculates age TV against INSEE, distance
TV against HTS, and number-of-vehicles TV against HTS. Only
`tv_distance(age, ref=INSEE)` governs the FP decision. The other indicators help
identify secondary effects; they must not silently change the question after the
results have been seen.

For Nantes/EDGT 44, the distance indicator is asymmetric: synthetic bins use
Euclidean activity-to-activity distance, whereas HTS bins use routed distance.
It remains a secondary diagnostic.

### 4. Declare the scrambles and checkpoints

```yaml
experiment:
  method: multiscramble_sobol
  seeds: [44011, 44012, 44013, 44014]
  seeds_provenance: Declared finite simulator-seed nuisance support; screening sha256:<actual screening digest>
  base_sample_sizes: [8, 16, 32]
  scramble_seeds: [44101, 44102, 44103, 44104]
analysis:
  completeness_threshold: 1.0
  confidence_level: 0.95
```

The four scramble seeds create four independent randomizations. Within each
scramble, sizes `8`, `16`, and `32` are nested: checkpoint 16 reuses the first 8
points, and checkpoint 32 reuses the first 16.

The maximum number of positions uses `S = 4` scrambles, `N = 32`, and `D = 3`
factors, including the seed:

```text
S × N × (2D+2) = 4 × 32 × 8 = 1 024 positions
```

The budget field is 1,280 with a 20% reserve, leaving exactly **1,024 structural
positions** available for the design. After projection onto the discrete
`3 × 3 × 4` supports, these positions represent **36 unique `runId` values**.
The scientific budget is deliberately checked against positions, while `run`
executes each `runId` only once. This equality is an explicit protocol choice,
not a general rule.

### 5. Render the FP campaign

From the eqasim folder, after canonical Morris production, render the campaign
into the `configs/` folder of the study. As for
[canonical Morris](what-when-how-canonical_morris.md#5-render-and-run-the-pilot),
`$ROOT/eqasim-sa` is a copy of the eqasim-sa source at the installed version
(the protocols are not part of the installed package), the renderer requires
absolute paths, and the snippet is Bash (on Windows, run it from Git Bash, or
write the same command on one line with absolute paths in PowerShell or cmd):

```bash
ROOT="$(cd .. && pwd -P)"
uv run python \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/render_protocol.py" \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/03-multiscramble-fp.yml" \
  "$ROOT/mon-analyse-sa/configs/multiscramble-fp.yml" \
  --model-config "$ROOT/eqasim-france/config_nantes_sa.yml" \
  --model-root "$ROOT/eqasim-france" \
  --data-manifest "$ROOT/mon-analyse-sa/manifest.json" \
  --lockfile "$ROOT/eqasim-france/uv.lock" \
  --scratch "$ROOT/mon-analyse-sa/scratch" \
  --data-path "$ROOT/eqasim-data" \
  --campaign-root "$ROOT/mon-analyse-sa/campaigns/multiscramble-fp" \
  --screening-campaign-root "$ROOT/mon-analyse-sa/campaigns/canonical-morris-production"
```

The renderer refuses to produce the YAML if the screening evidence is missing,
incomplete, unstable, or incompatible. `config_nantes_sa.yml` is the same copy of
the Nantes eqasim configuration as for canonical Morris. The renderer also
checks that the screening campaign was planned with the same eqasim code
fingerprint, data manifest, lockfile, and `eqasim-sa` version.

### 6. Plan, estimate, and run

```
uv run eqasim-sa plan multiscramble-fp
uv run eqasim-sa check multiscramble-fp --calibration 00-calibration
uv run eqasim-sa estimate multiscramble-fp --calibration 00-calibration
uv run eqasim-sa run multiscramble-fp
uv run eqasim-sa analyze multiscramble-fp
```

The specified calibration must already contain at least one complete run and be
compatible with the resources for this execution. Without a compatible
observation, follow your site's procedure before executing the 36 unique runs
represented by the 1,024 positions.

### 7. Read an FP decision

The analysis files are in the current analysis generation of the campaign,
`analysis/generations/<generationId>/` (named by `analysis-generation.json`).
The `multiscramble-sobol-indices.parquet` file aggregates the four scrambles at
the final checkpoint. For FP, examine the first-order columns, rank, and
`is_actionable`.

**Fictitious** illustration:

| Factor | Mean first-order index | Across-scramble interval | Actionable | FP rank |
| --- | ---: | ---: | --- | ---: |
| `matching_minimum_observations` | `0.41` | `0.34-0.48` | yes | `1` |
| `matching_minimum_age` | `0.16` | `0.09-0.23` | yes | `2` |
| `seed` | `0.27` | `0.18-0.36` | no | blank |

In this fictitious example, the conditional learning priority is
`matching_minimum_observations` because it has the largest mean first-order index
among actionable factors. The seed may explain visible variation, but it does
not become a learning target.

Before writing that sentence, check:

- `multiscramble-sobol-by-scramble.parquet` to see the four independent estimates;
- `multiscramble-sobol-convergence.parquet` for stability across checkpoints;
- `multiscramble-sobol-diagnostics.parquet` for out-of-range values, contrasts, and duplicates;
- `convergence-evidence.parquet` to see whether the `ci_width` criterion passed;
- `level-summary.parquet` and `factor-variance-share.parquet` for the output
  level by level and each factor's main-effect variance share (eta squared,
  without interval), over the base `A` and `B` rows of every scramble; they are
  descriptive and do not replace the indices;
- `governed-report.json` for the campaign status.

Raw indices are not clipped to `[0, 1]`. An out-of-range value from a finite
sample remains visible in the diagnostics and suggests increasing the budget or
revisiting the design.

An `unstable` status prohibits naming a priority. A `conditional` status permits
only a priority conditional on the declared setting. The current contract leaves
robustness checks pending and has `claimAuthorized: false`; it therefore does not
produce an authorized, robust final claim.

Optionally, draw the figures of the published analysis:

```
uv run eqasim-sa plot multiscramble-fp
```

Valid for `multiscramble_sobol`: `output-summary` (one row per indicator: median, q05 to q95 and min to max across the plan positions, never model uncertainty); `multiscramble-indices` (first and total order means with their CI at the last checkpoint, with the rank of each actionable factor under the objective's ranking rule); `multiscramble-convergence` (CI width against the base sample size N; needs the convergence table and the governed report); and `multiscramble-by-scramble` (one point per scramble and per factor at the last checkpoint); and `by-level` (one box per level of each factor, with the published eta squared in the panel title). Each carries the foot line with `claimAuthorized` (currently always `false`): none of them authorizes a final claim. See [Figures](workflow-and-results.md#figures).

### How the first-order index is calculated

In each scramble, the first-order index of factor `i` is the mean of two SALib
estimates, A→B and B→A:

```text
S1[i] = ( mean((B − m1)·(AB_i − A)) + mean((A − m2)·(BA_i − B)) ) / (2V)
```

`A`, `B`, `AB_i` and `BA_i` are the outputs at the corresponding positions, and
`V` is the variance of `A` and `B` together. Each form is the Saltelli et al.
(2010) estimator with the centring of SALib (`SALib.analyze.sobol`), the mean of
all the outputs it receives: `m1` is the mean of `A`, `B` and the `AB` of every
factor, `m2` the mean of `A`, `B` and the `BA` of every factor.
[Demonstration Sobol](what-when-how-sobol.md#5-read-the-results-without-overinterpreting-them)
follows SciPy, which centres on the mean of `A` and `B` only: on the same
outputs, the two `S1` can differ when `N` is small. The total-order index does
not depend on the centring.

An indicator whose `A` and `B` outputs are all equal in one scramble at one
checkpoint has no variance to share. `analyze` then stops with an error that
names the indicator, and publishes no table for any indicator; a previous
analysis stays in place.

First check that the indicator reads the right column: `category`, `simulated`
and `references` in [`outputs`](yaml-reference.md#outputs), or `column` for a
`value` indicator. What you can do then depends on the indicator:

- **Secondary indicator**: correct its column, or, if the column is right, list
  in [`indicators`](yaml-reference.md#choosing-indicators) only the indicators
  you keep (add the block if the configuration has none); then rerun `analyze`.
  The plan seals only the primary indicator, so no new plan or run is needed. Do
  not add, remove or rename an output, or change its `file` or `separator`: the
  plan seals them. Report that you removed the indicator because its `A` and `B`
  outputs did not vary in at least one scramble at one checkpoint.
- **Primary indicator**: the plan seals it with the charter, columns included, so
  it can be neither corrected, removed nor replaced in this campaign. Make a new
  campaign, with a new `campaign_root`, a new plan and new runs. If the column is
  right, keep the same indicator with a larger first checkpoint in
  `base_sample_sizes`, which helps only if the indicator does vary over the
  design. Another primary indicator is another question, to declare as such.

In both cases, `analyze --descriptive-only` publishes the values of every
indicator, constant ones included, without Sobol indices.

## FF variant: test whether a factor can be fixed

FF must be a separate campaign, with objective `ff` and a tolerance declared
**before** `plan`. The Nantes protocol
[`04-multiscramble-ff.yml`](../protocols/nantes-scientific/04-multiscramble-ff.yml)
uses `practical_tolerance: 0.05`, checkpoints `[16, 32, 64]`, and four other
scramble seeds.

Call the renderer in the same way, replacing the source, output, and root:

```bash
uv run python \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/render_protocol.py" \
  "$ROOT/eqasim-sa/protocols/nantes-scientific/04-multiscramble-ff.yml" \
  "$ROOT/mon-analyse-sa/configs/multiscramble-ff.yml" \
  --model-config "$ROOT/eqasim-france/config_nantes_sa.yml" \
  --model-root "$ROOT/eqasim-france" \
  --data-manifest "$ROOT/mon-analyse-sa/manifest.json" \
  --lockfile "$ROOT/eqasim-france/uv.lock" \
  --scratch "$ROOT/mon-analyse-sa/scratch" \
  --data-path "$ROOT/eqasim-data" \
  --campaign-root "$ROOT/mon-analyse-sa/campaigns/multiscramble-ff" \
  --screening-campaign-root "$ROOT/mon-analyse-sa/campaigns/canonical-morris-production"
```

Then run the complete FF campaign separately from FP:

```
uv run eqasim-sa plan multiscramble-ff
uv run eqasim-sa check multiscramble-ff --calibration 00-calibration
uv run eqasim-sa estimate multiscramble-ff --calibration 00-calibration
uv run eqasim-sa run multiscramble-ff
uv run eqasim-sa analyze multiscramble-ff
```

The FF plan contains `4 × 64 × 8 = 2,048` structural positions projected onto
the same **36 unique runs**. Then read `multiscramble-sobol-indices.parquet` in
the current analysis generation of
`mon-analyse-sa/campaigns/multiscramble-ff/` (the
`analysis/generations/<generationId>/` folder named by
`analysis-generation.json`).

For the primary indicator, FF compares the **upper bound of the total-order
interval**, column `total_order_ci_high`, with `0.05`. This tolerance is a
dimensionless total variance share; it is not `0.05` TV-distance units. The
`within_practical_tolerance` column records the comparison for actionable factors
of the primary indicator. If the bound is fictitiously `0.04`, the factor is
conditionally within tolerance, including interactions. If it is `0.08`, the
factor is not. A point estimate below `0.05` is insufficient if its upper bound
exceeds the tolerance.

Use this classification only when `convergence-evidence.parquet` confirms that
the `ci_width` criterion passed and `governed-report.json` has `conditional`
status. With `unstable`, the computed column remains diagnostic and supports no
FF decision.

The seed and secondary indicators never receive an FF decision.

## What you can conclude

For FP, after convergence, you may name a conditional learning priority among
the actionable factors. For FF, **after convergence**, you may say that a factor
is conditionally within the declared tolerance for the primary indicator,
including interactions.

You may not extend this conclusion to other supports, dependence structures,
indicators, or scenarios. You may neither rank nor fix the seed. With
`claimAuthorized: false`, the statement remains conditional and is not
authorized as a robust final claim.

## Checklist

- A complete, converged canonical Morris production campaign with `conditional` status exists.
- The charter chooses exactly one objective, FP or FF.
- Supports, probabilities, and independence are justified.
- At least four independent scrambles and doubling sample sizes are declared.
- `seed` is included as a finite non-actionable factor.
- For FF, the tolerance is declared before `plan`, and total order is used.
- Convergence, diagnostics, and the governed report are read before any conclusion is written.

## Next steps

- Previous step: [Canonical Morris](what-when-how-canonical_morris.md)
- Demonstration only: [Demonstration Sobol](what-when-how-sobol.md)
- Complete protocol: [Scientific Nantes](../protocols/nantes-scientific/README.md)
- References: [YAML](yaml-reference.md), [parameters and methods](parameters-and-methods.md), and [workflow and results](workflow-and-results.md)
