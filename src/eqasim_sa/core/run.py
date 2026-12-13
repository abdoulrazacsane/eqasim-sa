"""Identify, execute, resume, and summarize individual campaign runs."""

import copy
import hashlib
import json
import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from eqasim_sa.core.campaign_snapshot import CampaignSnapshot
from eqasim_sa.utils import platform
from eqasim_sa.utils.names import validate_portable_name
from eqasim_sa.utils.filesystem import (
    copy_file_atomic,
    fsync_directory,
    reject_links_below,
    validate_directory,
    validate_regular_file,
    write_atomic,
)
from eqasim_sa.core.ledger import (
    RunRecord,
    archive_file_name,
    archive_transaction,
    recover_archives,
    run_lease,
    validate_parameters,
)
from eqasim_sa.ports.backend import Backend
from eqasim_sa.ports.simulator import (
    Artifact,
    ExecutionEvidence,
    JsonValue,
    MachineIdentity,
    Manifest,
    ResolvedConfig,
    SimulationError,
    Simulator,
)

CANONICALIZATION_VERSION = 1
EXCLUDED_PATHS = (
    "config.data_path",
    "config.git_binary",
    "config.java_binary",
    "config.java_memory",
    "config.maven_binary",
    "config.output_path",
    "config.processes",
    "working_directory",
)
DOMAIN = b"eqasim-sa:run:v1\0"


@dataclass(frozen=True)
class RunSpec:
    """Resolved execution request and parameters for one unique run."""

    campaign: str
    resolved_config: ResolvedConfig
    seed: int
    expected_context_hash: str
    parameters: dict[str, None | bool | int | float | str]


@dataclass(frozen=True)
class RunResult:
    """Stable run identity, terminal status, and optional error message."""

    run_id: str
    status: str
    error: str | None = None


def _validate_json(value: object) -> None:
    if (
        value is None
        or type(value) in (bool, int, str)
        or type(value) is float
        and math.isfinite(value)
    ):
        return
    if type(value) in (list, dict):
        if type(value) is dict and not all(type(key) is str for key in value):
            raise TypeError("JSON object keys must be strings")
        for item in value if type(value) is list else value.values():
            _validate_json(item)
        return
    if type(value) is float:
        raise ValueError("JSON numbers must be finite")
    raise TypeError(f"unsupported JSON value: {type(value).__name__}")


def canonical_config(config: ResolvedConfig, seed: int) -> ResolvedConfig:
    """Remove infrastructure fields from a JSON-compatible run configuration."""

    if type(seed) is not int or not -(2**63) <= seed < 2**63:
        raise ValueError("seed must be a signed int64")
    _validate_json(config)
    result = copy.deepcopy(config)
    result.pop("working_directory", None)
    nested = result.get("config")
    if nested is not None and type(nested) is not dict:
        raise TypeError("config block must be an object")
    if type(nested) is dict:
        for path in EXCLUDED_PATHS:
            nested.pop(path.removeprefix("config."), None)
        declared_seed = nested.pop("random_seed", seed)
        if isinstance(declared_seed, bool) or declared_seed != seed:
            raise ValueError("config.random_seed conflicts with explicit seed")
    return result


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def model_document_bytes(base_config: ResolvedConfig) -> bytes:
    """Canonical JSON of the experiment-defining part of an eqasim config.

    Like a run identity, it ignores the infrastructure keys of
    ``EXCLUDED_PATHS`` and ``config.random_seed``: a machine-only change
    (``data_path``, ``processes``...) leaves it unchanged.
    """

    document = copy.deepcopy(base_config)
    nested = document.get("config") if type(document) is dict else None
    if type(nested) is dict:
        nested.pop("random_seed", None)
    return _canonical_json(canonical_config(document, 0))


def validate_model_document(payload: object) -> dict:
    """Validate the canonical ``modelDocument`` sealed in a plan."""

    try:
        if not isinstance(payload, bytes):
            raise ValueError
        document = json.loads(payload)
        if (
            type(document) is not dict
            or type(document.get("config")) is not dict
            or model_document_bytes(document) != payload
        ):
            raise ValueError
    except (TypeError, UnicodeError, ValueError) as error:
        raise ValueError("plan modelDocument metadata is invalid") from error
    return document


def compute_run_id(config: ResolvedConfig, seed: int) -> str:
    """Derive a deterministic versioned identity from config and seed."""

    envelope: dict[str, JsonValue] = {
        "canonicalizationVersion": CANONICALIZATION_VERSION,
        "excludedPaths": list(EXCLUDED_PATHS),
        "config": canonical_config(config, seed),
        "seed": seed,
    }
    encoded = json.dumps(
        envelope,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(DOMAIN + encoded).hexdigest()[:32]


def validate_manifest(manifest: Manifest, workdir: Path) -> tuple[Artifact, ...]:
    """Validate simulator artifacts and confine them to one attempt directory."""

    attempt = Path(os.path.abspath(os.fspath(manifest.attempt_directory)))
    work = Path(os.path.abspath(os.fspath(workdir)))
    try:
        validate_directory(work)
        validate_directory(attempt)
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as error:
        raise ValueError("attempt directory or workdir traverses a symlink") from error
    if attempt == work or not attempt.is_relative_to(work):
        raise ValueError("attempt directory escapes workdir")
    try:
        reject_links_below(work, attempt, "attempt directory")
    except ValueError as error:
        raise ValueError("attempt directory or workdir traverses a symlink") from error
    if not manifest.artifacts:
        raise ValueError("manifest must contain at least one artifact")
    validated: dict[str, Artifact] = {}
    for artifact in manifest.artifacts:
        if not isinstance(artifact, Artifact):
            raise TypeError("manifest artifacts must be Artifact objects")
        file_name = archive_file_name(artifact.name, artifact.source_path)
        validate_portable_name(file_name, "artifact")
        if artifact.name in validated:
            raise ValueError(f"duplicate artifact name: {artifact.name!r}")
        if not isinstance(artifact.path, Path):
            raise TypeError("artifact paths must be Path objects")
        if ".." in artifact.path.parts:
            raise ValueError(f"artifact path contains parent segment: {artifact.path}")
        source = Path(os.path.abspath(os.fspath(artifact.path)))
        if not source.is_relative_to(attempt):
            raise ValueError(f"artifact escapes attempt directory: {artifact.path}")
        try:
            reject_links_below(attempt, source, "artifact")
            validate_regular_file(source)
        except FileNotFoundError:
            raise
        except (OSError, ValueError) as error:
            raise ValueError(
                f"artifact escapes attempt directory: {artifact.path}"
            ) from error
        validated[artifact.name] = Artifact(artifact.name, source, artifact.source_path)
    return tuple(
        sorted(validated.values(), key=lambda item: item.name.encode("utf-8"))
    )


def execute_run(
    spec: RunSpec,
    simulator: Simulator,
    campaign_root: Path,
    workdir: Path,
    interrupted=None,
) -> RunResult:  # type: ignore[no-untyped-def]
    """Execute and durably publish one run with resumable failure handling."""

    run_id = ""
    try:
        run_id = compute_run_id(spec.resolved_config, spec.seed)
    except Exception as error:
        return RunResult(run_id, "failed", str(error))
    try:
        with run_lease(campaign_root, run_id, interrupted):
            publishing = False
            try:
                completed = CampaignSnapshot.run_completed(campaign_root, spec)
                recover_archives(campaign_root, run_id, completed=completed)
                if completed:
                    _remove_failure_log(campaign_root, run_id)
                    return RunResult(run_id, "skipped")
                start = time.monotonic()
                manifest = simulator.simulate(spec.resolved_config, spec.seed, workdir)
                publishing = True
                artifacts = validate_manifest(manifest, workdir)
                with archive_transaction(
                    campaign_root, run_id, artifacts, interrupted
                ) as publication:
                    if interrupted is not None and interrupted():
                        raise KeyboardInterrupt
                    _remove_failure_log(campaign_root, run_id)
                    attempt = Path(
                        os.path.abspath(os.fspath(manifest.attempt_directory))
                    )
                    resolved_workdir = Path(os.path.abspath(os.fspath(workdir)))
                    validate_directory(attempt)
                    if attempt == resolved_workdir or not attempt.is_relative_to(
                        resolved_workdir
                    ):
                        raise ValueError("successful attempt escapes workdir")
                    reject_links_below(resolved_workdir, attempt, "attempt directory")
                    platform.remove_tree(attempt)
                    publication.commit(
                        RunRecord(
                            run_id,
                            spec.campaign,
                            spec.seed,
                            spec.expected_context_hash,
                            platform.hostname(),
                            time.monotonic() - start,
                            spec.parameters,
                            manifest.scratch_bytes,
                        ),
                        execution_evidence=manifest.execution_evidence,
                    )
                return RunResult(run_id, "completed")
            except SimulationError as error:
                try:
                    log = error.log_path.resolve(strict=True)
                    attempt, work = (
                        error.attempt_directory.resolve(strict=True),
                        workdir.resolve(),
                    )
                    if attempt == work or not attempt.is_relative_to(work):
                        raise ValueError(
                            "simulation attempt escapes workdir: "
                            f"{error.attempt_directory}"
                        )
                    if not log.is_file() or not log.is_relative_to(attempt):
                        raise ValueError(
                            f"simulation log escapes attempt directory: {error.log_path}"
                        )
                    copy_file_atomic(
                        log, campaign_root / "logs" / f"{run_id}.log"
                    )
                except Exception as log_error:
                    return RunResult(
                        run_id,
                        "failed",
                        f"{error}; log publication failed: {log_error}",
                    )
                return RunResult(run_id, "failed", str(error))
            except Exception as error:
                if not publishing:
                    return RunResult(run_id, "failed", str(error))
                try:
                    destination = campaign_root / "logs" / f"{run_id}.log"
                    write_atomic(
                        destination,
                        lambda path: path.write_text(
                            str(error) + "\n", encoding="utf-8", newline="\n"
                        ),
                    )
                except Exception as log_error:
                    return RunResult(
                        run_id,
                        "failed",
                        f"{error}; log publication failed: {log_error}",
                    )
                return RunResult(run_id, "failed", str(error))
    except Exception as error:
        return RunResult(run_id, "failed", str(error))


def pending_run_specs(
    campaign_root: Path,
    specs: tuple[RunSpec, ...],
    completed: frozenset[str] | None = None,
) -> tuple[RunSpec, ...]:
    """Filter out specs whose validated completion markers already exist.

    ``completed`` is the result of ``CampaignSnapshot.completed_specs`` when the
    caller has it: computing it reads every archive.
    """

    if completed is None:
        completed = CampaignSnapshot.completed_specs(campaign_root, specs)
    return tuple(
        spec
        for spec in specs
        if compute_run_id(spec.resolved_config, spec.seed) not in completed
    )


MACHINE_FIELDS = (
    "executable_sha256",
    "environment_sha256",
    "invocation",
    "model_config_sha256",
    "processes",
    "eqasim_sa_sha256",
)
# Plain-language cause of a refusal, per differing evidence field.
MACHINE_FIELD_CAUSES = {
    "executable_sha256": "executable differs",
    "invocation": "executable differs",
    "environment_sha256": "environment differs",
    "model_config_sha256": "model configuration changed",
    "processes": "process count changed",
    "eqasim_sa_sha256": "eqasim-sa installation changed",
}


def require_same_machine(
    existing: Mapping[str, ExecutionEvidence | None],
    current: ExecutionEvidence | MachineIdentity | None,
) -> None:
    """Refuse to resume a campaign whose runs were executed elsewhere."""

    differing = set()
    for evidence in existing.values():
        if evidence is None:
            continue
        if current is None:
            differing.add("execution evidence unavailable")
            continue
        for field in MACHINE_FIELDS:
            if getattr(evidence, field) != getattr(current, field):
                differing.add(field)
    if differing:
        # The environment is recorded only as one digest of its names and
        # values: neither is kept, so neither can be shown.
        causes = sorted({MACHINE_FIELD_CAUSES.get(field, field) for field in differing})
        raise ValueError(
            "campaign runs were executed on another machine or with other inputs: "
            f"{', '.join(causes)} (differing: {', '.join(sorted(differing))}); "
            "prepare a new campaign on this machine"
        )


def _remove_failure_log(campaign_root: Path, run_id: str) -> None:
    log = campaign_root / "logs" / f"{run_id}.log"
    if not log.exists():
        return
    platform.remove_file(log)
    fsync_directory(log.parent)


def run_one(
    spec: RunSpec,
    simulator: Simulator,
    backend: Backend,
    campaign_root: Path,
    workdir: Path,
    current_context_hash: str,
) -> RunResult:
    """Execute one run through a backend after checking its context identity."""

    try:
        run_id = compute_run_id(spec.resolved_config, spec.seed)
        validate_parameters(spec.parameters)
    except Exception as error:
        return RunResult("", "failed", str(error))
    if current_context_hash != spec.expected_context_hash:
        return RunResult(
            run_id,
            "failed",
            f"contextHash mismatch: expected "
            f"{spec.expected_context_hash!r}, current {current_context_hash!r}",
        )
    try:
        results = tuple(
            backend.map(
                lambda item: execute_run(item, simulator, campaign_root, workdir),
                (spec,),
            )
        )
    except Exception as error:
        return RunResult(run_id, "failed", str(error))
    if len(results) != 1:
        raise RuntimeError(f"backend returned {len(results)} results for one run")
    return results[0]


def summarize_runs(run_ids: list[str], results: list[RunResult]) -> dict:
    """Validate backend results and aggregate their terminal statuses."""

    if len(results) != len(run_ids) or [result.run_id for result in results] != run_ids:
        raise RuntimeError(
            "backend result cardinality or identities do not match submitted runs"
        )
    statuses = ("completed", "skipped", "failed")
    if any(result.status not in statuses for result in results):
        raise RuntimeError("backend returned an unknown run status")
    counts = {
        status: sum(result.status == status for result in results)
        for status in statuses
    }
    failures = [
        {"runId": result.run_id, "error": result.error or "worker failed"}
        for result in results
        if result.status == "failed"
    ]
    return {
        "status": "failed" if failures else "completed",
        "total": len(results),
        **counts,
        "failures": failures,
        "error": None,
    }
