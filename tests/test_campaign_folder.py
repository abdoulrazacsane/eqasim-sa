"""Names and inventory of a campaign folder, with interruption leftovers."""

import os
import shutil
from pathlib import Path

import pytest

from eqasim_sa.core.campaign_folder import (
    archive_backup_name,
    archive_leftover,
    archive_staging_name,
    foreign_entry,
    is_temporary,
    links_are_ours,
    temporary_links_are_ours,
    tree_intruder,
)
from eqasim_sa.utils import platform
from tests.conftest import make_symlink

RUN = "a" * 32
ARTIFACTS = {"indicators.parquet"}


def test_temporary_names() -> None:
    assert is_temporary(".t0123abcd") and is_temporary(".b0123abcd")
    for name in (".t0123abc", ".s0123abcd", "t0123abcd", ".t0123ABCD", ".t0123abcd.x"):
        assert not is_temporary(name)


def test_archive_names_carry_the_run_id() -> None:
    assert archive_leftover(archive_staging_name(RUN)) == ("s", RUN)
    assert archive_leftover(archive_backup_name(RUN)) == ("b", RUN)
    assert archive_staging_name(RUN) != archive_staging_name(RUN)
    assert archive_leftover(".s01234567") is None


def test_links_are_ours_counts_every_link(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    published = tmp_path / "x.log"
    published.write_text("log")
    assert links_are_ours(published, staging)
    os.link(published, staging / ".b00000001")
    os.link(published, staging / ".b00000002")
    assert links_are_ours(published, staging)
    os.link(published, tmp_path / "copie.log")
    assert not links_are_ours(published, staging)


def campaign(tmp_path: Path) -> Path:
    root = tmp_path / "campaign"
    for name in ("runs", "archives", "logs"):
        (root / name).mkdir(parents=True)
    (root / "plan.parquet").write_bytes(b"plan")
    return root


def foreign(root: Path) -> str | None:
    return foreign_entry(root, {RUN}, ARTIFACTS)


def test_foreign_entry_accepts_every_documented_leftover(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    assert foreign(root) is None
    (root / "runs" / f"{RUN}.parquet").write_bytes(b"marker")
    (root / "archives" / RUN).mkdir()
    (root / "archives" / RUN / "indicators.parquet").write_bytes(b"x")
    log = root / "logs" / f"{RUN}.log"
    log.write_text("log")
    log.chmod(0o600)
    assert foreign(root) is None
    technical = root / ".eqasim-sa"
    (technical / "locks" / "runs").mkdir(parents=True)
    (technical / "transactions").mkdir()
    (root / "analysis" / "staging").mkdir(parents=True)
    leftovers = [
        root / "archives" / archive_staging_name(RUN),
        root / "archives" / archive_backup_name(RUN),
        root / "analysis" / "staging" / ("c" * 32),
    ]
    for directory in leftovers:
        directory.mkdir()
        assert foreign(root) is None
    files = [
        root / "logs" / ".t0000000a",
        root / "logs" / ".b0000000b",
        technical / "transactions" / ".t0000000a",
        technical / "transactions" / ".b0000000b",
        root / "analysis" / "staging" / ".t0000000a",
        root / "analysis" / "staging" / ".b0000000b",
    ]
    for file in files:
        file.write_bytes(b"x")
        file.chmod(0o600)
        assert foreign(root) is None
    for lock in ("plan.lock", "analysis.lock", "slurm.lock", f"runs/{RUN}.lock"):
        path = technical / "locks" / lock
        path.write_bytes(b"")
        path.chmod(0o600)
        assert foreign(root) is None


def test_published_files_may_link_to_their_writers_leftovers(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    (root / ".eqasim-sa" / "transactions").mkdir(parents=True)
    os.link(root / "plan.parquet", root / ".eqasim-sa" / "transactions" / ".b0000000a")
    log = root / "logs" / f"{RUN}.log"
    log.write_text("log")
    log.chmod(0o600)
    os.link(log, root / "logs" / ".b0000000b")
    assert foreign(root) is None
    os.link(log, root / "copie.log")
    assert foreign(root) == "copie.log"


@pytest.mark.parametrize(
    "relative",
    [
        "notes.txt",
        "runs/.aaaa.parquet.x.tmp",
        "archives/.s01234567",
        "archives/.s" + "b" * 32 + "-01234567",
        "analysis/staging/user-work.txt",
        ".eqasim-sa/locks/other.lock",
        "indicators.parquet",
    ],
)
def test_foreign_entry_names_the_intruder(tmp_path: Path, relative: str) -> None:
    root = campaign(tmp_path)
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if relative.startswith("archives/"):
        path.mkdir()
    else:
        path.write_bytes(b"x")
    assert foreign(root) == relative


def test_symbolic_link_named_like_a_leftover_is_foreign(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    staging = root / "analysis" / "staging"
    staging.mkdir(parents=True)
    target = tmp_path / "target"
    target.write_bytes(b"x")
    make_symlink(staging / ".t01234567", target)
    assert foreign(root) == "analysis/staging/.t01234567"


@pytest.mark.parametrize(
    "scope", ["logs", ".eqasim-sa/transactions", "analysis/staging"]
)
def test_linked_leftovers_outlive_their_published_file(
    tmp_path: Path, scope: str
) -> None:
    root = campaign(tmp_path)
    directory = root / scope
    directory.mkdir(parents=True, exist_ok=True)
    first = directory / ".b00000001"
    first.write_bytes(b"x")
    os.link(first, directory / ".b00000002")
    assert foreign(root) is None
    os.link(first, tmp_path / "outside")
    assert foreign(root) == f"{scope}/.b00000001"


@pytest.mark.parametrize(
    "lock", ["plan.lock", "analysis.lock", "slurm.lock", f"runs/{RUN}.lock"]
)
def test_hard_linked_lock_is_foreign(tmp_path: Path, lock: str) -> None:
    root = campaign(tmp_path)
    path = root / ".eqasim-sa" / "locks" / lock
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    path.chmod(0o600)
    assert foreign(root) is None
    os.link(path, tmp_path / "outside")
    assert foreign(root) == f".eqasim-sa/locks/{lock}"


def test_staging_tree_keeps_links_inside_itself(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    tree = root / "analysis" / "staging" / ("d" * 32)
    (tree / "generation").mkdir(parents=True)
    table = tree / "generation" / "indicators.parquet"
    table.write_bytes(b"x")
    os.link(table, tree / "generation" / ".t01234567")
    assert foreign(root) is None
    os.link(table, tmp_path / "outside")
    assert foreign(root) == f"analysis/staging/{'d' * 32}"


def test_generations_hold_only_declared_outputs(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    generation = root / "analysis" / "generations" / ("e" * 64)
    generation.mkdir(parents=True)
    (generation / "indicators.parquet").write_bytes(b"x")
    assert foreign(root) is None
    (generation / "notes.txt").write_bytes(b"x")
    assert foreign(root) == f"analysis/generations/{'e' * 64}"


def test_generation_manifest_may_link_to_a_staging_leftover(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    staging = root / "analysis" / "staging"
    staging.mkdir(parents=True)
    manifest = root / "analysis-generation.json"
    manifest.write_bytes(b"{}")
    os.link(manifest, staging / ".b01234567")
    assert foreign(root) is None


def test_archive_leftover_with_undeclared_file_is_foreign(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    leftover = root / "archives" / archive_staging_name(RUN)
    leftover.mkdir()
    (leftover / "indicators.parquet").write_bytes(b"x")
    assert foreign(root) is None
    (leftover / "other.parquet").write_bytes(b"x")
    assert foreign(root) == f"archives/{leftover.name}"


def test_archived_file_is_foreign_without_declared_outputs(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    (root / "archives" / RUN).mkdir()
    (root / "archives" / RUN / "indicators.parquet").write_bytes(b"x")
    assert foreign_entry(root, {RUN}, None) == f"archives/{RUN}"


@pytest.mark.parametrize(
    "windows",
    [
        # The POSIX private-mode refusal can only be exercised on a POSIX host:
        # forcing IS_WINDOWS=False on Windows would run the filesystem layer with
        # POSIX uid and ctime semantics that do not exist there. The True case
        # covers the Windows branch on every host.
        pytest.param(False, marks=pytest.mark.posix_only),
        True,
    ],
)
def test_private_mode_of_a_run_lock_is_posix_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    # Windows reports 0o666 (or 0o444) for every regular file, so the POSIX
    # "private file" mode test cannot apply there, like the owner check.
    root = campaign(tmp_path)
    lock = root / ".eqasim-sa" / "locks" / "runs" / f"{RUN}.lock"
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b"")
    lock.chmod(0o666)
    monkeypatch.setattr(platform, "IS_WINDOWS", windows)

    expected = None if windows else f".eqasim-sa/locks/runs/{RUN}.lock"
    assert foreign(root) == expected
    assert lock.is_file()


@pytest.mark.parametrize(
    "relative",
    [".", "locks", "locks/runs", "transactions", "slurm"],
)
def test_symbolic_link_in_the_technical_folder_is_foreign(
    tmp_path: Path, relative: str
) -> None:
    root = campaign(tmp_path)
    technical = root / ".eqasim-sa"
    (technical / "locks" / "runs").mkdir(parents=True)
    (technical / "transactions").mkdir()
    (technical / "slurm").mkdir()
    target = technical if relative == "." else technical / relative
    external = tmp_path / "external"
    external.mkdir()
    shutil.rmtree(target)
    make_symlink(target, external, target_is_directory=True)

    assert foreign(root) is not None
    assert foreign(root).startswith(".eqasim-sa")


def test_technical_folder_of_another_user_is_foreign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = campaign(tmp_path)
    technical = root / ".eqasim-sa"
    technical.mkdir()
    uid = technical.stat().st_uid
    # The product reads the current user only through platform.current_uid, so
    # this exercises the ownership refusal on every OS (st_uid is 0 on Windows).
    monkeypatch.setattr(platform, "current_uid", lambda: uid + 1)

    assert foreign(root) == ".eqasim-sa"


def test_links_are_ours_does_not_count_a_temporary_as_its_own_extra_link(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    leftover = staging / ".t01234567"
    leftover.write_bytes(b"x")
    assert links_are_ours(leftover, staging)
    os.link(leftover, tmp_path / "outside")
    assert not links_are_ours(leftover, staging)


def test_a_temporary_is_ours_when_every_link_is_in_its_folder(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    leftover = folder / ".t01234567"
    leftover.write_bytes(b"x")
    assert temporary_links_are_ours(leftover, set())
    published = folder / "plan.yml"
    os.link(leftover, published)
    assert not temporary_links_are_ours(leftover, set())
    assert temporary_links_are_ours(leftover, {"plan.yml"})
    os.link(leftover, tmp_path / "outside")
    assert not temporary_links_are_ours(leftover, {"plan.yml"})


def test_tree_intruder_names_the_first_offending_entry(tmp_path: Path) -> None:
    tree = tmp_path / "slurm"
    (tree / "a").mkdir(parents=True)
    (tree / "a" / "ok.txt").write_bytes(b"x")
    assert tree_intruder(tree) is None
    # Links inside the tree are its own.
    os.link(tree / "a" / "ok.txt", tree / ".t01234567")
    assert tree_intruder(tree) is None
    shared = tree / "a" / "shared.txt"
    shared.write_bytes(b"x")
    os.link(shared, tmp_path / "outside")
    assert tree_intruder(tree) == shared


@pytest.mark.posix_only
def test_transaction_temporaries_are_private_but_backups_keep_their_mode(
    tmp_path: Path,
) -> None:
    root = campaign(tmp_path)
    transactions = root / ".eqasim-sa" / "transactions"
    transactions.mkdir(parents=True)
    staged = transactions / ".t01234567"
    staged.write_bytes(b"x")
    staged.chmod(0o600)
    assert foreign(root) is None
    staged.chmod(0o666)
    assert foreign(root) == ".eqasim-sa/transactions/.t01234567"
    staged.unlink()
    os.link(root / "plan.parquet", transactions / ".b0000000a")
    (root / "plan.parquet").chmod(0o644)
    assert foreign(root) is None


def test_archived_output_named_like_os_metadata_is_checked(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    archive = root / "archives" / RUN
    archive.mkdir()
    (archive / "Thumbs.db").write_bytes(b"explorer")
    assert foreign_entry(root, {RUN}, {"indicators.parquet"}) is None
    assert foreign_entry(root, {RUN}, {"Thumbs.db"}) is None
    os.link(archive / "Thumbs.db", tmp_path / "outside")
    assert foreign_entry(root, {RUN}, {"Thumbs.db"}) == f"archives/{RUN}"
