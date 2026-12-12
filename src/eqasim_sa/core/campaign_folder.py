"""Names and inventory of everything a campaign folder may contain.

The writers (plan, run, analyze) name their temporary files here and the
inventory (``foreign_entry``) accepts exactly what an interrupted writer can
leave behind, so a campaign that a command interrupted is never refused.
"""

import os
import re
import secrets
import stat
from pathlib import Path

from eqasim_sa.core.analysis_outputs import OUTPUT_FILENAMES
from eqasim_sa.utils import platform
from eqasim_sa.utils.filesystem import owned_by_current_user
from eqasim_sa.utils.names import is_os_metadata_file

TECHNICAL_DIRECTORY = ".eqasim-sa"
TRANSACTIONS_DIRECTORY = "transactions"
ANALYSIS_DIRECTORY = "analysis"
STAGING_DIRECTORY = "staging"
GENERATIONS_DIRECTORY = "generations"
GENERATION_MANIFEST = "analysis-generation.json"
PLAN_FILE = "plan.parquet"

_TEMPORARY = re.compile(r"\.[tb][0-9a-f]{8}")
_ARCHIVE_LEFTOVER = re.compile(r"\.([sb])([0-9a-f]{32})-[0-9a-f]{8}")
_STAGING_ENTRY = re.compile(r"[0-9a-f]{32}")
_GENERATION = re.compile(r"[0-9a-f]{64}")
_LOCKS = frozenset({"plan.lock", "analysis.lock", "slurm.lock"})
# Folders whose own writers (plot, analyses, slurm backend) control the content.
_OPAQUE = frozenset({"figures", "analyses-cache"})


def is_temporary(name: str) -> bool:
    """Whether ``name`` is a temporary (``.t``) or backup (``.b``) file name."""

    return _TEMPORARY.fullmatch(name) is not None


def archive_staging_name(run_id: str) -> str:
    """A fresh name for the folder in which a run's archive is assembled."""

    return f".s{run_id}-{secrets.token_hex(4)}"


def archive_backup_name(run_id: str) -> str:
    """A fresh name for the folder that keeps a replaced archive."""

    return f".b{run_id}-{secrets.token_hex(4)}"


def archive_leftover(name: str) -> tuple[str, str] | None:
    """``("s" | "b", run_id)`` for an archive staging or backup folder name."""

    match = _ARCHIVE_LEFTOVER.fullmatch(name)
    return None if match is None else (match.group(1), match.group(2))


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except OSError:
        return None


def owned_regular(path: Path, private: bool = False) -> bool:
    """A regular file (not a link) of the current user; ``private`` also
    requires no group or other permission, except on Windows."""

    info = _lstat(path)
    if (
        info is None
        or platform.is_link(path)
        or not stat.S_ISREG(info.st_mode)
        or not owned_by_current_user(info)
    ):
        return False
    return not (
        private and not platform.IS_WINDOWS and stat.S_IMODE(info.st_mode) & 0o077
    )


def owned_directory(path: Path) -> bool:
    """A directory (not a link) of the current user."""

    info = _lstat(path)
    return (
        info is not None
        and not platform.is_link(path)
        and stat.S_ISDIR(info.st_mode)
        and owned_by_current_user(info)
    )


def _identity(info: os.stat_result) -> tuple[int, int]:
    return (info.st_dev, info.st_ino)


def links_are_ours(path: Path, staging: Path) -> bool:
    """Whether ``path`` has one link, or each extra link is an
    ``is_temporary`` entry of ``staging`` at the same inode."""

    info = _lstat(path)
    if info is None:
        return False
    if info.st_nlink == 1:
        return True
    try:
        entries = list(staging.iterdir())
    except OSError:
        return False
    ours = 0
    for entry in entries:
        if not is_temporary(entry.name) or platform.is_link(entry):
            continue
        other = _lstat(entry)
        if other is not None and _identity(other) == _identity(info):
            ours += 1
    return info.st_nlink - 1 == ours


def _entries(path: Path) -> list[Path]:
    """The entries of a folder, without OS metadata files, by name."""

    return sorted(
        (entry for entry in path.iterdir() if not is_os_metadata_file(entry)),
        key=lambda entry: entry.name,
    )


def _single_link(path: Path) -> bool:
    info = _lstat(path)
    return info is not None and info.st_nlink == 1


def _published(path: Path, staging: Path, inodes: set, private: bool = False) -> bool:
    """A published file whose extra links all are temporaries of ``staging``;
    its inode joins ``inodes``."""

    if not owned_regular(path, private) or not links_are_ours(path, staging):
        return False
    inodes.add(_identity(path.lstat()))
    return True


def _leftover(path: Path, inodes: set) -> bool:
    """A temporary file whose every link is accounted for: it is alone, or
    linked to a validated published file, or all its links are temporaries
    of its own folder (the published file is gone)."""

    if not is_temporary(path.name) or not owned_regular(path):
        return False
    info = path.lstat()
    if info.st_nlink == 1 or _identity(info) in inodes:
        return True
    try:
        siblings = list(path.parent.iterdir())
    except OSError:
        return False
    same = 0
    for entry in siblings:
        other = _lstat(entry)
        if (
            is_temporary(entry.name)
            and other is not None
            and not platform.is_link(entry)
            and _identity(other) == _identity(info)
        ):
            same += 1
    return same == info.st_nlink


def _tree_files(path: Path, files: list[Path]) -> bool:
    """Collect the files of a tree of owned regular files and directories."""

    if owned_directory(path):
        return all(_tree_files(child, files) for child in path.iterdir())
    files.append(path)
    return owned_regular(path)


def _owned_tree(path: Path) -> bool:
    """An owned tree in which every link of every file is inside the tree."""

    files: list[Path] = []
    if not _tree_files(path, files):
        return False
    inside: dict[tuple[int, int], int] = {}
    for file in files:
        identity = _identity(file.lstat())
        inside[identity] = inside.get(identity, 0) + 1
    return all(
        inside[_identity(file.lstat())] == file.lstat().st_nlink for file in files
    )


def _archive_directory(path: Path, archive_files: set[str] | None) -> bool:
    return owned_directory(path) and all(
        archive_files is not None
        and artifact.name in archive_files
        and owned_regular(artifact)
        and _single_link(artifact)
        for artifact in _entries(path)
    )


def _archives(directory: Path, run_ids: set[str], archive_files: set[str] | None):
    for entry in _entries(directory):
        leftover = archive_leftover(entry.name)
        run_id = entry.name if leftover is None else leftover[1]
        if run_id not in run_ids or not _archive_directory(entry, archive_files):
            yield entry


def _runs(directory: Path, run_ids: set[str], transactions: Path, inodes: set):
    for entry in _entries(directory):
        if not (
            entry.suffix == ".parquet"
            and entry.stem in run_ids
            and _published(entry, transactions, inodes)
        ):
            yield entry


def _logs(directory: Path, run_ids: set[str]):
    inodes: set = set()
    leftovers = []
    for entry in _entries(directory):
        if is_temporary(entry.name):
            leftovers.append(entry)
        elif not (
            entry.suffix == ".log"
            and entry.stem in run_ids
            and _published(entry, directory, inodes, private=True)
        ):
            yield entry
    yield from (entry for entry in leftovers if not _leftover(entry, inodes))


def _locks(directory: Path, run_ids: set[str]):
    if not owned_directory(directory):
        yield directory
        return
    for entry in sorted(directory.iterdir(), key=lambda item: item.name):
        if entry.name in _LOCKS:
            if not (owned_regular(entry, private=True) and _single_link(entry)):
                yield entry
        elif entry.name == "runs" and owned_directory(entry):
            for lease in sorted(entry.iterdir(), key=lambda item: item.name):
                if not (
                    lease.suffix == ".lock"
                    and lease.stem in run_ids
                    and owned_regular(lease, private=True)
                    and _single_link(lease)
                ):
                    yield lease
        else:
            yield entry


def _technical(directory: Path, run_ids: set[str], inodes: set):
    for entry in sorted(directory.iterdir(), key=lambda item: item.name):
        if entry.name == "locks":
            yield from _locks(entry, run_ids)
        elif entry.name == TRANSACTIONS_DIRECTORY:
            if not owned_directory(entry):
                yield entry
                continue
            for item in sorted(entry.iterdir(), key=lambda item: item.name):
                if not _leftover(item, inodes):
                    yield item
        elif entry.name == "slurm":
            if not owned_directory(entry):
                yield entry
        else:
            yield entry


def _analysis(directory: Path, inodes: set):
    for entry in _entries(directory):
        if entry.name == STAGING_DIRECTORY and owned_directory(entry):
            for item in _entries(entry):
                if is_temporary(item.name):
                    if not _leftover(item, inodes):
                        yield item
                elif not (_STAGING_ENTRY.fullmatch(item.name) and _owned_tree(item)):
                    yield item
        elif entry.name == GENERATIONS_DIRECTORY and owned_directory(entry):
            for generation in _entries(entry):
                outputs = _entries(generation) if owned_directory(generation) else []
                if (
                    not _GENERATION.fullmatch(generation.name)
                    or not outputs
                    or not all(
                        output.name in OUTPUT_FILENAMES
                        and owned_regular(output)
                        and _single_link(output)
                        for output in outputs
                    )
                ):
                    yield generation
        else:
            yield entry


def foreign_entry(
    campaign_root: Path, run_ids: set[str], archive_files: set[str] | None
) -> str | None:
    """The first relative path (alphabetical) that no writer of the campaign
    could have created, or None.

    ``figures/``, ``analyses-cache/`` and ``.eqasim-sa/slurm/`` are not read:
    their own writers control them. ``archive_files`` are the output names an
    archive may hold; None accepts no archived file.
    """

    root = campaign_root
    transactions = root / TECHNICAL_DIRECTORY / TRANSACTIONS_DIRECTORY
    staging = root / ANALYSIS_DIRECTORY / STAGING_DIRECTORY
    transaction_inodes: set = set()
    analysis_inodes: set = set()
    found: list[Path] = []
    # The folders holding leftovers come last: the published files they link to
    # are known by then.
    last = {TECHNICAL_DIRECTORY, ANALYSIS_DIRECTORY}
    for entry in sorted(_entries(root), key=lambda item: (item.name in last, item.name)):
        name = entry.name
        valid = True
        if name == PLAN_FILE:
            valid = _published(entry, transactions, transaction_inodes)
        elif name == GENERATION_MANIFEST:
            valid = _published(entry, staging, analysis_inodes)
        elif name in _OPAQUE:
            valid = owned_directory(entry)
        elif not owned_directory(entry):
            valid = False
        elif name == "runs":
            found += _runs(entry, run_ids, transactions, transaction_inodes)
        elif name == "archives":
            found += _archives(entry, run_ids, archive_files)
        elif name == "logs":
            found += _logs(entry, run_ids)
        elif name == TECHNICAL_DIRECTORY:
            found += _technical(entry, run_ids, transaction_inodes)
        elif name == ANALYSIS_DIRECTORY:
            found += _analysis(entry, analysis_inodes)
        else:
            valid = False
        if not valid:
            found.append(entry)
    if not found:
        return None
    return min(path.relative_to(root).as_posix() for path in found)
