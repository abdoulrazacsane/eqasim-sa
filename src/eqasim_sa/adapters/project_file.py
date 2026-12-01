"""Load the project file ``eqasim-sa.yml`` and name the study's configurations.

The project file sits in the eqasim folder (the model root), as synpp's
``config.yml`` does, and ties that folder to one study: the folder holding
``configs/``, ``campaigns/``, ``manifest.json`` and the README. Every command
reads it from the current directory unless ``--config FILE`` names another.
When it does not exist, ``init`` creates it from a commented template
(:func:`create_project_file`) and stops.
"""

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

import yaml

from eqasim_sa.adapters.eqasim.config import CAMPAIGN, load_yaml_source, yaml_error_reason
from eqasim_sa.adapters.meta_config_defaults import DEFAULT_INVOCATION
from eqasim_sa.templates import project_file_template
from eqasim_sa.utils import platform
from eqasim_sa.utils.filesystem import publish_bytes
from eqasim_sa.utils.names import validate_portable_name

PROJECT_FILE = "eqasim-sa.yml"
CONFIGS_DIRECTORY = "configs"
CONFIG_SUFFIX = ".yml"
REQUIRED_KEYS = ("study", "data_path")
OPTIONAL_KEYS = ("model_config", "scratch", "invocation")
DEFAULT_MODEL_CONFIG = "config.yml"
EXAMPLE = "study: ../my-study\ndata_path: ../eqasim-data\n"


@dataclass(frozen=True)
class ProjectFile:
    """The validated content of one project file, with absolute paths.

    ``model_config`` keeps the path as written: a relative one is read from
    the model root, and the starters record it that way. ``given`` is the
    project file as the user named it, for messages. ``written_absolute``
    holds the keys among ``data_path`` and ``scratch`` written as absolute
    paths: the starters record those absolute, the others relative.
    """

    path: Path
    given: Path
    model_root: Path
    study: Path
    name: str
    data_path: Path
    model_config: Path
    scratch: Path | None
    invocation: tuple[str, ...]
    written_absolute: frozenset[str] = frozenset()

    @property
    def configs(self) -> Path:
        return self.study / CONFIGS_DIRECTORY

    def meta_config(self, name: str) -> Path:
        """Path of the configuration ``name`` of ``<study>/configs/``."""

        return resolve_meta_config(self.configs, name)


def quoted(value: object) -> str:
    """``value`` between single quotes, as typed, for a message.

    A Python repr would double every backslash (``'a\\\\b'`` for ``a\\b``),
    and the JSON output would double them again. Only a name holding a
    control character, which a message cannot show, keeps its repr.
    """

    if isinstance(value, str) and value.isprintable():
        return f"'{value}'"
    return repr(value)


def validate_project_name(name: object) -> str:
    """Return ``name`` or raise if it cannot prefix campaign names."""

    if not isinstance(name, str) or len(name) > 64 or not CAMPAIGN.fullmatch(name):
        raise ValueError(
            f"project name {quoted(name)} (the name of the study folder) must be one "
            "safe path segment of 1 to 64 characters: letters, digits, '.', '_' "
            "and '-', starting with a letter or a digit"
        )
    return validate_portable_name(name, "project name")


def shell_argument(text: str) -> str:
    """``text`` as one argument that POSIX shells, PowerShell and cmd read alike.

    Letters, digits, ``.``, ``_``, ``-`` and ``/`` (plus ``\\`` and ``:`` on
    Windows, where paths hold them) stay bare; anything else is put between
    double quotes, inside which none of these shells splits words or reads
    ``'``, ``&``, ``;``, ``(``, ``|``, ``<``, ``~`` or a space. Double quotes
    do not protect ``"``, ``$``, a backquote, ``!`` or ``%`` in all three
    shells, and no other quoting does: a path holding one of those is quoted
    the same way, and may need editing before it is pasted.
    """

    safe = r"[\w./\\:-]+" if platform.IS_WINDOWS else r"[\w./-]+"
    if re.fullmatch(safe, text):
        return text
    return f'"{text}"'


def init_command(given: Path) -> str:
    """The ``init`` command line that reads the project file ``given``.

    The path is quoted as :func:`shell_argument` does.
    """

    given = Path(given)
    if given == Path(PROJECT_FILE):
        return "uv run eqasim-sa init"
    return f"uv run eqasim-sa --config {shell_argument(str(given))} init"


def missing_file_message(given: Path) -> str:
    """Why the project file ``given`` cannot be read, and where to run from."""

    where = (
        "in the current directory"
        if given == Path(PROJECT_FILE)
        else "at the path given with --config"
    )
    return (
        f"project file not found: {given} {where}. Run eqasim-sa from your "
        f"eqasim folder, the folder that contains {PROJECT_FILE}, or pass "
        f"--config FILE before the command."
    )


def dangling_link_message(given: Path) -> str:
    """Why a project file that is a link to nothing is neither read nor created."""

    return (
        f"project file {given} is a symbolic link whose target does not exist; "
        "init never replaces it: remove the link, or give another file with --config"
    )


def _missing_file_message(given: Path) -> str:
    example = "".join(f"  {line}\n" for line in EXAMPLE.splitlines())
    return (
        f"{missing_file_message(given)} {init_command(given)} creates it from a "
        f"commented template. A minimal {PROJECT_FILE}:\n{example}"
    )


def create_project_file(given: Path = Path(PROJECT_FILE)) -> Path:
    """Create the project file ``given`` from the commented template.

    Nothing is ever replaced: an existing entry at ``given`` (a file, a
    folder, a symbolic link even dangling) is refused, as is one that appears
    while the file is written. The parent folder must exist; reaching it
    through a symbolic link is fine. Return ``given``.
    """

    given = Path(given)
    path = Path(os.path.abspath(given))
    never = "init never replaces it"
    if platform.is_link(path):
        if not path.exists():
            raise FileExistsError(dangling_link_message(given))
        raise FileExistsError(
            f"project file {given} is a symbolic link; {never}: remove the "
            "link, or give another file with --config"
        )
    if os.path.lexists(path):
        if not path.is_file():
            raise FileExistsError(f"project file {given} is not a regular file; {never}")
        raise FileExistsError(f"project file {given} already exists; {never}")
    folder = given.parent
    if not os.path.lexists(path.parent):
        raise FileNotFoundError(
            f"cannot create project file {given}: its folder {folder} does not exist; "
            "create the folder, or give another file with --config"
        )
    if not path.parent.is_dir():
        raise NotADirectoryError(
            f"cannot create project file {given}: {folder} is not a folder"
        )
    destination = path.parent.resolve(strict=True) / path.name
    try:
        publish_bytes(
            project_file_template().encode("utf-8"),
            destination,
            replace=False,
            default_mode=0o644,
        )
    except (OSError, ValueError) as error:
        if isinstance(error, (FileExistsError, ValueError)) and os.path.lexists(
            destination
        ):
            raise FileExistsError(
                f"project file {given} appeared while init was creating it; {never}: "
                f"run {init_command(given)} again to use it"
            ) from error
        if not isinstance(error, OSError):
            raise
        # The raw error names a hidden temporary file, not the project file.
        reason = error.strerror or str(error) or error.__class__.__name__
        raise OSError(f"cannot create project file {given}: {reason}") from error
    return given


def _string(document: dict, key: str, given: Path) -> str | None:
    if key not in document:
        return None
    value = document[key]
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise TypeError(
            f"key '{key}' in project file {given} must be a non-empty string (a path)"
        )
    return value


def _written_absolute(value: str) -> bool:
    """Whether ``value`` names a path from a root or a drive, not from the file.

    On Windows, ``C:\\data`` and ``\\data`` (the root of the current drive)
    are both absolute here: neither is read from the folder of the file.
    """

    return bool(PurePath(value).anchor)


def _invocation(document: dict, given: Path) -> tuple[str, ...]:
    if "invocation" not in document:
        return DEFAULT_INVOCATION
    value = document["invocation"]
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item and "\0" not in item for item in value)
    ):
        raise TypeError(
            f"key 'invocation' in project file {given} must be a non-empty list "
            "of non-empty strings, for example [uv, run, --locked, python, -m, synpp]"
        )
    return tuple(value)


def load_project_file(given: Path = Path(PROJECT_FILE)) -> ProjectFile:
    """Read and validate the project file ``given``.

    Relative paths in the file are read from the folder of the file, which is
    also the model root. Nothing is checked on disk beyond the file itself:
    each command checks what it uses.
    """

    given = Path(given)
    path = Path(os.path.abspath(given))
    if not path.exists():
        if platform.is_link(path):
            raise FileNotFoundError(dangling_link_message(given))
        raise FileNotFoundError(_missing_file_message(given))
    if not path.is_file():
        raise ValueError(f"project file {given} must be a regular file")
    try:
        # utf-8-sig: Windows editors may start the file with a byte order mark.
        document = load_yaml_source(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as error:
        raise ValueError(f"cannot read project file {given}: not UTF-8 text") from error
    except yaml.YAMLError as error:
        raise ValueError(
            f"cannot parse project file {given}: {yaml_error_reason(error)}"
        ) from error
    except (TypeError, ValueError) as error:
        raise ValueError(f"cannot parse project file {given}: {error}") from error
    if not isinstance(document, dict):
        raise TypeError(
            f"project file {given} must be a mapping of keys, for example:\n{EXAMPLE}"
        )
    allowed = REQUIRED_KEYS + OPTIONAL_KEYS
    for key in document:
        if key not in allowed:
            raise ValueError(
                f"unknown key '{key}' in project file {given}; "
                f"allowed keys: {', '.join(allowed)}"
            )
    for key in REQUIRED_KEYS:
        if key not in document:
            raise ValueError(f"missing required key '{key}' in project file {given}")
    root = path.parent
    written = {
        key: value
        for key in ("study", "data_path", "scratch")
        if (value := _string(document, key, given)) is not None
    }
    paths = {key: Path(os.path.abspath(root / value)) for key, value in written.items()}
    try:
        # The name as written, not after abspath: on Windows abspath drops a
        # trailing dot or space ("study." becomes "study"), which would accept
        # a name refused elsewhere and create a folder of another name.
        name = validate_project_name((root / written["study"]).name)
    except ValueError as error:
        raise ValueError(f"key 'study' in project file {given}: {error}") from None
    return ProjectFile(
        path=path,
        given=given,
        model_root=root,
        study=paths["study"],
        name=name,
        data_path=paths["data_path"],
        model_config=Path(_string(document, "model_config", given) or DEFAULT_MODEL_CONFIG),
        scratch=paths.get("scratch"),
        invocation=_invocation(document, given),
        written_absolute=frozenset(
            key
            for key in ("data_path", "scratch")
            if key in written and _written_absolute(written[key])
        ),
    )


def is_meta_config_name(name: str) -> bool:
    """Whether a file named ``name`` in ``configs/`` is a configuration.

    Exactly the names a positional ``NAME`` can designate: ending with
    ``.yml``, not hidden.
    """

    return (
        name.endswith(CONFIG_SUFFIX)
        and not name.startswith(".")
        and len(name) > len(CONFIG_SUFFIX)
    )


def available_meta_configs(configs: Path) -> tuple[str, ...]:
    """Names, without ``.yml``, of the configurations in ``configs``."""

    return tuple(
        sorted(
            entry.name[: -len(CONFIG_SUFFIX)]
            for entry in configs.iterdir()
            if is_meta_config_name(entry.name) and entry.is_file()
        )
    )


def resolve_meta_config(configs: Path, name: str) -> Path:
    """Path of the configuration ``name`` (with or without ``.yml``) in ``configs``.

    ``name`` is a file name, never a path: absolute paths, folders and ``..``
    are refused, and only a configuration listed in ``configs`` is accepted
    (with its exact case, on every file system). Accents match whatever
    Unicode normalization the name was typed or saved in (macOS often stores
    them decomposed); the returned path is the name as stored on disk.
    """

    hint = "for example 01-grid or 01-grid.yml"
    if not isinstance(name, str) or not name or "\0" in name:
        raise ValueError(f"configuration name must be a non-empty name, {hint}")
    if (
        PurePosixPath(name).is_absolute()
        or PureWindowsPath(name).is_absolute()
        or PureWindowsPath(name).drive
    ):
        raise ValueError(
            f"configuration {quoted(name)} must be the name of a file of the study's "
            f"configs folder, not an absolute path ({hint})"
        )
    if "/" in name or "\\" in name:
        raise ValueError(
            f"configuration {quoted(name)} must be the name of a file of the study's "
            f"configs folder, without a folder ({hint})"
        )
    stem = name[: -len(CONFIG_SUFFIX)] if name.endswith(CONFIG_SUFFIX) else name
    if stem in {"", ".", ".."}:
        raise ValueError(f"configuration {quoted(name)} is not a configuration name ({hint})")
    if not configs.is_dir():
        raise FileNotFoundError(
            f"the study has no configs folder ({configs}); run eqasim-sa init "
            "from the eqasim folder first"
        )
    available = available_meta_configs(configs)
    wanted = unicodedata.normalize("NFC", stem)
    matches = [
        candidate
        for candidate in available
        if unicodedata.normalize("NFC", candidate) == wanted
    ]
    listed = ", ".join(available) if available else "none"
    if not matches:
        raise FileNotFoundError(
            f"unknown configuration {quoted(name)}: no {stem}{CONFIG_SUFFIX} in {configs}; "
            f"available configurations: {listed}"
        )
    if len(matches) > 1:
        raise FileNotFoundError(
            f"ambiguous configuration {quoted(name)}: {len(matches)} files of {configs} "
            "have this name, written with different Unicode forms of the same "
            "accents; keep only one of them"
        )
    return configs / f"{matches[0]}{CONFIG_SUFFIX}"
