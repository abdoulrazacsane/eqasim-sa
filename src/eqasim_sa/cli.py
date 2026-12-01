"""Define the command-line interface and its JSON response envelope."""

import argparse
import importlib.metadata
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from eqasim_sa.adapters.project_file import (
    PROJECT_FILE,
    create_project_file,
    init_command,
    load_project_file,
    missing_file_message,
)
from eqasim_sa.core.run import RunSpec, run_one
from eqasim_sa.utils import platform

EQASIM_PARAMETERS = {"sampling_rate", "hts", "income_assignation_method"}
PUBLIC_COMMANDS = (
    "init",
    "show-config",
    "plan",
    "run",
    "estimate",
    "check",
    "analyze",
    "plot",
)


def installed_version() -> str:
    """The installed eqasim-sa version, or ``unknown`` without package metadata."""

    try:
        return importlib.metadata.version("eqasim-sa")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


class _VersionAction(argparse.Action):
    """Like argparse's version action, but reads the version only when used."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):  # type: ignore[no-untyped-def]
        super().__init__(option_strings, dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[no-untyped-def]
        print(f"{parser.prog} {installed_version()}")
        parser.exit()


def emit(payload: dict) -> None:
    """Print one JSON response: a single line with sorted keys, as every
    command does."""

    print(json.dumps(payload, sort_keys=True, allow_nan=False))


USAGE_EXAMPLE = f"""\
Run eqasim-sa from your eqasim folder, next to its project file {PROJECT_FILE}
(or pass --config FILE before the command). Without one, the first
'uv run eqasim-sa init' creates it from a commented template; edit it, then
run init again. A minimal {PROJECT_FILE}:

  study: ../my-study
  data_path: ../eqasim-data

Then, for example:

  uv run eqasim-sa init
  uv run eqasim-sa plan 00-calibration
  uv run eqasim-sa run 00-calibration
  uv run eqasim-sa plan 01-grid
  uv run eqasim-sa check 01-grid
  uv run eqasim-sa estimate 01-grid
  uv run eqasim-sa run 01-grid
  uv run eqasim-sa analyze 01-grid
  uv run eqasim-sa plot 01-grid

NAME is a configuration of <study>/configs/, given with or without .yml.
"""
INIT_EPILOG = f"""\
Example, from the eqasim folder: uv run eqasim-sa init

Without {PROJECT_FILE} (or the file given with --config), init only creates it
from a commented template (status projectFileCreated) and stops: check the
paths in it, then run init again. It never replaces an existing file.

Keys of {PROJECT_FILE} (relative paths are read from its folder, the eqasim
folder, which is the model root):

  study: ../my-study          required; the study folder, created by init;
                              its name prefixes the campaign names
  data_path: ../eqasim-data   required; the eqasim input data
  model_config: config.yml    optional; the eqasim configuration
                              (default: config.yml)
  scratch: ../scratch         optional; local scratch, created when absent
                              (default: <study>/scratch)
  invocation: [uv, run, --locked, python, -m, synpp]
                              optional; the synpp command (this default)

The study manifest hashes the complete data tree. A rerun keeps your edits,
recreates missing generated files, and refuses a project file value that
differs from what the starters record.
"""
NAME_HELP = (
    "configuration of <study>/configs/, with or without .yml (for example 01-grid)"
)


def _add_name(command: argparse.ArgumentParser) -> None:
    command.add_argument("name", metavar="NAME", help=NAME_HELP)


def _add_calibration(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--calibration",
        action="append",
        default=[],
        metavar="NAME",
        help=(
            "resource-calibration configuration of <study>/configs/, used in "
            "addition to the calibration.meta_configs of NAME; repeat for several"
        ),
    )


def parser() -> argparse.ArgumentParser:
    """Build the argument parser for every installed command."""

    result = argparse.ArgumentParser(
        prog="eqasim-sa",
        description="Sensitivity-analysis runner for eqasim pipelines.",
        epilog=USAGE_EXAMPLE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    result.add_argument(
        "--version", action=_VersionAction, help="print the installed version and exit"
    )
    # dest differs from the --config of the internal fake-run command.
    result.add_argument(
        "--config",
        dest="project_file",
        type=Path,
        default=Path(PROJECT_FILE),
        metavar="FILE",
        help=f"project file (default: ./{PROJECT_FILE} in the current directory)",
    )
    # The internal commands fake-run and eqasim-run are left out of the usage
    # line (explicit metavar) and of the command list in --help (they are added
    # without help=, so argparse lists no entry for them).
    commands = result.add_subparsers(
        dest="command", metavar="{" + ",".join(PUBLIC_COMMANDS) + "}"
    )
    init = commands.add_parser(
        "init",
        help="create a complete sensitivity-analysis project",
        description=(
            "Create the study the project file names (starter meta-configurations,\n"
            "a README, and the data manifest), without planning or executing any\n"
            "campaign. Every input comes from the project file, by default\n"
            f"{PROJECT_FILE} in the current directory."
        ),
        epilog=INIT_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    init.add_argument(
        "--regenerate-data-manifest",
        action="store_true",
        help="rebuild and atomically replace <study>/manifest.json",
    )
    show = commands.add_parser(
        "show-config",
        help="show the complete meta-config with defaults applied",
    )
    _add_name(show)
    plan = commands.add_parser("plan", help="seal a deterministic experiment plan")
    _add_name(plan)
    run = commands.add_parser("run", help="execute every unique run in a sealed plan")
    _add_name(run)
    estimate = commands.add_parser(
        "estimate", help="estimate the compute time and disk space of a planned campaign"
    )
    _add_name(estimate)
    _add_calibration(estimate)
    check = commands.add_parser("check", help="check a planned campaign before running it")
    _add_name(check)
    _add_calibration(check)
    check.add_argument(
        "--smoke",
        action="store_true",
        help="also execute two temporary real eqasim runs (sampling_rate 0.001)",
    )
    analyze = commands.add_parser(
        "analyze", help="compute indicators and sensitivity results from run archives"
    )
    _add_name(analyze)
    analyze.add_argument(
        "--descriptive-only",
        action="store_true",
        help="publish non-inferential descriptive outputs from completed runs",
    )
    plot = commands.add_parser(
        "plot", help="draw the figures valid for the published analysis"
    )
    _add_name(plot)
    plot.add_argument(
        "--figure",
        action="append",
        default=[],
        metavar="FIGURE",
        help="draw only this figure; repeat for several (default: every valid figure)",
    )
    fake = commands.add_parser("fake-run")
    fake.add_argument("--campaign-root", type=Path, required=True)
    fake.add_argument("--campaign", required=True)
    fake.add_argument("--config", type=Path, required=True)
    fake.add_argument("--seed", type=int, required=True)
    fake.add_argument("--expected-context-hash", required=True)
    fake.add_argument("--current-context-hash", required=True)
    fake.add_argument("--workdir", type=Path, required=True)
    eqasim = commands.add_parser("eqasim-run")
    eqasim.add_argument("--campaign-root", type=Path, required=True)
    eqasim.add_argument("--campaign", required=True)
    eqasim.add_argument("--config-yaml", type=Path, required=True)
    eqasim.add_argument("--eqasim-root", type=Path, required=True)
    eqasim.add_argument("--invocation-json", required=True)
    eqasim.add_argument("--scratch", type=Path, required=True)
    eqasim.add_argument("--seed", type=int, required=True)
    eqasim.add_argument("--expected-context-hash", required=True)
    eqasim.add_argument("--current-context-hash", required=True)
    eqasim.add_argument(
        "--outputs-json",
        required=True,
        help='declared outputs as {"name": {"file": ..., "separator": ...}}',
    )
    return result


def dispatch(
    simulator: Any,
    backend: Any,
    eqasim_factory: Any = None,
    plan_factory: Any = None,
    run_factory: Any = None,
    estimate_factory: Any = None,
    check_factory: Any = None,
    init_factory: Any = None,
    analyze_factory: Any = None,
    show_config_factory: Any = None,
    plot_factory: Any = None,
    project_factory: Any = load_project_file,
) -> int:
    """Dispatch one parsed command and emit its stable JSON response.

    Public commands read the project file (``--config``, by default
    ``./eqasim-sa.yml``) and name a configuration of ``<study>/configs/``;
    ``project_factory`` loads that file. The internal commands do not read it.
    """

    arguments = parser().parse_args()
    if arguments.command is None:
        parser().print_help()
        return 0

    def meta_config() -> Path:
        return project_factory(arguments.project_file).meta_config(arguments.name)

    def meta_configs() -> tuple[Path, tuple[Path, ...]]:
        project = project_factory(arguments.project_file)
        return project.meta_config(arguments.name), tuple(
            project.meta_config(name) for name in arguments.calibration
        )

    if arguments.command == "show-config":
        try:
            if show_config_factory is None:
                raise RuntimeError("show-config adapter is not configured")
            text = show_config_factory(meta_config())
            buffer = getattr(sys.stdout, "buffer", None)
            if buffer is None:
                print(text, end="")
            else:
                sys.stdout.flush()
                buffer.write(text.encode("utf-8"))
                buffer.flush()
            return 0
        except Exception as error:
            print(
                str(error).strip() or error.__class__.__name__, file=sys.stderr
            )
            return 1
    if arguments.command == "init":
        started = time.monotonic()
        given = arguments.project_file
        empty = {
            "status": "failed",
            "initVersion": 4,
            "projectName": None,
            "projectFile": str(given),
            "manifest": None,
            "readme": None,
            "metaConfigs": {
                method: None
                for method in ("calibration", "grid", "discrete_oat", "sobol")
            },
            "restored": [],
            "kept": [],
            "next": None,
            "elapsedSeconds": 0.0,
            "error": None,
        }
        try:
            if init_factory is None:
                raise RuntimeError("init adapter is not configured")
            # As the loader sees it: `..` removed as written, then links
            # followed. A link to nothing is left to the loader, which refuses it.
            path = Path(os.path.abspath(given))
            if not path.exists() and not platform.is_link(path):
                if arguments.regenerate_data_manifest:
                    raise FileNotFoundError(
                        f"{missing_file_message(given)} Run {init_command(given)} "
                        "without --regenerate-data-manifest first: it creates "
                        f"{given} from a commented template."
                    )
                create_project_file(given)
                emit(
                    {
                        **empty,
                        "status": "projectFileCreated",
                        "next": (
                            f"check the paths in {given}, then run again: "
                            f"{init_command(given)}"
                        ),
                        "elapsedSeconds": time.monotonic() - started,
                    }
                )
                return 0
            project = project_factory(arguments.project_file)
            empty["projectName"] = project.name
            payload = init_factory(project, arguments.regenerate_data_manifest)
            emit(payload)
            return 0
        except (Exception, KeyboardInterrupt) as error:
            message = re.sub(
                r"(?<![A-Za-z0-9_.-])/(?:[^\s:;,]+)",
                "<path>",
                str(error).strip() or error.__class__.__name__,
            )
            failed = {
                **empty,
                "elapsedSeconds": time.monotonic() - started,
                "error": message,
            }
            emit(failed)
            return 130 if isinstance(error, KeyboardInterrupt) else 1
    if arguments.command == "plan":
        try:
            if plan_factory is None:
                raise RuntimeError("plan adapter is not configured")
            result = plan_factory(meta_config())
            payload = {
                "status": result.status,
                "path": str(result.path),
                "designPositions": result.design_positions,
                "uniqueRuns": result.unique_runs,
                "contextHash": result.context_hash,
                "error": None,
            }
            emit(payload)
            return 0
        except Exception as error:
            message = str(error).strip() or error.__class__.__name__
            emit(
                {
                    "status": "failed",
                    "path": None,
                    "designPositions": 0,
                    "uniqueRuns": 0,
                    "contextHash": None,
                    "error": message,
                }
            )
            return 1
    if arguments.command == "run":
        empty = {
            "status": "failed",
            "total": 0,
            "completed": 0,
            "skipped": 0,
            "failed": 0,
            "failures": [],
        }
        try:
            if run_factory is None:
                raise RuntimeError("run adapter is not configured")
            payload = run_factory(meta_config())
            emit(payload)
            return 0 if payload["status"] == "completed" else 1
        except Exception as error:
            message = str(error).strip() or error.__class__.__name__
            emit({**empty, "error": message})
            return 1
    if arguments.command == "estimate":
        empty = {
            "status": "failed",
            "estimateVersion": 2,
            "method": None,
            "formula": None,
            "formulaInputs": None,
            "designPositions": None,
            "runs": None,
            "calibrationRuns": None,
            "meanDurationSeconds": None,
            "meanDurableBytesPerRun": None,
            "estimatedComputeHours": None,
            "estimatedDiskBytes": None,
            "workers": None,
            "observedScratchBytesPerWorker": None,
            "estimatedScratchBytes": None,
        }
        try:
            if estimate_factory is None:
                raise RuntimeError("estimate adapter is not configured")
            payload = estimate_factory(*meta_configs())
            emit(payload)
            return 0
        except Exception as error:
            message = str(error).strip() or error.__class__.__name__
            emit({**empty, "error": message})
            return 1
    if arguments.command == "check":
        try:
            if check_factory is None:
                raise RuntimeError("check adapter is not configured")
            payload = check_factory(*meta_configs(), arguments.smoke)
        except Exception as error:
            message = re.sub(
                r"(?<![A-Za-z0-9_.-])/(?:[^\s:;,]+)",
                "<path>",
                str(error).strip() or error.__class__.__name__,
            )
            payload = {
                "status": "invalid",
                "checkVersion": 2,
                "elapsedSeconds": 0.0,
                "checks": [],
                "estimatedDiskBytes": None,
                "requiredDiskBytes": None,
                "freeDiskBytes": None,
                "missingDiskBytes": None,
                "estimatedScratchBytes": None,
                "freeScratchBytes": None,
                "missingScratchBytes": None,
                "error": message,
            }
        emit(payload)
        return 0 if payload["status"] == "valid" else 1
    if arguments.command == "analyze":
        empty = {
            "status": "failed",
            "path": None,
            "runs": 0,
            "indicators": 0,
            "values": 0,
            "completionRate": None,
            "expected": 0,
            "completed": 0,
            "missing": 0,
            "failed": 0,
            "dispersionPath": None,
            "sensitivityMethod": None,
            "sensitivityPath": None,
            "convergencePath": None,
            "rankReversalsPath": None,
            "byScramblePath": None,
            "diagnosticsPath": None,
            "noiseFloorPath": None,
            "replicationAllocationPath": None,
            "outputSummaryPath": None,
            "convergenceEvidencePath": None,
            "governedReportPath": None,
            "inferenceStatus": None,
            "analyses": {},
            "warnings": [],
        }
        try:
            if analyze_factory is None:
                raise RuntimeError("analyze adapter is not configured")
            path = meta_config()
            payload = (
                analyze_factory(path, descriptive_only=True)
                if arguments.descriptive_only
                else analyze_factory(path)
            )
            emit(payload)
            return 0
        except (Exception, KeyboardInterrupt) as error:
            message = str(error).strip() or error.__class__.__name__
            emit({**empty, "error": message})
            return 130 if isinstance(error, KeyboardInterrupt) else 1
    if arguments.command == "plot":
        try:
            if plot_factory is None:
                raise RuntimeError("plot adapter is not configured")
            payload = plot_factory(meta_config(), tuple(arguments.figure))
            emit(payload)
            return 0
        except (Exception, KeyboardInterrupt) as error:
            print(
                str(error).strip() or error.__class__.__name__, file=sys.stderr
            )
            return 130 if isinstance(error, KeyboardInterrupt) else 1
    try:
        if arguments.command == "fake-run":
            config = json.loads(arguments.config.read_text(encoding="utf-8"))
            workdir = arguments.workdir
        else:
            if eqasim_factory is None:
                raise RuntimeError("eqasim adapter is not configured")
            simulator, config, workdir = eqasim_factory(arguments)
        if not isinstance(config, dict):
            raise TypeError("configuration root must be an object")
        nested = config.get("config", {})
        if not isinstance(nested, dict):
            raise TypeError("configuration block 'config' must be an object")
    except Exception as error:
        emit({"runId": "", "status": "failed", "error": str(error)})
        return 1
    retained_parameters = (
        nested.keys() if arguments.command == "fake-run" else EQASIM_PARAMETERS
    )
    parameters = {
        key: value
        for key, value in nested.items()
        if key in retained_parameters and isinstance(value, (bool, int, float, str))
    }
    spec = RunSpec(
        arguments.campaign,
        config,
        arguments.seed,
        arguments.expected_context_hash,
        parameters,
    )
    result = run_one(
        spec,
        simulator,
        backend,
        arguments.campaign_root,
        workdir,
        arguments.current_context_hash,
    )
    emit(
        {
            "runId": result.run_id,
            "status": result.status,
            "error": result.error,
        }
    )
    return 0 if result.status in {"completed", "skipped"} else 1
