import json
import os
import re
import socket
import threading
from pathlib import Path

import pytest

from eqasim_sa.adapters.eqasim.workspace import (
    CAMPAIGN_MAX,
    SLOT_MAX,
    workspace_prefix_length,
    WorkerWorkspace,
)
from eqasim_sa.utils import platform
from tests.conftest import make_symlink


def workspace(
    scratch: Path,
    *,
    slot: int = 0,
    context_hash: str = "a" * 64,
    interrupted=lambda: False,  # type: ignore[no-untyped-def]
) -> WorkerWorkspace:
    return WorkerWorkspace(scratch, "campaign", slot, context_hash, interrupted)


@pytest.mark.parametrize("slot", [0, 2, 47])
def test_workspace_owns_one_shared_slot_grammar(tmp_path: Path, slot: int) -> None:
    current = workspace(tmp_path, slot=slot)

    assert current.root == tmp_path / "esa/campaign" / f"w{slot}"
    assert current.cache == current.root / ("c" + "a" * 12)

    with current.session():
        current.prepare_cache()
        current.mark_clean()

    WorkerWorkspace.validate_scratch(tmp_path)


@pytest.mark.parametrize("slot", [-1, True, 1.0, "2", 10**SLOT_MAX])
def test_workspace_rejects_noncanonical_slots(tmp_path: Path, slot: object) -> None:
    with pytest.raises(ValueError, match="slot"):
        workspace(tmp_path, slot=slot)  # type: ignore[arg-type]


@pytest.mark.parametrize("context_hash", [None, "", "../bad", "bad/name", "a" * 63, "A" * 64])
def test_workspace_requires_a_safe_context_hash(
    tmp_path: Path, context_hash: object
) -> None:
    with pytest.raises((TypeError, ValueError), match="context_hash"):
        workspace(tmp_path, context_hash=context_hash)  # type: ignore[arg-type]


def test_clean_cache_is_reused_and_measured(tmp_path: Path) -> None:
    first = workspace(tmp_path)
    with first.session():
        cache = first.prepare_cache()
        (cache / "kept.bin").write_bytes(b"1234")
        first.mark_clean()

    second = workspace(tmp_path)
    with second.session():
        assert (second.prepare_cache() / "kept.bin").read_bytes() == b"1234"
        assert second.cache_bytes() == 4


def test_active_cache_is_purged_before_reuse(tmp_path: Path) -> None:
    first = workspace(tmp_path)
    with first.session():
        cache = first.prepare_cache()
        (cache / "stale").write_text("discard")
        first.mark_active()

    second = workspace(tmp_path)
    with second.session():
        cache = second.prepare_cache()
        assert not (cache / "stale").exists()
        assert second.status() == "active"


def test_structurally_invalid_clean_cache_is_purged_under_lease(
    tmp_path: Path,
) -> None:
    current = workspace(tmp_path)
    with current.session():
        cache = current.prepare_cache()
        current.mark_clean()
        target = cache / "target"
        target.write_text("owned\n")
        make_symlink(cache / "unsafe", target)

    with workspace(tmp_path).session() as reopened:
        cache = reopened.prepare_cache()
        assert not (cache / "target").exists()
        assert not (cache / "unsafe").exists()


@pytest.mark.parametrize(
    "kind",
    [
        "symlink",
        "hardlink",
        pytest.param("fifo", marks=pytest.mark.posix_only),
        pytest.param("socket", marks=pytest.mark.posix_only),
    ],
)
def test_invalid_cache_entries_fail_measurement_and_leave_active(
    tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = workspace(tmp_path)
    bound_socket = None
    with current.session():
        cache = current.prepare_cache()
        current.mark_active()
        target = cache / "target"
        target.write_text("owned\n")
        invalid = cache / "invalid"
        if kind == "symlink":
            make_symlink(invalid, target)
        elif kind == "hardlink":
            os.link(target, invalid)
        elif kind == "fifo":
            os.mkfifo(invalid)
        else:
            bound_socket = socket.socket(socket.AF_UNIX)
            monkeypatch.chdir(cache)
            bound_socket.bind("invalid")

        with pytest.raises(ValueError, match="non-symlinks|hard links|regular files"):
            current.cache_bytes()
        with pytest.raises(ValueError, match="non-symlinks|hard links|regular files"):
            current.mark_clean()
        assert current.status() == "active"
    if bound_socket is not None:
        bound_socket.close()


def test_workspace_lease_wait_is_interruptible(tmp_path: Path) -> None:
    stopped = threading.Event()
    first = workspace(tmp_path)
    second = workspace(tmp_path, interrupted=stopped.is_set)
    interrupted = threading.Event()

    with first.session():
        def wait() -> None:
            try:
                with second.session():
                    pass
            except KeyboardInterrupt:
                interrupted.set()

        thread = threading.Thread(target=wait)
        thread.start()
        stopped.set()
        thread.join(5)

    assert not thread.is_alive()
    assert interrupted.is_set()


def test_scratch_inventory_rejects_foreign_worker_content(tmp_path: Path) -> None:
    slot = tmp_path / "esa/campaign/w2"
    slot.mkdir(parents=True)
    (slot / "foreign").write_text("foreign")

    with pytest.raises(FileExistsError, match="foreign"):
        WorkerWorkspace.validate_scratch(tmp_path)


def test_scratch_inventory_accepts_any_safe_campaign_name(tmp_path: Path) -> None:
    # The user's own configurations share the scratch with the starters.
    for campaign in ("project-grid", "project-04-grid-spy"):
        (tmp_path / "esa" / campaign / "w0").mkdir(parents=True)

    WorkerWorkspace.validate_scratch(tmp_path)


def _used_scratch(scratch: Path) -> tuple[Path, ...]:
    """A scratch after one run; returns its folders, worker slot and attempt."""

    current = workspace(scratch)
    with current.session():
        current.prepare_cache()
        attempt = current.create_attempt()
        current.mark_clean()
    (attempt / "output").mkdir()
    return (
        scratch,
        scratch / "esa",
        current.root.parent,
        current.root,
        current.cache,
        attempt,
    )


@pytest.mark.parametrize("name", [".DS_Store", "._run.log", "Thumbs.db", "Desktop.ini"])
def test_scratch_inventory_ignores_os_metadata_files(tmp_path: Path, name: str) -> None:
    folders = _used_scratch(tmp_path)
    for folder in folders:
        (folder / name).write_bytes(b"Finder")

    WorkerWorkspace.validate_scratch(tmp_path)

    assert all((folder / name).read_bytes() == b"Finder" for folder in folders)


@pytest.mark.parametrize("kind", ["symlink", "folder"])
def test_scratch_inventory_refuses_a_link_or_folder_named_like_os_metadata(
    tmp_path: Path, kind: str
) -> None:
    folders = _used_scratch(tmp_path)
    target = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    target.write_bytes(b"Finder")
    for folder in folders[:4]:
        entry = folder / ".DS_Store"
        if kind == "folder":
            entry.mkdir()
        else:
            make_symlink(entry, target)
        with pytest.raises(FileExistsError, match="foreign content in init scratch"):
            WorkerWorkspace.validate_scratch(tmp_path)
        if kind == "folder":
            entry.rmdir()
        else:
            entry.unlink()


@pytest.mark.parametrize("name", [".hidden", "with space", "c" * (CAMPAIGN_MAX + 1)])
def test_scratch_inventory_rejects_an_unsafe_campaign_name(
    tmp_path: Path, name: str
) -> None:
    (tmp_path / "esa" / name).mkdir(parents=True)

    with pytest.raises(FileExistsError, match="foreign content in init scratch"):
        WorkerWorkspace.validate_scratch(tmp_path)


def test_scratch_inventory_requires_owned_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = workspace(tmp_path)
    with current.session():
        current.prepare_cache()
        current.mark_clean()

    # The product reads the current user only through platform.current_uid, so
    # this exercises the ownership refusal on every OS (st_uid is 0 on Windows).
    uid = current.root.stat().st_uid
    monkeypatch.setattr(platform, "current_uid", lambda: uid + 1)
    with pytest.raises(FileExistsError, match="owned"):
        WorkerWorkspace.validate_scratch(tmp_path)


def test_layout_is_short(tmp_path: Path) -> None:
    ws = WorkerWorkspace(tmp_path, "nantes-pilot-v1", 3, "f" * 64, lambda: False)
    assert (
        ws.cache.relative_to(tmp_path.resolve()).as_posix()
        == "esa/nantes-pilot-v1/w3/c" + "f" * 12
    )


def test_identity_file_holds_the_full_context(tmp_path: Path) -> None:
    ws = workspace(tmp_path, context_hash="ab" * 32)
    with ws.session():
        ws.prepare_cache()
    assert json.loads((ws.root / ("c" + "ab" * 6 + ".json")).read_text("utf-8")) == {
        "schemaVersion": 1,
        "campaign": "campaign",
        "contextHash": "ab" * 32,
    }
    with workspace(tmp_path, context_hash="ab" * 32).session():
        pass


def test_prefix_collision_is_explicit_error(tmp_path: Path) -> None:
    first = workspace(tmp_path, context_hash="a" * 12 + "0" * 52)
    with first.session():
        first.prepare_cache()
    second = workspace(tmp_path, context_hash="a" * 12 + "1" * 52)
    with pytest.raises(ValueError, match="context hash prefix collision"):
        with second.session():
            second.prepare_cache()


def test_corrupt_identity_file_is_rejected(tmp_path: Path) -> None:
    first = workspace(tmp_path)
    with first.session():
        first.prepare_cache()
    first._identity.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="identity"):
        with workspace(tmp_path).session():
            pass


def test_attempt_name_is_short(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    with ws.session():
        attempt = ws.create_attempt()
    assert re.fullmatch(r"a[0-9a-f]{12}", attempt.name)
    assert attempt.parent == ws.root
    WorkerWorkspace.validate_scratch(tmp_path)


def test_campaign_length_is_bounded(tmp_path: Path) -> None:
    workspace_for = lambda name: WorkerWorkspace(  # noqa: E731
        tmp_path, name, 0, "a" * 64, lambda: False
    )
    workspace_for("c" * CAMPAIGN_MAX)
    with pytest.raises(ValueError, match="campaign"):
        workspace_for("c" * (CAMPAIGN_MAX + 1))


def test_budget_matches_layout() -> None:
    assert workspace_prefix_length("c" * CAMPAIGN_MAX) == (
        len("/esa//w/a") + CAMPAIGN_MAX + SLOT_MAX + 12
    )
    assert workspace_prefix_length("demo") == len("/esa/demo/w9999/a") + 12
