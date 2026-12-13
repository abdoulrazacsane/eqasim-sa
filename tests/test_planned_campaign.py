"""Opening a planned campaign happens in one module, for every command."""

import ast
import hashlib
import shutil
import time
from dataclasses import replace
from pathlib import Path

import pytest

import eqasim_sa.adapters as adapters
from eqasim_sa.adapters import checks, planned_campaign
from eqasim_sa.adapters.application import (
    analyze_from_meta_config,
    check_from_meta_config,
    plan_from_meta_config,
    run_from_meta_config,
)
from eqasim_sa.adapters.planned_campaign import PlannedCampaign, Use
from eqasim_sa.adapters.worker import Indexed, WorkerBatch
from eqasim_sa.core.run import RunSpec
from tests.conftest import make_symlink
from tests.meta_config_factory import execution, loads, meta_config
from tests.test_campaign_run import _completed_spy_campaign, add_execution, meta_fixture


ADAPTERS = Path(adapters.__file__).parent


def _modules() -> list[tuple[str, ast.Module]]:
    return [
        (path.relative_to(ADAPTERS).as_posix(), ast.parse(path.read_text("utf-8")))
        for path in sorted(ADAPTERS.rglob("*.py"))
    ]


def _imported(tree: ast.Module) -> set[str]:
    """Every module imported anywhere in ``tree``, functions included."""

    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            names.update({base, *(f"{base}.{alias.name}" for alias in node.names)})
    return names


def test_worker_does_not_import_the_application() -> None:
    importers = [
        name
        for name, tree in _modules()
        if any(
            module == "eqasim_sa.adapters.application"
            or (module.startswith(".") and module.endswith("application"))
            for module in _imported(tree)
        )
    ]
    assert importers == []


def test_no_default_hides_a_missing_configuration_field() -> None:
    hidden = []
    for name, tree in _modules():
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("getattr", "hasattr")
                and any(
                    isinstance(item, ast.Name) and item.id == "meta"
                    for item in ast.walk(node.args[0])
                )
            ):
                hidden.append(f"{name}:{node.lineno}")
    assert hidden == []


@pytest.mark.parametrize(
    ("use", "options"),
    [
        (Use.PLAN, {}),
        (Use.RUN, {}),
        (Use.WORKER, {}),
        (Use.INSPECT, {"validate_factors": False}),
        (Use.ANALYZE, {"verify_data": False, "use_sealed_plan": True}),
    ],
)
@pytest.mark.parametrize("deadline", [None, 12.5])
def test_the_use_chooses_how_the_configuration_is_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    use: Use,
    options: dict[str, bool],
    deadline: float | None,
) -> None:
    path = tmp_path / "meta.yml"
    path.write_text("sealed\n", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    meta, seen = meta_config(meta_config_sha256=digest), []
    monkeypatch.setattr(
        planned_campaign,
        "load_meta_config",
        lambda path, **given: seen.append((path, given)) or meta,
    )

    assert PlannedCampaign.open(path, use, deadline).meta is meta
    assert seen == [(path.resolve(), {"deadline": deadline, **options})]


def test_run_refuses_a_configuration_that_changes_while_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "meta.yml"
    path.write_text("sealed\n", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    def load(path: Path, **options: object):  # type: ignore[no-untyped-def]
        path.write_text("changed\n", encoding="utf-8")
        return meta_config(meta_config_sha256=digest)

    monkeypatch.setattr(planned_campaign, "load_meta_config", load)

    with pytest.raises(
        RuntimeError, match="^meta-config changed while preparing execution$"
    ):
        PlannedCampaign.open(path, Use.RUN)


def test_run_refuses_a_configuration_changed_and_changed_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A SLURM worker would refuse, after submission, the digest of other bytes."""

    path, _ = _completed_spy_campaign(tmp_path, monkeypatch)
    marker = sorted((tmp_path / "campaign" / "runs").glob("*.parquet"))[0]
    marker.unlink()
    first, real = path.read_bytes(), planned_campaign.load_meta_config

    def load(path: Path, **options: object):  # type: ignore[no-untyped-def]
        path.write_bytes(first + b"# other bytes\n")
        try:
            return real(path, **options)
        finally:
            path.write_bytes(first)

    with monkeypatch.context() as patch:
        patch.setattr(planned_campaign, "load_meta_config", load)
        with pytest.raises(
            RuntimeError, match="^meta-config changed while preparing execution$"
        ):
            run_from_meta_config(path)

    assert path.read_bytes() == first
    assert not marker.exists()
    assert run_from_meta_config(path)["completed"] == 1


def test_only_run_follows_a_link_to_the_configuration(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    link = tmp_path / "link.yml"
    make_symlink(link, meta)

    assert PlannedCampaign.open(link, Use.RUN).path == meta.resolve()
    with pytest.raises(ValueError, match="^meta-config must not be a symlink$"):
        PlannedCampaign.open(link, Use.PLAN)
    with pytest.raises(FileNotFoundError, match="^meta-config not found: "):
        PlannedCampaign.open(tmp_path / "absent.yml", Use.RUN)


def test_specs_are_read_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, _ = _completed_spy_campaign(tmp_path, monkeypatch)
    sorted((tmp_path / "campaign" / "runs").glob("*.parquet"))[0].unlink()
    real, reads = planned_campaign.load_run_specs, []
    monkeypatch.setattr(
        planned_campaign,
        "load_run_specs",
        lambda *args: reads.append(args[0]) or real(*args),
    )

    campaign = PlannedCampaign.open(path, Use.RUN)
    assert reads == []
    specs = campaign.specs()
    pending = campaign.pending()
    campaign.require_same_machine()

    assert campaign.specs() is specs
    assert len(pending) == 1 and pending[0] in specs
    assert reads == [tmp_path / "campaign" / "plan.parquet"]


def test_check_reads_the_plan_again_to_estimate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plan replaced after its first verification is refused, not trusted."""

    (tmp_path / "first").mkdir()
    (tmp_path / "other").mkdir()
    path, _ = _completed_spy_campaign(tmp_path / "first", monkeypatch)
    other, _, _, _ = meta_fixture(tmp_path / "other")
    plan_from_meta_config(other)

    def replace_plan(*args: object) -> None:
        shutil.copyfile(
            tmp_path / "other" / "campaign" / "plan.parquet",
            tmp_path / "first" / "campaign" / "plan.parquet",
        )

    monkeypatch.setattr(checks, "probe_environment", replace_plan)

    payload = check_from_meta_config(path, (), False)

    failed = {
        item["name"]: item["error"]
        for item in payload["checks"]
        if item["status"] == "failed"
    }
    assert set(failed) == {"diskSpace"}
    assert "mismatch" in failed["diskSpace"]


def test_check_requires_only_the_bytes_that_are_not_stored_yet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = _completed_spy_campaign(tmp_path, monkeypatch)
    campaign = tmp_path / "campaign"
    missing, completed = sorted((campaign / "runs").glob("*.parquet"))
    missing.unlink()
    stored = (campaign / "plan.parquet", completed) + tuple(
        (campaign / "archives" / completed.stem).iterdir()
    )

    payload = check_from_meta_config(path, (), False)

    assert payload["requiredDiskBytes"] > 0
    assert payload["requiredDiskBytes"] == payload["estimatedDiskBytes"] - sum(
        item.stat().st_size for item in stored
    )


def test_check_reads_every_configuration_within_its_time_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = []
    # The target last: the variables that its runs saw are still set for the check.
    for name in ("calibration", "target"):
        (tmp_path / name).mkdir()
        paths.insert(0, _completed_spy_campaign(tmp_path / name, monkeypatch)[0])
    real, deadlines = planned_campaign.load_meta_config, {}

    def load(path: Path, **options):  # type: ignore[no-untyped-def]
        deadlines[path] = options["deadline"]
        return real(path, **options)

    monkeypatch.setattr(planned_campaign, "load_meta_config", load)

    started = time.monotonic()
    payload = check_from_meta_config(paths[0], (paths[1],), False)

    assert payload["status"] == "valid"
    assert list(deadlines) == paths
    assert None not in deadlines.values()
    assert len(set(deadlines.values())) == 1
    assert started + 55 <= deadlines[paths[0]] <= time.monotonic() + 55


def test_campaign_without_execution_block(tmp_path: Path) -> None:
    path, _, _, _ = meta_fixture(tmp_path)

    assert PlannedCampaign.open(path, Use.PLAN).meta.execution is None
    assert plan_from_meta_config(path).status == "created"
    with pytest.raises(ValueError, match="^execution section is required for run$"):
        run_from_meta_config(path)
    checked = {
        item["name"]: item["status"]
        for item in check_from_meta_config(path, (), False)["checks"]
    }
    assert checked == {
        "metaConfig": "passed",
        "sealedPlan": "passed",
        "uniqueConfigSeedPairs": "passed",
        "eqasimEnvironment": "failed",
        "diskSpace": "failed",
    }
    # It reads the plan and stops only at the runs that nobody executed.
    with pytest.raises(ValueError, match="completeness 0 is below threshold"):
        analyze_from_meta_config(path)


def test_a_campaign_without_runs_accepts_any_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _, _, _ = meta_fixture(tmp_path)
    plan_from_meta_config(path)
    monkeypatch.setattr(
        planned_campaign,
        "current_machine_identity",
        lambda *args, **options: pytest.fail("identity compared"),
    )

    PlannedCampaign.open(path, Use.WORKER).require_same_machine()


@pytest.mark.linux_only
def test_worker_keeps_the_order_of_its_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eqasim_sa.adapters.backends.slurm import EqasimSlurmJob

    path = tmp_path / "meta.yml"
    path.write_bytes(b"sealed\n")
    valid = meta_config(campaign_root=tmp_path, execution=execution(backend="slurm"))
    job = EqasimSlurmJob(
        path,
        valid.context_hash,
        hashlib.sha256(b"sealed\n").hexdigest(),
        valid.eqasim_sa_sha256,
    )
    spec = RunSpec("demo", {"config": {}}, 1, valid.context_hash, {})
    # Every configuration has the faults of the next ones too.
    local = replace(valid, execution=execution())
    other = meta_config(
        campaign_root=tmp_path,
        execution=execution(),
        context_descriptor={**valid.context_descriptor, "lockfileSha256": "d" * 64},
    )
    for meta, message in (
        (replace(other, context_hash="0" * 64), "context descriptor does not match"),
        (other, "contextHash changed before remote execution"),
        (local, "remote execution requires execution.backend slurm"),
        (valid, "plan.parquet must be a regular non-symlink file"),
    ):
        loads(monkeypatch, meta)
        with pytest.raises(ValueError, match=f"^{message}"):
            job(WorkerBatch(0, (Indexed(0, spec),)))
    path.write_bytes(b"changed\n")
    with pytest.raises(ValueError, match="changed before remote execution"):
        job(WorkerBatch(0, (Indexed(0, spec),)))


def test_a_slurm_campaign_is_checked_by_its_workers(tmp_path: Path) -> None:
    path, _, _, _ = meta_fixture(tmp_path)
    plan_from_meta_config(path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    add_execution(path, scratch, backend="slurm")

    item = checks._same_machine_item(PlannedCampaign.open(path, Use.INSPECT))

    assert item["status"] == "skipped"
    assert "compared on the compute node" in item["note"]
