"""Simulator port and immutable value objects exchanged with the core."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Protocol, TypeAlias

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
ResolvedConfig: TypeAlias = dict[str, JsonValue]
SHA256 = re.compile(r"^[0-9a-f]{64}$")
CHILD_ENVIRONMENT_DOMAIN = b"eqasim-sa:child-environment:v1\0"
EXECUTION_EVIDENCE_DOMAIN = b"eqasim-sa:execution-evidence:v3\0"
EXECUTION_EVIDENCE_SCHEMA_VERSION = 3


def _recorded_absolute(path: str) -> bool:
    """Whether a recorded executable is absolute on the OS that recorded it.

    Evidence is a portable record read on any host, so the test must not
    depend on the reader's OS: since Python 3.13, ``ntpath.isabs`` no longer
    treats ``/usr/bin/python3`` as absolute. A POSIX root path or a fully
    qualified Windows path (drive and root, or UNC) is accepted everywhere;
    a bare name, a drive-relative ``C:python`` or a rootless ``\\python`` is
    refused everywhere.
    """

    return PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()


@dataclass(frozen=True)
class MachineIdentity:
    """The machine-bound subset of ``ExecutionEvidence`` (no data tree hash)."""

    executable_sha256: str
    environment_sha256: str
    environment_variables: tuple[str, ...]
    invocation: tuple[str, ...]
    model_config_sha256: str
    eqasim_sa_sha256: str | None


@dataclass(frozen=True)
class ExecutionEvidence:
    """Canonical attestation of model, data, executable, environment, and source."""

    context_hash: str
    data_tree_sha256: str
    environment_sha256: str
    environment_variables: tuple[str, ...]
    executable_sha256: str
    invocation: tuple[str, ...]
    model_source_sha256: str
    model_config_sha256: str
    schema_version: int = EXECUTION_EVIDENCE_SCHEMA_VERSION
    eqasim_sa_sha256: str | None = None

    def __post_init__(self) -> None:
        digests = (
            self.context_hash,
            self.data_tree_sha256,
            self.environment_sha256,
            self.executable_sha256,
            self.model_source_sha256,
            self.model_config_sha256,
        )
        if any(
            type(value) is not str or SHA256.fullmatch(value) is None
            for value in digests
        ):
            raise ValueError("execution evidence contains an invalid SHA-256 digest")
        if (
            type(self.schema_version) is not int
            or self.schema_version != EXECUTION_EVIDENCE_SCHEMA_VERSION
        ):
            raise ValueError("unsupported execution evidence schema version")
        if (
            not isinstance(self.eqasim_sa_sha256, str)
            or SHA256.fullmatch(self.eqasim_sa_sha256) is None
        ):
            raise ValueError("execution evidence requires eqasimSaSha256")
        if (
            type(self.invocation) is not tuple
            or not self.invocation
            or not all(
                type(item) is str and item and "\0" not in item
                for item in self.invocation
            )
            or not _recorded_absolute(self.invocation[0])
        ):
            raise ValueError("execution evidence invocation must use an absolute executable")
        if (
            type(self.environment_variables) is not tuple
            or not all(
                type(name) is str and name and "=" not in name and "\0" not in name
                for name in self.environment_variables
            )
            or tuple(sorted(set(self.environment_variables))) != self.environment_variables
        ):
            raise ValueError("execution evidence environment names are invalid")

    def _descriptor(self) -> dict[str, object]:
        descriptor = {
            "contextHash": self.context_hash,
            "dataTreeSha256": self.data_tree_sha256,
            "environmentSha256": self.environment_sha256,
            "environmentVariables": list(self.environment_variables),
            "executableSha256": self.executable_sha256,
            "invocation": list(self.invocation),
            "modelSourceSha256": self.model_source_sha256,
            "modelConfigSha256": self.model_config_sha256,
            "schemaVersion": self.schema_version,
            "eqasimSaSha256": self.eqasim_sa_sha256,
        }
        return descriptor

    def canonical_bytes(self) -> bytes:
        descriptor = json.dumps(
            self._descriptor(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        evidence_sha256 = hashlib.sha256(
            EXECUTION_EVIDENCE_DOMAIN + descriptor
        ).hexdigest()
        return json.dumps(
            {**self._descriptor(), "evidenceSha256": evidence_sha256},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")

    @classmethod
    def from_bytes(cls, payload: bytes) -> "ExecutionEvidence":
        try:
            document = json.loads(payload)
            if not isinstance(document, dict) or type(document.get("schemaVersion")) is not int:
                raise ValueError
            schema_version = document["schemaVersion"]
            expected = {
                "contextHash",
                "dataTreeSha256",
                "evidenceSha256",
                "environmentSha256",
                "environmentVariables",
                "executableSha256",
                "invocation",
                "modelSourceSha256",
                "modelConfigSha256",
                "schemaVersion",
                "eqasimSaSha256",
            }
            if (
                schema_version != EXECUTION_EVIDENCE_SCHEMA_VERSION
                or set(document) != expected
            ):
                raise ValueError
            if not isinstance(document["environmentVariables"], list) or not isinstance(
                document["invocation"], list
            ):
                raise ValueError
            evidence = cls(
                context_hash=document["contextHash"],
                data_tree_sha256=document["dataTreeSha256"],
                environment_sha256=document["environmentSha256"],
                environment_variables=tuple(document["environmentVariables"]),
                executable_sha256=document["executableSha256"],
                invocation=tuple(document["invocation"]),
                model_source_sha256=document["modelSourceSha256"],
                model_config_sha256=document["modelConfigSha256"],
                schema_version=schema_version,
                eqasim_sa_sha256=document.get("eqasimSaSha256"),
            )
            if payload != evidence.canonical_bytes():
                raise ValueError
            return evidence
        except (TypeError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            raise ValueError("execution evidence is invalid or noncanonical") from error


@dataclass(frozen=True)
class Artifact:
    """Declared simulator output offered for durable publication.

    ``name`` is the declared output name, ``path`` the file to archive and
    ``source_path`` its POSIX path relative to the simulator's output folder.
    """

    name: str
    path: Path
    source_path: str


@dataclass(frozen=True)
class Manifest:
    """Simulator outputs, attempt ownership, resource use, and provenance."""

    artifacts: tuple[Artifact, ...]
    attempt_directory: Path
    scratch_bytes: int = 0
    execution_evidence: bytes | None = None


class SimulationError(RuntimeError):
    """Simulation failure with a validated log inside its attempt directory."""

    def __init__(self, message: str, log_path: Path, attempt_directory: Path) -> None:
        attempt = attempt_directory.resolve(strict=True)
        log = log_path.resolve(strict=True)
        if not attempt.is_dir():
            raise ValueError("simulation attempt must be a directory")
        if not log.is_file() or not log.is_relative_to(attempt):
            raise ValueError("simulation log escapes attempt directory")
        super().__init__(message)
        self._log_path = log
        self._attempt_directory = attempt

    @property
    def log_path(self) -> Path:
        return self._log_path

    @property
    def attempt_directory(self) -> Path:
        return self._attempt_directory


class Simulator(Protocol):
    """Execute resolved configurations into declared output files."""

    def simulate(
        self, config: ResolvedConfig, seed: int, workdir: Path
    ) -> Manifest: ...
