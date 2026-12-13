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
    write_bytes_exclusive,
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


def interrupt_after(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str, error: BaseException
) -> None:
    """Raise ``error`` once, just after the first call of ``name`` took effect."""

    real = getattr(owner, name)
    fired = False

    def call(*arguments):  # type: ignore[no-untyped-def]
        nonlocal fired
        real(*arguments)
        if not fired:
            fired = True
            raise error

    monkeypatch.setattr(owner, name, call)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError("link reply lost")])
def test_exclusive_publication_interrupted_by_its_link_is_withdrawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    destination = tmp_path / "value.bin"
    interrupt_after(monkeypatch, durable_publication, "_link", error)

    with pytest.raises(type(error)):
        write_bytes_exclusive(b"new", destination)

    assert not tuple(tmp_path.iterdir())
    assert write_bytes_exclusive(b"new", destination).read_bytes() == b"new"


@pytest.mark.parametrize("failure", ["removal", "directory"])
def test_exclusive_publication_interrupted_by_its_link_reports_an_unproven_withdrawal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    folder, staging = tmp_path / "folder", tmp_path / "staging"
    destination = folder / "value.bin"
    real_link, real_unlink = durable_publication._link, durable_publication.os.unlink

    def link(source: Path, target: Path) -> None:
        real_link(source, target)
        if failure == "directory":
            folder.rename(tmp_path / "detached")
            folder.mkdir()
        raise KeyboardInterrupt

    def unlink(path, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        if failure == "removal" and Path(path) == destination:
            raise OSError("removal refused")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(durable_publication, "_link", link)
    monkeypatch.setattr(durable_publication.os, "unlink", unlink)
    with pytest.raises(PublicationOutcomeUnknown):
        write_bytes_exclusive(b"new", destination, staging_directory=staging)

    visible = folder if failure == "removal" else tmp_path / "detached"
    assert (visible / "value.bin").read_bytes() == b"new"


def test_interrupted_exclusive_publication_never_removes_a_foreign_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.bin"

    def link(source: Path, target: Path) -> None:
        target.write_bytes(b"foreign")
        raise KeyboardInterrupt

    monkeypatch.setattr(durable_publication, "_link", link)
    with pytest.raises(KeyboardInterrupt):
        write_bytes_exclusive(b"new", destination)

    assert [path.read_bytes() for path in tmp_path.iterdir()] == [b"foreign"]


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError("reply lost")])
@pytest.mark.parametrize("previous", [None, b"original"])
def test_atomic_replacement_interrupted_by_its_rename_is_rolled_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    previous: bytes | None,
) -> None:
    destination = tmp_path / "value.bin"
    if previous is not None:
        destination.write_bytes(previous)
    interrupt_after(
        monkeypatch, durable_publication.platform, "replace_with_retry", error
    )

    with pytest.raises(type(error)):
        write_bytes_atomic(b"new", destination)

    assert [path.read_bytes() for path in tmp_path.iterdir()] == (
        [] if previous is None else [previous]
    )


def test_atomic_replacement_interrupted_by_its_rename_keeps_an_unrestored_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.bin"
    destination.write_bytes(b"original")
    real_replace = durable_publication.platform.replace_with_retry

    def replace(source: Path, target: Path) -> None:
        if BACKUP.fullmatch(source.name):
            raise OSError("restoration refused")
        real_replace(source, target)
        raise KeyboardInterrupt

    monkeypatch.setattr(durable_publication.platform, "replace_with_retry", replace)
    with pytest.raises(PublicationOutcomeUnknown):
        write_bytes_atomic(b"new", destination)

    assert [path.read_bytes() for path in backup_files(tmp_path)] == [b"original"]


def test_atomic_replacement_interrupted_by_its_backup_leaves_no_second_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "value.bin"
    destination.write_bytes(b"original")
    interrupt_after(monkeypatch, durable_publication, "_link", KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        write_bytes_atomic(b"new", destination)

    assert [path.read_bytes() for path in tmp_path.iterdir()] == [b"original"]


@pytest.mark.parametrize("write", [write_bytes_exclusive, write_bytes_atomic])
def test_destination_changed_after_its_publication_is_reported_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write
) -> None:  # type: ignore[no-untyped-def]
    destination = tmp_path / "value.bin"
    real_flush = durable_publication.fsync_directory

    def flush(path: Path) -> None:
        if destination.exists() and destination.read_bytes() == b"new":
            (tmp_path / "foreign").write_bytes(b"foreign")
            os.replace(tmp_path / "foreign", destination)
            raise OSError("flush refused")
        real_flush(path)

    monkeypatch.setattr(durable_publication, "fsync_directory", flush)
    with pytest.raises(PublicationOutcomeUnknown):
        write(b"new", destination)

    assert destination.read_bytes() == b"foreign"
