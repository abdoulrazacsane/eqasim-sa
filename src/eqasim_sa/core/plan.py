"""Build deterministic campaign plans and validate their sealed metadata."""

import copy
import json
import math
import os
import re
import stat
import time
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pyarrow as pa

from eqasim_sa.core.campaign_folder import (
    PLAN_FILE,
    TECHNICAL_DIRECTORY,
    TRANSACTIONS_DIRECTORY,
    is_temporary,
    links_are_ours,
    owned_regular,
)
from eqasim_sa.core.context_identity import ExecutionContextIdentity
from eqasim_sa.core.indicators import OutputDeclaration, validate_output_name
from eqasim_sa.core.methods.common import (
    MAX_PLAN_CELLS,
    MAX_PLAN_POSITIONS,
    _json,
    design_id,
    is_signed_int64,
)
from eqasim_sa.core.methods.design import (
    CanonicalMorrisDesign,
    DiscreteOATDesign,
    GridDesign,
    MultiScrambleSobolDesign,
    SobolDesign,
)
from eqasim_sa.core.methods.method import Cost
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.methods.structured import (
    FIXED,
    NAME,
    _structured_json,
    plan_schema_version,
)
from eqasim_sa.core.ledger import RESERVED_COLUMNS
from eqasim_sa.core.run import (
    RunSpec,
    compute_run_id,
    model_document_bytes,
    validate_model_document,
)
from eqasim_sa.utils import platform
from eqasim_sa.utils.arrow import read_parquet
from eqasim_sa.utils.filesystem import (
    PublicationOutcomeUnknown,
    file_identity,
    file_lease,
    file_state,
    fsync_directory,
    owned_by_current_user,
    reject_links_below,
    secure_directory,
    write_parquet_exclusive,
)
from eqasim_sa.utils.names import is_os_metadata_file

HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class SealedPlanInputs:
    """What a published plan sealed: eqasim model document and context."""

    model_document: dict
    context_descriptor: dict[str, str]
    context_hash: str


@dataclass(frozen=True)
class PlanResult:
    """Publication status and cardinalities of a deterministic plan."""

    status: str
    path: Path
    design_positions: int
    unique_runs: int
    context_hash: str


def estimate_plan(
    design_positions: int,
    run_ids: tuple[str, ...],
    plan_bytes: int,
    observations: tuple[tuple[float, int, int], ...],
    workers: int,
    method: str,
    formula_inputs: dict | None,
) -> dict:
    """Estimate campaign resources from design size and calibration data.

    ``formula_inputs`` gives the size of the design for ``method``: Grid takes
    ``{"R": seeds, "L": {factor: levels}}``; the other methods take the
    integers named in their formula.
    """

    if any(
        type(value) is not int or value < 0 for value in (design_positions, plan_bytes)
    ):
        raise ValueError(
            "design positions and plan bytes must be non-negative integers"
        )
    if not observations:
        raise ValueError("no completed calibration run yet")
    if any(
        type(duration) not in (int, float)
        or not math.isfinite(duration)
        or duration < 0
        or type(size) is not int
        or size < 0
        or type(scratch) is not int
        or scratch < 0
        for duration, size, scratch in observations
    ):
        raise ValueError(
            "observation duration, durable bytes and scratch bytes must be finite and non-negative"
        )
    if isinstance(workers, bool) or not isinstance(workers, int) or workers <= 0:
        raise ValueError("workers must be a strictly positive integer")
    if method not in METHODS:
        raise ValueError(f"unsupported estimate method: {method}")
    METHODS[method].check_cost(Cost(formula_inputs, design_positions))
    count, runs = len(observations), len(set(run_ids))
    durations, durable_bytes, scratch_bytes = zip(*observations)
    mean_duration = sum(durations) / count
    mean_bytes = sum(durable_bytes) / count
    observed_scratch = max(scratch_bytes)
    hours, disk = runs * mean_duration / 3600, math.ceil(plan_bytes + runs * mean_bytes)
    scratch = workers * observed_scratch
    if not all(
        math.isfinite(value) and value >= 0
        for value in (mean_duration, mean_bytes, hours, disk, scratch)
    ):
        raise OverflowError("estimate exceeds finite JSON numeric range")
    return {
        "status": "estimated",
        "estimateVersion": 2,
        "method": method,
        "formula": METHODS[method].formula,
        "formulaInputs": formula_inputs,
        "designPositions": design_positions,
        "runs": runs,
        "calibrationRuns": count,
        "meanDurationSeconds": mean_duration,
        "meanDurableBytesPerRun": mean_bytes,
        "estimatedComputeHours": hours,
        "estimatedDiskBytes": disk,
        "workers": workers,
        "observedScratchBytesPerWorker": observed_scratch,
        "estimatedScratchBytes": scratch,
        "error": None,
    }


def _scalar(name: str, value: object) -> None:
    if type(value) not in (int, float, str):
        raise TypeError(f"factor {name!r} must be scalar")
    if (
        type(value) is int
        and not -(2**63) <= value < 2**63
        or type(value) is float
        and not math.isfinite(value)
        or type(value) is str
        and (not value or "\0" in value)
    ):
        raise ValueError(
            f"factor {name!r} values must be finite int64 or non-empty strings without NUL"
        )


Design = GridDesign | DiscreteOATDesign | CanonicalMorrisDesign | SobolDesign | MultiScrambleSobolDesign


def _validate_plan_allocation(design: Design, names: tuple[str, ...]) -> None:
    positions = METHODS[design.method].cost(design).positions
    if positions > MAX_PLAN_POSITIONS:
        raise ValueError(
            f"{design.method} allocation exceeds the safe cap of "
            f"{MAX_PLAN_POSITIONS} design positions"
        )
    columns = len(names) - ("seed" in names) + len(FIXED)
    if positions * columns > MAX_PLAN_CELLS:
        raise ValueError(
            f"{design.method} allocation exceeds the safe cap of "
            f"{MAX_PLAN_CELLS} table cells"
        )


def _validate(design: Design) -> tuple[str, ...]:
    if design.method not in METHODS:
        # The methods whose seed is a factor come last.
        *others, last = sorted(
            METHODS, key=lambda name: METHODS[name].seed_role == "factor"
        )
        raise ValueError(f"method must be {', '.join(others)} or {last}")
    if not isinstance(design.base_config, dict) or not isinstance(
        design.base_config.get("config"), dict
    ):
        raise TypeError("base configuration and its config block must be mappings")
    _json(design.base_config)
    names = tuple(sorted(design.factors))
    if not isinstance(design.structured_factors, dict):
        raise TypeError("structured_factors must be a mapping")
    if set(design.structured_factors) - set(names):
        raise ValueError("structured_factors must name declared factors")
    method = METHODS[design.method]
    method.check_factors(design)
    if not names:
        raise ValueError("at least one factor is required")
    for name in names:
        if (
            type(name) is not str
            or not NAME.fullmatch(name)
            or name in FIXED + RESERVED_COLUMNS
        ):
            raise ValueError(f"invalid or reserved factor name: {name!r}")
        values = design.factors[name]
        if not isinstance(values, list) or not values:
            raise ValueError(f"factor {name!r} values must be a non-empty list")
        for value in values:
            _scalar(name, value)
        if len({type(value) for value in values}) != 1:
            raise TypeError(f"factor {name!r} levels must have the same type")
        if method.distinct_levels and len(values) < 2:
            raise ValueError(f"factor {name!r} needs two or more values")
        if method.distinct_levels and len(set(values)) != len(values):
            raise ValueError(f"factor {name!r} values must be distinct")
        if name in design.structured_factors:
            configurations = design.structured_factors[name]
            if list(configurations) != values:
                raise ValueError(
                    f"structured factor {name!r} labels must exactly match factor support"
                )
            if name not in design.base_config["config"]:
                raise ValueError(f"structured factor {name!r} is absent from base config")
            base_value = design.base_config["config"][name]
            if not isinstance(base_value, list) or any(
                not isinstance(item, str) for item in base_value
            ):
                raise TypeError(
                    f"structured factor {name!r} base config value must be a list of strings"
                )
            payloads = []
            for label, payload in configurations.items():
                if not isinstance(label, str) or not label or "\0" in label:
                    raise ValueError("structured factor labels must be safe strings")
                if (
                    not isinstance(payload, list)
                    or not payload
                    or any(
                        not isinstance(item, str) or not item or "\0" in item
                        for item in payload
                    )
                    or len(set(payload)) != len(payload)
                ):
                    raise ValueError(
                        f"structured factor {name!r} payloads must be non-empty unique string lists"
                    )
                payloads.append(tuple(payload))
            if len(set(payloads)) != len(payloads):
                raise ValueError(f"structured factor {name!r} payloads must be distinct")
    if not design.seeds or not all(is_signed_int64(seed) for seed in design.seeds):
        raise ValueError("seeds must be non-empty signed int64 values")
    if len(set(design.seeds)) != len(design.seeds):
        raise ValueError("seeds must be unique")
    if not HEX64.fullmatch(design.context_hash):
        raise ValueError(
            "context_hash must contain 64 lowercase hexadecimal characters"
        )
    try:
        context_identity = ExecutionContextIdentity.from_descriptor(
            design.context_descriptor
        )
    except ValueError:
        raise ValueError("context_descriptor must contain exactly four string keys")
    if context_identity.sha256 != design.context_hash:
        raise ValueError("context_hash does not match context_descriptor")
    _outputs_declaration(design)
    method.check_settings(design)
    # Before ``validate``, whose computations may be expensive.
    _validate_plan_allocation(design, names)
    return method.validate(design)


def _outputs_declaration(design: Design) -> bytes:
    """Canonical sealed outputs: name, file and separator, sorted by name."""

    if not isinstance(design.outputs, Mapping):
        raise TypeError("outputs must be a mapping")
    entries = []
    for name, declaration in design.outputs.items():
        validate_output_name(name)
        if not isinstance(declaration, OutputDeclaration):
            raise TypeError(f"output {name!r} must be an OutputDeclaration")
        entries.append({"name": name, **declaration.sealed()})
    folded = [entry["name"].casefold() for entry in entries]
    if len(set(folded)) != len(folded):
        raise ValueError("output names must not differ only by case")
    return _json(sorted(entries, key=lambda entry: entry["name"].encode("utf-8")))


def _table(design: Design, names: tuple[str, ...]) -> pa.Table:
    metadata = {
        b"planSchemaVersion": b"",  # first key; the method gives the version
        b"canonicalizationVersion": b"1",
        b"contextDescriptor": ExecutionContextIdentity.from_descriptor(
            design.context_descriptor
        ).canonical_bytes,
        b"outputsDeclaration": _outputs_declaration(design),
        b"modelDocument": model_document_bytes(design.base_config),
    }
    if design.structured_factors:
        metadata.update(
            {
                b"structuredFactorsVersion": b"1",
                b"structuredFactors": _structured_json(design.structured_factors),
            }
        )
    method = METHODS[design.method]
    sealed = method.seal(design, names)
    metadata[b"planSchemaVersion"] = plan_schema_version(
        design.structured_factors, sealed.schema_version
    )
    metadata.update(sealed.metadata)
    columns = tuple(name for name in names if name != "seed")
    scalar_types = {int: pa.int64(), float: pa.float64(), str: pa.string()}
    types = (
        [pa.string()] * 4
        + [pa.int64(), pa.string()]
        + [scalar_types[type(design.factors[n][0])] for n in columns]
    )
    rows, identifiers, runs, resolved_runs = [], set(), {}, {}
    for levels, seed, role, preimage in method.positions(sealed.definition):
        identifier = design_id(method.domain, preimage)
        if identifier in identifiers:
            raise RuntimeError("designId collision between distinct design positions")
        identifiers.add(identifier)
        projected = (
            tuple(
                (
                    type(value),
                    value.hex() if type(value) is float else value,
                )
                for value in levels
            ),
            (type(seed), seed),
        )
        cached = resolved_runs.get(projected)
        if cached is None:
            resolved = resolve_config(design, columns, levels, seed)
            cached = (_json(resolved), compute_run_id(resolved, seed))
            resolved_runs[projected] = cached
        canonical, run_id = cached
        if runs.setdefault(run_id, canonical) != canonical:
            raise RuntimeError(
                "runId collision between distinct resolved configurations"
            )
        rows.append(
            [
                identifier,
                design.method,
                role,
                run_id,
                seed,
                design.context_hash,
                *levels,
            ]
        )
    schema = pa.schema(
        [
            pa.field(name, kind, nullable=False)
            for name, kind in zip((*FIXED, *columns), types)
        ],
        metadata=metadata,
    )
    arrays = [
        pa.array([row[i] for row in rows], type=kind) for i, kind in enumerate(types)
    ]
    return pa.Table.from_arrays(arrays, schema=schema)


def resolve_config(
    design: Design,
    names: tuple[str, ...],
    values: tuple,
    seed: int,
) -> dict:
    """Resolve one design point into an executable model configuration."""

    resolved = copy.deepcopy(design.base_config)
    nested = resolved["config"]
    for name, value in zip(names, values):
        nested[name] = copy.deepcopy(
            design.structured_factors[name][value]
            if name in design.structured_factors
            else value
        )
    nested["random_seed"] = seed
    return resolved


MISSING_MODEL_DOCUMENT = (
    "plan.parquet has no sealed modelDocument; plan a new campaign"
)
_CONTEXT_DRIFT = {
    "eqasimSourceSha256": "eqasim source",
    "dataManifestSha256": "data manifest",
    "lockfileSha256": "lockfile",
    "eqasimSaVersion": "eqasim-sa version",
}


def _explain_sealed_drift(
    expected: Mapping[bytes, bytes] | None, actual: Mapping[bytes, bytes] | None
) -> None:
    """Name the first context key, eqasim config or output that differs from the plan."""

    expected = expected or {}
    actual = actual or {}
    if b"modelDocument" not in actual:
        raise ValueError(MISSING_MODEL_DOCUMENT)
    try:
        planned = json.loads(actual[b"contextDescriptor"])
        current = json.loads(expected[b"contextDescriptor"])
    except (KeyError, TypeError, ValueError):
        planned = current = None
    if isinstance(planned, dict) and isinstance(current, dict):
        for key, label in _CONTEXT_DRIFT.items():
            if planned.get(key) != current.get(key):
                raise ValueError(f"{label} changed since plan ({key})")
    if actual.get(b"modelDocument") != expected.get(b"modelDocument"):
        raise ValueError("eqasim config changed since plan")
    try:
        planned_outputs = json.loads(actual[b"outputsDeclaration"])
        current_outputs = json.loads(expected[b"outputsDeclaration"])
        before = {entry["name"]: entry for entry in planned_outputs}
        after = {entry["name"]: entry for entry in current_outputs}
    except (KeyError, TypeError, ValueError):
        return
    for name in sorted(set(before) | set(after)):
        if name not in after:
            raise ValueError(f"output {name!r} removed since plan")
        if name not in before:
            raise ValueError(f"output {name!r} added since plan")
        for attribute in ("file", "separator"):
            if before[name].get(attribute) != after[name].get(attribute):
                raise ValueError(f"output {name!r} changed since plan: {attribute}")


def unique_config_seed_pairs(design: Design) -> bool:
    """Report whether every design row maps to a distinct run identity."""

    names = _validate(design)
    ids = _table(design, names)["runId"].to_pylist()
    return len(ids) == len(set(ids))


def _read_published_plan(path: Path) -> pa.Table:
    if platform.is_link(path) or not path.is_file():
        raise ValueError("plan.parquet must be a regular non-symlink file")
    transactions = path.parent / TECHNICAL_DIRECTORY / TRANSACTIONS_DIRECTORY
    if transactions.exists() or platform.is_link(transactions):
        reject_links_below(path.parent, transactions, "campaign transactions")
        secure_directory(transactions)
    actual = _read_committed_plan(path)
    if actual is None:
        raise ValueError("plan.parquet disappeared before its commit was proven")
    return actual


def sealed_inputs(plan_path: Path) -> SealedPlanInputs:
    """Read the eqasim model document and context sealed by a published plan."""

    metadata = _read_published_plan(plan_path).schema.metadata or {}
    if b"modelDocument" not in metadata:
        raise ValueError(MISSING_MODEL_DOCUMENT)
    document = validate_model_document(metadata[b"modelDocument"])
    try:
        identity = ExecutionContextIdentity.from_canonical_bytes(
            metadata[b"contextDescriptor"]
        )
    except (KeyError, ValueError) as error:
        raise ValueError("plan contextDescriptor metadata is invalid") from error
    return SealedPlanInputs(document, identity.as_dict(), identity.sha256)


def load_run_specs(
    path: Path, design: Design, campaign: str
) -> tuple[RunSpec, ...]:
    """Verify a sealed plan against its design and reconstruct unique runs."""

    if platform.is_link(path) or not path.is_file():
        raise ValueError("plan.parquet must be a regular non-symlink file")
    names = _validate(design)
    actual = _read_published_plan(path)
    expected = _table(design, names)
    same = expected.equals(actual)
    if METHODS[design.method].accepts_reordered_rows and expected.schema.equals(
        actual.schema, check_metadata=True
    ):
        expected_rows = {row["designId"]: row for row in expected.to_pylist()}
        actual_rows = {row["designId"]: row for row in actual.to_pylist()}
        same = len(actual_rows) == len(actual) and actual_rows == expected_rows
    if not expected.schema.equals(actual.schema, check_metadata=True) or not same:
        _explain_sealed_drift(expected.schema.metadata, actual.schema.metadata)
        raise ValueError(
            "plan schema, metadata, context, designId, factors, seed, or runId mismatch"
        )
    specs = {}
    for row in expected.to_pylist():
        if row["runId"] not in specs:
            columns = tuple(name for name in names if name != "seed")
            values = tuple(row[name] for name in columns)
            specs[row["runId"]] = RunSpec(
                campaign,
                resolve_config(design, columns, values, row["seed"]),
                row["seed"],
                design.context_hash,
                dict(zip(columns, values)),
            )
    return tuple(specs.values())


_PLAN_LOCK = "plan.lock"

# How long a reader waits for a publication in progress.
_PUBLICATION_SECONDS = 5.0

_PLAN_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def _plan_transactions(root: Path) -> Path:
    technical = root / TECHNICAL_DIRECTORY
    transactions = technical / TRANSACTIONS_DIRECTORY
    locks = technical / "locks"
    secure_directory(technical, create=True)
    foreign = sorted(
        {entry.name for entry in technical.iterdir()}
        - {TRANSACTIONS_DIRECTORY, "locks"}
    )
    if not foreign and os.path.lexists(locks):
        secure_directory(locks)
        foreign = sorted(
            f"locks/{entry.name}"
            for entry in locks.iterdir()
            if entry.name != _PLAN_LOCK
        )
    if foreign:
        raise FileExistsError(
            "campaign technical directory contains foreign state: "
            f".eqasim-sa/{foreign[0]}"
        )
    secure_directory(transactions, create=True)
    for entry in transactions.iterdir():
        try:
            info = entry.lstat()
        except FileNotFoundError:
            # A concurrent plan has just finished with it.
            continue
        if (
            not is_temporary(entry.name)
            or not stat.S_ISREG(info.st_mode)
            or not owned_by_current_user(info)
            or info.st_nlink not in {1, 2}
        ):
            raise FileExistsError(
                "campaign transaction directory contains foreign state: "
                f".eqasim-sa/transactions/{entry.name}"
            )
    return transactions


def _plan_lease(root: Path, *, blocking: bool):  # type: ignore[no-untyped-def]
    """The lease a ``plan`` holds while it publishes ``plan.parquet``."""

    locks = root / TECHNICAL_DIRECTORY / "locks"
    if not os.path.lexists(locks):
        # Not by secure_directory, which would hide why it cannot be created.
        locks.mkdir(exist_ok=True)
    secure_directory(locks)
    return file_lease(locks / _PLAN_LOCK, blocking=blocking)


def _has_second_name(root: Path) -> bool:
    """Whether ``plan.parquet`` has several links, all of them ours: the plan is
    being published, or its publication was interrupted."""

    destination = root / PLAN_FILE
    transactions = root / TECHNICAL_DIRECTORY / TRANSACTIONS_DIRECTORY
    try:
        links = destination.lstat().st_nlink
    except FileNotFoundError:
        return False
    if links == 1 or not owned_regular(destination):
        return False
    reject_links_below(root, transactions, "campaign transactions")
    return links_are_ours(destination, transactions)


def _finish_under_lease(root: Path) -> bool:
    """Finish an interrupted publication; the caller holds the plan lease.

    The content was flushed before it was linked: once the campaign folder is
    flushed too, a plan that nobody is publishing any more is committed, even if
    its second name cannot be removed. Return whether such a plan was found.
    """

    # Read again: the plan that held the lease may have just finished.
    if not _has_second_name(root):
        return False
    destination = root / PLAN_FILE
    transactions = root / TECHNICAL_DIRECTORY / TRANSACTIONS_DIRECTORY
    published = file_identity(destination.lstat())
    # A failure is reported: a power loss could still remove the plan.
    fsync_directory(root)
    try:
        for entry in transactions.iterdir():
            try:
                same = file_identity(entry.lstat()) == published
            except FileNotFoundError:
                continue
            # The other temporaries may belong to a live run.
            if same and is_temporary(entry.name):
                platform.remove_file(entry)
        fsync_directory(transactions)
    except OSError:
        pass
    return True


def _finish_publication(root: Path) -> bool:
    """``_finish_under_lease`` if no process holds the plan lease."""

    if not _has_second_name(root):
        return False
    try:
        with _plan_lease(root, blocking=False):
            return _finish_under_lease(root)
    except BlockingIOError:
        return False


def _wait_for_publication(deadline: float) -> None:
    """Pause before looking again at a publication in progress, until ``deadline``."""

    if time.monotonic() >= deadline:
        raise PublicationOutcomeUnknown(
            "plan publication remains visible without a proven commit"
        )
    time.sleep(0.001)


def settle_plan(campaign_root: Path) -> None:
    """Finish the publication of a plan whose command was interrupted.

    While another command holds the plan lease, wait for the plan to be
    committed, as long as a reader does and with the same final error. Nothing
    happens and nothing is created when ``plan.parquet`` has a single link or
    does not exist.
    """

    deadline = time.monotonic() + _PUBLICATION_SECONDS
    while _has_second_name(campaign_root) and not _finish_publication(campaign_root):
        _wait_for_publication(deadline)


def _read_committed_plan(
    destination: Path, *, leased: bool = False
) -> pa.Table | None:
    """Read only a plan whose exclusive publication has crossed its fsync point.

    ``leased`` tells that the caller holds the plan lease.
    """
    root = destination.parent
    transactions = root / TECHNICAL_DIRECTORY / TRANSACTIONS_DIRECTORY
    finish = _finish_under_lease if leased else _finish_publication
    deadline = time.monotonic() + _PUBLICATION_SECONDS
    while True:
        # True: several links may remain, but the plan is committed.
        committed = finish(root)
        try:
            if platform.is_link(destination):
                raise ValueError("plan.parquet must be a regular non-symlink file")
            descriptor = os.open(destination, _PLAN_READ_FLAGS)
        except FileNotFoundError:
            return None
        try:
            initial = os.fstat(descriptor)
            if not stat.S_ISREG(initial.st_mode):
                raise ValueError("plan.parquet must be a regular non-symlink file")
            if initial.st_nlink != 1 and not links_are_ours(destination, transactions):
                try:
                    visible = destination.lstat()
                except FileNotFoundError:
                    continue
                if (
                    file_identity(visible) != file_identity(initial)
                    or visible.st_nlink != initial.st_nlink
                ):
                    # The publication finished or was undone meanwhile.
                    continue
                raise ValueError(
                    "plan.parquet must not be a foreign hard-linked file"
                )
            if initial.st_nlink == 1 or committed:
                with os.fdopen(os.dup(descriptor), "rb") as stream:
                    table = read_parquet(stream)
                final = os.fstat(descriptor)
                try:
                    visible = destination.lstat()
                except FileNotFoundError:
                    continue
                if file_state(initial) == file_state(final) == file_state(visible):
                    return table
                if (
                    file_identity(visible) == file_identity(initial)
                    and visible.st_nlink != initial.st_nlink
                ):
                    # Another reader removed the second name meanwhile.
                    continue
                raise RuntimeError("plan.parquet changed while being read")
        finally:
            os.close(descriptor)
        _wait_for_publication(deadline)


def _same_plan(candidate: pa.Table, existing: pa.Table) -> bool:
    return candidate.schema.equals(
        existing.schema, check_metadata=True
    ) and candidate.equals(existing)


def _validate_existing_plan_technical(root: Path) -> None:
    technical = root / ".eqasim-sa"
    if not technical.exists() and not platform.is_link(technical):
        return
    secure_directory(technical)
    children = {entry.name: entry for entry in technical.iterdir()}
    foreign = sorted(set(children) - {"locks", "transactions", "slurm"})
    if foreign:
        raise FileExistsError(
            "campaign technical directory contains foreign state: "
            f".eqasim-sa/{foreign[0]}"
        )
    for child in children.values():
        secure_directory(child)


def build_plan(design: Design) -> PlanResult:
    """Create or verify an immutable deterministic plan for a campaign."""

    names = _validate(design)
    method = METHODS[design.method]
    design_positions = method.cost(design).positions
    if method.scientific:
        try:
            budget = design.scientific_contract["charter"]["budget"]
            allowed = _available_scientific_runs(
                budget["maximum_runs"], budget["reserve_fraction"]
            )
        except (KeyError, TypeError) as error:
            raise ValueError("scientific_contract must contain charter budget") from error
        if allowed == 0 or design_positions > allowed:
            raise ValueError(
                f"{method.label} design positions {design_positions} "
                f"exceed scientific execution budget {allowed}"
            )
    candidate = _table(design, names)
    root, destination = design.campaign_root, design.campaign_root / "plan.parquet"
    _validate_existing_plan_technical(root)
    if platform.is_link(destination) or (
        destination.exists() and not destination.is_file()
    ):
        raise ValueError("plan.parquet must be a regular non-symlink file")
    settle_plan(root)
    if destination.exists():
        existing = _read_committed_plan(destination)
        if existing is not None and _same_plan(candidate, existing):
            return PlanResult(
                "unchanged",
                Path("plan.parquet"),
                len(candidate),
                len(set(candidate["runId"].to_pylist())),
                design.context_hash,
            )
        if existing is not None:
            raise FileExistsError("plan differs; choose a new campaign_root")
    if root.exists():
        # Finder or Explorer metadata of a folder the user opened is no state.
        entries = {
            entry.name for entry in root.iterdir() if not is_os_metadata_file(entry)
        }
        if entries - {".eqasim-sa", "plan.parquet"}:
            raise FileExistsError("campaign_root contains durable state without a plan")
    transactions = _plan_transactions(root)
    with _plan_lease(root, blocking=True):
        while True:
            try:
                write_parquet_exclusive(
                    candidate,
                    destination,
                    staging_directory=transactions,
                )
            except FileExistsError:
                existing = _read_committed_plan(destination, leased=True)
                if existing is None:
                    continue
                if _same_plan(candidate, existing):
                    return PlanResult(
                        "unchanged",
                        Path("plan.parquet"),
                        len(candidate),
                        len(set(candidate["runId"].to_pylist())),
                        design.context_hash,
                    )
                raise FileExistsError("plan differs; choose a new campaign_root") from None
            break
    return PlanResult(
        "created",
        Path("plan.parquet"),
        len(candidate),
        len(set(candidate["runId"].to_pylist())),
        design.context_hash,
    )


def _available_scientific_runs(maximum_runs: int, reserve_fraction: float) -> int:
    return int(
        Decimal(maximum_runs)
        * (Decimal(1) - Decimal(str(reserve_fraction)))
    )
