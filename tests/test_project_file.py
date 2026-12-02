"""The project file eqasim-sa.yml and the configuration NAME of every command."""

import json
import os
import sys
import unicodedata
from pathlib import Path

import pytest

from eqasim_sa.adapters.application import main
from eqasim_sa.adapters.meta_config_defaults import DEFAULT_INVOCATION
from eqasim_sa.adapters.project_file import (
    PROJECT_FILE,
    available_meta_configs,
    load_project_file,
    resolve_meta_config,
)
from eqasim_sa.cli import dispatch
from tests.conftest import cli_project


def _write(folder: Path, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / PROJECT_FILE
    path.write_text(text, encoding="utf-8")
    return path


# --- Parsing -----------------------------------------------------------------


def test_minimal_project_file_takes_every_default(tmp_path: Path) -> None:
    path = _write(tmp_path / "eqasim", "study: ../my-study\ndata_path: ../eqasim-data\n")

    project = load_project_file(path)

    assert project.path == path
    assert project.model_root == tmp_path / "eqasim"
    assert project.study == tmp_path / "my-study"
    assert project.name == "my-study"
    assert project.configs == tmp_path / "my-study" / "configs"
    assert project.data_path == tmp_path / "eqasim-data"
    # Kept as written: a relative model_config is read from the model root.
    assert project.model_config == Path("config.yml")
    assert project.scratch is None
    assert project.invocation == DEFAULT_INVOCATION


def test_every_key_is_read(tmp_path: Path) -> None:
    data = tmp_path / "absolute data"
    path = _write(
        tmp_path / "eqasim",
        "study: studies/nested/study.v2\n"
        f"data_path: {json.dumps(str(data))}\n"
        "model_config: configs/local.yml\n"
        "scratch: ../scratch\n"
        "invocation: [python, -m, synpp]\n",
    )

    project = load_project_file(path)

    assert project.study == tmp_path / "eqasim" / "studies" / "nested" / "study.v2"
    assert project.name == "study.v2"
    assert project.data_path == data
    assert project.model_config == Path("configs/local.yml")
    assert project.scratch == tmp_path / "scratch"
    assert project.invocation == ("python", "-m", "synpp")


def test_relative_paths_are_read_from_the_folder_of_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "eqasim", "study: ../my-study\ndata_path: ../data\n")
    elsewhere = tmp_path / "elsewhere" / "deeper"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)

    project = load_project_file(Path("../../eqasim") / PROJECT_FILE)

    assert project.model_root == tmp_path / "eqasim"
    assert project.study == tmp_path / "my-study"
    assert project.data_path == tmp_path / "data"


def test_absolute_model_config_is_kept_absolute(tmp_path: Path) -> None:
    config = tmp_path / "configs" / "eqasim.yml"
    path = _write(
        tmp_path / "eqasim",
        f"study: ../s\ndata_path: ../d\nmodel_config: {json.dumps(str(config))}\n",
    )

    assert load_project_file(path).model_config == config


def test_absolute_data_path_and_scratch_are_noted_as_written(tmp_path: Path) -> None:
    data = tmp_path / "data"
    path = _write(
        tmp_path / "eqasim",
        f"study: ../s\ndata_path: {json.dumps(str(data))}\nscratch: ../scratch\n",
    )

    project = load_project_file(path)

    assert project.written_absolute == frozenset({"data_path"})
    assert (project.data_path, project.scratch) == (data, tmp_path / "scratch")
    assert project.given == path


def test_relative_paths_are_not_noted_absolute(tmp_path: Path) -> None:
    path = _write(tmp_path / "eqasim", "study: ../s\ndata_path: ../d\n")

    assert load_project_file(path).written_absolute == frozenset()


@pytest.mark.windows_only
@pytest.mark.parametrize("data_path", ["C:\\eqasim-data", "\\eqasim-data", "/eqasim-data"])
def test_windows_drive_and_root_paths_are_noted_absolute(
    tmp_path: Path, data_path: str
) -> None:
    path = _write(
        tmp_path / "eqasim", f"study: ../s\ndata_path: {json.dumps(data_path)}\n"
    )

    assert load_project_file(path).written_absolute == frozenset({"data_path"})


def test_the_default_file_is_eqasim_sa_yml_in_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "eqasim", "study: ../s\ndata_path: ../d\n")
    monkeypatch.chdir(tmp_path / "eqasim")

    assert load_project_file().model_root == tmp_path / "eqasim"


@pytest.mark.windows_only
def test_windows_separators_are_accepted(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "eqasim",
        "study: ..\\studies\\my-study\n"
        "data_path: ..\\data\n"
        "model_config: sub\\config.yml\n"
        "scratch: ../mixed\\scratch\n",
    )

    project = load_project_file(path)

    assert project.study == tmp_path / "studies" / "my-study"
    assert project.name == "my-study"
    assert project.data_path == tmp_path / "data"
    assert project.model_config == Path("sub") / "config.yml"
    assert project.scratch == tmp_path / "mixed" / "scratch"


def test_a_missing_file_explains_where_to_run_and_shows_an_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(FileNotFoundError) as caught:
        load_project_file()

    message = str(caught.value)
    assert message.startswith(
        "project file not found: eqasim-sa.yml in the current directory."
    )
    assert "eqasim folder" in message
    assert "--config FILE" in message
    assert "study: ../my-study\n" in message
    assert "data_path: ../eqasim-data" in message


def test_a_missing_file_given_with_config_is_named(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="at the path given with --config"):
        load_project_file(tmp_path / "absent.yml")


def test_a_folder_is_not_a_project_file(tmp_path: Path) -> None:
    (tmp_path / PROJECT_FILE).mkdir()

    with pytest.raises(ValueError, match="must be a regular file"):
        load_project_file(tmp_path / PROJECT_FILE)


@pytest.mark.parametrize("key", ["study", "data_path"])
def test_a_missing_required_key_is_named(tmp_path: Path, key: str) -> None:
    document = {"study": "../s", "data_path": "../d"}
    del document[key]
    path = _write(tmp_path, json.dumps(document))

    with pytest.raises(ValueError) as caught:
        load_project_file(path)

    assert str(caught.value) == (
        f"missing required key '{key}' in project file {path}"
    )


def test_an_unknown_key_is_named_with_the_allowed_keys(tmp_path: Path) -> None:
    path = _write(tmp_path, "study: ../s\ndata_path: ../d\nproject_name: x\n")

    with pytest.raises(ValueError) as caught:
        load_project_file(path)

    assert str(caught.value) == (
        f"unknown key 'project_name' in project file {path}; allowed keys: "
        "study, data_path, model_config, scratch, invocation"
    )


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("study: 12", "study"),
        ("study: ''", "study"),
        ("study: null", "study"),
        ("data_path: [a, b]", "data_path"),
        ("model_config: {a: 1}", "model_config"),
        ("scratch: true", "scratch"),
        ("scratch: ''", "scratch"),
        ("invocation: uv run python -m synpp", "invocation"),
        ("invocation: []", "invocation"),
        ("invocation: [uv, '']", "invocation"),
        ("invocation: [uv, 3]", "invocation"),
    ],
)
def test_a_wrong_type_is_named(tmp_path: Path, line: str, key: str) -> None:
    document = {"study": "study: ../s", "data_path": "data_path: ../d"}
    document[key] = line
    path = _write(tmp_path, "\n".join(document.values()) + "\n")

    with pytest.raises(TypeError) as caught:
        load_project_file(path)

    assert str(caught.value).startswith(f"key '{key}' in project file {path} must be")


@pytest.mark.parametrize(
    "text", ["- study\n- data_path\n", "just text\n", "", "study: [a,\n", "a: 1\na: 2\n"]
)
def test_unreadable_documents_are_refused(tmp_path: Path, text: str) -> None:
    path = _write(tmp_path, text)

    with pytest.raises((TypeError, ValueError), match="project file"):
        load_project_file(path)


@pytest.mark.parametrize("study", ["../bad name", "../-dash", "../" + "a" * 65, "../con"])
def test_the_study_folder_name_must_be_a_safe_project_name(
    tmp_path: Path, study: str
) -> None:
    path = _write(tmp_path / "eqasim", f"study: {json.dumps(study)}\ndata_path: ../d\n")

    with pytest.raises(ValueError) as caught:
        load_project_file(path)

    assert str(caught.value).startswith(f"key 'study' in project file {path}: ")
    assert "project name" in str(caught.value)


# --- Configuration NAME ----------------------------------------------------------


def _configs(tmp_path: Path) -> Path:
    configs = tmp_path / "study" / "configs"
    (configs / "analyses").mkdir(parents=True)
    for name in ("01-grid.yml", "00-calibration.yml", "notes.txt", ".hidden.yml"):
        (configs / name).write_text("", encoding="utf-8")
    return configs


@pytest.mark.parametrize("name", ["01-grid", "01-grid.yml"])
def test_a_name_is_given_with_or_without_its_extension(tmp_path: Path, name: str) -> None:
    configs = _configs(tmp_path)

    assert resolve_meta_config(configs, name) == configs / "01-grid.yml"


def test_available_configurations_are_the_yml_files(tmp_path: Path) -> None:
    assert available_meta_configs(_configs(tmp_path)) == ("00-calibration", "01-grid")


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("/tmp/01-grid.yml", "not an absolute path"),
        ("C:\\study\\01-grid.yml", "not an absolute path"),
        ("C:01-grid.yml", "not an absolute path"),
        ("\\\\server\\share\\01-grid.yml", "not an absolute path"),
        ("configs/01-grid.yml", "without a folder"),
        ("configs\\01-grid", "without a folder"),
        ("../study/configs/01-grid", "without a folder"),
        ("..", "is not a configuration name"),
        ("...yml", "is not a configuration name"),
        (".", "is not a configuration name"),
        ("", "non-empty name"),
    ],
)
def test_a_name_is_never_a_path(tmp_path: Path, name: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        resolve_meta_config(_configs(tmp_path), name)


@pytest.mark.parametrize("name", ["01-gird", "01-GRID", "notes.txt", "analyses", ".hidden"])
def test_an_unknown_name_lists_the_available_configurations(
    tmp_path: Path, name: str
) -> None:
    configs = _configs(tmp_path)

    with pytest.raises(FileNotFoundError) as caught:
        resolve_meta_config(configs, name)

    message = str(caught.value)
    assert message.startswith(f"unknown configuration {name!r}: ")
    assert message.endswith("available configurations: 00-calibration, 01-grid")


NFC = unicodedata.normalize("NFC", "04-mobilité")
NFD = unicodedata.normalize("NFD", "04-mobilité")


@pytest.mark.parametrize(
    ("on_disk", "typed"),
    [(NFD, NFC), (NFD, NFC + ".yml"), (NFC, NFD), (NFD, NFD), (NFC, NFC)],
)
def test_accents_match_whatever_unicode_form_the_name_uses(
    tmp_path: Path, on_disk: str, typed: str
) -> None:
    # macOS (Finder, Cocoa editors, rsync from a Mac) often stores accents
    # decomposed (NFD) while a terminal types them precomposed (NFC).
    configs = _configs(tmp_path)
    (configs / f"{on_disk}.yml").write_text("", encoding="utf-8")
    (stored,) = [
        entry.name for entry in configs.iterdir() if entry.name.startswith("04-")
    ]

    resolved = resolve_meta_config(configs, typed)

    assert resolved.name == stored
    assert resolved.is_file()


def test_names_differing_only_by_unicode_form_are_ambiguous(tmp_path: Path) -> None:
    configs = _configs(tmp_path)
    (configs / f"{NFC}.yml").write_text("", encoding="utf-8")
    (configs / f"{NFD}.yml").write_text("", encoding="utf-8")
    if len([entry for entry in configs.iterdir() if entry.name.startswith("04-")]) < 2:
        pytest.skip("this file system stores one file for both Unicode forms")

    for typed in (NFC, NFD):
        with pytest.raises(FileNotFoundError, match="^ambiguous configuration "):
            resolve_meta_config(configs, typed)


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("a\\b", "'a\\b'"),
        ("C:\\study\\01-grid.yml", "'C:\\study\\01-grid.yml'"),
        # A control character cannot be shown: the repr is kept.
        ("a/\tb", "'a/\\tb'"),
    ],
)
def test_a_refused_name_is_shown_as_typed(tmp_path: Path, name: str, shown: str) -> None:
    # A repr would double each backslash, and the JSON output again.
    with pytest.raises(ValueError) as caught:
        resolve_meta_config(_configs(tmp_path), name)

    assert str(caught.value).startswith(f"configuration {shown} must be")


def test_the_json_error_shows_a_backslash_name_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    cli_project(tmp_path, monkeypatch, "01-grid")
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "plan", "a\\b"])

    assert main() == 1
    output = capsys.readouterr().out
    assert json.loads(output)["error"].startswith("configuration 'a\\b' must be")
    assert "a\\\\\\\\b" not in output


def test_a_study_without_configs_asks_for_init(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="run eqasim-sa init"):
        resolve_meta_config(tmp_path / "study" / "configs", "01-grid")


# --- Command line ------------------------------------------------------------------


@pytest.mark.parametrize("arguments", [["--version"], ["--help"], ["plan", "--help"], ["init", "--help"]])
def test_version_and_help_need_no_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, arguments: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *arguments])

    with pytest.raises(SystemExit) as caught:
        main()

    assert caught.value.code == 0
    output = capsys.readouterr().out
    assert output.startswith("eqasim-sa ") or output.startswith("usage: eqasim-sa")


def test_plot_help_names_the_figure_and_the_configuration_differently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "plot", "--help"])

    with pytest.raises(SystemExit) as caught:
        main()

    assert caught.value.code == 0
    assert "usage: eqasim-sa plot [-h] [--figure FIGURE] NAME" in capsys.readouterr().out


def test_no_command_prints_help_without_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa"])

    assert main() == 0
    assert "uv run eqasim-sa plan 01-grid" in capsys.readouterr().out


@pytest.mark.parametrize(
    "removed",
    [
        ["plan", "--meta-config", "configs/01-grid.yml"],
        ["init", "--project-name", "study"],
        ["init", "--model-root", "."],
        ["init", "--data-path", "data"],
        ["init", "--directory", "study"],
        ["init", "--scratch", "scratch"],
        ["init", "--model-config", "config.yml"],
        ["init", "--invocation", "python"],
        ["check", "01-grid", "--calibration-meta-config", "00-calibration.yml"],
    ],
)
def test_the_old_options_are_gone(
    monkeypatch: pytest.MonkeyPatch, capsys, removed: list[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *removed])

    with pytest.raises(SystemExit) as caught:
        dispatch(None, None)

    assert caught.value.code == 2
    assert "usage: eqasim-sa" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["target", "target.yml"])
def test_commands_receive_the_configuration_of_the_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, name: str
) -> None:
    configs = cli_project(tmp_path, monkeypatch, "target")
    seen = []

    def plan(path):  # type: ignore[no-untyped-def]
        seen.append(path)
        raise RuntimeError("stop")

    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "plan", name])

    assert dispatch(None, None, plan_factory=plan) == 1
    assert seen == [configs / "target.yml"]


def test_config_option_names_another_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    project = _write(tmp_path / "eqasim", "study: ../study\ndata_path: ../data\n")
    configs = tmp_path / "study" / "configs"
    configs.mkdir(parents=True)
    (configs / "01-grid.yml").write_text("", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    seen = []
    monkeypatch.setattr(
        sys,
        "argv",
        ["eqasim-sa", "--config", os.path.relpath(project), "run", "01-grid"],
    )

    def run(path):  # type: ignore[no-untyped-def]
        seen.append(path)
        return {"status": "completed"}

    assert dispatch(None, None, run_factory=run) == 0
    assert seen == [configs / "01-grid.yml"]


def test_calibration_options_are_configuration_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    configs = cli_project(tmp_path, monkeypatch, "01-grid", "00-calibration", "00-other")
    seen = []

    def estimate(target, calibrations):  # type: ignore[no-untyped-def]
        seen.append((target, calibrations))
        return {"status": "estimated"}

    def check(target, calibrations, smoke):  # type: ignore[no-untyped-def]
        seen.append((target, calibrations, smoke))
        return {"status": "valid"}

    for command, factory in (("estimate", estimate), ("check", check)):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "eqasim-sa", command, "01-grid",
                "--calibration", "00-calibration", "--calibration", "00-other.yml",
            ],
        )
        assert dispatch(None, None, estimate_factory=estimate, check_factory=check) == 0

    calibrations = (configs / "00-calibration.yml", configs / "00-other.yml")
    assert seen == [
        (configs / "01-grid.yml", calibrations),
        (configs / "01-grid.yml", calibrations, False),
    ]


@pytest.mark.parametrize(
    ("command", "stream"),
    [
        (["show-config"], "err"),
        (["plan"], "out"),
        (["run"], "out"),
        (["estimate"], "out"),
        (["check"], "out"),
        (["analyze"], "out"),
        (["plot"], "err"),
    ],
)
def test_every_command_reports_a_missing_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, command, stream
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *command, "01-grid"])

    assert main() == 1
    output = getattr(capsys.readouterr(), stream)
    assert "project file not found: eqasim-sa.yml in the current directory" in output


def test_init_creates_a_missing_project_file_instead_of_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    # The template itself: tests/test_project_file_template.py.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "init"])

    assert main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "projectFileCreated"
    assert payload["projectName"] is None and payload["error"] is None
    assert load_project_file().name == "my-study"


def test_a_windows_editor_file_with_bom_and_crlf_is_read(tmp_path: Path) -> None:
    path = tmp_path / "eqasim" / PROJECT_FILE
    path.parent.mkdir()
    path.write_bytes(b"\xef\xbb\xbfstudy: ../s\r\ndata_path: ../d\r\n")

    project = load_project_file(path)

    assert (project.name, project.data_path) == ("s", tmp_path / "d")
