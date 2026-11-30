"""Portable file-name rules enforced on every operating system."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from pathlib import Path

from eqasim_sa.utils import platform

_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{index}" for index in range(1, 10)}
    | {f"lpt{index}" for index in range(1, 10)}
)


def validate_portable_name(name: str, what: str) -> str:
    """Return ``name`` or raise if it is not a portable file name."""
    reason = None
    if not isinstance(name, str):
        reason = "must be a string"
    elif name.split(".", 1)[0].lower() in _RESERVED:
        reason = "reserved on Windows"
    elif name.endswith("."):
        reason = "ends with a dot"
    elif name.endswith(" "):
        reason = "ends with a space"
    if reason is not None:
        raise ValueError(f"{what} {name!r} is not a portable file name: {reason}")
    return name


def reject_case_collisions(names: Iterable[str], what: str) -> None:
    """Raise if two names differ only by case."""
    seen: dict[str, str] = {}
    for name in names:
        key = name.casefold()
        other = seen.setdefault(key, name)
        if other != name:
            raise ValueError(
                f"{what} names {other!r} and {name!r} differ only by case"
            )


# Files the macOS Finder and the Windows Explorer write into a folder the user
# merely opens: .DS_Store, AppleDouble ._<name> files (on volumes that are not
# APFS or HFS+), Thumbs.db and desktop.ini (case-insensitive, like Windows).
_WINDOWS_METADATA = frozenset({"thumbs.db", "desktop.ini"})


def is_os_metadata(name: str) -> bool:
    """Whether ``name`` is a file manager's metadata file name."""

    return (
        name == ".DS_Store"
        or name.startswith("._")
        or name.lower() in _WINDOWS_METADATA
    )


def is_os_metadata_file(path: Path) -> bool:
    """Whether ``path`` is a file manager's metadata file that a folder
    inventory may ignore: an OS metadata name on a regular, non-symlink file.

    Such a file is left as it is, never read, hashed nor copied. A symbolic
    link, a junction or a folder with such a name is not ignored. A file that
    disappeared since it was listed is ignored too: Finder deletes them.
    """

    if not is_os_metadata(path.name):
        return False
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not platform.is_link(path)
