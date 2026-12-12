"""Safe, resumable project scaffolding for the init command."""

import hashlib
import os
import re
import stat
import tempfile
import time
from pathlib import Path

import yaml


from eqasim_sa.adapters.data_manifest import generate_data_manifest, load_data_manifest
from eqasim_sa.adapters.eqasim.artifacts import DEFAULT_OUTPUT_PREFIX
from eqasim_sa.adapters.eqasim.config import (
    load_yaml_document,
    load_yaml_source,
    validate_eqasim_document,
    yaml_error_reason,
)
from eqasim_sa.adapters.meta_config_defaults import resolve_meta_config_document
from eqasim_sa.adapters.eqasim.workspace import WorkerWorkspace
from eqasim_sa.adapters.project_file import (
    PROJECT_FILE,
    ProjectFile,
    is_meta_config_name,
    quoted,
    validate_project_name,
)
from eqasim_sa.adapters.templates import render_project
from eqasim_sa.core.analyses import (
    ANALYSES_CACHE_DIRECTORY,
    ANALYSES_LOG_DIRECTORY,
    CACHE_ENTRY,
    CACHE_TEMPORARY,
    LOG_ENTRY,
    LOG_TEMPORARY,
)
from eqasim_sa.core.analysis_outputs import OUTPUT_FILENAMES
from eqasim_sa.core.analysis_publication import ANALYSIS_STATE_DIRECTORY
from eqasim_sa.core.ledger import archive_file_name
from eqasim_sa.utils import platform
from eqasim_sa.utils.arrow import read_parquet
from eqasim_sa.utils.filesystem import (
    owned_by_current_user,
    publish_bytes,
    reject_links_below,
    resolve_root,
)
from eqasim_sa.utils.names import is_os_metadata_file


def _directory(path: Path, name: str) -> Path:
    resolved = resolve_root(path, name)
    if not resolved.is_dir():
        raise ValueError(f"{name} must be an existing directory")
    return resolved


def _directory_or_create(path: Path, name: str) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return _directory(path, name)


def _resolved_location(path: Path, name: str) -> Path:
    """Resolve the existing prefix of a user-supplied root once.

    Links among existing components (system ancestors, or the root itself) are
    accepted; components that do not exist yet are appended lexically.
    """
    lexical = Path(os.path.abspath(path))
    missing: list[str] = []
    existing = lexical
    while not os.path.lexists(existing) and existing.parent != existing:
        missing.append(existing.name)
        existing = existing.parent
    return resolve_root(existing, name).joinpath(*reversed(missing))


GITATTRIBUTES = ".gitattributes"
# Defense in depth: keep the study's sealed text inputs LF in every checkout.
GITATTRIBUTES_CONTENT = (
    b"*.yml text eol=lf\n"
    b"*.yaml text eol=lf\n"
    b"*.json text eol=lf\n"
    b"*.lock text eol=lf\n"
)
# Layout written by `eqasim-sa plot` (core/figures/plot.py): one directory per
# analysis generation id, plus hidden staging/retired leftovers of the swap.
FIGURES_DIRECTORY = "figures"
FIGURES_INDEX = "figures.json"
FIGURES_GENERATION = re.compile(r"[0-9a-f]{64}")
FIGURES_LEFTOVER = re.compile(r"\.(?:staging|retired)-[0-9a-f]{32}")
INIT_CONFIGS = {
    "calibration": "configs/00-calibration.yml",
    "grid": "configs/01-grid.yml",
    "discrete_oat": "configs/02-discrete-oat.yml",
    "sobol": "configs/03-sobol.yml",
}
INIT_DERIVED = {
    "grid": {
        "indicators.parquet",
        "replication-dispersion.parquet",
        "output-summary.parquet",
        "governed-report.json",
        "analysis-generation.json",
    },
    "discrete_oat": {
        "indicators.parquet", "replication-dispersion.parquet",
        "discrete-oat-effects.parquet", "output-summary.parquet",
        "governed-report.json", "analysis-generation.json",
    },
    "sobol": {
        "indicators.parquet", "sobol-indices.parquet", "output-summary.parquet",
        "governed-report.json", "analysis-generation.json",
    },
}


def _entries(path: Path) -> tuple[Path, ...]:
    """The entries of a folder, without the metadata files that Finder and
    Explorer write into a folder the user opens (see ``is_os_metadata_file``)."""

    return tuple(entry for entry in path.iterdir() if not is_os_metadata_file(entry))


def _regular(path: Path, description: str, private: bool = False) -> None:
    try:
        info = path.lstat()
    except OSError as error:
        raise FileExistsError(f"foreign content in init project: {description}") from error
    if (
        not stat.S_ISREG(info.st_mode)
        or not owned_by_current_user(info)
        or info.st_nlink != 1
        or private
        and not platform.IS_WINDOWS
        and stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise FileExistsError(f"foreign content in init project: {description}")


def _validate_project_manifest(path: Path) -> None:
    try:
        load_data_manifest(path)
    except ValueError as error:
        raise ValueError("invalid project manifest") from error


def _backup(path: Path, destination: Path, description: str) -> None:
    try:
        info, target = path.lstat(), destination.lstat()
    except OSError as error:
        raise FileExistsError(f"foreign content in init project: {description}") from error
    if (
        not stat.S_ISREG(info.st_mode)
        or not stat.S_ISREG(target.st_mode)
        or not owned_by_current_user(info)
        or not owned_by_current_user(target)
        or info.st_nlink != 2
        or (info.st_dev, info.st_ino) != (target.st_dev, target.st_ino)
    ):
        raise FileExistsError(f"foreign content in init project: {description}")


ANALYSES_DIRECTORY = "analyses"


def _starter_campaigns(
    directory: Path, rendered: dict[str, bytes]
) -> dict[str, str]:
    """Campaign folder name, under ``campaigns/``, of each rendered starter.

    Derived from each starter's ``campaign`` and (default) ``campaign_root``,
    read from ``configs/``, so it always matches what ``plan`` creates.
    """

    campaigns = {}
    configs = directory / "configs"
    for method, relative in INIT_CONFIGS.items():
        document = resolve_meta_config_document(
            load_yaml_source(rendered[Path(relative).name].decode("utf-8"))
        )
        root = Path(os.path.normpath(configs / document["campaign_root"]))
        if root.parent != directory / "campaigns":
            raise ValueError(f"starter {relative} has no campaign folder under campaigns/")
        campaigns[method] = root.name
    return campaigns


def _user_analyses(path: Path, relative: str = f"configs/{ANALYSES_DIRECTORY}") -> None:
    """Accept user analysis scripts as they are: files and folders, no links."""

    def foreign(description: str) -> FileExistsError:
        return FileExistsError(f"foreign content in init project: {description}")

    if platform.is_link(path) or not path.is_dir():
        raise foreign(relative)
    for child in path.iterdir():
        child_relative = f"{relative}/{child.name}"
        if platform.is_link(child):
            raise foreign(child_relative)
        if child.is_dir():
            _user_analyses(child, child_relative)
        elif not child.is_file():
            raise foreign(child_relative)


def _control_names(directory: Path, campaigns: dict[str, str]) -> set[str]:
    names = set()
    for name in campaigns.values():
        root = directory / "campaigns" / name
        digest = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        names.update(
            {f".eqasim-sa-plan-{digest}.lock", f".eqasim-sa-campaign-{digest}.lock"}
        )
    return names


def _preflight_project(directory: Path, scratch_relative: Path | None) -> bool:
    """Check the top-level layout; campaign folders are checked once rendered."""
    if not directory.exists():
        return True
    if platform.is_link(directory) or not directory.is_dir():
        raise ValueError("study must not be a file or symlink")
    entries = _entries(directory)
    if not entries:
        return True
    expected = {"manifest.json", "README.md", "configs", "campaigns", GITATTRIBUTES}
    scratch_top = scratch_relative.parts[0] if scratch_relative else None
    if scratch_top:
        expected.add(scratch_top)
    for entry in entries:
        if platform.is_link(entry) or entry.name not in expected:
            if entry.name in {"nantes.yml", "nantes-calibration.yml"}:
                raise FileExistsError("old starter detected; choose a new project directory")
            raise FileExistsError(f"foreign content in init project: {entry.name}")
    if os.path.lexists(directory / "README.md"):
        # A missing README is recreated.
        _regular(directory / "README.md", "README.md")
    _regular(directory / "manifest.json", "manifest.json")
    attributes = directory / GITATTRIBUTES
    if os.path.lexists(attributes) and (
        platform.is_link(attributes) or not attributes.is_file()
    ):
        raise FileExistsError(f"foreign content in init project: {GITATTRIBUTES}")
    for name in {"configs", "campaigns"}:
        path = directory / name
        if platform.is_link(path) or not path.is_dir():
            raise FileExistsError(f"foreign content in init project: {name}")
    for entry in _entries(directory / "configs"):
        relative = f"configs/{entry.name}"
        if entry.name == ANALYSES_DIRECTORY:
            _user_analyses(entry)
            continue
        # The starters and the user's own configurations: the files a NAME
        # designates. Init compares only the starters, recreates only a
        # missing one, and leaves the user's configurations untouched.
        if not is_meta_config_name(entry.name):
            raise FileExistsError(
                f"foreign content in init project: {relative} (configs/ holds "
                f"the .yml configurations and the {ANALYSES_DIRECTORY} folder)"
            )
        _regular(entry, relative)
    if scratch_relative and (directory / scratch_relative.parts[0]).exists():
        current = directory
        for index, part in enumerate(scratch_relative.parts):
            parent = current
            current /= part
            if not current.exists():
                if parent != directory and _entries(parent):
                    raise FileExistsError("foreign content in init scratch")
                break
            if platform.is_link(current) or not current.is_dir():
                raise FileExistsError("foreign content in init scratch")
            if index + 1 < len(scratch_relative.parts):
                names = {entry.name for entry in _entries(current)}
                next_name = scratch_relative.parts[index + 1]
                if names not in (set(), {next_name}):
                    raise FileExistsError("foreign content in init scratch")
    return False


# Values that init writes into each starter; a rerun compares only these.
INIT_FILLED_KEYS = (
    ("model", "root"),
    ("model", "config"),
    ("model", "data_manifest"),
    ("execution", "scratch"),
    ("execution", "invocation"),
    ("execution", "machine_options", "data_path"),
    ("campaign",),
    ("campaign_root",),
)
_MISSING = object()


def _init_value(document: dict, key: tuple[str, ...]) -> object:
    value: object = document
    for part in key:
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _compare_starter(relative: str, actual: bytes, rendered: bytes) -> None:
    """Refuse a starter whose init-filled values differ from what init renders.

    Everything else in the file is the user's: it is kept as written.
    """

    try:
        document = resolve_meta_config_document(load_yaml_source(actual.decode("utf-8")))
    except (UnicodeDecodeError, TypeError, ValueError, yaml.YAMLError) as error:
        reason = (
            yaml_error_reason(error)
            if isinstance(error, yaml.YAMLError)
            else error.__class__.__name__
        )
        raise FileExistsError(f"init cannot parse {relative}: {reason}") from error
    if not isinstance(document, dict):
        raise FileExistsError(f"init cannot parse {relative}: not a mapping")
    expected = resolve_meta_config_document(load_yaml_source(rendered.decode("utf-8")))
    for key in INIT_FILLED_KEYS:
        if _init_value(document, key) != _init_value(expected, key):
            raise FileExistsError(
                f"init inputs changed: {'.'.join(key)} in {relative}"
            )


def _generated_files(
    directory: Path, rendered: dict[str, bytes]
) -> tuple[list[str], list[str], dict[str, bytes]]:
    """Missing generated files to recreate, edited ones to keep, and the
    effective content of every file (kept as on disk, otherwise rendered)."""

    missing, kept, effective = [], [], dict(rendered)
    for name in sorted(rendered, key=lambda item: (item != "README.md", item)):
        relative = "README.md" if name == "README.md" else f"configs/{name}"
        path = directory / relative
        if not os.path.lexists(path):
            missing.append(relative)
            continue
        actual = path.read_bytes()
        if actual == rendered[name]:
            continue
        if name != "README.md":
            _compare_starter(relative, actual, rendered[name])
        # The README's only input, model_config, is checked in the starters.
        kept.append(relative)
        effective[name] = actual
    return missing, kept, effective


def _preflight_campaigns(directory: Path, campaigns: dict[str, str]) -> None:
    """Accept under campaigns/ folders, never links, and the starters' locks.

    The starters' campaign folders are inspected later (``_durable_preflight``);
    the others belong to the user's own configurations, whose ``plan`` and
    ``run`` check them: init neither reads nor writes inside them.
    """

    controls = _control_names(directory, campaigns)
    for entry in _entries(directory / "campaigns"):
        if platform.is_link(entry):
            raise FileExistsError(f"foreign content in init project: campaigns/{entry.name}")
        if entry.name in controls:
            _regular(entry, f"campaigns/{entry.name}", private=True)
        elif not entry.is_dir():
            raise FileExistsError(f"foreign content in init project: campaigns/{entry.name}")


def _init_campaign_allowed(
    root: Path,
    expected_ids: set[str],
    method: str,
    expected_artifacts: set[str] | None = None,
) -> None:
    derived = INIT_DERIVED["grid" if method == "calibration" else method]
    campaign = root.name
    allowed = {
        "plan.parquet", "runs", "archives", "logs", ".eqasim-sa",
        ANALYSIS_STATE_DIRECTORY, ANALYSES_CACHE_DIRECTORY, FIGURES_DIRECTORY, *derived,
    }
    temporary = re.compile(r"\.([0-9a-f]{32})\.parquet\.([A-Za-z0-9_-]+)\.tmp")
    backup = re.compile(r"\.([0-9a-f]{32})\.parquet\.([A-Za-z0-9_-]+)\.backup")
    for entry in _entries(root):
        if platform.is_link(entry) or entry.name not in allowed:
            raise FileExistsError(f"foreign content in init campaign {campaign}: {entry.name}")
        if entry.name == ANALYSIS_STATE_DIRECTORY:
            _analysis_state_allowed(entry, campaign)
            continue
        if entry.name == ANALYSES_CACHE_DIRECTORY:
            _analyses_cache_allowed(entry, campaign)
            continue
        if entry.name == FIGURES_DIRECTORY:
            _figures_allowed(entry, campaign)
            continue
        if entry.name == ".eqasim-sa":
            _technical_state_allowed(entry, expected_ids, campaign)
            continue
        if entry.name == "plan.parquet" or entry.name in derived:
            _regular(entry, f"campaigns/{campaign}/{entry.name}")
            continue
        if not entry.is_dir():
            raise FileExistsError(f"foreign content in init campaign {campaign}: {entry.name}")
        for child in _entries(entry):
            if entry.name == "runs" and (match := temporary.fullmatch(child.name)):
                if match.group(1) not in expected_ids:
                    raise FileExistsError(
                        f"foreign content in init campaign {campaign}: {entry.name}/{child.name}"
                    )
                _regular(child, f"campaigns/{campaign}/runs/{child.name}", private=True)
                continue
            if entry.name == "runs" and (match := backup.fullmatch(child.name)):
                if match.group(1) not in expected_ids:
                    raise FileExistsError(
                        f"foreign content in init campaign {campaign}: {entry.name}/{child.name}"
                    )
                _backup(
                    child,
                    root / "runs" / f"{match.group(1)}.parquet",
                    f"campaigns/{campaign}/runs/{child.name}",
                )
                continue
            expected_name = (
                f"{child.stem}.parquet"
                if entry.name == "runs"
                else f"{child.stem}.log"
                if entry.name == "logs"
                else child.name
            )
            run_id = child.stem if entry.name != "archives" else child.name
            valid_type = child.is_dir() if entry.name == "archives" else child.is_file()
            if (
                platform.is_link(child)
                or not valid_type
                or run_id not in expected_ids
                or child.name != expected_name
            ):
                raise FileExistsError(
                    f"foreign content in init campaign {campaign}: {entry.name}/{child.name}"
                )
            if entry.name != "archives":
                marker_backups = (
                    tuple(
                        candidate
                        for candidate in entry.iterdir()
                        if (match := backup.fullmatch(candidate.name))
                        and match.group(1) == child.stem
                    )
                    if entry.name == "runs"
                    else ()
                )
                if len(marker_backups) == 1:
                    _backup(
                        marker_backups[0],
                        child,
                        f"campaigns/{campaign}/runs/{marker_backups[0].name}",
                    )
                else:
                    _regular(
                        child,
                        f"campaigns/{campaign}/{entry.name}/{child.name}",
                        private=entry.name == "logs",
                    )
            if entry.name == "archives":
                for artifact in child.iterdir():
                    # Thumbs.db or desktop.ini can name a declared output.
                    if (
                        expected_artifacts is None
                        or artifact.name not in expected_artifacts
                    ) and is_os_metadata_file(artifact):
                        continue
                    if (
                        platform.is_link(artifact)
                        or not artifact.is_file()
                        or expected_artifacts is None
                        or artifact.name not in expected_artifacts
                    ):
                        relative = f"archives/{child.name}/{artifact.name}"
                        raise FileExistsError(
                            f"foreign content in init campaign {campaign}: {relative}"
                        )
                    _regular(
                        artifact,
                        f"campaigns/{campaign}/archives/{child.name}/{artifact.name}",
                    )


def _owned_technical_tree(path: Path, description: str) -> None:
    try:
        info = path.lstat()
    except OSError as error:
        raise FileExistsError(f"foreign content in init project: {description}") from error
    if platform.is_link(path) or not owned_by_current_user(info):
        raise FileExistsError(f"foreign content in init project: {description}")
    if stat.S_ISREG(info.st_mode):
        _regular(path, description)
        return
    if not stat.S_ISDIR(info.st_mode):
        raise FileExistsError(f"foreign content in init project: {description}")
    for child in path.iterdir():
        _owned_technical_tree(child, f"{description}/{child.name}")


def _owned_technical_directory(path: Path, description: str, campaign: str) -> None:
    try:
        info = path.lstat()
    except OSError as error:
        raise FileExistsError(
            f"foreign content in init campaign {campaign}: {description}"
        ) from error
    if (
        platform.is_link(path)
        or not stat.S_ISDIR(info.st_mode)
        or not owned_by_current_user(info)
    ):
        raise FileExistsError(
            f"foreign content in init campaign {campaign}: {description}"
        )


def _technical_state_allowed(
    path: Path, expected_ids: set[str], campaign: str
) -> None:
    _owned_technical_directory(path, ".eqasim-sa", campaign)
    children = {entry.name: entry for entry in path.iterdir()}
    foreign = sorted(set(children) - {"locks", "transactions", "slurm"})
    if foreign:
        raise FileExistsError(
            f"foreign content in init campaign {campaign}: .eqasim-sa/{foreign[0]}"
        )
    locks = children.get("locks")
    if locks is not None:
        _owned_technical_directory(locks, ".eqasim-sa/locks", campaign)
        for entry in locks.iterdir():
            if entry.name == "runs":
                _owned_technical_directory(entry, ".eqasim-sa/locks/runs", campaign)
                for lease in entry.iterdir():
                    if lease.stem not in expected_ids or lease.suffix != ".lock":
                        raise FileExistsError(
                            f"foreign content in init campaign {campaign}: .eqasim-sa/locks/runs/{lease.name}"
                        )
                    _regular(
                        lease,
                        f"campaigns/{campaign}/.eqasim-sa/locks/runs/{lease.name}",
                        private=True,
                    )
            elif entry.name in {"analysis.lock", "slurm.lock"}:
                _regular(
                    entry,
                    f"campaigns/{campaign}/.eqasim-sa/locks/{entry.name}",
                    private=True,
                )
            else:
                raise FileExistsError(
                    f"foreign content in init campaign {campaign}: .eqasim-sa/locks/{entry.name}"
                )
    transactions = children.get("transactions")
    if transactions is not None:
        _owned_technical_directory(transactions, ".eqasim-sa/transactions", campaign)
        transaction = re.compile(
            r"\.(?:plan\.parquet|([0-9a-f]{32})\.parquet)\.([A-Za-z0-9_-]+)\.(?:tmp|backup)"
            r"|\.[tb][0-9a-f]{8}"
        )
        for entry in transactions.iterdir():
            match = transaction.fullmatch(entry.name)
            if (
                match is None
                or match.group(1) is not None
                and match.group(1) not in expected_ids
            ):
                raise FileExistsError(
                    f"foreign content in init campaign {campaign}: .eqasim-sa/transactions/{entry.name}"
                )
            _regular(
                entry,
                f"campaigns/{campaign}/.eqasim-sa/transactions/{entry.name}",
                private=True,
            )
    slurm_state = children.get("slurm")
    if slurm_state is not None:
        _owned_technical_directory(slurm_state, ".eqasim-sa/slurm", campaign)
        _owned_technical_tree(
            slurm_state, f"campaigns/{campaign}/.eqasim-sa/slurm"
        )


def _figures_allowed(path: Path, campaign: str) -> None:
    """Accept only what `eqasim-sa plot` writes: recomputable PNG and indexes."""

    def foreign() -> FileExistsError:
        return FileExistsError(f"foreign content in init campaign {campaign}: {FIGURES_DIRECTORY}")

    if platform.is_link(path) or not path.is_dir():
        raise foreign()
    for child in _entries(path):
        if platform.is_link(child) or not child.is_dir():
            raise foreign()
        if FIGURES_LEFTOVER.fullmatch(child.name):
            continue
        if FIGURES_GENERATION.fullmatch(child.name) is None:
            raise foreign()
        for item in _entries(child):
            if item.name != FIGURES_INDEX and not item.name.endswith(".png"):
                raise foreign()
            try:
                _regular(item, f"campaigns/{campaign}/{FIGURES_DIRECTORY}/{child.name}/{item.name}")
            except FileExistsError as error:
                raise foreign() from error


def _analyses_cache_allowed(path: Path, campaign: str) -> None:
    """Accept only recomputable analysis results, their logs and temporaries."""

    def foreign(relative: str) -> FileExistsError:
        return FileExistsError(f"foreign content in init campaign {campaign}: {relative}")

    def directory(entry: Path, relative: str) -> None:
        info = entry.lstat()
        if (
            platform.is_link(entry)
            or not stat.S_ISDIR(info.st_mode)
            or not owned_by_current_user(info)
        ):
            raise foreign(relative)

    directory(path, ANALYSES_CACHE_DIRECTORY)
    for child in _entries(path):
        relative = f"{ANALYSES_CACHE_DIRECTORY}/{child.name}"
        logs = child.name == ANALYSES_LOG_DIRECTORY
        if not logs and re.fullmatch(r"[A-Za-z0-9_-]+", child.name) is None:
            raise foreign(relative)
        directory(child, relative)
        patterns = (LOG_ENTRY, LOG_TEMPORARY) if logs else (CACHE_ENTRY, CACHE_TEMPORARY)
        for item in _entries(child):
            if not any(pattern.fullmatch(item.name) for pattern in patterns):
                raise foreign(f"{relative}/{item.name}")
            _regular(item, f"campaigns/{campaign}/{relative}/{item.name}")


def _analysis_state_allowed(path: Path, campaign: str) -> None:
    state_name = path.name
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or not owned_by_current_user(info)
        or platform.is_link(path)
    ):
        raise FileExistsError(
            f"foreign content in init campaign {campaign}: {state_name}"
        )
    children = {entry.name: entry for entry in _entries(path)}
    if set(children) - {"staging", "generations"}:
        raise FileExistsError(
            f"foreign content in init campaign {campaign}: {state_name}"
        )
    staging = children.get("staging")
    if staging is not None:
        if platform.is_link(staging) or not staging.is_dir() or _entries(staging):
            raise FileExistsError(
                f"foreign content in init campaign {campaign}: {state_name}/staging"
            )
    generations = children.get("generations")
    if generations is None:
        return
    if platform.is_link(generations) or not generations.is_dir():
        raise FileExistsError(
            f"foreign content in init campaign {campaign}: {state_name}/generations"
        )
    for generation in _entries(generations):
        if (
            platform.is_link(generation)
            or not generation.is_dir()
            or re.fullmatch(r"[0-9a-f]{64}", generation.name) is None
        ):
            raise FileExistsError(
                f"foreign content in init campaign {campaign}: {state_name}/generations"
            )
        outputs = _entries(generation)
        if not outputs or any(output.name not in OUTPUT_FILENAMES for output in outputs):
            raise FileExistsError(
                f"foreign content in init campaign {campaign}: {state_name}/generations/"
                f"{generation.name}"
            )
        for output in outputs:
            _regular(
                output,
                f"campaigns/{campaign}/{state_name}/generations/"
                f"{generation.name}/{output.name}",
            )


def _empty_destination(destination: Path, staging: Path) -> None:
    """Remove the empty study folder that the staged project replaces.

    The metadata files Finder or Explorer wrote into it, if the user opened
    it, move unchanged into the staged project, which takes the folder's place.
    """

    entries = tuple(destination.iterdir())
    if not all(is_os_metadata_file(entry) for entry in entries):
        raise FileExistsError("study folder changed while publishing init project")
    moved = []
    try:
        for entry in entries:
            try:
                platform.replace_with_retry(entry, staging / entry.name)
            except FileNotFoundError:
                continue
            moved.append(entry.name)
        destination.rmdir()
    except BaseException:
        for name in moved:
            try:
                platform.replace_with_retry(staging / name, destination / name)
            except OSError:
                pass
        raise


def _publish_scaffold(
    destination: Path,
    templates: dict[str, bytes],
    scratch_relative: Path | None,
    data: Path,
) -> None:
    parent = destination.parent.resolve(strict=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=parent))
    try:
        (staging / "configs").mkdir()
        (staging / "campaigns").mkdir()
        if scratch_relative:
            (staging / scratch_relative).mkdir(parents=True)
        for name, content in templates.items():
            target = staging / ("README.md" if name == "README.md" else f"configs/{name}")
            target.write_bytes(content)
        (staging / GITATTRIBUTES).write_bytes(GITATTRIBUTES_CONTENT)
        generate_data_manifest(data, staging / "manifest.json")
        if destination.exists():
            _empty_destination(destination, staging)
        platform.replace_with_retry(staging, destination)
        staging = None
    finally:
        if staging is not None:
            platform.remove_tree(staging)


def _declared_archive_files(
    starters: dict[str, bytes], prefix: str, eqasim_config: dict
) -> set[str]:
    """Archive file names of the outputs declared by the starters.

    A declaration that cannot name an archive file adds nothing: checking it
    is ``plan``'s job, and no run can have archived it.
    """

    names = set()
    for name, content in starters.items():
        if not name.endswith(".yml"):
            continue
        document = resolve_meta_config_document(
            load_yaml_source(content.decode("utf-8")), eqasim_config
        )
        outputs = document.get("outputs") if isinstance(document, dict) else None
        if not isinstance(outputs, dict):
            continue
        for output, declaration in outputs.items():
            if isinstance(declaration, dict) and isinstance(
                declaration.get("file"), str
            ):
                try:
                    names.add(
                        archive_file_name(
                            output, declaration["file"].replace("{prefix}", prefix)
                        )
                    )
                except ValueError:
                    continue
    return names


def _durable_preflight(
    directory: Path, expected_artifacts: set[str], campaigns: dict[str, str]
) -> None:
    for method, name in campaigns.items():
        root = directory / "campaigns" / name
        if not root.exists():
            continue
        plan = root / "plan.parquet"
        if not plan.exists():
            if _entries(root):
                raise FileExistsError(f"init campaign {name} has state without a plan")
            continue
        _regular(plan, f"campaigns/{name}/plan.parquet")
        try:
            run_ids = set(read_parquet(plan, columns=["runId"])["runId"].to_pylist())
        except Exception as error:
            raise FileExistsError(f"invalid init campaign plan: {name}") from error
        if not run_ids or any(
            not isinstance(run_id, str) or re.fullmatch(r"[0-9a-f]{32}", run_id) is None
            for run_id in run_ids
        ):
            raise FileExistsError(f"invalid init campaign plan: {name}")
        _init_campaign_allowed(root, run_ids, method, expected_artifacts)


def init_from_inputs(
    project_name: str,
    directory: Path,
    model_root: Path,
    data_path: Path,
    scratch: Path | None,
    invocation: tuple[str, ...],
    model_config: Path = Path("config.yml"),
    regenerate_data_manifest: bool = False,
    *,
    data_path_absolute: bool = False,
    scratch_absolute: bool = False,
    project_file: Path = Path(PROJECT_FILE),
) -> dict:
    """Create or safely resume a generated demonstration project.

    ``data_path_absolute`` and ``scratch_absolute`` keep those paths absolute
    in the starters; ``project_file`` names the project file in messages.
    """

    started = time.monotonic()
    project_name = validate_project_name(project_name)
    if not invocation or not all(
        isinstance(item, str) and item and "\0" not in item for item in invocation
    ):
        raise ValueError("invocation must contain non-empty arguments")
    lexical_directory = Path(os.path.abspath(directory))
    if not lexical_directory.parent.resolve(strict=True).is_dir():
        raise ValueError("the parent folder of study must be an existing directory")
    absolute = _resolved_location(lexical_directory, "study")
    lexical_scratch = (
        lexical_directory / "scratch"
        if scratch is None
        else Path(os.path.abspath(scratch))
    )
    selected_scratch = (
        absolute / lexical_scratch.relative_to(lexical_directory)
        if lexical_scratch.is_relative_to(lexical_directory)
        else _resolved_location(lexical_scratch, "scratch")
    )
    if selected_scratch == absolute or absolute.is_relative_to(selected_scratch):
        raise ValueError("scratch must not be the study folder nor contain it")
    scratch_relative = (
        selected_scratch.relative_to(absolute)
        if selected_scratch.is_relative_to(absolute)
        else None
    )
    if scratch_relative and scratch_relative.parts[0] in {
        "README.md", "configs", "campaigns", GITATTRIBUTES,
    }:
        raise ValueError("nested scratch must not overlap generated static paths")
    if scratch_relative is not None:
        reject_links_below(absolute, selected_scratch, "scratch")
    model = _directory(model_root, "model root")
    if (
        absolute == model
        or absolute.is_relative_to(model)
        or model.is_relative_to(absolute)
        or selected_scratch == model
        or selected_scratch.is_relative_to(model)
    ):
        raise ValueError(
            "study and scratch must not overlap the model root (the eqasim "
            "folder, which contains the project file): place them outside it"
        )
    new_project = _preflight_project(absolute, scratch_relative)
    restored: list[str] = []
    kept: list[str] = []
    # Like model.config: relative to the eqasim folder, or absolute.
    selected_config = model / model_config
    if platform.is_link(selected_config) or not selected_config.is_file():
        problem = (
            "is a symlink (name the file itself)"
            if platform.is_link(selected_config)
            else "is not a regular file"
            if os.path.lexists(selected_config)
            else "does not exist"
        )
        # Relative values are read from the eqasim folder, like model.config.
        raise ValueError(
            f"key 'model_config' in project file {project_file}: "
            f"{quoted(str(model_config))} is {os.path.normpath(selected_config)}, "
            f"which {problem}"
        )
    model_document = load_yaml_document(selected_config)
    validate_eqasim_document(model_document)
    data = _directory(data_path, "data_path")
    if scratch_relative is None and selected_scratch.exists():
        selected_scratch = _directory(selected_scratch, "scratch")
    expected = render_project(
        absolute, project_name, model, data, selected_scratch,
        invocation, model_document["config"], model_config,
        data_absolute=data_path_absolute,
        scratch_absolute=scratch_absolute,
    )
    campaigns = _starter_campaigns(absolute, expected)
    if scratch_relative is None and selected_scratch.exists():
        WorkerWorkspace.validate_scratch(selected_scratch)
    prefix = model_document["config"].get("output_prefix", DEFAULT_OUTPUT_PREFIX)
    prefix = prefix if isinstance(prefix, str) else DEFAULT_OUTPUT_PREFIX
    if new_project:
        created_external_scratch = False
        if scratch_relative is None:
            created_external_scratch = not selected_scratch.exists()
            selected_scratch = _directory_or_create(selected_scratch, "scratch")
        try:
            _publish_scaffold(absolute, expected, scratch_relative, data)
        except BaseException:
            if created_external_scratch:
                try:
                    selected_scratch.rmdir()
                except OSError:
                    pass
            raise
    else:
        # Starters first: a renamed campaign is an init input change, not a
        # foreign campaign folder.
        missing, kept, effective = _generated_files(absolute, expected)
        _preflight_campaigns(absolute, campaigns)
        if not regenerate_data_manifest:
            _validate_project_manifest(absolute / "manifest.json")
        # Archives follow the outputs of the starters as they are on disk.
        _durable_preflight(
            absolute, _declared_archive_files(effective, prefix, model_document["config"]), campaigns
        )
        selected_scratch = _directory_or_create(selected_scratch, "scratch")
    WorkerWorkspace.validate_scratch(selected_scratch)
    if not new_project:
        # Only after every check: recreate missing generated files, never
        # overwriting one that appeared meanwhile.
        for relative in missing:
            publish_bytes(
                expected[Path(relative).name],
                absolute / relative,
                replace=False,
                default_mode=0o644,
            )
            restored.append(relative)
        attributes = absolute / GITATTRIBUTES
        if not os.path.lexists(attributes):
            # Never overwrite a user's .gitattributes; only restore a missing one.
            try:
                publish_bytes(
                    GITATTRIBUTES_CONTENT, attributes, replace=False, default_mode=0o644
                )
                restored.append(GITATTRIBUTES)
            except FileExistsError:
                pass
    manifest = absolute / "manifest.json"
    if not new_project and regenerate_data_manifest:
        generate_data_manifest(data, manifest, replace=True)
    return {
        "status": "initialized" if new_project or regenerate_data_manifest else "unchanged",
        "initVersion": 4,
        "projectName": project_name,
        "projectFile": str(project_file),
        "manifest": "manifest.json",
        "readme": "README.md",
        "metaConfigs": dict(INIT_CONFIGS),
        "restored": restored,
        "kept": kept,
        "next": None,
        "elapsedSeconds": time.monotonic() - started,
        "error": None,
    }


def init_from_project(project: ProjectFile, regenerate_data_manifest: bool = False) -> dict:
    """Create or safely resume the study the project file names."""

    return init_from_inputs(
        project.name,
        project.study,
        project.model_root,
        project.data_path,
        project.scratch,
        project.invocation,
        project.model_config,
        regenerate_data_manifest,
        data_path_absolute="data_path" in project.written_absolute,
        scratch_absolute="scratch" in project.written_absolute,
        project_file=project.given,
    )
