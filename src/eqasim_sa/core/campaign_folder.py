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

from eqasim_sa.core.analyses import ANALYSES_CACHE_DIRECTORY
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
_OPAQUE = frozenset({"figures", ANALYSES_CACHE_DIRECTORY})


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


def _links_in(folder: Path, info: os.stat_result, accepted, skip: Path | None) -> int:
    """How many entries of ``folder`` (not ``skip``, no symbolic link) are
    another name of the file ``info`` and have an accepted name."""

    try:
        entries = list(folder.iterdir())
    except OSError:
        return -1
    count = 0
    for entry in entries:
        if entry == skip or not accepted(entry.name) or platform.is_link(entry):
            continue
        other = _lstat(entry)
        if other is not None and _identity(other) == _identity(info):
            count += 1
    return count


def links_are_ours(path: Path, staging: Path) -> bool:
    """Whether ``path`` has one link, or each extra link is an
    ``is_temporary`` entry of ``staging`` at the same inode. A temporary
    ``path`` inside ``staging`` is not an extra link of itself."""

    info = _lstat(path)
    if info is None:
        return False
    if info.st_nlink == 1:
        return True
    return info.st_nlink - 1 == _links_in(staging, info, is_temporary, path)


def temporary_links_are_ours(path: Path, published: set[str]) -> bool:
    """Whether every link of the temporary ``path`` is in its own folder: itself,
    other temporaries, and the files named in ``published`` (the file it was
    published as)."""

    info = _lstat(path)
    if info is None:
        return False
    return info.st_nlink == _links_in(
        path.parent, info, lambda name: is_temporary(name) or name in published, None
    )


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
    return temporary_links_are_ours(path, set())


def _tree_files(
    path: Path, files: list[tuple[Path, os.stat_result]]
) -> Path | None:
    """Collect the files of a tree of owned regular files and directories;
    the first entry that is neither, or None. An entry that vanishes during
    the walk is gone."""

    if owned_directory(path):
        try:
            children = sorted(path.iterdir(), key=lambda item: item.name)
        except OSError:
            return None
        for child in children:
            bad = _tree_files(child, files)
            if bad is not None:
                return bad
        return None
    info = _lstat(path)
    if info is None:
        return None
    files.append((path, info))
    return None if owned_regular(path) else path


def tree_intruder(path: Path) -> Path | None:
    """The first entry of an owned tree that is foreign, or None: a file or
    folder that is not owned, or a file with a link outside the tree."""

    files: list[tuple[Path, os.stat_result]] = []
    bad = _tree_files(path, files)
    if bad is not None:
        return bad
    inside: dict[tuple[int, int], int] = {}
    for _, info in files:
        inside[_identity(info)] = inside.get(_identity(info), 0) + 1
    for file, info in files:
        if inside[_identity(info)] != info.st_nlink:
            return file
    return None


def _owned_tree(path: Path) -> bool:
    """An owned tree in which every link of every file is inside the tree."""

    return tree_intruder(path) is None


def _archive_directory(path: Path, archive_files: set[str] | None) -> bool:
    # Thumbs.db or desktop.ini can name a declared output: that one is checked.
    return owned_directory(path) and all(
        archive_files is not None
        and artifact.name in archive_files
        and owned_regular(artifact)
        and _single_link(artifact)
        for artifact in path.iterdir()
        if artifact.name in (archive_files or ()) or not is_os_metadata_file(artifact)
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
                # The writers create their ``.t`` files 0600; a ``.b`` file is a
                # link to its predecessor and keeps its mode.
                private = not item.name.startswith(".t") or owned_regular(
                    item, private=True
                )
                if not (private and _leftover(item, inodes)):
                    yield item
        elif entry.name == "slurm":
            if not owned_directory(entry):
                yield entry
        else:
            yield entry


def is_staging_entry(path: Path) -> bool:
    """Whether ``path`` has the name, the type and the owner of what ``analyze``
    writes in ``analysis/staging``. Its links are not read: a live analysis may
    be changing them (see ``is_staging_leftover``)."""

    if is_temporary(path.name):
        return owned_regular(path)
    return _STAGING_ENTRY.fullmatch(path.name) is not None and owned_directory(path)


def _staging_leftover(path: Path, inodes: set) -> bool:
    return is_staging_entry(path) and (
        _leftover(path, inodes) if is_temporary(path.name) else _owned_tree(path)
    )


def is_staging_leftover(path: Path) -> bool:
    """Whether an interrupted ``analyze`` can have left ``path``, an entry of a
    campaign's ``analysis/staging``. Call it under ``analysis.lock``."""

    staging = path.parent
    inodes: set = set()
    _published(staging.parent.parent / GENERATION_MANIFEST, staging, inodes)
    return _staging_leftover(path, inodes)


def _analysis(directory: Path, inodes: set):
    for entry in _entries(directory):
        if entry.name == STAGING_DIRECTORY and owned_directory(entry):
            for item in _entries(entry):
                if not _staging_leftover(item, inodes):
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
