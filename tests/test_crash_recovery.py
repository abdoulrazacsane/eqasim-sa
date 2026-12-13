"""No command, killed at any point, loses the campaign."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not hasattr(os, "fork"), reason="needs fork and SIGKILL"
)


def scan(command: str, tmp_path: Path) -> list[dict]:
    """Interrupt ``command`` at every point (see ``tests/crash_scan.py``)."""

    completed = subprocess.run(
        [sys.executable, "-m", "tests.crash_scan", command, str(tmp_path / "scan")],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def assert_recovers(points: list[dict], minimum: int) -> None:
    assert len(points) >= minimum
    assert [
        point
        for point in points
        if set(point["then"].values()) != {"ok"} or not point["same_result"]
    ] == []


@pytest.mark.parametrize("command, minimum", [("plan", 9), ("init", 3)])
def test_plan_and_init_recover_from_every_interruption(
    tmp_path: Path, command: str, minimum: int
) -> None:
    assert_recovers(scan(command, tmp_path), minimum)


@pytest.mark.parametrize(
    "command, minimum",
    [("run", 45), ("run-failing", 32), ("rearchive", 56), ("rollback", 58)],
)
def test_run_recovers_from_every_interruption(
    tmp_path: Path, command: str, minimum: int
) -> None:
    assert_recovers(scan(command, tmp_path), minimum)


@pytest.mark.parametrize(
    "command, minimum",
    [("analyze", 73), ("reanalyze", 75), ("plot", 23), ("replot", 29)],
)
def test_analysis_recovers_from_every_interruption(
    tmp_path: Path, command: str, minimum: int
) -> None:
    assert_recovers(scan(command, tmp_path), minimum)
