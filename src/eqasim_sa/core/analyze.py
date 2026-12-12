"""Analyze complete campaign snapshots and prepare governed results."""

import json
import math
import os
import stat
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import pyarrow as pa
from scipy.stats import t as student_t

from eqasim_sa.core.analysis_publication import (
    AnalysisPublication,
    validate_descriptive_execution_evidence,
    validate_scientific_execution_evidence,
)
from eqasim_sa.core.campaign_snapshot import CampaignSnapshot, DerivedOutputs
from eqasim_sa.core.indicators import (
    Indicator,
    analysis_identity,
    indicator_definition_sha256,
)
from eqasim_sa.core.methods.canonical_morris import (
    _canonical_morris_tables,
    _replication_allocation,
)
from eqasim_sa.core.methods.common import validate_bootstrap_resamples
from eqasim_sa.core.methods.discrete_oat import _discrete_oat_effects
from eqasim_sa.core.methods.levels import level_tables
from eqasim_sa.core.methods.method import Method, MethodTables, OpenedPlan
from eqasim_sa.core.methods.multiscramble_sobol import (
    _multiscramble_sobol_tables,
)
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.methods.sobol import _sobol_ranking, _sobol_tables
from eqasim_sa.core.methods.structured import (
    validate_structured_plan_metadata,
    validate_structured_plan_rows,
)
from eqasim_sa.core.reporting import (
    _convergence_evidence_table,
    _governed_report,
    _output_summary_table,
)
from eqasim_sa.core.software_identity import read_software_identity
from eqasim_sa.utils.arrow import read_parquet, rows_to_table
from eqasim_sa.utils import platform
from eqasim_sa.utils.filesystem import open_regular

@dataclass(frozen=True)
class AnalyzeResult:
    """Outputs, counts, and inference status produced by campaign analysis.

    ``outputs`` maps each published role to its absolute path.
    """

    outputs: Mapping[str, Path]
    sensitivity_method: str | None
    runs: int
    indicators: int
    values: int
    completion_rate: float
    expected: int
    completed: int
    missing: int
    failed: int
    inference_status: str | None = None


def analyze(
    campaign_root: Path,
    indicators: Sequence[Indicator],
    *,
    campaign: str,
    completeness_threshold: float,
    seed_role: str = "replication",
    method: str = "grid",
    bootstrap_resamples: int | None = None,
    confidence_level: float | None = None,
    convergence_checkpoints: tuple[int, ...] | None = None,
    screening_top_k: int | None = None,
    meta_config_sha256: str | None = None,
    descriptive_only: bool = False,
    derived_outputs: DerivedOutputs | None = None,
    derived_workers: int = 1,
) -> AnalyzeResult:
    """Analyze a campaign and publish outputs under its governed contract.

    ``derived_outputs`` computes the analysis outputs indicators read, for each
    captured run (``derived_workers`` runs at a time), under the analysis
    lease; any error fails the analysis whatever the completeness threshold.
    """

    campaign_root = campaign_root.resolve(strict=True)
    return _analyze_campaign(
        campaign_root,
        indicators,
        campaign,
        completeness_threshold,
        seed_role,
        method,
        bootstrap_resamples,
        confidence_level,
        convergence_checkpoints,
        screening_top_k,
        meta_config_sha256,
        descriptive_only,
        derived_outputs,
        derived_workers,
    )


@dataclass(frozen=True)
class _AnalysisOptions:
    """Settings of the analysis methods; each method reads its own."""

    bootstrap_resamples: int | None
    confidence_level: float | None
    convergence_checkpoints: tuple[int, ...] | None
    screening_top_k: int | None


def _check_request(
    method: Method,
    seed_role: str,
    indicators: Sequence[Indicator],
    options: _AnalysisOptions,
) -> None:
    # The methods whose seed is a factor are the Sobol ones.
    subject = "Sobol" if method.seed_role == "factor" else method.name
    if method.seed_role is not None and seed_role != method.seed_role:
        raise ValueError(f"{subject} requires seed_role {method.seed_role}")
    if method.requires_indicator and not indicators:
        raise ValueError(f"{subject} requires at least one indicator")
    method.validate_options(options)


def _check_unregistered_request(
    method: str,
    seed_role: str,
    indicators: Sequence[Indicator],
    options: _AnalysisOptions,
) -> None:
    """``_check_request`` for a method that is not in ``METHODS`` yet."""

    oat_methods = {"discrete_oat", "canonical_morris"}
    if method in oat_methods and seed_role != "replication":
        raise ValueError(f"{method} requires seed_role replication")
    if method in oat_methods and not indicators:
        raise ValueError(f"{method} requires at least one indicator")
    if method in {"sobol", "multiscramble_sobol"} and seed_role != "factor":
        raise ValueError("Sobol requires seed_role factor")
    if method in {"sobol", "multiscramble_sobol"} and not indicators:
        raise ValueError("Sobol requires at least one indicator")
    if method == "sobol":
        validate_bootstrap_resamples(
            options.bootstrap_resamples,
            method="Sobol",
            minimum=1,
        )
    if method == "sobol" and (
        type(options.confidence_level) is not float
        or not math.isfinite(options.confidence_level)
        or not 0 < options.confidence_level < 1
    ):
        raise ValueError("Sobol confidence_level must be a finite float in (0,1)")
    if method == "canonical_morris":
        validate_bootstrap_resamples(
            options.bootstrap_resamples,
            method="canonical_morris",
            minimum=100,
        )
        if (
            type(options.confidence_level) is not float
            or not math.isfinite(options.confidence_level)
            or not 0 < options.confidence_level < 1
        ):
            raise ValueError(
                "canonical_morris confidence_level must be a finite float in (0,1)"
            )
        if (
            not isinstance(options.convergence_checkpoints, tuple)
            or not options.convergence_checkpoints
            or any(
                type(value) is not int or value < 2
                for value in options.convergence_checkpoints
            )
            or tuple(sorted(set(options.convergence_checkpoints)))
            != options.convergence_checkpoints
        ):
            raise ValueError(
                "canonical_morris convergence_checkpoints must be sorted unique integers at least 2"
            )
        if type(options.screening_top_k) is not int or options.screening_top_k <= 0:
            raise ValueError("canonical_morris screening_top_k must be positive")
    if method == "multiscramble_sobol" and (
        type(options.confidence_level) is not float
        or not math.isfinite(options.confidence_level)
        or not 0 < options.confidence_level < 1
    ):
        raise ValueError("multiscramble_sobol confidence_level must be a finite float in (0,1)")


def _analyze_campaign(
    campaign_root: Path,
    indicators: Sequence[Indicator],
    campaign: str,
    completeness_threshold: float,
    seed_role: str,
    method: str,
    bootstrap_resamples: int | None,
    confidence_level: float | None,
    convergence_checkpoints: tuple[int, ...] | None,
    screening_top_k: int | None,
    meta_config_sha256: str | None,
    descriptive_only: bool,
    derived_outputs: DerivedOutputs | None,
    derived_workers: int,
) -> AnalyzeResult:
    if type(descriptive_only) is not bool:
        raise ValueError("descriptive_only must be boolean")
    options = _AnalysisOptions(
        bootstrap_resamples, confidence_level, convergence_checkpoints, screening_top_k
    )
    registered = METHODS.get(method)
    if registered is not None:
        _check_request(registered, seed_role, indicators, options)
    else:
        _check_unregistered_request(method, seed_role, indicators, options)
    if seed_role not in {"replication", "factor"}:
        raise ValueError("seed_role must be replication or factor")
    if (
        type(completeness_threshold) is not float
        or not math.isfinite(completeness_threshold)
        or not 0 <= completeness_threshold <= 1
    ):
        raise ValueError("completeness_threshold must be a finite float in [0,1]")
    _validate_indicators(indicators)
    plan = campaign_root / "plan.parquet"
    if platform.is_link(plan) or not plan.is_file():
        raise ValueError("plan.parquet must be a regular non-symlink file")
    plan_snapshot = CampaignSnapshot.inspect_plan(plan)
    plan_table = plan_snapshot.table
    structured_factors = validate_structured_plan_metadata(
        dict(plan_table.schema.metadata or {})
    )
    validate_structured_plan_rows(plan_table, structured_factors)
    if not len(plan_table):
        raise ValueError("plan contains no expected runs")
    methods = (
        set(plan_table["method"].to_pylist())
        if "method" in plan_table.column_names
        else set()
    )
    if (
        len(methods) != 1
        or (registered is None and method not in _UNREGISTERED_METHODS)
        or methods != {method}
    ):
        actual = next(iter(methods), "missing") if len(methods) <= 1 else "mixed"
        raise ValueError(
            f"plan method {actual} is incompatible with requested method {method}"
        )
    if (
        registered is None or registered.requires_complete
    ) and completeness_threshold != 1.0:
        raise ValueError(f"{method.title()} completeness_threshold must equal 1.0")
    opened: OpenedPlan = (
        registered.open(plan_table, options)
        if registered is not None
        else _open_unregistered(plan_table, method, options, structured_factors)
    )
    sealed_scientific_contract = opened.scientific_contract
    indicator_identities = tuple(_current_indicator_identities(indicators))
    analysis_software = read_software_identity()
    if sealed_scientific_contract is not None:
        if sealed_scientific_contract["software"] != {
            "eqasimSaVersion": analysis_software.version,
            "eqasimSaSha256": analysis_software.sha256,
        }:
            raise ValueError(
                "active eqasim-sa software does not match the sealed scientific plan"
            )
        _validate_scientific_indicator_definitions(
            indicator_identities, sealed_scientific_contract
        )
    snapshot = CampaignSnapshot.capture(
        campaign_root,
        plan,
        campaign,
        inspected_plan=plan_snapshot,
    )
    inspected_expected = set(snapshot.expected_ids)
    inspected_completed = set(snapshot.completed_ids)
    inspected_failed = _failure_ids(
        campaign_root, inspected_expected - inspected_completed
    )
    inspected_missing = inspected_expected - inspected_completed - inspected_failed
    inspected_rate = len(inspected_completed) / len(inspected_expected)
    if not descriptive_only and inspected_rate < completeness_threshold:
        raise ValueError(
            "campaign completeness "
            f"{inspected_rate:.17g} is below threshold {completeness_threshold:.17g}: "
            f"missing={len(inspected_missing)}, failed={len(inspected_failed)}"
        )
    if sealed_scientific_contract is not None:
        validate_scientific_execution_evidence(
            plan_table,
            campaign,
            snapshot.execution_evidence,
            sealed_scientific_contract,
            allow_empty=descriptive_only,
        )
    elif descriptive_only:
        validate_descriptive_execution_evidence(snapshot.execution_evidence)
    with AnalysisPublication(campaign_root) as publication:
        plan_capture, run_capture = publication.capture(
            snapshot,
            sealed_scientific_contract,
            allow_empty_scientific_evidence=descriptive_only,
            derived_outputs=derived_outputs,
            derived_workers=derived_workers,
        )
        expected_ids = set(run_capture.expected_ids)
        completed_ids = set(run_capture.completed_ids)
        if not expected_ids:
            raise ValueError("plan contains no expected runs")
        failed_ids = _failure_ids(campaign_root, expected_ids - completed_ids)
        missing_ids = expected_ids - completed_ids - failed_ids
        completion_rate = len(completed_ids) / len(expected_ids)
        if not descriptive_only and completion_rate < completeness_threshold:
            raise ValueError(
                "campaign completeness "
                f"{completion_rate:.17g} is below threshold {completeness_threshold:.17g}: "
                f"missing={len(missing_ids)}, failed={len(failed_ids)}"
            )
        try:
            rows = []
            for run_id in sorted(completed_ids):
                artifacts = run_capture.artifacts[run_id]
                for indicator in indicators:
                    try:
                        value = indicator.compute(artifacts)
                    except Exception as error:
                        raise ValueError(
                            f"run {run_id}, indicator {indicator.name!r}: {error}"
                        ) from error
                    if type(value) is not float or not math.isfinite(value):
                        raise ValueError(
                            f"run {run_id}, indicator {indicator.name!r}: must return a finite float"
                        )
                    rows.append((run_id, indicator.name, value))
            schema = pa.schema(
                [
                    ("runId", pa.string()),
                    ("indicator", pa.string()),
                    ("value", pa.float64()),
                ]
            )
            table = pa.Table.from_arrays(
                [
                    pa.array((row[index] for row in rows), type=field.type)
                    for index, field in enumerate(schema)
                ],
                schema=schema,
            )
            outputs = {
                "indicators": table,
                "outputSummary": _output_summary_table(
                    plan_table,
                    rows,
                    tuple(indicator.name for indicator in indicators),
                ),
            }
            if seed_role == "replication":
                outputs["dispersion"] = _dispersion_table(plan_capture.path, rows)
            inference_status = None
            scientific_contract = sealed_scientific_contract
            sensitivity_table = None
            convergence_table = None
            if not descriptive_only:
                tables = opened.tables(rows)
                outputs.update(tables.outputs)
                sensitivity_table = tables.sensitivity
                convergence_table = tables.convergence
                if opened.pilot:
                    inference_status = "pilot_only"
            complete = (
                len(completed_ids) == len(expected_ids)
                and not missing_ids
                and not failed_ids
            )
            if not complete:
                inference_status = "incomplete_noninferential"
            elif descriptive_only:
                inference_status = "descriptive_noninferential"
            elif scientific_contract is None:
                inference_status = "demonstration_noninferential"
            criterion_reports = []
            converged = False
            if scientific_contract is not None and not descriptive_only:
                evidence_table, converged, criterion_reports = _convergence_evidence_table(
                    method,
                    scientific_contract["charter"],
                    convergence_table,
                    {
                        parameter["name"]
                        for parameter in scientific_contract["parameters"]
                        if parameter["name"] != "seed"
                        or scientific_contract["charter"]["stochastic"]["target"]
                        != "finite_seed_factor"
                    },
                )
                outputs["convergenceEvidence"] = evidence_table
                if inference_status != "pilot_only":
                    inference_status = "conditional" if converged else "unstable"
            def build_governed_report(
                records: Mapping[str, Mapping[str, object]],
            ) -> Mapping[str, object]:
                return _governed_report(
                    method=method,
                    inference_status=inference_status,
                    completion_rate=completion_rate,
                    expected=len(expected_ids),
                    completed=len(completed_ids),
                    missing=len(missing_ids),
                    failed=len(failed_ids),
                    output_records=records,
                    scientific_contract=scientific_contract,
                    sensitivity_table=sensitivity_table,
                    converged=converged,
                    criterion_reports=criterion_reports,
                )

            def guard_indicators() -> None:
                if tuple(_current_indicator_identities(indicators)) != indicator_identities:
                    raise RuntimeError("indicator implementation changed during analysis")

            guard_indicators()
            published = publication.publish(
                outputs,
                {
                "sensitivityMethod": method if "sensitivity" in outputs else None,
                "completionRate": completion_rate,
                "expected": len(expected_ids),
                "completed": len(completed_ids),
                "missing": len(missing_ids),
                "failed": len(failed_ids),
                "inferenceStatus": inference_status,
                },
                governed_report=build_governed_report,
                meta_config_sha256=meta_config_sha256,
                analysis_options={
                    "campaign": campaign,
                    "completenessThreshold": completeness_threshold,
                    "seedRole": seed_role,
                    "method": method,
                    "bootstrapResamples": bootstrap_resamples,
                    "confidenceLevel": confidence_level,
                    "convergenceCheckpoints": (
                        list(convergence_checkpoints)
                        if convergence_checkpoints is not None
                        else None
                    ),
                    "screeningTopK": screening_top_k,
                    "descriptiveOnly": descriptive_only,
                },
                numerical_engine=opened.numerical_engine,
                plan=plan_capture,
                runs=run_capture,
                indicator_identities=indicator_identities,
                software_identity=analysis_software,
                indicator_guard=guard_indicators,
            )
            return AnalyzeResult(
                outputs=published.paths,
                sensitivity_method=method if "sensitivity" in outputs else None,
                runs=len(completed_ids),
                indicators=len(indicators),
                values=len(rows),
                completion_rate=completion_rate,
                expected=len(expected_ids),
                completed=len(completed_ids),
                missing=len(missing_ids),
                failed=len(failed_ids),
                inference_status=inference_status,
            )
        except BaseException:
            raise


def _current_indicator_identities(
    indicators: Sequence[Indicator],
) -> tuple[dict[str, object], ...]:
    return tuple(analysis_identity(indicator) for indicator in indicators)


def _validate_scientific_indicator_definitions(
    identities: Sequence[dict[str, object]], scientific_contract: dict
) -> None:
    for identity in identities:
        try:
            indicator_definition_sha256(identity)
        except ValueError as error:
            raise ValueError(
                f"current indicator {identity.get('name')!r} has incomplete scientific provenance"
            ) from error
    try:
        decision = scientific_contract["charter"]["decision"]
        primary_name = decision["primary_indicator"]
        sealed = decision["primary_indicator_definition"]
        sealed_sha256 = decision["primary_indicator_definition_sha256"]
    except (KeyError, TypeError) as error:
        raise ValueError("scientific plan has no sealed primary indicator definition") from error
    matches = [identity for identity in identities if identity.get("name") == primary_name]
    if len(matches) != 1:
        raise ValueError(
            "currently supplied indicators must contain the sealed primary indicator exactly once"
        )
    current = matches[0]
    try:
        current_sha256 = indicator_definition_sha256(current)
    except ValueError as error:
        raise ValueError("current primary indicator has incomplete scientific provenance") from error
    if current != sealed or current_sha256 != sealed_sha256:
        raise ValueError(
            "current primary indicator definition does not match the sealed scientific plan"
        )


# The methods that are not in ``METHODS`` yet, and what ``analyze`` does for them.
_UNREGISTERED_METHODS = frozenset(
    {"discrete_oat", "canonical_morris", "sobol", "multiscramble_sobol"}
)


def _open_unregistered(
    plan: pa.Table,
    method: str,
    options: _AnalysisOptions,
    structured_factors: dict[str, dict[str, list[str]]],
) -> OpenedPlan:
    """Validate every sealed row before run-state or indicator access."""

    contract = engine = None
    pilot = False
    if method == "discrete_oat":
        _discrete_oat_effects(plan, [])
    elif method == "canonical_morris":
        _canonical_morris_tables(
            plan,
            [],
            options.bootstrap_resamples,
            options.confidence_level,
            options.convergence_checkpoints,
            options.screening_top_k,
            include_noise_floor=False,
        )
        design = json.loads(plan.schema.metadata[b"canonicalMorrisDesign"])
        contract, engine = design["scientificContract"], design["numericalEngine"]
        pilot = contract["charter"]["stochastic"]["allocation"]["phase"] == "pilot"
    elif method == "sobol":
        _sobol_ranking(
            plan,
            [],
            options.bootstrap_resamples,
            options.confidence_level,
            structured_factors,
        )
    else:
        _multiscramble_sobol_tables(
            plan, [], options.confidence_level, structured_factors
        )
        design = json.loads(plan.schema.metadata[b"multiScrambleSobolDesign"])
        contract, engine = design["scientificContract"], design["numericalEngine"]
    return _UnregisteredPlan(
        contract, engine, pilot, plan, method, options, structured_factors
    )


@dataclass(frozen=True)
class _UnregisteredPlan:
    scientific_contract: dict | None
    numerical_engine: dict | None
    pilot: bool
    plan: pa.Table
    method: str
    options: _AnalysisOptions
    structured_factors: dict[str, dict[str, list[str]]]
    definition: None = None

    def tables(self, observations: list[tuple[str, str, float]]) -> MethodTables:
        plan, options = self.plan, self.options
        if self.method == "discrete_oat":
            return MethodTables(
                {"sensitivity": _discrete_oat_effects(plan, observations)}
            )
        if self.method == "canonical_morris":
            ranking, convergence, reversals, noise = _canonical_morris_tables(
                plan,
                observations,
                options.bootstrap_resamples,
                options.confidence_level,
                options.convergence_checkpoints,
                options.screening_top_k,
                include_noise_floor=True,
            )
            outputs: dict[str, pa.Table | bytes] = {
                "sensitivity": ranking,
                "convergence": convergence,
                "rankReversals": reversals,
                "noiseFloor": noise,
            }
            if self.pilot:
                sealed = json.loads(plan.schema.metadata[b"canonicalMorrisDesign"])
                outputs["replicationAllocation"] = json.dumps(
                    _replication_allocation(sealed, noise),
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            return MethodTables(outputs, ranking, convergence)
        if self.method == "sobol":
            indices, second_order, summary = _sobol_tables(
                plan,
                observations,
                options.bootstrap_resamples,
                options.confidence_level,
                self.structured_factors,
            )
            outputs = {"sensitivity": indices}
            if second_order is not None:
                outputs["secondOrder"] = second_order
            outputs["sobolSummary"] = summary
            sensitivity = convergence = None
            bootstrap = {
                "bootstrap_resamples": options.bootstrap_resamples,
                "confidence_level": options.confidence_level,
            }
        else:
            indices, by_scramble, convergence, diagnostics = _multiscramble_sobol_tables(
                plan, observations, options.confidence_level, self.structured_factors
            )
            outputs = {
                "sensitivity": indices,
                "byScramble": by_scramble,
                "convergence": convergence,
                "diagnostics": diagnostics,
            }
            sensitivity = indices
            bootstrap = {}
        outputs["levelSummary"], outputs["varianceShare"] = level_tables(
            plan, observations, self.method, **bootstrap
        )
        return MethodTables(outputs, sensitivity, convergence)


def _failure_ids(campaign_root: Path, incomplete: set[str]) -> set[str]:
    logs = campaign_root / "logs"
    if not logs.exists() and not platform.is_link(logs):
        return set()
    if platform.is_link(logs) or not logs.is_dir():
        raise ValueError("logs must be a regular non-symlink directory")
    failed = set()
    for run_id in incomplete:
        path = logs / f"{run_id}.log"
        if not path.exists() and not platform.is_link(path):
            continue
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
                raise ValueError("must be a non-empty regular file")
            descriptor = open_regular(path)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
                    raise ValueError("must be a non-empty regular file")
                if not os.read(descriptor, 1):
                    raise ValueError("must be readable and non-empty")
            finally:
                os.close(descriptor)
        except Exception as error:
            raise ValueError(f"invalid failure log {path}: {error}") from error
        failed.add(run_id)
    return failed


def _dispersion_table(plan: Path, rows: list[tuple[str, str, float]]) -> pa.Table:
    table = read_parquet(plan)
    fixed = {"designId", "method", "role", "runId", "seed", "contextHash"}
    parameters = tuple(sorted(set(table.column_names) - fixed))
    reserved = {"indicator", "n", "mean", "std", "cv", "ci95_low", "ci95_high"}
    collision = set(parameters) & reserved
    if collision:
        raise ValueError(
            f"plan parameters collide with dispersion columns: {sorted(collision)}"
        )
    configurations: dict[str, tuple] = {}
    for row in table.select(("runId", *parameters)).to_pylist():
        key = tuple(row[name] for name in parameters)
        previous = configurations.setdefault(row["runId"], key)
        if previous != key:
            raise ValueError(
                f"plan has inconsistent configuration for runId {row['runId']}"
            )
    groups: dict[tuple, list[float]] = {}
    for run_id, indicator, value in rows:
        groups.setdefault((*configurations[run_id], indicator), []).append(value)
    # Two-sided 95% Student quantile for each number of values observed.
    critical = {
        n: float(student_t.ppf(0.975, n - 1))
        for n in set(map(len, groups.values()))
        if n > 1
    }
    result = []
    for key in sorted(groups):
        values = groups[key]
        n = len(values)
        mean = statistics.fmean(values)
        std = statistics.stdev(values) if n > 1 else None
        margin = critical[n] * std / n**0.5 if std is not None else None
        if margin is not None and not math.isfinite(margin):
            margin = None
        cv = None if std is None or mean == 0 else std / abs(mean)
        if cv is not None and not math.isfinite(cv):
            cv = None
        low = None if margin is None else mean - margin
        high = None if margin is None else mean + margin
        if low is not None and not math.isfinite(low):
            low = None
        if high is not None and not math.isfinite(high):
            high = None
        result.append((*key, n, mean, std, cv, low, high))
    fields = [table.schema.field(name) for name in parameters] + [
        pa.field("indicator", pa.string(), nullable=False),
        pa.field("n", pa.int64(), nullable=False),
        pa.field("mean", pa.float64(), nullable=False),
        pa.field("std", pa.float64()),
        pa.field("cv", pa.float64()),
        pa.field("ci95_low", pa.float64()),
        pa.field("ci95_high", pa.float64()),
    ]
    schema = pa.schema(fields)
    return rows_to_table(result, schema)


def _validate_indicators(indicators: Sequence[Indicator]) -> None:
    names: set[str] = set()
    identities: set[object] = set()
    for indicator in indicators:
        if indicator.name in names:
            raise ValueError(f"duplicate indicator name: {indicator.name}")
        names.add(indicator.name)
        identity = getattr(indicator, "identity", None)
        if identity is not None:
            if identity in identities:
                raise ValueError(f"duplicate indicator identity: {identity!r}")
            identities.add(identity)
