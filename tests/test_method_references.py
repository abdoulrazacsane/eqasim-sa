"""Every method still produces its frozen plan and analysis tables."""

import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

from eqasim_sa.utils.arrow import read_parquet
from tests.method_references import (
    CASES,
    REFERENCES,
    analyzed_tables,
    fixed_software,
    frozen_plan,
    plan_document,
    publication_document,
    sealed_plan,
)


def _assert_same_table(actual: pa.Table, expected: pa.Table, role: str) -> None:
    assert actual.schema.equals(expected.schema, check_metadata=True), role
    assert actual.num_rows == expected.num_rows, role
    for name in expected.column_names:
        left, right = actual[name].to_pylist(), expected[name].to_pylist()
        if not pa.types.is_floating(expected.schema.field(name).type):
            assert left == right, f"{role}.{name}"
            continue
        missing = [value is None for value in right]
        assert [value is None for value in left] == missing, f"{role}.{name}"
        np.testing.assert_allclose(
            [value for value in left if value is not None],
            [value for value in right if value is not None],
            rtol=1e-12,
            atol=1e-12,
            equal_nan=True,
            err_msg=f"{role}.{name}",
        )


def _assert_reference_tables(tables: dict[str, pa.Table], case: str) -> None:
    expected = {
        path.stem: read_parquet(path) for path in (REFERENCES / case).glob("*.parquet")
    }
    assert expected and set(tables) == set(expected)
    for role, table in expected.items():
        _assert_same_table(tables[role], table, role)


@pytest.mark.parametrize("case", CASES)
def test_sealed_plan_is_unchanged(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed_software(monkeypatch)

    document = plan_document(sealed_plan(tmp_path / "campaign", case))

    expected = (REFERENCES / case / "plan.json").read_text(encoding="utf-8")
    actual_plan, expected_plan = json.loads(document), json.loads(expected)
    for part in ("metadata", "columns", "rows"):
        assert actual_plan[part] == expected_plan[part], part
    # The text also tells 1 from 1.0.
    assert document == expected


@pytest.mark.parametrize("case", CASES)
def test_analysis_tables_are_unchanged(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed_software(monkeypatch)

    _assert_reference_tables(analyzed_tables(tmp_path / "campaign", case), case)

    expected_publication = REFERENCES / case / "publication.json"
    assert publication_document(tmp_path / "campaign") == expected_publication.read_text(
        encoding="utf-8"
    )


def test_a_structured_sobol_plan_written_earlier_is_analyzed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``analyze`` refused this plan when its ``plan.json`` was frozen."""

    case = "sobol-structured"
    fixed_software(monkeypatch)
    plan = frozen_plan(case)
    expected = (REFERENCES / case / "plan.json").read_text(encoding="utf-8")
    assert plan_document(plan) == expected

    _assert_reference_tables(analyzed_tables(tmp_path / "campaign", case, plan), case)


def test_every_reference_belongs_to_a_case() -> None:
    folders = {path.name for path in REFERENCES.iterdir() if path.is_dir()}
    assert folders == set(CASES)
