import ast
import tomllib
from pathlib import Path

import pytest

from eqasim_sa import launcher

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "version",
    [(3, 13, 11, "final", 0), (3, 14, 0, "final", 0), (3, 15, 1, "final", 0), (4, 0, 0, "final", 0)],
)
def test_supported_interpreter_has_no_error(version):
    assert launcher.interpreter_error(version, "/x/python") is None


@pytest.mark.parametrize(
    "version", [(3, 12, 9, "final", 0), (3, 11, 11, "final", 0), (2, 7, 18, "final", 0)]
)
def test_older_interpreter_is_refused(version):
    assert launcher.interpreter_error(version, "/x/python") is not None


def test_other_interpreter_is_named_with_the_reinstall_command():
    message = launcher.interpreter_error((3, 11, 11, "final", 0), "/tool/bin/python")

    assert message == (
        "eqasim-sa requires Python 3.13 or later, but this environment runs "
        "Python 3.11.11 (/tool/bin/python). In the folder whose environment runs "
        "eqasim-sa (your eqasim folder), recreate the environment with Python "
        "3.13 or later, for example: uv sync --locked --python 3.13"
    )


def test_main_refuses_another_interpreter_before_loading_the_application(
    monkeypatch, capsys
):
    monkeypatch.setattr(launcher.sys, "version_info", (3, 11, 11, "final", 0))

    def forbidden(*args, **kwargs):
        raise AssertionError("the application must not be imported")

    monkeypatch.setattr("builtins.__import__", forbidden)
    code = launcher.main()
    monkeypatch.undo()

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "runs Python 3.11.11" in captured.err


def test_launcher_imports_only_the_standard_library():
    tree = ast.parse((ROOT / "src/eqasim_sa/launcher.py").read_text(encoding="utf-8"))
    top_level = [
        node
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]

    assert [alias.name for node in top_level for alias in node.names] == ["sys"]


def test_console_script_goes_through_the_launcher():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert project["project"]["scripts"]["eqasim-sa"] == "eqasim_sa.launcher:main"
