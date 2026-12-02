"""init creates a missing project file from a commented template, then stops."""

import json
import re
import sys
import tomllib
from pathlib import Path, PurePosixPath

import pytest

import eqasim_sa.adapters.project_file as project_file_module
from eqasim_sa.adapters.application import main
from eqasim_sa.adapters.meta_config_defaults import DEFAULT_INVOCATION
from eqasim_sa.adapters.project_file import (
    PROJECT_FILE,
    create_project_file,
    load_project_file,
)
from eqasim_sa.cli import dispatch
from eqasim_sa.templates import (
    NAMES,
    PROJECT_FILE_TEMPLATE,
    project_file_template,
    project_templates,
)
from tests.conftest import make_symlink

REPOSITORY = Path(__file__).resolve().parents[1]
INIT_KEYS = {
    "status", "initVersion", "projectName", "projectFile", "manifest", "readme",
    "metaConfigs", "restored", "kept", "next", "elapsedSeconds", "error",
}


def _init(monkeypatch: pytest.MonkeyPatch, capsys, *arguments: str):
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *arguments])
    status = main()
    captured = capsys.readouterr()
    return status, json.loads(captured.out)


def _uncommented(text: str) -> str:
    """The template with its commented-out optional keys enabled."""

    return re.sub(r"(?m)^# (scratch|invocation): ", r"\1: ", text)


# --- The template --------------------------------------------------------------


def test_the_template_is_lf_utf8_text_with_forward_slashes() -> None:
    text = project_file_template()
    raw = (REPOSITORY / "src/eqasim_sa/templates" / PROJECT_FILE_TEMPLATE).read_bytes()

    assert text.endswith("\n") and "\r" not in text
    assert raw.decode("utf-8").replace("\r\n", "\n") == text
    assert "\\" not in text
    assert all(len(line) <= 79 for line in text.splitlines())
    assert text.startswith("# eqasim-sa project file")
    assert "uv run eqasim-sa init" in text
    for key in ("study", "data_path", "model_config", "scratch", "invocation"):
        assert re.search(rf"(?m)^(# )?{key}: ", text), key


def test_the_template_explains_every_key_in_a_comment() -> None:
    blocks = project_file_template().split("\n\n")
    for key in ("study", "data_path", "model_config", "scratch", "invocation"):
        (block,) = [block for block in blocks if re.search(rf"(?m)^(# )?{key}: ", block)]
        comments = [line for line in block.splitlines() if line.startswith("# ")]
        assert len(comments) >= 2, key


def test_the_template_loads_as_is_and_with_every_optional_key(tmp_path: Path) -> None:
    folder = tmp_path / "eqasim"
    folder.mkdir()
    path = folder / PROJECT_FILE
    path.write_text(project_file_template(), encoding="utf-8")

    project = load_project_file(path)

    assert project.study == tmp_path / "my-study"
    assert project.name == "my-study"
    assert project.data_path == tmp_path / "eqasim-data"
    assert project.model_config == Path("config.yml")
    assert project.scratch is None
    assert project.invocation == DEFAULT_INVOCATION

    path.write_text(_uncommented(project_file_template()), encoding="utf-8")
    full = load_project_file(path)
    assert full.scratch == tmp_path / "my-study" / "scratch"
    assert full.invocation == DEFAULT_INVOCATION


def test_the_template_is_not_a_starter_meta_configuration() -> None:
    assert PROJECT_FILE_TEMPLATE not in NAMES
    assert PROJECT_FILE not in project_templates()
    assert "/" in PROJECT_FILE_TEMPLATE
    package = tomllib.loads((REPOSITORY / "pyproject.toml").read_text())
    patterns = package["tool"]["setuptools"]["package-data"]["eqasim_sa"]
    starter_patterns = [pattern for pattern in patterns if pattern.count("/") == 1]
    assert starter_patterns and not any(
        PurePosixPath(f"templates/{PROJECT_FILE_TEMPLATE}").full_match(pattern)
        for pattern in starter_patterns
    )


def test_the_wheel_ships_the_template() -> None:
    """Every package-data pattern matches files, and every file of
    templates/ is both matched by one and required by the wheel verifier."""

    package = tomllib.loads((REPOSITORY / "pyproject.toml").read_text())
    patterns = package["tool"]["setuptools"]["package-data"]["eqasim_sa"]
    package_root = REPOSITORY / "src/eqasim_sa"
    resources = {
        path.relative_to(package_root).as_posix()
        for path in (package_root / "templates").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    data = {name for name in resources if not name.endswith(".py")}
    assert f"templates/{PROJECT_FILE_TEMPLATE}" in data
    assert all(
        any(PurePosixPath(name).full_match(pattern) for pattern in patterns)
        for name in data
    )
    namespace: dict = {}
    exec(
        (REPOSITORY / ".github/scripts/verify_release_wheel.py").read_text(),
        namespace,
    )
    assert namespace["REQUIRED_TEMPLATES"] == {f"eqasim_sa/{name}" for name in resources}


# --- Creation by init -------------------------------------------------------------


def test_init_creates_the_default_project_file_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    eqasim = tmp_path / "eqasim"
    eqasim.mkdir()
    monkeypatch.chdir(eqasim)

    status, payload = _init(monkeypatch, capsys, "init")

    assert status == 0
    assert set(payload) == INIT_KEYS
    assert payload["status"] == "projectFileCreated"
    assert payload["initVersion"] == 4
    assert payload["projectFile"] == PROJECT_FILE
    assert payload["projectName"] is None and payload["manifest"] is None
    assert payload["error"] is None
    assert payload["next"] == (
        "check the paths in eqasim-sa.yml, then run again: uv run eqasim-sa init"
    )
    assert (eqasim / PROJECT_FILE).read_bytes() == project_file_template().encode()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["eqasim"]
    assert [path.name for path in eqasim.iterdir()] == [PROJECT_FILE]


def test_init_creates_the_file_given_with_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    (tmp_path / "eqasim").mkdir()
    monkeypatch.chdir(tmp_path)

    status, payload = _init(
        monkeypatch, capsys, "--config", "eqasim/nantes.yml", "init"
    )

    assert status == 0 and payload["status"] == "projectFileCreated"
    assert payload["projectFile"] == str(Path("eqasim/nantes.yml"))
    assert payload["next"] == (
        f"check the paths in {Path('eqasim/nantes.yml')}, then run again: "
        f"uv run eqasim-sa --config {Path('eqasim/nantes.yml')} init"
    )
    created = tmp_path / "eqasim" / "nantes.yml"
    assert created.read_text(encoding="utf-8") == project_file_template()
    assert load_project_file(created).study == tmp_path / "my-study"
    assert not (tmp_path / "my-study").exists()


def test_the_next_command_quotes_a_path_with_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    (tmp_path / "my eqasim").mkdir()
    monkeypatch.chdir(tmp_path)

    status, payload = _init(
        monkeypatch, capsys, "--config", "my eqasim/eqasim-sa.yml", "init"
    )

    assert status == 0
    assert payload["next"].endswith(
        f'uv run eqasim-sa --config "{Path("my eqasim/eqasim-sa.yml")}" init'
    )


def test_a_second_init_uses_the_created_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    eqasim = tmp_path / "eqasim"
    eqasim.mkdir()
    monkeypatch.chdir(eqasim)
    assert _init(monkeypatch, capsys, "init")[1]["status"] == "projectFileCreated"
    created = (eqasim / PROJECT_FILE).read_bytes()
    seen = []

    def initialize(project, regenerate):
        seen.append((project.path, project.study, project.data_path, regenerate))
        return {"status": "initialized"}

    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "init"])
    assert dispatch(None, None, init_factory=initialize) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "initialized"
    assert seen == [
        (eqasim / PROJECT_FILE, tmp_path / "my-study", tmp_path / "eqasim-data", False)
    ]
    assert (eqasim / PROJECT_FILE).read_bytes() == created


def test_a_second_real_init_reports_missing_inputs_without_a_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    eqasim = tmp_path / "eqasim"
    eqasim.mkdir()
    monkeypatch.chdir(eqasim)
    _init(monkeypatch, capsys, "init")

    status, payload = _init(monkeypatch, capsys, "init")

    assert status == 1 and payload["status"] == "failed"
    assert set(payload) == INIT_KEYS
    assert payload["projectName"] == "my-study"
    assert payload["projectFile"] == PROJECT_FILE and payload["next"] is None
    assert not (tmp_path / "my-study").exists()


def test_regenerate_without_a_project_file_asks_for_init_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)

    status, payload = _init(monkeypatch, capsys, "init", "--regenerate-data-manifest")

    assert status == 1 and payload["status"] == "failed"
    assert set(payload) == INIT_KEYS
    assert payload["error"].startswith(
        "project file not found: eqasim-sa.yml in the current directory"
    )
    assert "uv run eqasim-sa init" in payload["error"]
    assert "without --regenerate-data-manifest" in payload["error"]
    assert list(tmp_path.iterdir()) == []


# --- Never overwrite ---------------------------------------------------------------


def test_an_existing_project_file_is_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / PROJECT_FILE).write_text("study: ../s\ndata_path: ../d\n")

    with pytest.raises(FileExistsError, match="already exists"):
        create_project_file(Path(PROJECT_FILE))

    assert (tmp_path / PROJECT_FILE).read_text() == "study: ../s\ndata_path: ../d\n"


def test_a_dangling_symlink_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    make_symlink(tmp_path / PROJECT_FILE, tmp_path / "absent.yml")

    status, payload = _init(monkeypatch, capsys, "init")

    assert status == 1 and payload["status"] == "failed"
    assert "symbolic link" in payload["error"]
    assert "eqasim-sa.yml" in payload["error"]
    assert not (tmp_path / "absent.yml").exists()
    assert (tmp_path / PROJECT_FILE).is_symlink()


def test_a_symlink_to_a_file_is_refused_by_creation(tmp_path: Path) -> None:
    target = tmp_path / "real.yml"
    target.write_text("study: ../s\ndata_path: ../d\n")
    make_symlink(tmp_path / PROJECT_FILE, target)

    with pytest.raises(FileExistsError, match="symbolic link"):
        create_project_file(tmp_path / PROJECT_FILE)

    assert target.read_text() == "study: ../s\ndata_path: ../d\n"


def test_a_folder_in_place_of_the_project_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / PROJECT_FILE).mkdir()

    status, payload = _init(monkeypatch, capsys, "init")

    assert status == 1 and payload["status"] == "failed"
    assert "must be a regular file" in payload["error"]
    assert list((tmp_path / PROJECT_FILE).iterdir()) == []
    with pytest.raises(FileExistsError, match="not a regular file"):
        create_project_file(tmp_path / PROJECT_FILE)


def test_a_missing_parent_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)

    status, payload = _init(monkeypatch, capsys, "--config", "absent/eqasim-sa.yml", "init")

    assert status == 1 and payload["status"] == "failed"
    assert payload["error"] == (
        f"cannot create project file {Path('absent/eqasim-sa.yml')}: its folder "
        f"{Path('absent')} does not exist; create the folder, or give another "
        "file with --config"
    )
    assert list(tmp_path.iterdir()) == []


def test_a_parent_that_is_a_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")

    with pytest.raises(NotADirectoryError, match="is not a folder"):
        create_project_file(tmp_path / "file" / PROJECT_FILE)


def test_a_file_appearing_during_creation_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / PROJECT_FILE
    publish = project_file_module.publish_bytes

    def concurrent(content, destination, **options):
        destination.write_text("study: ../theirs\ndata_path: ../d\n")
        return publish(content, destination, **options)

    monkeypatch.setattr(project_file_module, "publish_bytes", concurrent)

    with pytest.raises(FileExistsError, match="appeared while init was creating it"):
        create_project_file(path)

    assert path.read_text() == "study: ../theirs\ndata_path: ../d\n"
    assert [entry.name for entry in tmp_path.iterdir()] == [PROJECT_FILE]


def test_creation_through_a_symlinked_folder_writes_into_its_target(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    make_symlink(tmp_path / "alias", real, target_is_directory=True)

    create_project_file(tmp_path / "alias" / PROJECT_FILE)

    assert (real / PROJECT_FILE).read_text(encoding="utf-8") == project_file_template()


# --- Other commands -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "stream"),
    [(["show-config"], "err"), (["plan"], "out"), (["plot"], "err")],
)
def test_other_commands_say_that_init_creates_a_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, command, stream
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *command, "01-grid"])

    assert main() == 1
    output = getattr(capsys.readouterr(), stream)
    assert "project file not found: eqasim-sa.yml" in output
    assert "uv run eqasim-sa init creates it from a commented template" in output
    assert list(tmp_path.iterdir()) == []


def test_the_missing_file_message_names_the_config_command(tmp_path: Path) -> None:
    given = tmp_path / "absent.yml"

    with pytest.raises(FileNotFoundError) as caught:
        load_project_file(given)

    assert f"uv run eqasim-sa --config {given} init creates it" in str(caught.value)
    assert not given.exists()


# --- Paths, links and refused writes --------------------------------------------------


def test_init_reads_a_path_through_a_link_and_dotdot_as_the_loader_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """``link/..`` is the folder holding ``link`` for the loader and the
    creation alike, never the parent of the link's target."""

    eqasim = tmp_path / "a"
    (tmp_path / "other" / "inner").mkdir(parents=True)
    eqasim.mkdir()
    make_symlink(eqasim / "link", tmp_path / "other" / "inner", target_is_directory=True)
    monkeypatch.chdir(eqasim)
    given = str(Path("link/../eqasim-sa.yml"))

    status, payload = _init(monkeypatch, capsys, "--config", given, "init")
    assert status == 0 and payload["status"] == "projectFileCreated"
    assert (eqasim / PROJECT_FILE).read_text(encoding="utf-8") == project_file_template()
    assert not (tmp_path / "other" / PROJECT_FILE).exists()

    seen = []

    def initialize(project, regenerate):
        seen.append(project.path)
        return {"status": "initialized"}

    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "--config", given, "init"])
    assert dispatch(None, None, init_factory=initialize) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "initialized"
    assert seen == [eqasim / PROJECT_FILE]


@pytest.mark.parametrize(
    "arguments",
    [["plan", "01-grid"], ["init"], ["init", "--regenerate-data-manifest"]],
)
def test_a_dangling_link_is_never_answered_with_the_advice_to_run_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, arguments
) -> None:
    monkeypatch.chdir(tmp_path)
    make_symlink(tmp_path / PROJECT_FILE, tmp_path / "gone.yml")
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *arguments])

    assert main() == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error == (
        "project file eqasim-sa.yml is a symbolic link whose target does not "
        "exist; init never replaces it: remove the link, or give another file "
        "with --config"
    )
    assert sorted(path.name for path in tmp_path.iterdir()) == [PROJECT_FILE]
    assert not (tmp_path / "gone.yml").exists()


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(13, "Permission denied", "/hidden/eqasim/.t0123abcd"),
        OSError(45, "Operation not supported", "/hidden/.t0123abcd", "/hidden/x"),
    ],
)
def test_a_refused_write_names_the_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, error
) -> None:
    monkeypatch.chdir(tmp_path)

    def refuse(content, destination, **options):
        raise error

    monkeypatch.setattr(project_file_module, "publish_bytes", refuse)

    status, payload = _init(monkeypatch, capsys, "init")

    assert status == 1 and payload["status"] == "failed"
    assert payload["error"] == (
        f"cannot create project file eqasim-sa.yml: {error.strerror}"
    )
    assert list(tmp_path.iterdir()) == []


# --- The next command -----------------------------------------------------------------


@pytest.mark.parametrize(
    "folder",
    ["l'etude", "a&b", "x;y", "(z)", "un dossier", "~home", "a,b", "@x"],
)
def test_the_next_command_quotes_a_path_holding_a_shell_character(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, folder
) -> None:
    (tmp_path / folder).mkdir()
    monkeypatch.chdir(tmp_path)
    given = str(Path(folder) / "alt.yml")

    status, payload = _init(monkeypatch, capsys, "--config", given, "init")

    assert status == 0
    assert payload["next"].endswith(f'uv run eqasim-sa --config "{given}" init')


@pytest.mark.parametrize("given", ["studies/b.yml", "études/b-1_x.yml"])
def test_the_next_command_leaves_a_plain_path_bare(given: str) -> None:
    assert project_file_module.init_command(Path(given)) == (
        f"uv run eqasim-sa --config {Path(given)} init"
    )


def test_windows_paths_keep_their_backslashes_and_drive_bare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(project_file_module.platform, "IS_WINDOWS", True)
    assert project_file_module.shell_argument(r"C:\eqasim\b.yml") == r"C:\eqasim\b.yml"
    assert project_file_module.shell_argument(r"C:\l'etude\b.yml") == (
        r'"C:\l' + "'" + r'etude\b.yml"'
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
@pytest.mark.parametrize(
    "text", ["l'etude/alt.yml", "a&b/x.yml", "x;y (z)/a b.yml", "~/a,b.yml", "é/x"]
)
def test_a_posix_shell_reads_the_quoted_path_back(text: str) -> None:
    import subprocess

    shown = project_file_module.shell_argument(text)
    result = subprocess.run(
        ["/bin/sh", "-c", f"printf %s {shown}"],
        capture_output=True,
        check=True,
    )
    assert result.stdout.decode("utf-8") == text


# --- The template's own instructions ----------------------------------------------------


def test_the_template_header_covers_a_file_created_through_config() -> None:
    header = project_file_template().split("\n\n")[0]

    assert "uv run eqasim-sa init" in header
    assert "uv run eqasim-sa --config FILE init" in header.replace("\n# ", " ")
    assert "this folder" not in header


@pytest.mark.parametrize("name", ["_my-study", ".sa", "nul", "study."])
def test_the_template_states_the_study_name_rules_the_loader_applies(
    tmp_path: Path, name: str
) -> None:
    block = next(
        block for block in project_file_template().split("\n\n") if "\nstudy: " in block
    )
    text = " ".join(line.removeprefix("# ") for line in block.splitlines())
    assert "starting with a letter or a digit" in text
    assert "not ending with a dot" in text
    assert "reserves" in text and "NUL" in text
    path = tmp_path / PROJECT_FILE
    path.write_text(f"study: ../{name}\ndata_path: ../d\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_project_file(path)
