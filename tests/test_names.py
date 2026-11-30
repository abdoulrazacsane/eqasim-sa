from pathlib import Path

import pytest

from eqasim_sa.utils import names
from tests.conftest import make_symlink
from tests.test_plan import meta_fixture
from eqasim_sa.adapters.meta_config import load_meta_config


@pytest.mark.parametrize(
    "name",
    ["nul", "CON", "Aux.txt", "nul.txt", "com1", "LPT9.parquet", "pilot.", "pilot "],
)
def test_rejects_non_portable(name: str) -> None:
    with pytest.raises(ValueError, match="is not a portable file name"):
        names.validate_portable_name(name, "campaign")


@pytest.mark.parametrize("name", ["nantes-pilot-v1", "console", "com10", "a.b"])
def test_accepts_portable(name: str) -> None:
    assert names.validate_portable_name(name, "campaign") == name


def test_rejects_case_collision() -> None:
    with pytest.raises(ValueError, match="differ only by case"):
        names.reject_case_collisions(["Age", "age"], "artifact")
    names.reject_case_collisions(["age", "age2"], "artifact")


def test_meta_config_rejects_reserved_campaign(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    meta.write_text(meta.read_text().replace("campaign: demo", "campaign: nul", 1))
    with pytest.raises(ValueError, match="not a portable file name"):
        load_meta_config(meta)


@pytest.mark.parametrize(
    "name",
    [
        ".DS_Store",
        "._.DS_Store",
        "._01-grid.yml",
        "._",
        "Thumbs.db",
        "thumbs.db",
        "THUMBS.DB",
        "desktop.ini",
        "Desktop.ini",
        "DESKTOP.INI",
    ],
)
def test_os_metadata_names(name: str) -> None:
    assert names.is_os_metadata(name)


@pytest.mark.parametrize(
    "name",
    [
        ".ds_store",
        ".DS_Store.yml",
        "DS_Store",
        ".DS_Store ",
        "_.DS_Store",
        ".hidden",
        "Thumbs.db.bak",
        "Thumbs",
        "my-desktop.ini",
        "01-grid.yml",
        "",
    ],
)
def test_other_names_are_not_os_metadata(name: str) -> None:
    assert not names.is_os_metadata(name)


@pytest.mark.parametrize("name", [".DS_Store", "._notes.txt", "Thumbs.db", "desktop.ini"])
def test_os_metadata_file_is_a_regular_non_symlink_file(tmp_path: Path, name: str) -> None:
    regular = tmp_path / "regular" / name
    regular.parent.mkdir()
    regular.write_bytes(b"\0\0\0\1Bud1")
    folder = tmp_path / "folder" / name
    folder.mkdir(parents=True)
    linked = tmp_path / "linked" / name
    linked.parent.mkdir()
    make_symlink(linked, regular)

    assert names.is_os_metadata_file(regular)
    assert not names.is_os_metadata_file(folder)
    assert not names.is_os_metadata_file(linked)
    assert not names.is_os_metadata_file(tmp_path / "regular" / "notes.txt")
    # Finder deletes them too: one that vanished since listing is no content.
    assert names.is_os_metadata_file(tmp_path / "missing" / name)
