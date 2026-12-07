"""Seal executable, model, environment, and data identities for a run."""

import hashlib
import json
import os
import stat
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

from eqasim_sa.adapters.data_manifest import (
    DataTreeState,
    load_data_manifest,
    verify_data_manifest,
    verify_data_tree_state,
)
from eqasim_sa.adapters.eqasim.source_fingerprint import (
    SourceFileNameError,
    model_source_sha256 as current_model_source_sha256,
)
from eqasim_sa.utils import platform
from eqasim_sa.utils.filesystem import (
    FileState,
    file_state,
    stable_file,
    stable_file_bytes,
)
from eqasim_sa.adapters.eqasim.config import load_yaml_source
from eqasim_sa.core.run import model_document_bytes
from eqasim_sa.core.software_identity import (
    SoftwareIdentity,
    verify_software_source_states,
)
from eqasim_sa.ports.simulator import (
    CHILD_ENVIRONMENT_DOMAIN,
    ExecutionEvidence,
    MachineIdentity,
)

# Per-session or per-terminal values: they change between two shells on the
# same machine but never affect what eqasim computes.
VOLATILE_ENVIRONMENT_NAMES = frozenset(
    {
        "DISPLAY",
        "HOSTNAME",
        "ITERM_SESSION_ID",
        "OLDPWD",
        "PWD",
        "SECURITYSESSIONID",
        "SHLVL",
        "SSH_AUTH_SOCK",
        "SSH_CLIENT",
        "SSH_CONNECTION",
        "SSH_TTY",
        "TEMP",
        "TERM_PROGRAM_VERSION",
        "TERM_SESSION_ID",
        "TMP",
        "TMPDIR",
        "WINDOWID",
        "WT_PROFILE_ID",
        "WT_SESSION",
        "XDG_SESSION_ID",
        "XDG_VTNR",
        "_",
    }
)
VOLATILE_ENVIRONMENT_PREFIXES = ("SLURM_", "SUBMITIT_")
# Variables of eqasim-sa's own environment that must not reach a process run
# in the eqasim folder: uv would warn that VIRTUAL_ENV is not the eqasim
# project environment, and the value says nothing about eqasim's inputs.
PARENT_ENVIRONMENT_NAMES = frozenset({"VIRTUAL_ENV"})
WINDOWS_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"


def child_process_environment(
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Environment for a process run in the eqasim folder (default: ours).

    Everything is passed on except :data:`PARENT_ENVIRONMENT_NAMES`.
    """
    return {
        name: value
        for name, value in (os.environ if environment is None else environment).items()
        if name not in PARENT_ENVIRONMENT_NAMES
    }


def normalized_child_environment(
    environment: Mapping[str, str],
) -> dict[str, str]:
    """Remove scheduler/session identity while retaining declared model inputs."""
    result = {
        name: value
        for name, value in child_process_environment(environment).items()
        if name not in VOLATILE_ENVIRONMENT_NAMES
        and not name.startswith(VOLATILE_ENVIRONMENT_PREFIXES)
    }
    result.setdefault("PATH", os.defpath)
    return result


def child_environment_sha256(child_environment: Mapping[str, str]) -> str:
    encoded = json.dumps(
        child_environment,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(CHILD_ENVIRONMENT_DOMAIN + encoded).hexdigest()


def _regular_state(path: Path) -> FileState:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"sealed file is no longer regular: {path}")
    return file_state(info)


def _path_executable(command: str, root: Path, environment: Mapping[str, str]) -> Path:
    if platform.IS_WINDOWS:
        return _windows_path_executable(command, root, environment)
    if "/" in command:
        candidate = Path(command)
        if not candidate.is_absolute():
            candidate = root / candidate
        candidates = (candidate,)
    else:
        search = environment.get("PATH", os.defpath)
        candidates = tuple(
            (Path(part) if Path(part).is_absolute() else root / part) / command
            for part in search.split(os.pathsep)
        )
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                resolved = candidate.resolve(strict=True)
                if not resolved.is_file() or not os.access(resolved, os.X_OK):
                    continue
                return resolved
        except OSError:
            continue
    raise FileNotFoundError(f"execution executable is not resolvable: {command}")


def _windows_path_executable(
    command: str, root: Path, environment: Mapping[str, str]
) -> Path:
    """Resolve like ``cmd.exe`` without its implicit current-directory search.

    Only the sealed ``PATH`` entries (relative ones under ``root``) are
    searched, with suffixes from the sealed ``PATHEXT``; the launch
    directory is never consulted, so a decoy there cannot be sealed.
    """
    pathext = environment.get("PATHEXT", WINDOWS_DEFAULT_PATHEXT)
    extensions = [extension for extension in pathext.split(";") if extension]
    names = [command + extension for extension in extensions]
    if any(command.upper().endswith(extension.upper()) for extension in extensions):
        names.insert(0, command)
    if os.path.dirname(command):
        candidate = Path(command)
        if not candidate.is_absolute():
            candidate = root / candidate
        directories = [candidate.parent]
        names = [Path(name).name for name in names]
    else:
        directories = [
            Path(part) if Path(part).is_absolute() else root / part
            for part in environment.get("PATH", os.defpath).split(os.pathsep)
            if part
        ]
    for directory in directories:
        for name in names:
            candidate = directory / name
            try:
                if candidate.is_file():
                    resolved = candidate.resolve(strict=True)
                    if resolved.is_file():
                        return resolved
            except OSError:
                continue
    raise FileNotFoundError(f"execution executable is not resolvable: {command}")


def resolve_invocation(
    invocation: Sequence[str], root: Path, environment: Mapping[str, str]
) -> tuple[str, ...]:
    """Resolve an invocation's executable to one stable absolute path."""

    values = tuple(invocation)
    if not values or not all(
        type(item) is str and item and "\0" not in item for item in values
    ):
        raise ValueError("invocation must contain non-empty strings without NUL")
    executable = _path_executable(values[0], root, environment)
    return str(executable), *values[1:]


class ExecutionSeal:
    """Guard all provenance inputs against mutation during execution."""

    def __init__(
        self,
        *,
        context_hash: str,
        model_root: Path,
        model_config: Path,
        model_config_bytes: bytes,
        model_source_sha256: str,
        model_source_exclusions: Sequence[Path],
        control_states: Sequence[tuple[Path, FileState]],
        data_manifest: Path,
        data_root: Path,
        invocation: Sequence[str],
        environment: Mapping[str, str],
        software_identity: SoftwareIdentity,
        processes: int,
    ) -> None:
        child_environment = normalized_child_environment(environment)
        if not all(
            type(name) is str
            and name
            and "=" not in name
            and "\0" not in name
            and type(value) is str
            and "\0" not in value
            for name, value in child_environment.items()
        ):
            raise ValueError("child environment contains an invalid name or value")
        self.environment = MappingProxyType(child_environment)
        self.model_root = model_root.resolve(strict=True)
        self.model_config = model_config.resolve(strict=True)
        self.model_config_bytes = bytes(model_config_bytes)
        self.model_source_sha256 = model_source_sha256
        self.model_source_exclusions = tuple(model_source_exclusions)
        self.control_states = tuple(control_states)
        self.data_manifest = data_manifest.resolve(strict=True)
        self.invocation = resolve_invocation(invocation, self.model_root, self.environment)
        self.software_identity = software_identity
        executable = Path(self.invocation[0])
        executable_snapshot = stable_file(executable)
        executable_sha256 = executable_snapshot.sha256
        self._executable_state = executable_snapshot.state
        self._executable = executable
        self._data_state: DataTreeState | None = None
        self._failure: str | None = None
        self._lock = threading.Lock()

        self._verify_current(include_data=False)
        manifest = load_data_manifest(self.data_manifest)
        self._data_state = verify_data_manifest(data_root, manifest)
        self._verify_current(include_data=True)

        environment_sha256 = child_environment_sha256(child_environment)
        self.evidence = ExecutionEvidence(
            context_hash=context_hash,
            data_tree_sha256=manifest.tree_sha256,
            environment_sha256=environment_sha256,
            executable_sha256=executable_sha256,
            invocation=self.invocation,
            model_source_sha256=model_source_sha256,
            model_config_sha256=model_config_sha256(self.model_config_bytes),
            processes=processes,
            eqasim_sa_sha256=software_identity.sha256,
        ).canonical_bytes()

    def _verify_current(self, *, include_data: bool) -> None:
        verify_software_source_states(self.software_identity)
        try:
            current_source = current_model_source_sha256(
                self.model_root, self.model_source_exclusions
            )
        except SourceFileNameError as error:
            raise RuntimeError(str(error)) from error
        except (OSError, ValueError) as error:
            raise RuntimeError(
                "eqasim source changed after context sealing"
            ) from error
        if current_source != self.model_source_sha256:
            raise RuntimeError("eqasim source changed after context sealing")
        for path, expected in self.control_states:
            try:
                current = _regular_state(path)
            except (OSError, ValueError) as error:
                raise RuntimeError(f"sealed control input changed: {path}") from error
            if current != expected:
                raise RuntimeError(f"sealed control input changed: {path}")
        try:
            config_bytes, config_snapshot = stable_file_bytes(self.model_config)
        except (OSError, ValueError) as error:
            raise RuntimeError("model config changed after context sealing") from error
        expected_config_state = dict(self.control_states).get(self.model_config)
        if (
            config_bytes != self.model_config_bytes
            or config_snapshot.state != expected_config_state
        ):
            raise RuntimeError("model config changed after context sealing")
        try:
            executable_state = _regular_state(self._executable)
        except (OSError, ValueError) as error:
            raise RuntimeError("resolved execution executable changed") from error
        if executable_state != self._executable_state:
            raise RuntimeError("resolved execution executable changed")
        if include_data:
            if self._data_state is None:
                raise RuntimeError("data tree was not sealed")
            verify_data_tree_state(self._data_state)

    def guard(self) -> None:
        with self._lock:
            if self._failure is not None:
                raise RuntimeError(self._failure)
            try:
                self._verify_current(include_data=True)
            except Exception as error:
                self._failure = f"execution provenance guard failed: {error}"
                raise RuntimeError(self._failure) from error


def model_config_sha256(config_bytes: bytes) -> str:
    """Identity of the eqasim config in execution evidence.

    It hashes the experiment-defining document sealed by the plan
    (``modelDocument``), so a machine-only edit of the config (``data_path``,
    ``java_memory``...) does not block resuming a campaign. ``processes`` is
    excluded here too but recorded on its own in the evidence: eqasim's
    statistical matching draws one random stream per process, so the process
    count changes the population.
    """

    document = load_yaml_source(config_bytes.decode("utf-8"))
    return hashlib.sha256(model_document_bytes(document)).hexdigest()


def current_machine_identity(
    meta,  # type: ignore[no-untyped-def]
    environment: Mapping[str, str] | None = None,
    deadline: float | None = None,
) -> MachineIdentity:
    """Identify this machine for the fields compared on resume.

    Read-only and cheap: it resolves and hashes the executable but never hashes
    the data tree and never runs eqasim.
    """

    if meta.execution is None:
        raise ValueError("execution section is required for machine identity")

    def check_deadline() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("machine identity time budget exhausted")

    check_deadline()
    child_environment = normalized_child_environment(
        os.environ if environment is None else environment
    )
    invocation = resolve_invocation(
        meta.execution.invocation, meta.model_root, child_environment
    )
    executable_sha256 = stable_file(Path(invocation[0])).sha256
    check_deadline()
    return MachineIdentity(
        executable_sha256=executable_sha256,
        environment_sha256=child_environment_sha256(child_environment),
        invocation=invocation,
        model_config_sha256=model_config_sha256(meta.model_bytes),
        processes=meta.execution.processes,
        eqasim_sa_sha256=meta.software_identity.sha256,
    )


def create_execution_seal(
    meta, environment: Mapping[str, str] | None = None
) -> ExecutionSeal:  # type: ignore[no-untyped-def]
    """Create and fully verify the execution seal for a loaded meta-config."""

    if meta.execution is None:
        raise ValueError("execution section is required for an execution seal")
    data_root = getattr(meta.execution, "data_path", None)
    if data_root is None:
        raise ValueError("effective execution data_path is required")
    return ExecutionSeal(
        context_hash=meta.context_hash,
        model_root=meta.model_root,
        model_config=meta.model_config,
        model_config_bytes=meta.model_bytes,
        model_source_sha256=meta.context_descriptor["eqasimSourceSha256"],
        model_source_exclusions=meta.model_source_exclusions,
        control_states=meta.control_states,
        data_manifest=meta.data_manifest,
        data_root=data_root,
        invocation=meta.execution.invocation,
        environment=os.environ if environment is None else environment,
        software_identity=meta.software_identity,
        processes=meta.execution.processes,
    )

