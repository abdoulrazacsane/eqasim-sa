"""Frozen plans and analysis tables of every method, at a fixed software identity.

``tests/fixtures/method-references`` describes what the methods produced before
their code moved behind one interface. Never regenerate it to make a test pass.

``python -m tests.method_references <folder>`` writes the references of the
source tree it runs in. Run it in two trees and compare the folders with
``diff -r``. Only ``CASES``, ``fixed_software`` and ``analyzed_tables`` know
internal names and signatures.
"""

import copy
import json
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.adapters.meta_config  # noqa: F401  (see fixed_software)
import eqasim_sa.core.indicators as indicators_module
import eqasim_sa.core.software_identity as software_module
from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.indicators import OutputDeclaration, indicator_definition_sha256
from eqasim_sa.core.ledger import RunRecord
from eqasim_sa.core.plan import Design, build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.provenance_helpers import (
    context_hash,
    execution_evidence,
    scientific_context_descriptor,
    scientific_indicator,
    scientific_indicator_definition,
    tv_table,
    write_artifact,
    write_verified_run,
)
from tests.test_canonical_morris_plan import canonical_design
from tests.test_multiscramble_sobol_plan import multiscramble_design
from tests.test_plan import base, design, discrete_oat_design, sobol_design
from tests.test_structured_configurations import CONFIGURATIONS, _grid_design


REFERENCES = Path(__file__).with_name("fixtures") / "method-references"
VERSION = "0.6.0"
SHA256 = "0" * 64
CAMPAIGN = "references"
SECOND = "second"
THIRD = "third"


def fixed_software(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give eqasim-sa one version and one digest wherever they are recorded.

    The package root and the source states stay real, because the analysis
    verifies them. An indicator definition records the digest of its own source
    file: it is fixed too.

    Limit: a module first imported while the patch is active would keep the
    fixed function afterwards. ``analyze`` and ``meta_config``, the two users of
    ``read_software_identity``, are therefore imported at the top of this file;
    import any new user there too.
    """

    real = software_module.read_software_identity

    def fixed(*args, **kwargs):  # type: ignore[no-untyped-def]
        return replace(real(*args, **kwargs), version=VERSION, sha256=SHA256)

    for name, module in list(sys.modules.items()):
        if (
            name.partition(".")[0] == "eqasim_sa"
            and getattr(module, "read_software_identity", None) is real
        ):
            monkeypatch.setattr(module, "read_software_identity", fixed)
    monkeypatch.setattr(indicators_module, "_source_sha256", lambda value: SHA256)


def _sealed(original: Design, primary: str = "age", **changes) -> Design:  # type: ignore[no-untyped-def]
    """The design of a test factory, bound to the fixed software identity.

    The factories read the real identity when they are imported, so the context
    and the software of the contract are replaced here. ``primary`` is the
    output read by the primary indicator.
    """

    descriptor = {**scientific_context_descriptor(), "eqasimSaVersion": VERSION}
    contract = changes.pop(
        "scientific_contract", getattr(original, "scientific_contract", None)
    )
    if contract is not None:
        contract = copy.deepcopy(contract)
        contract["software"] = {"eqasimSaVersion": VERSION, "eqasimSaSha256": SHA256}
        definition = scientific_indicator_definition(primary)
        contract["charter"]["decision"].update(
            primary_indicator=definition["name"],
            primary_indicator_definition=definition,
            primary_indicator_definition_sha256=indicator_definition_sha256(definition),
        )
        changes["scientific_contract"] = contract
    first = "value" if original.method == "canonical_morris" else "age"
    return replace(
        original,
        context_descriptor=descriptor,
        context_hash=context_hash(descriptor),
        outputs={
            name: OutputDeclaration(f"{name}.csv", ",")
            for name in (first, SECOND, THIRD)
        },
        **changes,
    )


# Seeds, scramble seeds and factor levels are unsorted wherever that is valid: the
# plan follows the declared order, and a sort would go unnoticed otherwise. The
# levels of ``discrete_oat``, the convergence checkpoints and the base sample
# sizes have to be ascending.


def _grid(root: Path) -> Design:
    return _sealed(
        design(root, factors={"b": ["y", "z", "x"], "a": [2, 1]}, seeds=(42, 41))
    )


def _grid_structured(root: Path) -> Design:
    original = _grid_design(root)
    return _sealed(
        original, factors={**original.factors, "a": [2, 1]}, seeds=(42, 41)
    )


def _discrete_oat(root: Path) -> Design:
    return _sealed(discrete_oat_design(root, seeds=(42, 41)))


def _morris(root: Path) -> Design:
    """No two factors have equal ``mu_star`` up to rounding, unless both are
    exactly inert: a rank would depend on the machine. Keep it so."""

    return canonical_design(
        root,
        design_seed=20260846,
        factors={
            "b": ["low", "middle", "high"],
            "a": [20, 10],
            "c": [1.5, 4.0, 0.5],
            "d": [1, 2],
        },
        seeds=(42, 41),
        trajectories=4,
        convergence_checkpoints=(2, 3, 4),
        screening_top_k=1,
    )


def _canonical_morris_pilot(root: Path) -> Design:
    """A pilot. Its primary indicator is the second one: the first does not
    depend on the seed, so its recommended allocation would be trivial."""

    original = _morris(root)
    contract = copy.deepcopy(original.scientific_contract)
    contract["charter"]["stochastic"]["allocation"]["target_mcse"] = 0.005
    return _sealed(original, SECOND, scientific_contract=contract)


def _canonical_morris_production(root: Path) -> Design:
    original = _morris(root)
    contract = copy.deepcopy(original.scientific_contract)
    contract["charter"]["stochastic"]["allocation"].update(
        phase="production",
        selected_replications=len(original.seeds),
        provenance="Pilot campaign",
    )
    return _sealed(original, "value", scientific_contract=contract)


# With this seed no two factors have equal total orders up to rounding, and some
# bootstrap resamples are degenerate. Keep it so.
SOBOL_SEED = 20260819


def _sobol(root: Path) -> Design:
    return _sealed(
        sobol_design(
            root,
            factors={"b": ["y", "z", "x"], "a": [2, 1]},
            seeds=(103, 101, 102),
            design_seed=SOBOL_SEED,
        )
    )


def _sobol_structured(root: Path) -> Design:
    return _sealed(
        sobol_design(
            root,
            base_config={"config": {"a": 1, "matching_attributes": ["sex"]}},
            factors={"matching_attributes": list(CONFIGURATIONS), "a": [2, 1]},
            seeds=(103, 101, 102),
            design_seed=SOBOL_SEED,
            structured_factors={"matching_attributes": copy.deepcopy(CONFIGURATIONS)},
        )
    )


def _multiscramble(root: Path, support: list, objective: str, **changes) -> Design:  # type: ignore[no-untyped-def]
    """The multi-scramble factory with a second factor ``b``.

    With these scrambles no index, nor the gap between the two orders, is equal
    to 0 or 1 up to rounding, unless it is exactly 0: an out-of-range flag would
    depend on the machine. Keep it so.
    """

    original = multiscramble_design(root)
    distribution = {**original.distributions["a"], "provenance": "declared support for b"}
    contract = copy.deepcopy(original.scientific_contract)
    charter = contract["charter"]
    charter["budget"]["maximum_runs"] = 1000
    charter["stopping"][0]["threshold"] = 1.0  # passed at one checkpoint of two
    charter["decision"]["objective"] = objective
    charter["decision"]["practical_tolerance"] = 0.5 if objective == "ff" else None
    inventory = charter["uncertainty"]["inventory"]["parameters"]
    inventory.insert(1, {**inventory[0], "name": "b"})
    factors, seeds = {"a": [1, 0], "b": support}, (20, 10)
    parameter_a, parameter_seed = contract["parameters"]
    parameter_a["support"], parameter_seed["support"] = factors["a"], list(seeds)
    contract["parameters"].insert(
        1, {"name": "b", "support": support, "distribution": distribution}
    )
    return _sealed(
        original,
        factors=factors,
        seeds=seeds,
        distributions={**original.distributions, "b": distribution},
        scientific_contract=contract,
        base_sample_sizes=(4, 8),
        scramble_seeds=(22, 2, 24, 13),
        **changes,
    )


def _multiscramble_sobol(root: Path) -> Design:
    return _multiscramble(root, [1.5, 4.0, 0.5], "fp")


def _multiscramble_sobol_structured(root: Path) -> Design:
    payloads = {"none": ["x"], "both": ["x", "y"], "other": ["y"]}
    base_config = base()
    base_config["config"]["b"] = ["x"]
    return _multiscramble(
        root,
        list(payloads),
        "ff",
        base_config=base_config,
        structured_factors={"b": payloads},
    )


CASES: Mapping[str, Callable[[Path], Design]] = {
    "grid": _grid,
    "grid-structured": _grid_structured,
    "discrete_oat": _discrete_oat,
    "canonical_morris-pilot": _canonical_morris_pilot,
    "canonical_morris-production": _canonical_morris_production,
    "sobol": _sobol,
    "sobol-structured": _sobol_structured,
    "multiscramble_sobol": _multiscramble_sobol,
    "multiscramble_sobol-structured": _multiscramble_sobol_structured,
}


def plan_document(plan: pa.Table) -> str:
    """The sealed metadata, in their order, the columns and every row, as JSON."""

    def lines(items) -> str:  # type: ignore[no-untyped-def]
        return ",\n".join(
            json.dumps(item, separators=(",", ":"), allow_nan=False) for item in items
        )

    metadata = [
        [key.decode("utf-8"), value.decode("utf-8")]
        for key, value in (plan.schema.metadata or {}).items()
    ]
    columns = [[field.name, str(field.type), field.nullable] for field in plan.schema]
    rows = zip(*(column.to_pylist() for column in plan.columns), strict=True)
    return (
        f'{{"metadata":[\n{lines(metadata)}\n],\n"columns":[\n{lines(columns)}\n],\n'
        f'"rows":[\n{lines(rows)}\n]}}\n'
    )


def sealed_plan(root: Path, case: str) -> pa.Table:
    """Publish the plan of ``case`` under ``root`` and read it back."""

    build_plan(CASES[case](root))
    return read_parquet(root / "plan.parquet")


def observations(plan: pa.Table) -> list[tuple[str, str, float]]:
    """Three values in [0, 1] per run, computed from the plan alone.

    The first is additive in the factor ranks. The second has an interaction
    and an additive seed term. The third has a slope per factor that depends on
    the seed: without it every ``seed_std`` and reversal probability is zero.
    The divisor is a power of two, so every value is exact in binary. The total
    variation read back from the archive may differ from it by one rounding
    (about 6e-17): the indicator normalizes its columns with two divisions.
    Morris bootstrap ranks, reversal and tie probabilities compare effects for
    exact equality, so they depend on these roundings. They only use IEEE
    divisions and correctly rounded sums, the same on every machine.
    """

    declared = json.loads(plan.schema.metadata[b"outputsDeclaration"])
    (first,) = (item["name"] for item in declared if item["name"] not in (SECOND, THIRD))
    factors = plan.column_names[plan.column_names.index("contextHash") + 1 :]
    domains = [sorted(set(plan[name].to_pylist())) for name in factors]
    last = [len(domain) - 1 for domain in domains]

    def values(ranks: list[int], slopes: list[int]) -> tuple[float, float, float]:
        return (
            float(sum((index + 1) * rank for index, rank in enumerate(ranks))),
            ranks[0] * ranks[1] + 0.25 * slopes[0],
            float(sum(slope * rank for slope, rank in zip(slopes, ranks))),
        )

    divisor = 1
    while divisor < max(values(last, [6] * len(last))):
        divisor *= 2
    result = {}
    for row in plan.to_pylist():
        ranks = [domain.index(row[name]) for name, domain in zip(factors, domains)]
        # Base-7 digits of the seed; the first is ``seed % 7``.
        slopes = [row["seed"] // 7**index % 7 for index in range(len(factors))]
        result[row["runId"]] = values(ranks, slopes)
    return [
        (run_id, f"tv_distance({name}, ref=reference)", value / divisor)
        for run_id, triple in result.items()
        for name, value in zip((first, SECOND, THIRD), triple)
    ]


def _json_table(document: object) -> pa.Table:
    """One row per leaf: a float in ``number``, anything else as JSON in ``text``."""

    rows = []

    def visit(path: str, value: object) -> None:
        if isinstance(value, (dict, list)) and value:
            items = value.items() if isinstance(value, dict) else enumerate(value)
            for key, item in items:
                visit(f"{path}/{key}", item)
        elif type(value) is float:
            rows.append({"path": path, "text": None, "number": value})
        else:
            rows.append({"path": path, "text": json.dumps(value), "number": None})

    visit("", document)
    return pa.Table.from_pylist(
        rows,
        schema=pa.schema(
            [("path", pa.string()), ("text", pa.string()), ("number", pa.float64())]
        ),
    )


def frozen_plan(case: str) -> pa.Table:
    """The table that ``plan_document`` froze in the ``plan.json`` of ``case``."""

    document = json.loads((REFERENCES / case / "plan.json").read_bytes())
    fields = [pa.field(name, kind, null) for name, kind, null in document["columns"]]
    metadata = {
        key.encode("utf-8"): value.encode("utf-8") for key, value in document["metadata"]
    }
    columns = zip(*document["rows"], strict=True)
    return pa.Table.from_arrays(
        [pa.array(column, field.type) for column, field in zip(columns, fields)],
        schema=pa.schema(fields, metadata=metadata),
    )


def analyzed_tables(
    root: Path, case: str, written: pa.Table | None = None
) -> dict[str, pa.Table]:
    """Run ``analyze`` on real archives holding ``observations``: role -> table.

    ``written`` is a plan made earlier, analyzed instead of a new one.
    The JSON outputs become tables. ``capturedRunSet`` is left out: it lists the
    archives, not results. So are the file digests of the governed report: they
    depend on the Parquet writer.
    """

    design = CASES[case](root)
    if written is None:
        build_plan(design)
    else:
        root.mkdir(parents=True)
        pq.write_table(written, root / "plan.parquet")
    plan = read_parquet(root / "plan.parquet")
    evidence = replace(execution_evidence(design.context_hash), eqasim_sa_sha256=SHA256)
    factors = plan.column_names[plan.column_names.index("contextHash") + 1 :]
    rows = {row["runId"]: row for row in plan.to_pylist()}
    for run_id, indicator, value in observations(plan):
        name = indicator.removeprefix("tv_distance(").partition(",")[0]
        write_artifact(root / "archives" / run_id, name, tv_table(value))
    for run_id, row in rows.items():
        parameters = {name: row[name] for name in factors}
        record = RunRecord(
            run_id, CAMPAIGN, row["seed"], design.context_hash, "node", 1.0, parameters
        )
        write_verified_run(root, record, evidence)

    options: dict[str, object] = {}
    if design.method in {"sobol", "multiscramble_sobol"}:
        options["seed_role"] = "factor"
    if design.method == "sobol":
        options.update(bootstrap_resamples=50, confidence_level=0.9)
    if design.method in {"canonical_morris", "multiscramble_sobol"}:
        options["confidence_level"] = design.confidence_level
    if design.method == "canonical_morris":
        options.update(
            bootstrap_resamples=design.bootstrap_resamples,
            convergence_checkpoints=design.convergence_checkpoints,
            screening_top_k=design.screening_top_k,
        )
    result = analyze(
        root,
        tuple(scientific_indicator(name) for name in design.outputs),
        campaign=CAMPAIGN,
        completeness_threshold=1.0,
        method=design.method,
        **options,
    )
    tables = {}
    for role, path in result.outputs.items():
        if role == "capturedRunSet":
            continue
        if path.suffix == ".parquet":
            tables[role] = read_parquet(path)
            continue
        document = json.loads(path.read_bytes())
        if role == "governedReport":
            for record in document["evidence"].values():
                if record is not None:
                    del record["sha256"]
        tables[role] = _json_table(document)
    return tables


def publication_document(root: Path) -> str:
    """What identifies the analysis published under ``root``, as JSON.

    ``analysisOptions`` and ``numericalEngine`` enter ``generationId``: they are
    compared exactly. The identifier itself depends on the Parquet writer.
    """

    manifest = json.loads((root / "analysis-generation.json").read_bytes())
    provenance = manifest["provenance"]
    document = {
        "sensitivityMethod": manifest["sensitivityMethod"],
        "analysisOptions": provenance["analysisOptions"],
        "numericalEngine": provenance["numericalEngine"],
        "outputs": {
            role: Path(record["path"]).name
            for role, record in manifest["outputs"].items()
        },
    }
    return json.dumps(document, indent=1, sort_keys=True, allow_nan=False) + "\n"


def write_references(destination: Path) -> None:
    """Write the references of every case into ``destination``, a new folder."""

    destination.mkdir(parents=True)
    for case in CASES:
        folder = destination / case
        folder.mkdir()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            texts = {"plan.json": plan_document(sealed_plan(root / "plan", case))}
            tables = analyzed_tables(root / "analysis", case)
            texts["publication.json"] = publication_document(root / "analysis")
        for name, text in texts.items():
            (folder / name).write_bytes(text.encode("utf-8"))
        for role, table in tables.items():
            pq.write_table(table, folder / f"{role}.parquet", compression="none")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m tests.method_references <new folder>")
    print(f"source tree: {Path(software_module.__file__).parents[1]}", file=sys.stderr)
    with pytest.MonkeyPatch.context() as patch:
        fixed_software(patch)
        write_references(Path(sys.argv[1]))
