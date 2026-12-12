"""Kill a command before each of its filesystem changes, then try to go on.

``python -m tests.crash_scan <command> <folder>`` prints, as JSON, one entry per
interruption point::

    [{"point": 1, "operation": "os.link .eqasim-sa/transactions/.t0a1b2c3d",
      "then": {"init": "ok", "again": "ok", "init_again": "ok"},
      "same_result": true}]

A value of ``then`` is ``"ok"`` or ``"<Type>: <message>"``. ``same_result`` tells
whether the command, run again, ends with the result of a run nobody stopped.

Each step is a forked child: an audit hook counts its filesystem changes and
sends it SIGKILL just before the chosen one. POSIX only. What PyArrow writes by
itself is not audited, but it only fills a file that the command created before.

To add a command, write its functions and one entry of ``COMMANDS``.
"""

import hashlib
import json
import os
import shutil
import signal
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# Before NumPy is imported: its thread pool does not survive a fork.
os.environ["OPENBLAS_NUM_THREADS"] = "1"

from eqasim_sa.adapters.project_init import _durable_preflight, init_from_inputs
from eqasim_sa.core import ledger
from eqasim_sa.core.campaign_folder import PLAN_FILE, TECHNICAL_DIRECTORY, is_temporary
from eqasim_sa.core.plan import GridDesign, build_plan, load_run_specs
from eqasim_sa.core.run import RunSpec, compute_run_id, execute_run
from eqasim_sa.ports.simulator import Artifact, Manifest, SimulationError
from tests.test_init import inputs, invocation
from tests.test_plan import design

CHANGES = frozenset(
    {"os.mkdir", "os.rename", "os.link", "os.remove", "os.rmdir", "os.truncate"}
)
WRITING = os.O_CREAT | os.O_WRONLY | os.O_RDWR
CHILD_SECONDS = 40
CAMPAIGN = "demo"
OLD_ARCHIVE = b"age\nold\n"
NEW_ARCHIVE = b"age\nnew\n"


def campaign_root(work: Path) -> Path:
    return work / "study" / "campaigns" / CAMPAIGN


def published_files(work: Path) -> dict[str, object]:
    """SHA-256 of every file of the study that is neither technical nor temporary,
    and the number of links of the plan: a recovery must leave only one."""

    study = work / "study"
    files: dict[str, object] = {
        path.relative_to(study).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(study.rglob("*"))
        if path.is_file()
        and not is_temporary(path.name)
        and TECHNICAL_DIRECTORY not in path.parts
    }
    plan_file = campaign_root(work) / PLAN_FILE
    if plan_file.exists():
        files["links of the plan"] = plan_file.stat().st_nlink
    return files


def check_campaign(work: Path) -> None:
    """What ``init`` checks in the campaign of a starter."""

    _durable_preflight(work / "study", {"age.csv"}, {"grid": CAMPAIGN})


@dataclass(frozen=True)
class Command:
    """One scanned command; every function receives the working folder."""

    prepare: Callable[[Path], object]
    run: Callable[[Path], object]
    init: Callable[[Path], object] = check_campaign
    result: Callable[[Path], object] = published_files


def empty_study(work: Path) -> None:
    (work / "study" / "campaigns").mkdir(parents=True)


def two_runs(work: Path) -> GridDesign:
    return design(campaign_root(work), factors={"a": [1]}, seeds=(11, 12))


def plan(work: Path) -> None:
    build_plan(two_runs(work))


def initialize(work: Path, regenerate: bool = False) -> None:
    init_from_inputs(
        "project", work / "study", work / "model", work / "data", None,
        invocation(), regenerate_data_manifest=regenerate,
    )


def damaged_study(work: Path) -> None:
    """A study without one of its starters, whose data changed since ``init``."""

    _, data = inputs(work)
    initialize(work)
    (work / "study" / "configs" / "01-grid.yml").unlink()
    (data / "added.txt").write_bytes(b"second\n")


def planned_runs(work: Path) -> tuple[RunSpec, ...]:
    root = campaign_root(work)
    return load_run_specs(root / PLAN_FILE, two_runs(work), CAMPAIGN)


def planned_study(work: Path) -> None:
    empty_study(work)
    plan(work)


def archive_folders(work: Path) -> list[Path]:
    archives = campaign_root(work) / "archives"
    return [
        archives / compute_run_id(spec.resolved_config, spec.seed)
        for spec in planned_runs(work)
    ]


def write_old_archive(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / "age.csv").write_bytes(OLD_ARCHIVE)


def unmarked_archives(work: Path) -> None:
    """Runs archived once, whose markers are missing."""

    planned_study(work)
    for archive in archive_folders(work):
        write_old_archive(archive)


def archives_set_aside(work: Path) -> None:
    """Runs killed between their two renames: the backups are the only copies."""

    planned_study(work)
    for archive in archive_folders(work):
        write_old_archive(archive.with_name(f".b{archive.name}-00000001"))
        write_old_archive(archive.with_name(f".s{archive.name}-00000002"))


class ScannedSimulator:
    """Write one output in this process, or fail with a log."""

    def __init__(self, fail: bool) -> None:
        self.fail = fail

    def simulate(self, config: dict, seed: int, workdir: Path) -> Manifest:
        attempt = workdir / uuid.uuid4().hex
        attempt.mkdir(parents=True)
        if self.fail:
            log = attempt / "run.log"
            log.write_bytes(b"simulation failed\n")
            raise SimulationError("simulation failed", log, attempt)
        output = attempt / "age.csv"
        output.write_bytes(NEW_ARCHIVE)
        return Manifest((Artifact("age", output, "age.csv"),), attempt)


def execute(work: Path, fail: bool = False, expected: str = "completed") -> None:
    """Every run, as a worker executes it; ``skipped`` is a success."""

    for spec in planned_runs(work):
        result = execute_run(
            spec, ScannedSimulator(fail), campaign_root(work), work / "scratch"
        )
        status = "completed" if result.status == "skipped" else result.status
        if status != expected:
            raise RuntimeError(f"{result.status}: {result.error}")


def execute_failing(work: Path) -> None:
    """Runs whose simulation fails: their only copies must be back in place."""

    execute(work, fail=True, expected="failed")
    for archive in archive_folders(work):
        if (archive / "age.csv").read_bytes() != OLD_ARCHIVE:
            raise RuntimeError(f"another archive is in place: {archive.name}")


def execute_without_marker(work: Path) -> None:
    """Runs whose marker is refused: ``commit`` puts the old archives back."""

    def refuse(*arguments: object, **options: object) -> Path:
        raise OSError("marker refused")

    ledger.write_parquet_exclusive = refuse
    execute(work, expected="failed")


def archived_files(work: Path) -> dict[str, str]:
    """SHA-256 of every file under ``archives/``, leftovers included."""

    archives = campaign_root(work) / "archives"
    return {
        path.relative_to(archives).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(archives.rglob("*"))
        if path.is_file()
    }


def old_archives_kept(work: Path) -> tuple[list[bool], list[str]]:
    """Whether each run still has a copy of its old archive, in place or set
    aside, and the staging folders left."""

    files = archived_files(work)
    old = hashlib.sha256(OLD_ARCHIVE).hexdigest()
    return (
        [
            any(archive.name in name and files[name] == old for name in files)
            for archive in archive_folders(work)
        ],
        [name for name in files if name.startswith(".s")],
    )


COMMANDS = {
    "plan": Command(empty_study, plan),
    "init": Command(
        damaged_study, lambda work: initialize(work, regenerate=True), init=initialize
    ),
    "run": Command(planned_study, execute, result=archived_files),
    "run-failing": Command(archives_set_aside, execute_failing, result=archived_files),
    "rearchive": Command(unmarked_archives, execute, result=archived_files),
    "rollback": Command(
        unmarked_archives, execute_without_marker, result=old_archives_kept
    ),
}


def count_changes(work: Path, kill_at: int | None, operations: list[str]) -> None:
    """Record every later change under ``work``; die just before number ``kill_at``."""

    prefix = f"{work}{os.sep}"

    def hook(event: str, arguments: tuple) -> None:
        if event == "open":
            flags = arguments[2]
            if not isinstance(flags, int) or not flags & WRITING:
                return
        elif event not in CHANGES:
            return
        path = arguments[0]
        if not isinstance(path, (str, os.PathLike)):
            return
        name = os.fspath(path)
        # A relative name is given with an open folder: shutil.rmtree.
        if os.path.isabs(name) and not name.startswith(prefix):
            return
        operations.append(f"{event} {name.removeprefix(prefix)}")
        if len(operations) == kill_at:
            os.kill(os.getpid(), signal.SIGKILL)

    sys.addaudithook(hook)


def child(
    function: Callable[[Path], object], work: Path, kill_at: int | None = None
) -> tuple[str, list[str]]:
    """Run one step in its own process: its outcome and its filesystem changes."""

    sys.stdout.flush()
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(reader)
            signal.alarm(CHILD_SECONDS)
            operations: list[str] = []
            with os.fdopen(writer, "w", encoding="utf-8") as stream:
                count_changes(work, kill_at, operations)
                try:
                    function(work)
                    outcome = "ok"
                except BaseException as error:
                    outcome = f"{type(error).__name__}: {error}"
                json.dump([outcome.replace(str(work), "<work>"), operations], stream)
        finally:
            os._exit(0)
    os.close(writer)
    with os.fdopen(reader, encoding="utf-8") as stream:
        answer = stream.read()
    _, status = os.waitpid(pid, 0)
    if os.WIFSIGNALED(status):
        return f"Killed: {signal.Signals(os.WTERMSIG(status)).name}", []
    outcome, operations = json.loads(answer)
    return outcome, operations


def scan(command: Command, folder: Path) -> list[dict]:
    """Interrupt ``command`` before each of its changes, always at the same path."""

    start, work = folder / "start", folder / "work"

    def step(function: Callable[[Path], object]) -> str:
        return child(function, work)[0]

    work.mkdir(parents=True)
    if (outcome := step(command.prepare)) != "ok":
        raise RuntimeError(f"cannot prepare the scan: {outcome}")
    work.rename(start)
    shutil.copytree(start, work)
    outcome, operations = child(command.run, work)
    if outcome != "ok":
        raise RuntimeError(f"the command fails without interruption: {outcome}")
    expected = command.result(work)
    points = []
    for point, operation in enumerate(operations, 1):
        shutil.rmtree(work)
        shutil.copytree(start, work)
        outcome, _ = child(command.run, work, point)
        if outcome != "Killed: SIGKILL":
            raise RuntimeError(f"point {point} was not reached: {outcome}")
        then = {
            "init": step(command.init),
            "again": step(command.run),
            "init_again": step(command.init),
        }
        points.append(
            {
                "point": point,
                "operation": operation,
                "then": then,
                "same_result": command.result(work) == expected,
            }
        )
    shutil.rmtree(work)
    shutil.rmtree(start)
    return points


def main() -> None:
    name, folder = sys.argv[1:]
    print(json.dumps(scan(COMMANDS[name], Path(folder).resolve()), indent=2))


if __name__ == "__main__":
    main()
