import os
import re
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.utils.filesystem as durable_publication
from eqasim_sa.utils.filesystem import (
    PublicationOutcomeUnknown,
    capture_stable_file,
    stable_file,
    verify_stable_file,
    write_parquet_atomic,
    write_parquet_exclusive,
    write_bytes_atomic,
    write_atomic,
)
from tests.conftest import fail_directory_fsync, make_symlink

TEMPORARY = re.compile(r"\.t[0-9a-f]{8}")
BACKUP = re.compile(r"\.b[0-9a-f]{8}")


def temporaries(directory: Path) -> tuple[Path, ...]:
    return tuple(p for p in directory.iterdir() if TEMPORARY.fullmatch(p.name))


def backup_files(directory: Path) -> tuple[Path, ...]:
    return tuple(p for p in directory.iterdir() if BACKUP.fullmatch(p.name))


def test_stable_capture_is_exclusive_and_verifiable(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "captured.bin"
    source.write_bytes(b"stable content")

    snapshot = capture_stable_file(source, destination)

    assert destination.read_bytes() == b"stable content"
    assert snapshot == stable_file(source)
    verify_stable_file(snapshot)
    with pytest.raises(FileExistsError):
        capture_stable_file(source, destination)


def test_stable_capture_rejects_symlink_source(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"content")
    linked = tmp_path / "linked.bin"
    make_symlink(linked, source)

    with pytest.raises(ValueError, match="non-symlink"):
        capture_stable_file(linked, tmp_path / "captured.bin")


def test_atomic_replacement_restores_previous_file_after_directory_fsync_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.parquet"
    pq.write_table(pa.table({"value": [1]}), destination, compression="zstd")
    fail_directory_fsync(
        monkeypatch, OSError("injected directory fsync failure")
    )
    with pytest.raises(OSError, match="directory fsync"):
        write_parquet_atomic(pa.table({"value": [2]}), destination)

    assert pq.read_table(destination).to_pylist() == [{"value": 1}]
    assert not temporaries(tmp_path)
    assert not backup_files(tmp_path)


def test_failed_atomic_rollback_preserves_recoverable_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.parquet"
    pq.write_table(pa.table({"value": [1]}), destination, compression="zstd")
    real_replace = durable_publication.os.replace
    replace_calls = 0

    def fail_rollback(source, target, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 2:
            raise OSError("injected rollback failure")
        real_replace(source, target, *args, **kwargs)

    fail_directory_fsync(
        monkeypatch, OSError("injected directory fsync failure")
    )
    monkeypatch.setattr(durable_publication.os, "replace", fail_rollback)

    with pytest.raises(PublicationOutcomeUnknown, match="rollback"):
        write_parquet_atomic(pa.table({"value": [2]}), destination)

    backups = backup_files(tmp_path)
    assert len(backups) == 1
    assert pq.read_table(backups[0]).to_pylist() == [{"value": 1}]


def test_exclusive_publication_never_clobbers_existing_destination(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "value.parquet"
    write_parquet_exclusive(pa.table({"value": [1]}), destination)

    with pytest.raises(FileExistsError):
        write_parquet_exclusive(pa.table({"value": [2]}), destination)

    assert pq.read_table(destination).to_pylist() == [{"value": 1}]


def test_atomic_bytes_remove_temporary_after_staging_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "pointer.json"
    real_write = Path.write_bytes

    def fail_write(path: Path, content: bytes) -> int:
        if TEMPORARY.fullmatch(path.name):
            real_write(path, content[:1])
            raise OSError("injected staging failure")
        return real_write(path, content)

    monkeypatch.setattr(Path, "write_bytes", fail_write)
    with pytest.raises(OSError, match="staging failure"):
        write_bytes_atomic(
            b"new", destination, staging_directory=tmp_path
        )

    assert not destination.exists()
    assert not temporaries(tmp_path)


@pytest.mark.parametrize(
    "damage",
    ["symlink", "hardlink", pytest.param("fifo", marks=pytest.mark.posix_only)],
)
def test_atomic_writer_must_leave_one_private_regular_file(
    tmp_path: Path, damage: str
) -> None:
    destination = tmp_path / "value.bin"
    foreign = tmp_path / "foreign.bin"
    foreign.write_bytes(b"foreign")

    def damage_staging(path: Path) -> None:
        path.unlink()
        if damage == "symlink":
            make_symlink(path, foreign)
        elif damage == "hardlink":
            os.link(foreign, path)
        else:
            os.mkfifo(path)

    with pytest.raises(ValueError, match="private regular"):
        write_atomic(destination, damage_staging)

    assert not destination.exists()
    assert not temporaries(tmp_path)


def test_atomic_rechecks_exact_predecessor_before_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.bin"
    destination.write_bytes(b"original")
    real_current = durable_publication.DirectoryAnchor.is_current
    mutated = False

    def mutate_during_parent_check(
        anchor: durable_publication.DirectoryAnchor,
    ) -> bool:
        nonlocal mutated
        if not mutated and backup_files(tmp_path):
            mutated = True
            destination.unlink()
            destination.write_bytes(b"concurrent")
        return real_current(anchor)

    monkeypatch.setattr(
        durable_publication.DirectoryAnchor,
        "is_current",
        mutate_during_parent_check,
    )
    with pytest.raises(RuntimeError, match="predecessor changed"):
        write_atomic(destination, lambda path: path.write_bytes(b"replacement"))

    assert destination.read_bytes() == b"concurrent"
    assert not backup_files(tmp_path)


@pytest.mark.parametrize("interruption", [False, True])
def test_atomic_rolls_back_every_failure_after_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interruption: bool,
) -> None:
    destination = tmp_path / "value.bin"
    destination.write_bytes(b"original")
    fail_directory_fsync(
        monkeypatch,
        KeyboardInterrupt() if interruption else OSError("injected post-replace failure"),
    )
    expected = KeyboardInterrupt if interruption else OSError
    with pytest.raises(expected):
        write_atomic(destination, lambda path: path.write_bytes(b"replacement"))

    assert destination.read_bytes() == b"original"
    assert not temporaries(tmp_path)
    assert not backup_files(tmp_path)


def test_atomic_rolls_back_new_destination_to_proven_absence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.bin"
    fail_directory_fsync(monkeypatch, OSError("injected post-replace failure"))
    with pytest.raises(OSError, match="post-replace"):
        write_atomic(destination, lambda path: path.write_bytes(b"replacement"))

    assert not destination.exists()


def test_atomic_cleanup_failure_after_commit_does_not_change_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.bin"
    destination.write_bytes(b"original")
    real_unlink = durable_publication.os.unlink

    def fail_backup_cleanup(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if BACKUP.fullmatch(Path(path).name):
            raise OSError("injected cleanup failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(durable_publication.os, "unlink", fail_backup_cleanup)

    assert write_atomic(
        destination, lambda path: path.write_bytes(b"replacement")
    ) == destination.resolve()
    assert destination.read_bytes() == b"replacement"
    assert len(backup_files(tmp_path)) == 1


def test_exclusive_publication_reports_unknown_when_absence_cannot_be_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.parquet"
    real_unlink = durable_publication.os.unlink

    def fail_rollback(path, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        if Path(path) == destination:
            raise OSError("injected rollback failure")
        real_unlink(path, *args, **kwargs)

    fail_directory_fsync(
        monkeypatch, OSError("injected directory fsync failure")
    )
    monkeypatch.setattr(durable_publication.os, "unlink", fail_rollback)

    with pytest.raises(PublicationOutcomeUnknown, match="rollback"):
        write_parquet_exclusive(pa.table({"value": [1]}), destination)

    assert pq.read_table(destination).to_pylist() == [{"value": 1}]
