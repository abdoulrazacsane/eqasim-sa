import hashlib
import json
from pathlib import Path

import pytest

from eqasim_sa.adapters import application, planned_campaign
from eqasim_sa.core.software_identity import read_software_identity
from eqasim_sa.ports.simulator import (
    EXECUTION_EVIDENCE_DOMAIN,
    ExecutionEvidence,
)
from tests.conftest import make_symlink
from tests.meta_config_factory import execution, loads, meta_config, scientific_charter


def _write_package(root: Path, names: tuple[str, ...]) -> None:
    payloads = {
        "__init__.py": b"VALUE = 1\n",
        "core/runner.py": b"def run():\n    return 1\n",
        "templates/campaign.yml": b"campaign: demo\n",
        "ignored.txt": b"not installed behavior\n",
    }
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payloads[name])


def test_software_identity_digest_is_canonical_and_deterministic(
    tmp_path: Path,
) -> None:
    names = (
        "__init__.py",
        "core/runner.py",
        "templates/campaign.yml",
        "ignored.txt",
    )
    first_root = tmp_path / "first" / "eqasim_sa"
    second_root = tmp_path / "second" / "eqasim_sa"
    _write_package(first_root, names)
    _write_package(second_root, tuple(reversed(names)))

    first = read_software_identity(first_root, version="test")
    second = read_software_identity(second_root, version="test")

    assert first.sha256 == second.sha256
    assert tuple(item.relative_path for item in first.source_states) == (
        "eqasim_sa/__init__.py",
        "eqasim_sa/core/runner.py",
        "eqasim_sa/templates/campaign.yml",
    )
    assert all(item.path.is_file() and not item.path.is_symlink() for item in first.source_states)
    assert tuple(item.state for item in first.source_states) != tuple(
        item.state for item in second.source_states
    )

    (second_root / "templates" / "campaign.yml").write_text("campaign: changed\n")
    changed = read_software_identity(second_root, version="test")
    assert changed.sha256 != first.sha256


def test_software_identity_rejects_symlinked_python_source(tmp_path: Path) -> None:
    root = tmp_path / "eqasim_sa"
    root.mkdir()
    (root / "__init__.py").write_text("")
    target = tmp_path / "foreign.py"
    target.write_text("VALUE = 1\n")
    make_symlink(root / "linked.py", target)

    with pytest.raises(ValueError, match="must not be a symlink"):
        read_software_identity(root, version="test")


V1_PAYLOAD = (
    b'{"contextHash":"'
    + b"c" * 64
    + b'","dataTreeSha256":"'
    + b"1" * 64
    + b'","environmentSha256":"'
    + b"2" * 64
    + b'","environmentVariables":["PATH"],"evidenceSha256":"'
    + b"485ac51f23d1ccb16071525a57e81f3406cb825b257bda2a61996afe852c45a8"
    + b'","executableSha256":"'
    + b"3" * 64
    + b'","invocation":["/usr/bin/test"],"modelCommit":"'
    + b"4" * 40
    + b'","modelConfigSha256":"'
    + b"5" * 64
    + b'","schemaVersion":1}'
)


def test_execution_evidence_rejects_schema_v1() -> None:
    with pytest.raises(ValueError, match="invalid or noncanonical"):
        ExecutionEvidence.from_bytes(V1_PAYLOAD)


def test_execution_evidence_binds_runner_digest() -> None:
    evidence = ExecutionEvidence(
        context_hash="c" * 64,
        data_tree_sha256="1" * 64,
        environment_sha256="2" * 64,
        executable_sha256="3" * 64,
        invocation=("/usr/bin/test",),
        model_source_sha256="4" * 64,
        model_config_sha256="5" * 64,
        processes=1,
        schema_version=5,
        eqasim_sa_sha256="6" * 64,
    )
    payload = evidence.canonical_bytes()
    document = json.loads(payload)
    evidence_sha256 = document.pop("evidenceSha256")
    descriptor = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")

    assert document["eqasimSaSha256"] == "6" * 64
    assert evidence_sha256 == hashlib.sha256(
        EXECUTION_EVIDENCE_DOMAIN + descriptor
    ).hexdigest()
    assert ExecutionEvidence.from_bytes(payload) == evidence


def _evidence_with_executable(executable: str) -> ExecutionEvidence:
    return ExecutionEvidence(
        context_hash="c" * 64,
        data_tree_sha256="1" * 64,
        environment_sha256="2" * 64,
        executable_sha256="3" * 64,
        invocation=(executable, "-m", "synpp"),
        model_source_sha256="4" * 64,
        model_config_sha256="5" * 64,
        processes=1,
        eqasim_sa_sha256="6" * 64,
    )


@pytest.mark.parametrize(
    "executable",
    [
        "/usr/bin/python3",
        "C:\\Python\\python.exe",
        "C:/Python/python.exe",
        "\\\\server\\share\\python.exe",
    ],
)
def test_execution_evidence_absolute_executable_is_valid_on_every_host(
    executable: str,
) -> None:
    # Evidence recorded on Linux/Slurm must stay readable on Windows and the
    # reverse: since Python 3.13, ntpath.isabs("/usr/bin/python3") is False.
    evidence = _evidence_with_executable(executable)

    assert ExecutionEvidence.from_bytes(evidence.canonical_bytes()) == evidence


@pytest.mark.parametrize(
    "executable", ["python", "bin/python3", "C:python", "\\python", "C:"]
)
def test_execution_evidence_refuses_relative_executable_on_every_host(
    executable: str,
) -> None:
    with pytest.raises(ValueError, match="absolute executable"):
        _evidence_with_executable(executable)


def test_scientific_run_refuses_no_seal_before_design_or_simulation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "meta.yml"
    path.write_text("sealed\n")
    meta = meta_config(
        charter=scientific_charter(tmp_path / "charter"),
        execution=execution(data_path=None),
        meta_config_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    loads(monkeypatch, meta)
    monkeypatch.setattr(
        planned_campaign,
        "_design",
        lambda *_: (_ for _ in ()).throw(AssertionError("design reached")),
    )
    monkeypatch.setattr(
        application,
        "EqasimSimulator",
        lambda *_: (_ for _ in ()).throw(AssertionError("simulation reached")),
    )

    with pytest.raises(ValueError, match="effective data_path and execution seal"):
        application.run_from_meta_config(path)


def test_scientific_smoke_refuses_no_seal_before_simulation(tmp_path: Path) -> None:
    from eqasim_sa.adapters.checks import _smoke

    meta = meta_config(
        charter=scientific_charter(tmp_path / "charter"),
        execution=execution(data_path=None),
    )

    with pytest.raises(ValueError, match="effective data_path and execution seal"):
        _smoke(meta, ())
