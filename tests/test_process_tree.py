"""Supervision of a launched process and every descendant it starts."""

import ctypes
import errno
import importlib
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from eqasim_sa.utils import platform, process_tree
from eqasim_sa.utils.process_tree import ProcessTree
from tests.conftest import WindowsProcessWatch, pid_alive

# Start a sleeping grandchild, publish its PID atomically, then either keep
# sleeping ("stay") or exit at once so the grandchild is orphaned ("leave").
SPAWNER = """
import os, subprocess, sys, time
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
partial = sys.argv[1] + ".partial"
with open(partial, "w", encoding="utf-8") as stream:
    stream.write(str(grandchild.pid))
os.replace(partial, sys.argv[1])
if sys.argv[2] == "stay":
    time.sleep(60)
"""


def wait_for(condition: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.02)


class _Grandchild:
    """The spawner's child; on Windows, also a handle held on it."""

    def __init__(self, pid: int, tree: ProcessTree) -> None:
        self.pid = pid
        self.watch: WindowsProcessWatch | None = None
        if sys.platform == "win32":
            self.watch = WindowsProcessWatch(pid)
            # A grandchild outside the job would not be stopped by it, e.g.
            # through the job that a venv's python.exe launcher creates.
            assert self.watch.in_job(tree._job), "grandchild escaped the job"

    def assert_gone(self) -> None:
        if not pid_alive(self.pid):
            return
        if self.watch is None:
            pytest.fail("grandchild still alive once the tree is empty")
        if self.watch.exits_within(5.0):
            pytest.fail(
                "grandchild still exiting when the tree reported empty: the "
                "job's count dropped before the process had exited"
            )
        pytest.fail("grandchild inside the job still running 5 s after termination")

    def close(self) -> None:
        if self.watch is not None:
            self.watch.close()


def _spawn(tmp_path: Path, mode: str) -> tuple[ProcessTree, _Grandchild]:
    pid_file = tmp_path / "grandchild.pid"
    tree = ProcessTree()
    process = tree.start(
        [sys.executable, "-c", SPAWNER, str(pid_file), mode],
        stdin=subprocess.DEVNULL,
    )
    try:
        wait_for(pid_file.exists)
        if mode == "leave":
            process.wait(timeout=15)
        return tree, _Grandchild(int(pid_file.read_text(encoding="utf-8")), tree)
    except BaseException:
        tree.close()
        raise


def test_terminate_kills_grandchildren(tmp_path: Path) -> None:
    tree, grandchild = _spawn(tmp_path, "stay")
    try:
        assert not tree.is_empty()
        tree.terminate(grace_seconds=1.0)
        assert tree.is_empty()
        grandchild.assert_gone()
    finally:
        tree.close()
        grandchild.close()


def test_orphaned_grandchild_is_still_killed(tmp_path: Path) -> None:
    tree, grandchild = _spawn(tmp_path, "leave")
    try:
        assert pid_alive(grandchild.pid)
        assert not tree.is_empty()
        tree.terminate(grace_seconds=1.0)
        assert tree.is_empty()
        grandchild.assert_gone()
    finally:
        tree.close()
        grandchild.close()


def test_finished_tree_is_empty_and_terminate_is_a_no_op() -> None:
    tree = ProcessTree()
    assert tree.is_empty()
    process = tree.start([sys.executable, "-c", "pass"])
    assert process.wait(timeout=15) == 0
    wait_for(tree.is_empty)
    tree.terminate(grace_seconds=1.0)
    tree.close()
    assert tree.is_empty()


def test_close_stops_a_running_tree(tmp_path: Path) -> None:
    tree, grandchild = _spawn(tmp_path, "stay")
    try:
        tree.close()
        assert tree.is_empty()
        grandchild.assert_gone()
    finally:
        grandchild.close()


def test_tree_cannot_be_started_twice() -> None:
    tree = ProcessTree()
    tree.start([sys.executable, "-c", "pass"])
    try:
        with pytest.raises(RuntimeError, match="already started"):
            tree.start([sys.executable, "-c", "pass"])
    finally:
        tree.close()


@pytest.mark.posix_only
def test_exited_but_unreaped_child_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # macOS refuses (EPERM, not ESRCH) to signal a group whose only member is
    # a zombie: the tree must report it as not empty yet, not raise.
    tree = ProcessTree()
    process = tree.start([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)
    try:
        # Wait for the exit without reaping, so the child stays a zombie.
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        with monkeypatch.context() as patch:
            patch.setattr(process, "poll", lambda: None)
            assert not tree.is_empty()
        assert tree.is_empty()
    finally:
        tree.close()


@pytest.mark.posix_only
def test_group_that_cannot_be_signalled_leaves_the_state_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(pid: int, signum: int) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    tree = ProcessTree()
    tree.start(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
    )
    try:
        with monkeypatch.context() as patch:
            patch.setattr(process_tree, "EXIT_SECONDS", 0.2)
            patch.setattr(process_tree.os, "killpg", refuse)
            with pytest.raises(RuntimeError, match="state is unknown"):
                tree.terminate(grace_seconds=0.0)
    finally:
        tree.close()
    assert tree.is_empty()


@pytest.mark.posix_only
def test_import_does_not_touch_windows_apis(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Windows API loaded at import time")

    monkeypatch.setattr(ctypes, "WinDLL", forbidden, raising=False)
    reloaded = importlib.reload(process_tree)
    try:
        assert reloaded._WINDOWS_API is None
        assert hasattr(reloaded, "ProcessTree")
    finally:
        monkeypatch.undo()
        importlib.reload(process_tree)


class _FakeWindowsApi:
    """Records Job Object calls so the Windows ordering is checked anywhere."""

    def __init__(
        self,
        *,
        assign_error: OSError | None = None,
        resume_error: OSError | None = None,
        terminate_error: OSError | None = None,
        exits: list[bool] | None = None,
        late_members: list[int] | None = None,
        killed_members: list[int] | None = None,
    ) -> None:
        self.calls: list[tuple[str, object]] = []
        self.active = 0
        self.members: list[int] = []
        self.assign_error = assign_error
        self.resume_error = resume_error
        self.terminate_error = terminate_error
        # Outcome of each wait() in turn; True once exhausted.
        self.exits = list(exits or [])
        # Processes that join the job after the first termination's wait.
        self.late_members = list(late_members or [])
        # Processes that joined just before the first termination: it kills
        # them, but they stay listed until they have exited.
        self.killed_members = list(killed_members or [])

    def create_job(self) -> int:
        self.calls.append(("create_job", None))
        return 77

    def assign(self, job: int, process: int) -> None:
        self.calls.append(("assign", (job, process)))
        if self.assign_error is not None:
            raise self.assign_error
        self.active = 1
        self.members = [4321]

    def resume(self, process: int) -> None:
        self.calls.append(("resume", process))
        if self.resume_error is not None:
            raise self.resume_error

    def terminate(self, job: int) -> None:
        self.calls.append(("terminate", job))
        if self.terminate_error is not None:
            raise self.terminate_error
        self.active, self.members = 0, []
        if self.killed_members:
            self.members, self.killed_members = self.killed_members, []
            self.active = len(self.members)

    def active_processes(self, job: int) -> int:
        return self.active

    def process_ids(self, job: int) -> list[int]:
        return list(self.members)

    def open_member(self, job: int, pid: int) -> int | None:
        self.calls.append(("open", pid))
        return pid + 100000

    def wait(self, handles: tuple[int, ...], timeout: float) -> bool:
        self.calls.append(("wait", handles))
        exited = self.exits.pop(0) if self.exits else True
        if exited and ("terminate", 77) in self.calls:
            # Every terminated process has now left the job.
            self.active, self.members = 0, []
            if self.late_members:
                self.members, self.late_members = self.late_members, []
                self.active = len(self.members)
        return exited

    def close(self, handle: int) -> None:
        self.calls.append(("close", handle))


class _FakePopen:
    def __init__(self, command: list[str], **options: object) -> None:
        self.command = command
        self.options = options
        self._handle = 1234
        self.pid = 4321
        self.killed = False

    def poll(self) -> int | None:
        return None

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return 1


def _windows_tree(
    monkeypatch: pytest.MonkeyPatch, api: _FakeWindowsApi
) -> list[_FakePopen]:
    created: list[_FakePopen] = []

    def popen(command: list[str], **options: object) -> _FakePopen:
        created.append(_FakePopen(command, **options))
        return created[-1]

    monkeypatch.setattr(platform, "IS_WINDOWS", True)
    monkeypatch.setattr(process_tree, "_windows_api", lambda: api)
    monkeypatch.setattr(process_tree, "subprocess", SimpleNamespace(
        Popen=popen, TimeoutExpired=subprocess.TimeoutExpired
    ))
    return created


def test_windows_child_starts_suspended_inside_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _FakeWindowsApi()
    created = _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    tree.start(["eqasim"], creationflags=0x10)
    flags = created[0].options["creationflags"]
    assert flags == 0x10 | process_tree.CREATE_SUSPENDED | process_tree.CREATE_NEW_PROCESS_GROUP
    assert "start_new_session" not in created[0].options
    assert [name for name, _ in api.calls] == ["create_job", "assign", "resume"]
    assert api.calls[1] == ("assign", (77, 1234))
    assert not tree.is_empty()
    tree.terminate(grace_seconds=5.0)
    assert tree.is_empty()
    tree.close()
    # Each process is opened before the job is terminated, and termination
    # returns only once those handles are signalled.
    assert api.calls[3:] == [
        ("open", 4321),
        ("terminate", 77),
        ("wait", (104321,)),
        ("close", 104321),
        ("close", 77),
    ]


def test_windows_termination_also_stops_processes_started_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _FakeWindowsApi(late_members=[5555])
    _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    tree.start(["eqasim"])
    tree.terminate(grace_seconds=5.0)
    assert tree.is_empty()
    assert [call for call in api.calls if call[0] != "close"][3:] == [
        ("open", 4321),
        ("terminate", 77),
        ("wait", (104321,)),
        ("open", 5555),
        ("terminate", 77),
        ("wait", (104321, 105555)),
    ]
    tree.close()


def test_windows_termination_waits_for_processes_started_just_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 5555 joins the job after the job was listed but before it was
    # terminated: the termination kills it, and the round must wait for it to
    # exit rather than return once it has left the job.
    api = _FakeWindowsApi(killed_members=[5555])
    _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    tree.start(["eqasim"])
    tree.terminate(grace_seconds=5.0)
    assert tree.is_empty()
    assert [call for call in api.calls if call[0] != "close"][3:] == [
        ("open", 4321),
        ("terminate", 77),
        ("open", 5555),
        ("wait", (104321, 105555)),
    ]
    tree.close()


def test_windows_tree_is_not_empty_until_its_processes_have_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The first wait times out: every process has left the job, but one has
    # not exited after the whole allowance.
    api = _FakeWindowsApi(exits=[False])
    _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    tree.start(["eqasim"])
    with pytest.raises(RuntimeError, match="state is unknown"):
        tree.terminate(grace_seconds=5.0)
    assert api.active == 0
    api.exits = [False]
    assert not tree.is_empty()
    assert api.calls[-1] == ("wait", (104321,))
    assert tree.is_empty()
    assert api.calls[-1] == ("close", 104321)
    tree.close()
    assert api.calls[-1] == ("close", 77)


def test_windows_assignment_failure_kills_the_suspended_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _FakeWindowsApi(assign_error=OSError("access denied"))
    created = _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    with pytest.raises(OSError, match="access denied"):
        tree.start(["eqasim"])
    assert created[0].killed
    assert [name for name, _ in api.calls] == ["create_job", "assign", "close"]
    assert tree.is_empty()


@pytest.mark.parametrize("terminate_fails", [False, True])
def test_windows_resume_failure_kills_child_and_releases_job(
    monkeypatch: pytest.MonkeyPatch, terminate_fails: bool
) -> None:
    api = _FakeWindowsApi(
        resume_error=OSError("resume refused"),
        terminate_error=OSError("terminate refused") if terminate_fails else None,
    )
    created = _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    with pytest.raises(OSError, match="terminate refused" if terminate_fails else "resume refused"):
        tree.start(["eqasim"])
    assert created[0].killed
    assert [name for name, _ in api.calls] == [
        "create_job", "assign", "resume", "terminate", "close"
    ]
    assert tree.is_empty()
    tree.close()
    assert [name for name, _ in api.calls].count("close") == 1


def test_windows_tree_state_after_failed_close_is_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _FakeWindowsApi(terminate_error=OSError("terminate refused"))
    _windows_tree(monkeypatch, api)
    tree = ProcessTree()
    tree.start(["eqasim"])
    with pytest.raises(OSError, match="terminate refused"):
        tree.close()
    assert api.calls[-1] == ("close", 77)
    with pytest.raises(RuntimeError, match="state is unknown"):
        tree.is_empty()
    tree.close()
