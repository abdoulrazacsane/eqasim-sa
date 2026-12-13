import hashlib
import json
import math
import os
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from eqasim_sa.core import ledger
import eqasim_sa.utils.filesystem as durable_publication
from eqasim_sa.core.campaign_snapshot import CampaignSnapshot
from eqasim_sa.core.ledger import ArtifactManifestEntry, RunRecord, run_path, write_run
from eqasim_sa.ports.simulator import Artifact, Manifest
from eqasim_sa.core.run import (
    RunSpec,
    compute_run_id,
    execute_run,
    pending_run_specs,
)
from eqasim_sa.ports.simulator import EXECUTION_EVIDENCE_DOMAIN, ExecutionEvidence
from tests.conftest import fail_directory_fsync, make_symlink
from tests.provenance_helpers import write_archive, write_verified_run

# Any well-formed manifest: record validation must fail before it is used.
UNUSED_MANIFEST = (ArtifactManifestEntry("output", "output.csv", 1, "0" * 64),)


def is_complete(campaign_root: Path, current: RunSpec) -> bool:
    return CampaignSnapshot.run_completed(campaign_root, current)


def codecs(path: Path) -> set[str]:
    metadata = pq.ParquetFile(path).metadata
    return {
        metadata.row_group(row).column(column).compression
        for row in range(metadata.num_row_groups)
        for column in range(metadata.row_group(row).num_columns)
    }


def test_writes_one_row_zstd_ledger_at_exact_path(tmp_path: Path) -> None:
    spec = run_spec(42, rate=0.1)
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    record = RunRecord(run_id, "demo", 42, "c" * 64, "node", 1.25, {"rate": 0.1})
    destination = write_verified_run(tmp_path, record)
    assert destination == tmp_path / "runs" / f"{run_id}.parquet"
    assert is_complete(tmp_path, spec)
    assert run_path(tmp_path, record.run_id) == destination
    table = pq.read_table(destination)
    assert table.column_names == [
        "runId",
        "campaign",
        "seed",
        "status",
        "attempts",
        "contextHash",
        "node",
        "duration",
        "scratchBytes",
        "rate",
    ]
    assert table.to_pylist() == [
        {
            "runId": run_id,
            "campaign": "demo",
            "seed": 42,
            "status": "completed",
            "attempts": 1,
            "contextHash": "c" * 64,
            "node": "node",
            "duration": 1.25,
            "scratchBytes": 0,
            "rate": 0.1,
        }
    ]
    assert codecs(destination) == {"ZSTD"}


def test_rejects_reserved_parameter_and_invalid_scalar(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="reserved"):
        write_run(
            tmp_path,
            RunRecord("a" * 32, "c", 1, "x", "n", 0.0, {"seed": 3}),
            UNUSED_MANIFEST,
        )
    with pytest.raises(TypeError):
        write_run(
            tmp_path,
            RunRecord("a" * 32, "c", 1, "x", "n", 0.0, {"x": [1]}),
            UNUSED_MANIFEST,
        )
    with pytest.raises(TypeError):
        write_run(
            tmp_path,
            RunRecord("a" * 32, "c", 1, "x", "n", 0.0, {"x": None}),
            UNUSED_MANIFEST,
        )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"run_id": "../escape"}, "run_id"),
        ({"campaign": ""}, "campaign"),
        ({"seed": True}, "seed"),
        ({"context_hash": ""}, "context_hash"),
        ({"node": None}, "node"),
        ({"duration": 0}, "duration"),
        ({"duration": -1.0}, "duration"),
        ({"duration": math.nan}, "duration"),
        ({"duration": math.inf}, "duration"),
        ({"scratch_bytes": True}, "scratch_bytes"),
        ({"scratch_bytes": -1}, "scratch_bytes"),
        ({"scratch_bytes": 2**63}, "scratch_bytes"),
    ],
)
def test_rejects_invalid_duration_and_scratch_before_write(
    tmp_path: Path, changes: dict[str, object], message: str
) -> None:
    record = RunRecord("a" * 32, "demo", 1, "ctx", "node", 1.0, {})
    with pytest.raises(ValueError, match=message):
        write_run(tmp_path, replace(record, **changes), UNUSED_MANIFEST)
    assert not (tmp_path / "runs").exists()


def test_rejects_invalid_run_id_before_constructing_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="run_id"):
        run_path(tmp_path, "../../escaped")
    assert not (tmp_path.parent / "escaped.parquet").exists()


def test_atomic_failure_cleans_temporary_and_preserves_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "value.parquet"
    pq.write_table(pa.table({"value": [1]}), destination, compression="zstd")
    original = destination.read_bytes()

    def fail_replace(*args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        raise OSError("injected")

    monkeypatch.setattr(ledger.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected"):
        durable_publication.write_parquet_atomic(
            pa.table({"value": [2]}), destination
        )
    assert destination.read_bytes() == original
    assert list(tmp_path.glob(".t????????")) == []


def test_directory_fsync_failure_rolls_back_new_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "value.parquet"
    fail_directory_fsync(monkeypatch, OSError("directory fsync failure"))
    with pytest.raises(OSError, match="directory fsync failure"):
        durable_publication.write_parquet_atomic(
            pa.table({"value": [2]}), destination
        )
    assert not destination.exists()


def test_directory_fsync_failure_restores_existing_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "value.parquet"
    pq.write_table(pa.table({"value": [1]}), destination, compression="zstd")
    fail_directory_fsync(monkeypatch, OSError("directory fsync failure"))
    with pytest.raises(OSError, match="directory fsync failure"):
        durable_publication.write_parquet_atomic(
            pa.table({"value": [2]}), destination
        )
    assert pq.read_table(destination).to_pylist() == [{"value": 1}]


def test_failed_rollback_preserves_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "value.parquet"
    pq.write_table(pa.table({"value": [1]}), destination, compression="zstd")
    real_replace = ledger.os.replace
    replace_calls = 0

    def fail_rollback(source, target, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 2:
            raise OSError("rollback failure")
        real_replace(source, target, *args, **kwargs)

    fail_directory_fsync(monkeypatch, OSError("directory fsync failure"))
    monkeypatch.setattr(ledger.os, "replace", fail_rollback)
    with pytest.raises(
        durable_publication.PublicationOutcomeUnknown, match="rollback"
    ):
        durable_publication.write_parquet_atomic(
            pa.table({"value": [2]}), destination
        )
    backups = list(tmp_path.glob(".b????????"))
    assert len(backups) == 1
    assert pq.read_table(backups[0]).to_pylist() == [{"value": 1}]


def test_run_marker_temporary_is_staged_outside_runs(tmp_path: Path) -> None:
    destination = tmp_path / "campaign" / "runs" / ("a" * 32 + ".parquet")

    def fail_writer(path: Path) -> None:
        assert path.parent == tmp_path / "campaign" / ".eqasim-sa" / "transactions"
        path.write_bytes(b"partial")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        durable_publication.write_atomic(destination, fail_writer)
    assert not tuple((tmp_path / "campaign" / "runs").iterdir())


@pytest.mark.parametrize(
    "directory",
    ["campaign", "runs", "technical", "transactions"],
)
def test_write_run_rechecks_every_pinned_publication_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    directory: str,
) -> None:
    record = RunRecord("a" * 32, "demo", 1, "ctx", "node", 1.0, {})
    manifest = write_archive(tmp_path, record.run_id)
    real_write = ledger.pq.write_table
    moved = False

    def replace_directory_after_staging(*arguments, **options):  # type: ignore[no-untyped-def]
        nonlocal moved
        result = real_write(*arguments, **options)
        if moved:
            return result
        moved = True
        target = {
            "campaign": tmp_path,
            "runs": tmp_path / "runs",
            "technical": tmp_path / ".eqasim-sa",
            "transactions": tmp_path / ".eqasim-sa/transactions",
        }[directory]
        detached = tmp_path.parent / f"detached-{directory}"
        target.rename(detached)
        target.mkdir(parents=True)
        return result

    monkeypatch.setattr(ledger.pq, "write_table", replace_directory_after_staging)

    with pytest.raises(RuntimeError, match="directories changed"):
        write_run(tmp_path, record, manifest)

    assert not (tmp_path / "runs" / f"{record.run_id}.parquet").exists()


def test_write_run_is_strictly_no_clobber(tmp_path: Path) -> None:
    record = RunRecord("a" * 32, "demo", 1, "ctx", "node", 1.0, {})
    destination = write_verified_run(tmp_path, record)
    before = destination.read_bytes()

    with pytest.raises(FileExistsError):
        write_verified_run(tmp_path, replace(record, duration=2.0))

    assert destination.read_bytes() == before
    assert not tuple((tmp_path / ".eqasim-sa/transactions").iterdir())


def test_write_run_does_not_delegate_ledger_proof_to_generic_path_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        durable_publication,
        "write_atomic",
        lambda *args, **options: (_ for _ in ()).throw(
            AssertionError("generic path writer used")
        ),
    )
    record = RunRecord("a" * 32, "demo", 1, "ctx", "node", 1.0, {})

    assert write_verified_run(tmp_path, record).is_file()


def run_spec(seed: int = 42, **parameters: object) -> RunSpec:
    config = {"config": {"random_seed": seed, **parameters}}
    return RunSpec("demo", config, seed, "c" * 64, parameters)


def complete(root: Path, spec: RunSpec) -> Path:
    return complete_v2(root, spec)[0]


def execution_evidence(context_hash: str = "c" * 64) -> ExecutionEvidence:
    return ExecutionEvidence(
        context_hash,
        "1" * 64,
        "2" * 64,
        "3" * 64,
        ("/usr/bin/python3", "-m", "synpp"),
        "4" * 64,
        "5" * 64,
        1,
        schema_version=5,
        eqasim_sa_sha256="6" * 64,
    )


def complete_v2(
    root: Path, spec: RunSpec, evidence: ExecutionEvidence | None = None
) -> tuple[Path, Path, bytes]:
    root.mkdir(parents=True, exist_ok=True)
    source = root / "source.csv"
    source.write_bytes(b"value\n1\n2\n")
    source_bytes = source.read_bytes()
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    record = RunRecord(
        run_id,
        spec.campaign,
        spec.seed,
        spec.expected_context_hash,
        "node",
        1.0,
        spec.parameters,
    )
    with ledger.archive_transaction(
        root, run_id, (Artifact("output", source, "output.csv"),)
    ) as publication:
        marker = publication.commit(record, execution_evidence=evidence)
    return marker, root / "archives" / run_id / "output.csv", source_bytes


def test_archive_transaction_never_replaces_a_competing_marker(
    tmp_path: Path,
) -> None:
    spec = run_spec(rate=1)
    tmp_path.mkdir(exist_ok=True)
    source = tmp_path / "source.csv"
    source.write_bytes(b"value\n1\n")
    record = replace(expected_record(spec), node="node", duration=1.0)

    with ledger.archive_transaction(
        tmp_path, record.run_id, (Artifact("output", source, "output.csv"),)
    ) as publication:
        source_bytes = source.read_bytes()
        marker = write_run(
            tmp_path,
            record,
            (
                ArtifactManifestEntry(
                    "output",
                    "output.csv",
                    len(source_bytes),
                    hashlib.sha256(source_bytes).hexdigest(),
                ),
            ),
        )
        before = marker.read_bytes()
        with pytest.raises(FileExistsError, match="completion marker"):
            publication.commit(record)

    assert marker.read_bytes() == before
    assert not (tmp_path / "archives" / record.run_id).exists()


def test_archive_marker_commit_uses_only_anchors_captured_during_prepare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = run_spec(rate=1)
    source = tmp_path / "source.csv"
    source.write_bytes(b"value\n1\n")
    record = replace(expected_record(spec), node="node", duration=1.0)

    with ledger.archive_transaction(
        tmp_path, record.run_id, (Artifact("output", source, "output.csv"),)
    ) as publication:
        monkeypatch.setattr(
            ledger,
            "anchor_directory",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("campaign re-anchored by pathname")
            ),
        )
        marker = publication.commit(record)

    assert marker.is_file()


def test_archive_transaction_marker_race_is_no_clobber_and_self_consistent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = run_spec(rate=1)
    tmp_path.mkdir(exist_ok=True)
    sources = []
    for value in (1, 2):
        source = tmp_path / f"source-{value}.csv"
        source.write_bytes(f"value\n{value}\n".encode())
        sources.append(source)
    record = replace(expected_record(spec), node="node", duration=1.0)
    barrier = threading.Barrier(2)
    real_publish = ledger.write_parquet_exclusive

    def race(table, destination, **options):  # type: ignore[no-untyped-def]
        barrier.wait(timeout=5)
        return real_publish(table, destination, **options)

    monkeypatch.setattr(ledger, "write_parquet_exclusive", race)
    committed = []
    errors = []

    def publish(value: int) -> None:
        try:
            with ledger.archive_transaction(
                tmp_path,
                record.run_id,
                (Artifact("output", sources[value - 1], "output.csv"),),
            ) as publication:
                publication.commit(record)
            committed.append(value)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=publish, args=(value,)) for value in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert all(not thread.is_alive() for thread in threads)
    assert len(committed) == 1, [repr(error) for error in errors]
    assert len(errors) == 1 and isinstance(errors[0], FileExistsError)
    completion = ledger.completion_state(tmp_path, expected_record(spec))
    assert completion is not None
    assert completion.archive == tmp_path / "archives" / record.run_id
    archive = tmp_path / "archives" / record.run_id / "output.csv"
    assert archive.read_bytes() == f"value\n{committed[0]}\n".encode()
    assert not tuple((tmp_path / "archives").glob(".b*"))
    assert not tuple((tmp_path / "archives").glob(".s*"))


def test_run_lease_is_private_to_run_and_rejects_foreign_lock(
    tmp_path: Path,
) -> None:
    root = tmp_path / "campaign"
    root.mkdir()
    run_id = "a" * 32
    blocked = threading.Event()
    interrupt = threading.Event()

    with ledger.run_lease(root, run_id):
        def contend() -> None:
            try:
                with ledger.run_lease(root, run_id, interrupt.is_set):
                    pass
            except KeyboardInterrupt:
                blocked.set()

        thread = threading.Thread(target=contend)
        thread.start()
        interrupt.set()
        thread.join(5)
        assert not thread.is_alive() and blocked.is_set()

    lock = root / ".eqasim-sa" / "locks" / "runs" / f"{run_id}.lock"
    lock.unlink()
    foreign = root.parent / "foreign"
    foreign.write_text("foreign")
    os.link(foreign, lock)
    with pytest.raises(ValueError, match="owned regular"):
        with ledger.run_lease(root, run_id):
            pass


def expected_record(spec: RunSpec) -> RunRecord:
    return RunRecord(
        compute_run_id(spec.resolved_config, spec.seed),
        spec.campaign,
        spec.seed,
        spec.expected_context_hash,
        "",
        0.0,
        spec.parameters,
    )


def test_v2_marker_has_canonical_manifest_and_copies_bytes(
    tmp_path: Path,
) -> None:
    spec = run_spec(rate=1)
    marker, artifact, source_bytes = complete_v2(tmp_path, spec)
    metadata = dict(pq.ParquetFile(marker).schema_arrow.metadata or {})
    manifest = json.loads(metadata[ledger.ARTIFACT_MANIFEST])
    canonical = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()

    assert metadata[ledger.COMPLETION_MARKER_VERSION] == b"2"
    assert metadata[ledger.ARTIFACT_MANIFEST] == canonical
    assert manifest == [
        {
            "name": "output",
            "sourcePath": "output.csv",
            "sha256": hashlib.sha256(source_bytes).hexdigest(),
            "size": len(source_bytes),
        }
    ]
    assert artifact.read_bytes() == source_bytes
    state = ledger.completion_state(tmp_path, expected_record(spec))
    assert state is not None
    assert state.artifacts == (
        ArtifactManifestEntry(
            "output",
            "output.csv",
            len(source_bytes),
            hashlib.sha256(source_bytes).hexdigest(),
        ),
    )
    assert state.archive == artifact.parent
    assert is_complete(tmp_path, spec)


def test_v2_marker_binds_canonical_execution_evidence(tmp_path: Path) -> None:
    spec = run_spec(rate=1)
    expected = execution_evidence()
    marker, _, _ = complete_v2(tmp_path, spec, expected)
    metadata = dict(pq.ParquetFile(marker).schema_arrow.metadata or {})

    assert metadata[ledger.EXECUTION_EVIDENCE] == expected.canonical_bytes()
    document = json.loads(metadata[ledger.EXECUTION_EVIDENCE])
    digest = document.pop("evidenceSha256")
    descriptor = json.dumps(
        document, sort_keys=True, separators=(",", ":")
    ).encode()
    assert digest == hashlib.sha256(EXECUTION_EVIDENCE_DOMAIN + descriptor).hexdigest()
    state = ledger.completion_state(tmp_path, expected_record(spec))
    assert state is not None and state.execution_evidence == expected


@pytest.mark.parametrize(
    "damage", ["format", "digest", "context", "invocation", "extra"]
)
def test_v2_reader_rejects_execution_evidence_metadata_tamper(
    tmp_path: Path, damage: str
) -> None:
    spec = run_spec(rate=1)
    marker, _, _ = complete_v2(tmp_path, spec, execution_evidence())
    table = pq.read_table(marker)
    metadata = dict(table.schema.metadata or {})
    document = json.loads(metadata[ledger.EXECUTION_EVIDENCE])
    if damage == "format":
        metadata[ledger.EXECUTION_EVIDENCE] = json.dumps(document, indent=2).encode()
    else:
        if damage == "digest":
            document["environmentSha256"] = "invalid"
        elif damage == "context":
            document = json.loads(execution_evidence("d" * 64).canonical_bytes())
        elif damage == "invocation":
            document["invocation"].append("--tampered")
        else:
            document["unexpected"] = True
        metadata[ledger.EXECUTION_EVIDENCE] = json.dumps(
            document, sort_keys=True, separators=(",", ":")
        ).encode()
    pq.write_table(table.replace_schema_metadata(metadata), marker, compression="zstd")

    with pytest.raises(ValueError, match="completion marker"):
        is_complete(tmp_path, spec)


@pytest.mark.parametrize(
    "damage",
    [
        "tamper",
        "hash",
        "missing",
        "extra",
        "symlink",
        "directory",
        pytest.param("fifo", marks=pytest.mark.posix_only),
    ],
)
def test_v2_reader_rejects_archive_inventory_and_content_damage(
    tmp_path: Path, damage: str
) -> None:
    spec = run_spec(rate=1)
    _, artifact, _ = complete_v2(tmp_path, spec)
    if damage == "tamper":
        artifact.write_bytes(artifact.read_bytes() + b"tampered")
    elif damage == "hash":
        content = bytearray(artifact.read_bytes())
        content[len(content) // 2] ^= 1
        artifact.write_bytes(content)
    elif damage == "missing":
        artifact.unlink()
    elif damage == "extra":
        (artifact.parent / "extra.csv").write_bytes(b"extra\n1\n")
    elif damage == "symlink":
        source = tmp_path / "source.csv"
        artifact.unlink()
        make_symlink(artifact, source)
    elif damage == "directory":
        artifact.unlink()
        artifact.mkdir()
    else:
        artifact.unlink()
        os.mkfifo(artifact)

    with pytest.raises(ValueError, match="completion marker"):
        is_complete(tmp_path, spec)


@pytest.mark.parametrize("name", [".DS_Store", "._output.csv", "Thumbs.db", "desktop.ini"])
def test_reader_ignores_os_metadata_files_in_archive_and_runs(
    tmp_path: Path, name: str
) -> None:
    spec = run_spec(rate=1)
    marker, artifact, _ = complete_v2(tmp_path, spec)
    in_archive, in_runs = artifact.parent / name, marker.parent / name
    in_archive.write_bytes(b"Finder")
    in_runs.write_bytes(b"Explorer")

    assert is_complete(tmp_path, spec)
    assert ledger.completion_marker_names(tmp_path) == (marker.name,)
    assert CampaignSnapshot.completed_specs(tmp_path, (spec,)) == {
        marker.name.removesuffix(".parquet")
    }
    assert (in_archive.read_bytes(), in_runs.read_bytes()) == (b"Finder", b"Explorer")


@pytest.mark.parametrize("kind", ["symlink", "folder"])
def test_reader_refuses_a_link_or_folder_named_like_os_metadata(
    tmp_path: Path, kind: str
) -> None:
    spec = run_spec(rate=1)
    marker, artifact, _ = complete_v2(tmp_path, spec)
    for directory in (artifact.parent, marker.parent):
        entry = directory / ".DS_Store"
        if kind == "folder":
            entry.mkdir()
        else:
            make_symlink(entry, tmp_path / "source.csv")

    with pytest.raises(ValueError, match="completion marker"):
        is_complete(tmp_path, spec)
    with pytest.raises(ValueError, match=r"invalid completion marker names: \['\.DS_Store'\]"):
        CampaignSnapshot.completed_specs(tmp_path, (spec,))


def test_an_output_archived_under_an_os_metadata_name_is_verified(tmp_path: Path) -> None:
    spec = run_spec(rate=1)
    source = tmp_path / "Thumbs.db"
    source.write_bytes(b"declared output\n")
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    record = RunRecord(
        run_id, spec.campaign, spec.seed, spec.expected_context_hash, "node", 1.0,
        spec.parameters,
    )
    with ledger.archive_transaction(
        tmp_path, run_id, (Artifact("Thumbs", source, "Thumbs.db"),)
    ) as publication:
        publication.commit(record)
    archived = tmp_path / "archives" / run_id / "Thumbs.db"
    assert is_complete(tmp_path, spec)

    archived.write_bytes(b"tampered output\n")
    with pytest.raises(ValueError, match="hash does not match manifest"):
        is_complete(tmp_path, spec)
    archived.unlink()
    with pytest.raises(ValueError, match="archive inventory does not match"):
        is_complete(tmp_path, spec)


def test_v2_reader_rejects_archive_changed_while_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = run_spec(rate=1)
    _, artifact, _ = complete_v2(tmp_path, spec)
    original_hash = ledger.descriptor_sha256

    def mutate_after_hash(descriptor: int, interrupted=None):  # type: ignore[no-untyped-def]
        digest = original_hash(descriptor, interrupted)
        artifact.write_bytes(b"x" * artifact.stat().st_size)
        return digest

    monkeypatch.setattr(ledger, "descriptor_sha256", mutate_after_hash)
    with pytest.raises(ValueError, match="changed while hashing"):
        is_complete(tmp_path, spec)


@pytest.mark.parametrize(
    ("name", "complete"),
    [(".DS_Store", True), ("._age.csv", True), ("Thumbs.db", True), ("extra.csv", False)],
)
def test_v2_reader_ignores_os_metadata_written_into_the_archive_while_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, complete: bool
) -> None:
    """Finder writing .DS_Store into an archive it opens changes the folder's
    times, not the archived files; a file of another name is still refused."""

    spec = run_spec(rate=1)
    _, artifact, _ = complete_v2(tmp_path, spec)
    original_hash = ledger.descriptor_sha256

    def open_in_finder(descriptor: int, interrupted=None):  # type: ignore[no-untyped-def]
        digest = original_hash(descriptor, interrupted)
        entry = artifact.parent / name
        if not entry.exists():
            entry.write_bytes(b"\0\0\0\1Bud1")
            os.utime(artifact.parent, ns=(1, 1))
        return digest

    monkeypatch.setattr(ledger, "descriptor_sha256", open_in_finder)
    if complete:
        assert is_complete(tmp_path, spec)
    else:
        with pytest.raises(ValueError, match="archive changed while verifying"):
            is_complete(tmp_path, spec)


@pytest.mark.posix_only
def test_v2_reader_rejects_campaign_root_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # POSIX only: Windows refuses to rename a directory while a file beneath
    # it is open, and the verifier keeps the completion marker under
    # campaign/runs open for the whole check (core/ledger.py, completion_state),
    # so the root swap injected here cannot happen on Windows: the OS itself
    # enforces the property this test checks.
    campaign = tmp_path / "campaign"
    spec = run_spec(rate=1)
    complete_v2(campaign, spec)
    original_hash = ledger.descriptor_sha256
    replaced = False

    def replace_root_after_hash(descriptor: int, interrupted=None):  # type: ignore[no-untyped-def]
        nonlocal replaced
        digest = original_hash(descriptor, interrupted)
        if not replaced:
            campaign.rename(tmp_path / "detached")
            campaign.mkdir()
            replaced = True
        return digest

    monkeypatch.setattr(ledger, "descriptor_sha256", replace_root_after_hash)
    with pytest.raises(ValueError, match="campaign root changed"):
        is_complete(campaign, spec)


def test_v2_reader_rejects_symlinked_archive_directory(tmp_path: Path) -> None:
    spec = run_spec(rate=1)
    _, artifact, _ = complete_v2(tmp_path, spec)
    archive = artifact.parent
    detached = archive.with_name("detached")
    archive.rename(detached)
    make_symlink(archive, detached, target_is_directory=True)

    with pytest.raises(ValueError, match="completion marker"):
        is_complete(tmp_path, spec)


@pytest.mark.parametrize("version", [None, b"1", b"99"])
def test_unknown_completion_marker_version_is_rejected(
    tmp_path: Path, version: bytes | None
) -> None:
    spec = run_spec(rate=1)
    marker = complete(tmp_path, spec)
    table = pq.read_table(marker).replace_schema_metadata(
        None if version is None else {ledger.COMPLETION_MARKER_VERSION: version}
    )
    pq.write_table(table, marker, compression="zstd")

    with pytest.raises(ValueError, match="unsupported completion marker version"):
        is_complete(tmp_path, spec)


def test_noncanonical_v2_manifest_is_rejected(tmp_path: Path) -> None:
    spec = run_spec(rate=1)
    marker, _, _ = complete_v2(tmp_path, spec)
    table = pq.read_table(marker)
    metadata = dict(table.schema.metadata or {})
    document = json.loads(metadata[ledger.ARTIFACT_MANIFEST])
    metadata[ledger.ARTIFACT_MANIFEST] = json.dumps(document, indent=2).encode()
    pq.write_table(
        table.replace_schema_metadata(metadata), marker, compression="zstd"
    )

    with pytest.raises(ValueError, match="noncanonical"):
        is_complete(tmp_path, spec)


def test_marker_writer_rejects_symlinked_parent_directory(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    make_symlink(campaign / "runs", outside, target_is_directory=True)
    record = RunRecord("a" * 32, "demo", 1, "ctx", "node", 1.0, {})

    with pytest.raises(ValueError, match="non-symlink"):
        write_run(campaign, record, UNUSED_MANIFEST)
    assert not tuple(outside.iterdir())


def test_pending_runs_are_ordered_and_validated_before_filtering(
    tmp_path: Path,
) -> None:
    first, second = run_spec(41, rate=1), run_spec(42, rate=2)
    assert pending_run_specs(tmp_path, (first, second)) == (first, second)
    complete(tmp_path, first)
    assert pending_run_specs(tmp_path, (first, second)) == (second,)
    complete(tmp_path, second)
    assert pending_run_specs(tmp_path, (first, second)) == ()


@pytest.mark.parametrize("unsafe", ["foreign", "symlink", "directory", "truncated"])
def test_pending_runs_reject_every_unsafe_runs_entry(
    tmp_path: Path, unsafe: str
) -> None:
    spec = run_spec(rate=1)
    runs = tmp_path / "runs"
    runs.mkdir()
    path = runs / (
        "notes.txt"
        if unsafe == "foreign"
        else f"{compute_run_id(spec.resolved_config, spec.seed)}.parquet"
    )
    if unsafe == "symlink":
        make_symlink(path, tmp_path / "missing")
    elif unsafe == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"PAR1" if unsafe == "truncated" else b"foreign")
    with pytest.raises(ValueError, match="completion marker"):
        pending_run_specs(tmp_path, (spec,))


@pytest.mark.parametrize(
    "damage",
    [
        "campaign",
        "seed",
        "status",
        "attempts",
        "contextHash",
        "parameter",
        "null",
        "extra",
        "missing",
        "rows",
        "compression",
    ],
)
def test_pending_runs_reject_marker_contract_damage(
    tmp_path: Path, damage: str
) -> None:
    spec = run_spec(rate=1)
    path = complete(tmp_path, spec)
    table = pq.read_table(path)
    rows = table.to_pylist()
    if damage == "rows":
        table = pa.Table.from_pylist(rows * 2, schema=table.schema)
    elif damage == "extra":
        table = table.append_column("extra", pa.array([1]))
    elif damage == "missing":
        table = table.drop(["node"])
    elif damage == "null":
        table = table.set_column(
            table.column_names.index("node"), "node", pa.array([None], type=pa.string())
        )
    elif damage == "compression":
        pass
    else:
        column = "rate" if damage == "parameter" else damage
        value = {
            "campaign": "other",
            "seed": 9,
            "status": "failed",
            "attempts": 2,
            "contextHash": "d" * 64,
            "parameter": 2,
        }[damage]
        table = table.set_column(
            table.column_names.index(column),
            column,
            pa.array([value], type=table.schema.field(column).type),
        )
    pq.write_table(table, path, compression=None if damage == "compression" else "zstd")
    with pytest.raises(ValueError, match="completion marker"):
        pending_run_specs(tmp_path, (spec,))


def test_is_complete_uses_the_strict_expected_contract(tmp_path: Path) -> None:
    spec = run_spec(rate=1)
    complete(tmp_path, spec)
    assert is_complete(tmp_path, spec)
    assert not is_complete(tmp_path, run_spec(rate=2))


RUN = "a" * 32
OTHER_RUN = "b" * 32


def archive_copy(campaign: Path, name: str, content: bytes) -> Path:
    """A folder of ``archives/`` holding one output."""

    folder = campaign / "archives" / name
    folder.mkdir(parents=True)
    (folder / "output.csv").write_bytes(content)
    return folder


def archive_copies(campaign: Path) -> dict[str, bytes]:
    """Content of the output of every folder of ``archives/``."""

    return {
        folder.name: (folder / "output.csv").read_bytes()
        for folder in (campaign / "archives").iterdir()
    }


def leftover_contents(campaign: Path, kind: str) -> list[bytes]:
    return [
        content
        for name, content in archive_copies(campaign).items()
        if name.startswith(f".{kind}")
    ]


def new_publication(campaign: Path):  # type: ignore[no-untyped-def]
    """A transaction archiving ``b"new"`` for ``RUN``, and its record."""

    source = campaign.parent / "source.csv"
    source.write_bytes(b"new")
    return (
        ledger.archive_transaction(
            campaign, RUN, (Artifact("output", source, "output.csv"),)
        ),
        RunRecord(RUN, "demo", 1, "c" * 64, "node", 1.0, {}),
    )


def refuse_marker(*arguments: object) -> Path:
    raise OSError("marker refused")


class OneOutput:
    """Simulate by writing one output in this process."""

    def simulate(self, config, seed, workdir):  # type: ignore[no-untyped-def]
        attempt = workdir / "attempt"
        attempt.mkdir(parents=True)
        output = attempt / "output.csv"
        output.write_bytes(b"new")
        return Manifest((Artifact("output", output, "output.csv"),), attempt)


def test_recover_restores_the_only_copy_of_an_archive(tmp_path: Path) -> None:
    archive_copy(tmp_path, f".b{RUN}-00000001", b"only copy")

    ledger.recover_archives(tmp_path, RUN, completed=False)

    assert archive_copies(tmp_path) == {RUN: b"only copy"}


def test_recover_restores_the_most_recent_backup_and_keeps_the_others(
    tmp_path: Path,
) -> None:
    recent = archive_copy(tmp_path, f".b{RUN}-00000001", b"recent")
    older = archive_copy(tmp_path, f".b{RUN}-00000002", b"older")
    os.utime(older, ns=(10**18, 10**18))
    os.utime(recent, ns=(2 * 10**18, 2 * 10**18))

    ledger.recover_archives(tmp_path, RUN, completed=False)

    assert archive_copies(tmp_path) == {RUN: b"recent", older.name: b"older"}


def test_backup_survives_until_the_marker_exists(tmp_path: Path) -> None:
    archive_copy(tmp_path, RUN, b"new")
    backup = archive_copy(tmp_path, f".b{RUN}-00000001", b"old")

    ledger.recover_archives(tmp_path, RUN, completed=False)
    assert archive_copies(tmp_path) == {RUN: b"new", backup.name: b"old"}

    ledger.recover_archives(tmp_path, RUN, completed=True)
    assert archive_copies(tmp_path) == {RUN: b"new"}


def test_recover_never_deletes_the_only_copy_of_a_run_said_complete(
    tmp_path: Path,
) -> None:
    archive_copy(tmp_path, f".b{RUN}-00000001", b"only copy")

    ledger.recover_archives(tmp_path, RUN, completed=True)

    assert archive_copies(tmp_path) == {RUN: b"only copy"}


def test_recover_never_touches_another_run(tmp_path: Path) -> None:
    others = {
        archive_copy(tmp_path, name, b"other").name
        for name in (f".s{OTHER_RUN}-00000001", f".b{OTHER_RUN}-00000001")
    }
    archive_copy(tmp_path, RUN, b"new")
    archive_copy(tmp_path, f".s{RUN}-00000001", b"partial")
    archive_copy(tmp_path, f".b{RUN}-00000001", b"old")

    ledger.recover_archives(tmp_path, RUN, completed=True)

    assert set(archive_copies(tmp_path)) == {RUN, *others}


@pytest.mark.parametrize("kind", ["s", "b"])
def test_recover_leaves_a_link_named_like_a_leftover(tmp_path: Path, kind: str) -> None:
    archive_copy(tmp_path, RUN, b"new")
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "output.csv").write_bytes(b"kept")
    link = tmp_path / "archives" / f".{kind}{RUN}-00000001"
    make_symlink(link, target, target_is_directory=True)

    ledger.recover_archives(tmp_path, RUN, completed=True)

    assert link.is_symlink()
    assert (target / "output.csv").read_bytes() == b"kept"


@pytest.mark.parametrize("kind", ["s", "b"])
def test_undeletable_staging_does_not_fail_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Nor does an undeletable backup, once the marker exists."""

    campaign = tmp_path / "campaign"
    spec = run_spec(rate=1)
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    archive_copy(campaign, run_id, b"old")
    archive_copy(campaign, f".{kind}{run_id}-00000001", b"leftover")
    real_remove = ledger._remove_entry
    refused = []

    def remove(path: Path) -> None:
        content = (path / "output.csv").read_bytes() if path.is_dir() else None
        if content == b"leftover":
            refused.append(content)
            raise PermissionError(13, "in use", str(path))
        real_remove(path)

    monkeypatch.setattr(ledger, "_remove_entry", remove)
    result = execute_run(spec, OneOutput(), campaign, tmp_path / "work")

    assert (result.status, result.error) == ("completed", None)
    assert b"leftover" in refused
    # A backup is renamed before its deletion: a half-deleted one is never a backup.
    assert archive_copies(campaign)[run_id] == b"new"
    assert leftover_contents(campaign, "s") == [b"leftover"]
    assert leftover_contents(campaign, "b") == []


def test_commit_deletes_every_backup_of_its_run_once_the_marker_exists(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    archive_copy(campaign, RUN, b"old")
    archive_copy(campaign, f".b{RUN}-00000001", b"older")
    other = archive_copy(campaign, f".b{OTHER_RUN}-00000001", b"other run")
    publication, record = new_publication(campaign)

    def marker_writer(root: Path, *arguments: object) -> Path:
        assert sorted(leftover_contents(root, "b")) == [b"old", b"older", b"other run"]
        return write_run(root, *arguments)  # type: ignore[arg-type]

    with publication as transaction:
        transaction.commit(record, marker_writer=marker_writer)

    assert archive_copies(campaign) == {RUN: b"new", other.name: b"other run"}


def test_commit_keeps_its_archive_set_aside_by_a_competing_writer(
    tmp_path: Path,
) -> None:
    """Without reliable locks, the loser puts the winner's archive back."""

    campaign = tmp_path / "campaign"
    archive = campaign / "archives" / RUN
    set_aside = archive.with_name(f".b{RUN}-00000001")
    publication, record = new_publication(campaign)

    def marker_writer(root: Path, *arguments: object) -> Path:
        marker = write_run(root, *arguments)  # type: ignore[arg-type]
        archive.rename(set_aside)
        archive_copy(root, RUN, b"competitor")
        return marker

    with publication as transaction:
        transaction.commit(record, marker_writer=marker_writer)

    assert archive_copies(campaign) == {RUN: b"competitor", set_aside.name: b"new"}


def test_rollback_with_several_backups_restores_the_last_and_keeps_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = tmp_path / "campaign"
    archive_copy(campaign, RUN, b"old")
    real_rename = ledger.platform.rename_with_retry
    competed = False

    def rename(source: Path, destination: Path) -> None:
        nonlocal competed
        if source.name.startswith(".s") and not competed:
            competed = True
            archive_copy(campaign, RUN, b"competitor")
        real_rename(source, destination)

    monkeypatch.setattr(ledger.platform, "rename_with_retry", rename)
    publication, record = new_publication(campaign)
    with pytest.raises(OSError, match="marker refused"):
        with publication as transaction:
            transaction.commit(record, marker_writer=refuse_marker)

    copies = archive_copies(campaign)
    assert copies.pop(RUN) == b"competitor"
    assert list(copies.values()) == [b"old"]


def test_rollback_restores_the_backup_when_the_new_archive_cannot_be_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = tmp_path / "campaign"
    archive_copy(campaign, RUN, b"old")

    def in_use(path: Path) -> None:
        raise PermissionError(13, "in use", str(path))

    monkeypatch.setattr(ledger, "_remove_entry", in_use)
    publication, record = new_publication(campaign)
    with pytest.raises(OSError, match="marker refused"):
        with publication as transaction:
            transaction.commit(record, marker_writer=refuse_marker)

    assert archive_copies(campaign)[RUN] == b"old"


def test_unknown_marker_outcome_keeps_the_archive_and_its_backup(
    tmp_path: Path,
) -> None:
    """The marker is visible but could be neither confirmed nor withdrawn."""

    campaign = tmp_path / "campaign"
    archive_copy(campaign, RUN, b"old")
    publication, record = new_publication(campaign)

    def marker_writer(root: Path, *arguments: object) -> Path:
        write_run(root, *arguments)  # type: ignore[arg-type]
        raise durable_publication.PublicationOutcomeUnknown("outcome unknown")

    with pytest.raises(durable_publication.PublicationOutcomeUnknown):
        with publication as transaction:
            transaction.commit(record, marker_writer=marker_writer)

    assert archive_copies(campaign)[RUN] == b"new"
    assert leftover_contents(campaign, "b") == [b"old"]
    assert ledger.completion_state(campaign, record) is not None


def test_run_command_keeps_the_only_copy_of_an_incomplete_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eqasim_sa.adapters.application import (
        plan_from_meta_config,
        run_from_meta_config,
    )
    from tests.test_campaign_run import add_execution, meta_fixture

    meta, _, _, _ = meta_fixture(tmp_path)
    meta.write_text(
        meta.read_text()
        .replace("a: [1, 2]", "a: [1]")
        .replace("b: [x, y]", "b: [x]")
    )
    plan_from_meta_config(meta)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    spy = Path(__file__).with_name("eqasim_spy.py")
    add_execution(meta, scratch, invocation=[sys.executable, str(spy)])
    monkeypatch.setenv("EQASIM_SPY_RECORD", str(tmp_path / "record.json"))
    monkeypatch.setenv("EQASIM_SPY_FAIL_SEED", "42")
    campaign = tmp_path / "campaign"
    first = run_from_meta_config(meta)
    assert (first["completed"], first["failed"]) == (1, 1)
    (marker,) = (campaign / "runs").iterdir()
    complete_run, incomplete_run = marker.stem, first["failures"][0]["runId"]
    archive_copy(campaign, f".b{complete_run}-00000001", b"replaced")
    archive_copy(campaign, f".b{incomplete_run}-00000001", b"only copy")

    second = run_from_meta_config(meta)

    assert (second["total"], second["failed"]) == (1, 1)
    archives = campaign / "archives"
    assert {entry.name for entry in archives.iterdir()} == {complete_run, incomplete_run}
    assert (archives / incomplete_run / "output.csv").read_bytes() == b"only copy"


def test_sweep_skips_a_run_whose_lease_is_held(tmp_path: Path) -> None:
    for run_id in (RUN, OTHER_RUN):
        write_verified_run(tmp_path, RunRecord(run_id, "demo", 1, "ctx", "n", 1.0, {}))
        archive_copy(tmp_path, f".s{run_id}-00000001", b"being written")
        archive_copy(tmp_path, f".b{run_id}-00000001", b"old")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path\n"
            "from eqasim_sa.core.ledger import run_lease\n"
            "with run_lease(Path(sys.argv[1]), sys.argv[2]):\n"
            "    print('held', flush=True); sys.stdin.read()",
            str(tmp_path),
            RUN,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline() == "held\n"
        sweeping = threading.Thread(
            target=ledger.sweep_completed_archives,
            args=(tmp_path, (RUN, OTHER_RUN)),
            daemon=True,
        )
        sweeping.start()
        sweeping.join(10)
        assert not sweeping.is_alive()
        assert set(archive_copies(tmp_path)) == {
            RUN, f".s{RUN}-00000001", f".b{RUN}-00000001", OTHER_RUN,
        }
    finally:
        holder.communicate()

    ledger.sweep_completed_archives(tmp_path, (RUN,))
    assert set(archive_copies(tmp_path)) == {RUN, OTHER_RUN}


def test_sweep_keeps_the_backup_of_a_run_whose_marker_was_withdrawn(
    tmp_path: Path,
) -> None:
    archive_copy(tmp_path, RUN, b"new")
    backup = archive_copy(tmp_path, f".b{RUN}-00000001", b"old")

    ledger.sweep_completed_archives(tmp_path, (RUN,))

    assert archive_copies(tmp_path) == {RUN: b"new", backup.name: b"old"}


def test_recover_renames_a_backup_before_deleting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-deleted backup is recent: it must never be the one restored."""

    archive_copy(tmp_path, RUN, b"new")
    archive_copy(tmp_path, f".b{RUN}-00000001", b"old")

    def interrupt(path: Path) -> None:
        (path / "output.csv").write_bytes(b"half-deleted")
        raise KeyboardInterrupt

    monkeypatch.setattr(ledger, "_remove_entry", interrupt)
    with pytest.raises(KeyboardInterrupt):
        ledger.recover_archives(tmp_path, RUN, completed=True)

    assert leftover_contents(tmp_path, "b") == []
    assert leftover_contents(tmp_path, "s") == [b"half-deleted"]


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError("link reply lost")])
@pytest.mark.parametrize("old", [None, b"old"])
def test_run_interrupted_by_the_link_of_its_marker_keeps_marker_and_archive_consistent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    old: bytes | None,
) -> None:
    campaign = tmp_path / "campaign"
    spec = run_spec(rate=1)
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    if old is not None:
        archive_copy(campaign, run_id, old)
    real_link = durable_publication._link

    def link(source: Path, destination: Path) -> None:
        real_link(source, destination)
        if destination.parent.name == "runs":
            raise error

    with monkeypatch.context() as patch:
        patch.setattr(durable_publication, "_link", link)
        if isinstance(error, KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                execute_run(spec, OneOutput(), campaign, tmp_path / "work")
        else:
            result = execute_run(spec, OneOutput(), campaign, tmp_path / "work")
            assert (result.status, result.error) == ("failed", "link reply lost")

    assert not is_complete(campaign, spec)
    assert archive_copies(campaign) == ({} if old is None else {run_id: old})

    assert execute_run(spec, OneOutput(), campaign, tmp_path / "work").status == "completed"
    assert is_complete(campaign, spec)
    assert archive_copies(campaign) == {run_id: b"new"}


def test_run_keeps_the_archive_of_a_marker_that_could_not_be_withdrawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = tmp_path / "campaign"
    spec = run_spec(rate=1)
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    archive_copy(campaign, run_id, b"old")
    real_link, real_remove = durable_publication._link, ledger.platform.remove_file

    def link(source: Path, destination: Path) -> None:
        real_link(source, destination)
        raise KeyboardInterrupt

    def remove(path: Path) -> None:
        if path.parent.name == "runs":
            raise PermissionError(13, "in use", str(path))
        real_remove(path)

    with monkeypatch.context() as patch:
        patch.setattr(durable_publication, "_link", link)
        patch.setattr(ledger.platform, "remove_file", remove)
        result = execute_run(spec, OneOutput(), campaign, tmp_path / "work")

    assert result.status == "failed"
    assert archive_copies(campaign)[run_id] == b"new"
    assert execute_run(spec, OneOutput(), campaign, tmp_path / "work").status == "skipped"
    assert archive_copies(campaign) == {run_id: b"new"}


@pytest.mark.parametrize("phase", ["staging", "withdrawal", "restoration", "flush"])
def test_failed_rollback_keeps_the_original_error_and_a_recoverable_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    campaign = tmp_path / "campaign"
    archive_copy(campaign, RUN, b"old")
    real_rename, real_flush = ledger.platform.rename_with_retry, ledger.fsync_directory
    rolling_back = False

    def interrupt(*arguments: object) -> Path:
        nonlocal rolling_back
        rolling_back = True
        raise KeyboardInterrupt

    def rename(source: Path, destination: Path) -> None:
        if phase == "staging" and source.name.startswith(".s"):
            interrupt()
        restoring = source.name.startswith(".b")
        if rolling_back and (
            restoring if phase in {"staging", "restoration"}
            else phase == "withdrawal" and not restoring
        ):
            raise PermissionError(13, "in use", str(source))
        real_rename(source, destination)

    def flush(path: Path) -> None:
        if rolling_back and phase == "flush":
            raise OSError("flush refused")
        real_flush(path)

    publication, record = new_publication(campaign)
    with monkeypatch.context() as patch:
        patch.setattr(ledger.platform, "rename_with_retry", rename)
        patch.setattr(ledger, "fsync_directory", flush)
        with pytest.raises(KeyboardInterrupt):
            with publication as transaction:
                transaction.commit(record, marker_writer=interrupt)
    assert b"old" in archive_copies(campaign).values()

    ledger.recover_archives(campaign, RUN, completed=False)

    copies = archive_copies(campaign)
    assert copies[RUN] == (b"new" if phase == "withdrawal" else b"old")
    assert b"old" in copies.values() and leftover_contents(campaign, "s") == []
