import ctypes
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    on_windows = sys.platform == "win32"
    on_linux = sys.platform == "linux"
    skip_posix = pytest.mark.skip(reason="POSIX-only test")
    skip_windows = pytest.mark.skip(reason="Windows-only test")
    skip_linux = pytest.mark.skip(reason="Linux-only test (slurm backend)")
    for item in items:
        if on_windows and "posix_only" in item.keywords:
            item.add_marker(skip_posix)
        elif not on_windows and "windows_only" in item.keywords:
            item.add_marker(skip_windows)
        if not on_linux and "linux_only" in item.keywords:
            item.add_marker(skip_linux)


def make_symlink(
    link: Path, target: Path, *, target_is_directory: bool = False
) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError:
        if sys.platform == "win32":
            pytest.skip("symlink creation not permitted on this platform")
        raise


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        synchronize = 0x00100000
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def fail_directory_fsync(
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    when: Callable[[Path], bool] = lambda path: True,
) -> Callable[[], bool]:
    """Make one directory flush of a durable publication raise ``error``.

    The first ``fsync_directory`` call for which ``when(path)`` holds (with
    ``path`` made absolute) raises; every other call, rollback flushes
    included, runs normally.  Injected at
    ``filesystem.fsync_directory`` rather than ``os.fsync``: on Windows the
    directory flush is a documented no-op that never reaches ``os.fsync``,
    while the publication code still calls it at the same commit points on
    every OS.  Returns a probe telling whether the failure fired.
    """

    import eqasim_sa.utils.filesystem as filesystem

    real = filesystem.fsync_directory
    guard = threading.Lock()
    fired = False

    def flush(path: Path) -> None:
        nonlocal fired
        with guard:
            fire = not fired and when(Path(os.path.abspath(path)))
            fired = fired or fire
        if fire:
            raise error
        real(path)

    monkeypatch.setattr(filesystem, "fsync_directory", flush)
    return lambda: fired


class WindowsProcessWatch:
    """A handle on a Windows process, held so its fate can be observed.

    Tells apart the two ways a process can outlive the job meant to kill it:
    it was never in the job, or it was killed but had not finished exiting.
    """

    def __init__(self, pid: int) -> None:
        self._kernel32 = kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.IsProcessInJob.restype = ctypes.c_int
        kernel32.IsProcessInJob.argtypes = (
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        synchronize, query_limited = 0x00100000, 0x00001000
        self._handle = kernel32.OpenProcess(synchronize | query_limited, False, pid)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def in_job(self, job: int) -> bool:
        member = ctypes.c_int(0)
        if not self._kernel32.IsProcessInJob(self._handle, job, ctypes.byref(member)):
            raise ctypes.WinError(ctypes.get_last_error())
        return bool(member.value)

    def exits_within(self, seconds: float) -> bool:
        return self._kernel32.WaitForSingleObject(self._handle, int(seconds * 1000)) == 0

    def close(self) -> None:
        self._kernel32.CloseHandle(self._handle)


@pytest.fixture
def synthetic_indicator(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``tv_distance`` return the first synthetic cell of its artifact.

    For method tests that feed arbitrary (signed or unbounded) indicator
    values through real archives.
    """

    from tests.provenance_helpers import control_indicator

    control_indicator(monkeypatch)


def cli_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *names: str
) -> Path:
    """Run commands from ``<tmp_path>/model``, whose project file names
    ``<tmp_path>/study``; write an empty ``configs/<name>.yml`` per name.

    Return the study's configs folder.
    """

    model = tmp_path / "model"
    configs = tmp_path / "study" / "configs"
    model.mkdir(exist_ok=True)
    configs.mkdir(parents=True, exist_ok=True)
    (model / "eqasim-sa.yml").write_text(
        "study: ../study\ndata_path: ../data\n", encoding="utf-8"
    )
    for name in names:
        (configs / f"{name}.yml").write_text("", encoding="utf-8")
    monkeypatch.chdir(model)
    return configs
