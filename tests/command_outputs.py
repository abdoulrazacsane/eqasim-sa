"""Frozen output of every command on one small campaign, in several situations.

``tests/fixtures/command-outputs.json`` holds what the commands printed before
the opening of a campaign moved to one module: exit code, complete standard
output and error, and the files that each command created, removed or changed.
Never regenerate it to make a test pass.

``python -m tests.command_outputs <file>`` writes the outputs of the source tree
it runs in. Only durations, sizes, digests, random names and folders are masked.
"""

import importlib.metadata
import io
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

from eqasim_sa.adapters.application import main
from tests.test_charter import _scientific


REFERENCE = Path(__file__).with_name("fixtures") / "command-outputs.json"
SPY = Path(__file__).with_name("eqasim_spy.py")
# The version recorded when the reference was frozen. It enters the campaign
# context, hence the run identifiers in file names, so a release must not
# change it.
VERSION = "0.6.0"

MEASURES = re.compile(r'("\w*(?:Seconds|Bytes|Hours)\w*": )-?[0-9.e+-]+')
# The longest first: a digest contains shorter hexadecimal words.
MASKED_TEXT = (
    (re.compile(r"\b[0-9a-f]{64}\b"), "sha256"),
    (re.compile(r"(?<=\.t)[0-9a-f]{8}\b|(?<=-)[0-9a-f]{8,32}\b"), "token"),
)
PATH_LENGTH = re.compile(r"(path length|limit of) \d+")


class Project:
    """An eqasim project, its study and the campaign ``demo`` of a grid."""

    def __init__(self, root: Path, patch: pytest.MonkeyPatch) -> None:
        self.root, self.patch = root, patch
        self.model = root / "model"
        self.campaign = root / "study" / "campaigns" / "demo"
        self.configuration = root / "study" / "configs" / "demo.yml"
        self.record: list[dict] = []
        self._masks: dict[str, str] = {}
        self.model.mkdir()
        (root / "data").mkdir()
        (root / "data" / "input.txt").write_bytes(b"first\n")
        (self.model / "config.yml").write_text(
            "working_directory: /cache\n"
            "run: [synthesis.output, analysis.synthesis.population]\n"
            "config:\n  a: 0\n  processes: 1\n  sampling_rate: 0.001\n"
            "  random_seed: 1234\n  data_path: ../data\n  output_path: /output\n"
            "  output_prefix: nantes_\n",
            encoding="utf-8",
        )
        (self.model / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        (self.model / "pipeline.py").write_text("STAGES = []\n", encoding="utf-8")
        (self.model / "eqasim-sa.yml").write_text(
            "study: ../study\ndata_path: ../data\n", encoding="utf-8"
        )
        patch.chdir(self.model)
        patch.setenv("EQASIM_SPY_RECORD", str(root / "record.json"))
        self.command("init")
        self.configure("demo")

    def configure(
        self,
        name: str,
        *,
        execution: bool = True,
        invocation: tuple[str, ...] = (sys.executable, str(SPY)),
        parameters: str = "  a: [1, 2]\n",
        extra: str = "",
    ) -> None:
        text = (
            f"campaign: {name}\ncampaign_root: ../campaigns/{name}\n"
            "model:\n  root: ../../model\n  config: config.yml\n"
            "  data_manifest: ../manifest.json\n"
            "  lockfile: ../../model/uv.lock\n"
            "experiment:\n  method: grid\n  seeds: [41, 42]\n"
            f"parameters:\n{parameters}"
            "outputs:\n  persons: {}\n  age:\n"
            "    category: Age class\n    simulated: Proportion_EQASIM\n"
            'indicators:\n  - share: {output: age, category: "65+"}\n'
        )
        if execution:
            text += (
                "execution:\n  backend: local\n  workers: 2\n  scratch: ../scratch\n"
                f"  invocation: {json.dumps(list(invocation))}\n"
            )
        self.configuration.with_name(f"{name}.yml").write_text(
            text + extra, encoding="utf-8"
        )

    def command(self, *arguments: str) -> None:
        """Run one command in this process and record all that it shows."""

        self.patch.setattr(sys, "argv", ["eqasim-sa", *arguments])
        before = self._files()
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
        errors = io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main()
        after = self._files()
        text = output.buffer.getvalue().decode("utf-8")  # type: ignore[attr-defined]
        self.record.append(
            {
                "command": " ".join(arguments),
                "exitCode": code,
                "stdout": self._mask(text).splitlines(keepends=True),
                "stderr": self._mask(errors.getvalue()),
                "created": self._names(after.keys() - before.keys()),
                "removed": self._names(before.keys() - after.keys()),
                "changed": self._names(
                    name
                    for name in before.keys() & after.keys()
                    if before[name] != after[name]
                ),
            }
        )

    def every_command(self) -> None:
        for command in ("show-config", "check", "estimate", "analyze", "plot", "run"):
            self.command(command, "demo")

    def interrupt_the_plan(self) -> None:
        """Leave the plan as a command killed before its last step does."""

        transactions = self.campaign / ".eqasim-sa" / "transactions"
        os.link(self.campaign / "plan.parquet", transactions / ".t0a1b2c3d")

    def run_files(self) -> list[Path]:
        return sorted((self.campaign / "runs").glob("*.parquet"))

    def _files(self) -> dict[str, tuple]:
        """Every file of the study; a folder counts only when it is empty."""

        found = {}
        for folder, folders, names in os.walk(self.root):
            # Python may compile the spy; eqasim-sa has nothing to do with it.
            folders[:] = [name for name in folders if name != "__pycache__"]
            for name in names:
                path = Path(folder, name)
                state = path.lstat()
                found[path.relative_to(self.root).as_posix()] = (
                    state.st_ino,
                    state.st_nlink,
                    state.st_mtime_ns,
                )
            if not folders and not names:
                found[Path(folder).relative_to(self.root).as_posix() + "/"] = ()
        return found

    def _names(self, names) -> list[str]:  # type: ignore[no-untyped-def]
        # Not numbered: the order of random names changes from one run to the next.
        return sorted(self._mask(name, number=False) for name in names)

    def _mask(self, text: str, *, number: bool = True) -> str:
        for path, name in ((sys.executable, "<python>"), (str(SPY), "<spy>")):
            text = text.replace(path, name)
        text = text.replace(str(self.root), "<root>")
        text = MEASURES.sub(r"\1<number>", text)
        text = PATH_LENGTH.sub(r"\1 <number>", text)
        for pattern, kind in MASKED_TEXT:
            text = pattern.sub(
                lambda match: self._number(kind, match.group(), number), text
            )
        return text

    def _number(self, kind: str, text: str, number: bool) -> str:
        if not number:
            return f"<{kind}>"
        return self._masks.setdefault(
            f"{kind} {text}",
            f"<{kind} {sum(name.startswith(kind) for name in self._masks) + 1}>",
        )


def valid_campaign(project: Project) -> None:
    project.command("plan", "demo")
    project.command("plan", "demo")
    project.command("estimate", "demo")
    project.command("run", "demo")
    project.every_command()
    project.command("analyze", "demo", "--descriptive-only")
    project.command("check", "demo", "--smoke")
    project.command("init")


def absent_plan(project: Project) -> None:
    project.every_command()


def plan_of_another_context(project: Project) -> None:
    project.command("plan", "demo")
    project.command("run", "demo")
    (project.model / "pipeline.py").write_text("STAGES = [1]\n", encoding="utf-8")
    project.command("plan", "demo")
    project.every_command()


def plan_of_other_factors(project: Project) -> None:
    project.command("plan", "demo")
    project.configure("demo", parameters="  a: [1, 3]\n")
    project.command("plan", "demo")
    project.every_command()


def another_machine(project: Project) -> None:
    project.command("plan", "demo")
    project.command("run", "demo")
    project.run_files()[0].unlink()
    project.patch.setenv("EQASIM_RUNTIME_OTHER", "machine")
    project.every_command()


def absent_execution(project: Project) -> None:
    project.configure("demo", execution=False)
    project.every_command()
    project.command("plan", "demo")
    project.every_command()
    project.configure("demo")
    project.command("run", "demo")
    project.configure("demo", execution=False)
    project.every_command()


def three_problems(project: Project) -> None:
    """``check`` lists all of them, with and without a valid plan."""

    project.command("plan", "demo")
    project.command("run", "demo")
    project.configure("calibration")
    project.configure(
        "demo",
        invocation=("absent-eqasim-command", "-m", "synpp"),
        extra="calibration:\n  meta_configs: [calibration.yml]\n",
    )
    # The eqasim environment, the machine and the plan of the calibration.
    project.command("check", "demo")
    (project.model / "pipeline.py").write_text("STAGES = [1]\n", encoding="utf-8")
    # The eqasim environment, the plan and the disk estimate that needs it.
    project.command("check", "demo")


def refused_configuration(project: Project) -> None:
    project.configure("demo", parameters="  a: [1, 2]\n  absent: [1, 2]\n")
    project.command("plan", "demo")
    project.every_command()


def refused_design(project: Project) -> None:
    """The configuration is valid, but a grid cannot honor its charter."""

    project.command("plan", "demo")
    project.configure("demo", parameters="  a: {values: [1, 2]}\n")
    document = _scientific(project.configuration)
    document["charter"]["uncertainty"]["inventory"]["parameters"].pop()
    project.configuration.write_text(
        yaml.safe_dump(document, sort_keys=False), encoding="utf-8"
    )
    project.command("plan", "demo")
    project.every_command()


def interrupted_plan(project: Project) -> None:
    """Each command meets the plan that a killed ``plan`` left."""

    project.command("plan", "demo")
    for command in (
        "show-config", "check", "estimate", "analyze", "plot", "plan", "run",
    ):
        project.interrupt_the_plan()
        project.command(command, "demo")
        (project.campaign / ".eqasim-sa" / "transactions" / ".t0a1b2c3d").unlink(
            missing_ok=True
        )


def leftover_archive(project: Project) -> None:
    """Only ``run`` deletes the replaced archive that a killed ``run`` left."""

    project.command("plan", "demo")
    project.command("run", "demo")
    run_id = project.run_files()[0].stem
    archives = project.campaign / "archives"
    shutil.copytree(archives / run_id, archives / f".b{run_id}-0a1b2c3d")
    project.command("plan", "demo")
    project.every_command()


def several_configurations(project: Project) -> None:
    project.configure("calibration", parameters="  a: [5]\n")
    project.command("plan", "demo")
    project.command("estimate", "demo", "--calibration", "calibration")
    project.command("check", "demo", "--calibration", "calibration")
    project.command("plan", "calibration")
    project.command("estimate", "demo", "--calibration", "calibration")
    project.command("run", "calibration")
    for command in ("estimate", "check"):
        project.command(command, "demo", "--calibration", "calibration")
    project.configure(
        "demo", extra="calibration:\n  meta_configs: [calibration.yml]\n"
    )
    for command in ("estimate", "check"):
        project.interrupt_the_plan()
        project.command(command, "demo")
        project.command(command, "demo", "--calibration", "demo")


SITUATIONS: dict[str, Callable[[Project], None]] = {
    function.__name__: function
    for function in (
        valid_campaign,
        absent_plan,
        plan_of_another_context,
        plan_of_other_factors,
        another_machine,
        absent_execution,
        three_problems,
        refused_configuration,
        refused_design,
        interrupted_plan,
        leftover_archive,
        several_configurations,
    )
}


def outputs(situation: str, root: Path) -> list[dict]:
    """What the commands of one situation show, run in the empty ``root``."""

    real_version = importlib.metadata.version

    def frozen_version(name: str) -> str:
        return VERSION if name == "eqasim-sa" else real_version(name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(importlib.metadata, "version", frozen_version)
        project = Project(root.resolve(), patch)
        SITUATIONS[situation](project)
    return project.record


def _write(destination: Path) -> None:
    recorded = {}
    for situation in SITUATIONS:
        with tempfile.TemporaryDirectory() as folder:
            recorded[situation] = outputs(situation, Path(folder))
    destination.write_text(
        json.dumps(recorded, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    _write(Path(sys.argv[1]))
