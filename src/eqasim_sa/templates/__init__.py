"""Expose the versioned resources bundled in the package.

The starters (``NAMES``) are rendered into a new study by ``init``. The
project file template lives in its own folder, apart from them, and is
written as is when ``init`` finds no project file.
"""

from importlib.resources import files


NAMES = (
    "README.md",
    "00-calibration.yml",
    "01-grid.yml",
    "02-discrete-oat.yml",
    "03-sobol.yml",
)
PROJECT_FILE_TEMPLATE = "project-file/eqasim-sa.yml"


def project_templates() -> dict[str, str]:
    """Return all starter resources as UTF-8 text keyed by output path."""

    root = files(__package__)
    return {name: root.joinpath(name).read_text(encoding="utf-8") for name in NAMES}


def project_file_template() -> str:
    """Return the commented project file template, with LF line endings.

    Read as text, so a checkout that converted the file to CRLF still yields
    LF.
    """

    root = files(__package__)
    return root.joinpath(*PROJECT_FILE_TEMPLATE.split("/")).read_text(encoding="utf-8")
