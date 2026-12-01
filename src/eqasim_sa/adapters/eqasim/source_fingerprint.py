"""Content fingerprint of the eqasim source tree, independent of Git."""

from __future__ import annotations

import hashlib
import json
import os
import time
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from eqasim_sa.utils import platform
from eqasim_sa.utils.names import is_os_metadata
from eqasim_sa.utils.text_identity import lf_sha256

MODEL_SOURCE_DOMAIN = b"eqasim-sa:model-source:v1\0"

_CODE_SUFFIXES = frozenset({".py", ".java"})
_BUILD_FILES = frozenset({"pom.xml", "pyproject.toml", "uv.lock"})
_ENVIRONMENT_MARKERS = ("pyvenv.cfg", "conda-meta")


class SourceFileNameError(ValueError):
    """A code file name under the eqasim folder cannot be encoded as UTF-8."""


def _check(deadline: float | None) -> None:
    if deadline is not None and deadline - time.monotonic() <= 0:
        raise TimeoutError("model source fingerprint time budget exhausted")


def _is_code(name: str) -> bool:
    # An AppleDouble ``._<name>.py`` that macOS writes next to a file on a
    # volume that is neither APFS nor HFS+ is metadata, not code: it can be
    # neither imported nor a synpp stage.
    if is_os_metadata(name):
        return False
    return name in _BUILD_FILES or Path(name).suffix in _CODE_SUFFIXES


def _skip_directory(
    directory: Path, excluded: frozenset[Path], deadline: float | None
) -> bool:
    _check(deadline)
    name = directory.name
    if name.startswith(".") or name == "__pycache__":
        return True
    if platform.is_link(directory):
        return True
    if any((directory / marker).exists() for marker in _ENVIRONMENT_MARKERS):
        return True
    return directory.resolve() in excluded


def _raise(error: OSError) -> None:
    raise error


def model_source_sha256(
    root: Path,
    excluded: Iterable[Path] = (),
    deadline: float | None = None,
) -> str:
    """Digest the code files under ``root`` (sorted POSIX paths, LF-normalized)."""

    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"model root is not a directory: {root}")
    skipped = frozenset(Path(path).resolve() for path in excluded)
    entries: list[tuple[str, str]] = []
    for current, directories, files in os.walk(root, followlinks=False, onerror=_raise):
        current_path = Path(current)
        directories[:] = [
            name
            for name in directories
            if not _skip_directory(current_path / name, skipped, deadline)
        ]
        for name in files:
            _check(deadline)
            path = current_path / name
            if not _is_code(name) or platform.is_link(path):
                continue
            relative = unicodedata.normalize("NFC", path.relative_to(root).as_posix())
            try:
                relative.encode("utf-8")
            except UnicodeEncodeError:
                raise SourceFileNameError(
                    "eqasim source contains a file name that is not valid UTF-8: "
                    f"{relative!r}"
                ) from None
            entries.append((relative, lf_sha256(path)))
    if not entries:
        raise ValueError(f"no eqasim source files found under {root}")
    entries.sort()
    payload = json.dumps(entries, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(MODEL_SOURCE_DOMAIN + payload.encode("utf-8")).hexdigest()


def eqasim_source_exclusions(root: Path, document: object) -> tuple[Path, ...]:
    """Directories an eqasim config writes into that lie under ``root``.

    eqasim-sa runs eqasim with ``root`` as its working directory, so a relative
    ``working_directory`` or ``config.output_path`` is resolved against
    ``root``, exactly as synpp and eqasim resolve it. Paths outside ``root``
    (or equal to it) are not returned: they never hold fingerprinted code, or
    excluding them would exclude the whole tree.
    """

    resolved_root = Path(root).resolve()
    values: list[object] = []
    if isinstance(document, dict):
        values.append(document.get("working_directory"))
        config = document.get("config")
        if isinstance(config, dict):
            values.append(config.get("output_path"))
    excluded = []
    for value in values:
        if not isinstance(value, str) or not value:
            continue
        path = Path(value)
        candidate = (path if path.is_absolute() else resolved_root / path).resolve()
        if candidate != resolved_root and candidate.is_relative_to(resolved_root):
            excluded.append(candidate)
    return tuple(sorted(set(excluded)))
