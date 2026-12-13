import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.figures.published import load_published_analysis
from eqasim_sa.core.methods.grid import GridOptions
from tests.test_analyze import _age_indicator
from tests.test_governed_reporting import _grid_with_duplicate_positions


def _published(tmp_path: Path) -> Path:
    root = _grid_with_duplicate_positions(tmp_path)
    analyze(
        root,
        (_age_indicator(),),
        campaign="test",
        completeness_threshold=1.0,
        method="grid",
        options=GridOptions(),
    )
    return root


@pytest.mark.usefixtures("synthetic_indicator")
def test_loads_grid_generation(tmp_path: Path) -> None:
    root = _published(tmp_path)

    published = load_published_analysis(root)

    assert published.method == "grid"
    assert published.seed_role == "replication"
    assert published.inference_status == "demonstration_noninferential"
    assert {"outputSummary", "dispersion", "governedReport", "indicators"} <= set(
        published.outputs
    )
    assert published.governed_report["claimAuthorized"] is False
    assert all(path.is_absolute() for path in published.outputs.values())
    assert published.table("outputSummary").num_rows > 0
    with pytest.raises(KeyError, match="noSuchRole"):
        published.table("noSuchRole")


def test_missing_manifest_says_run_analyze(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="run `eqasim-sa analyze` first"):
        load_published_analysis(tmp_path)


@pytest.mark.usefixtures("synthetic_indicator")
def test_tampered_table_is_refused(tmp_path: Path) -> None:
    root = _published(tmp_path)
    published = load_published_analysis(root)
    path = published.outputs["outputSummary"]
    table = pq.read_table(path)
    pq.write_table(table.slice(0, max(table.num_rows - 1, 0)), path)

    with pytest.raises(ValueError, match="outputSummary.*sha256"):
        published.table("outputSummary")


@pytest.mark.usefixtures("synthetic_indicator")
def test_tampered_governed_report_is_refused(tmp_path: Path) -> None:
    root = _published(tmp_path)
    path = load_published_analysis(root).outputs["governedReport"]
    path.write_text(path.read_text() + " ")

    with pytest.raises(ValueError, match="governedReport.*sha256"):
        load_published_analysis(root)


@pytest.mark.usefixtures("synthetic_indicator")
@pytest.mark.parametrize(("key", "value"), [("version", 7), ("layout", "mutable-v0")])
def test_wrong_manifest_is_refused(tmp_path: Path, key: str, value: object) -> None:
    root = _published(tmp_path)
    manifest = root / "analysis-generation.json"
    data = json.loads(manifest.read_text())
    data[key] = value
    manifest.write_text(json.dumps(data))

    with pytest.raises(ValueError, match="unsupported analysis manifest"):
        load_published_analysis(root)


@pytest.mark.usefixtures("synthetic_indicator")
def test_version_8_manifest_is_refused_with_advice(tmp_path: Path) -> None:
    root = _published(tmp_path)
    manifest = root / "analysis-generation.json"
    data = json.loads(manifest.read_text())
    data["version"] = 8
    # The run markers of eqasim-sa 0.5.0 and earlier are refused by analyze.
    rerun = r"rerun analyze.*runs were made by eqasim-sa 0\.5\.0 or earlier.*new plan"
    for method, advice in (
        ("grid", rerun),
        ("discrete_oat", rerun),
        ("sobol", rerun),
        ("canonical_morris", "new plan"),
        ("multiscramble_sobol", "new plan"),
    ):
        data["provenance"]["analysisOptions"]["method"] = method
        manifest.write_text(json.dumps(data))
        with pytest.raises(ValueError, match=f"unsupported.*version 8.*{advice}"):
            load_published_analysis(root)


@pytest.mark.usefixtures("synthetic_indicator")
@pytest.mark.parametrize(
    "provenance",
    [None, {}, {"analysisOptions": {}}, {"analysisOptions": {"method": ["grid"]}}],
)
def test_version_8_manifest_without_a_method_is_refused(
    tmp_path: Path, provenance: object
) -> None:
    root = _published(tmp_path)
    manifest = root / "analysis-generation.json"
    data = json.loads(manifest.read_text())
    data.update(version=8, provenance=provenance)
    manifest.write_text(json.dumps(data))

    with pytest.raises(ValueError, match="unsupported analysis manifest.*got version 8"):
        load_published_analysis(root)


@pytest.mark.usefixtures("synthetic_indicator")
def test_document_reads_verified_json_and_refuses_tampering(tmp_path: Path) -> None:
    root = _published(tmp_path)
    published = load_published_analysis(root)
    assert published.document("governedReport")["claimAuthorized"] is False
    with pytest.raises(KeyError, match="noSuchRole"):
        published.document("noSuchRole")
    path = published.outputs["governedReport"]
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="governedReport.*sha256"):
        published.document("governedReport")


@pytest.mark.usefixtures("synthetic_indicator")
@pytest.mark.parametrize("generation_id", ["../analysis", "A" * 64, "0" * 63, 7])
def test_unsafe_generation_id_is_refused(tmp_path: Path, generation_id) -> None:
    # The id names the figures directory that plot renames and deletes.
    root = _published(tmp_path)
    manifest = root / "analysis-generation.json"
    data = json.loads(manifest.read_text())
    data["generationId"] = generation_id
    manifest.write_text(json.dumps(data))

    with pytest.raises(ValueError, match="unsupported analysis manifest: .*generationId"):
        load_published_analysis(root)


@pytest.mark.usefixtures("synthetic_indicator")
def test_output_outside_its_generation_is_refused(tmp_path: Path) -> None:
    root = _published(tmp_path)
    manifest = root / "analysis-generation.json"
    data = json.loads(manifest.read_text())
    entry = data["outputs"]["outputSummary"]
    outside = root / "output-summary.parquet"
    outside.write_bytes((root / entry["path"]).read_bytes())
    entry["path"] = "output-summary.parquet"
    manifest.write_text(json.dumps(data))

    with pytest.raises(ValueError, match="unsupported analysis manifest: outputSummary"):
        load_published_analysis(root)
