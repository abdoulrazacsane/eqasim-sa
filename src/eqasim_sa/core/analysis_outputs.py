"""Catalogue of the outputs an analysis generation may contain."""

from typing import Mapping

from eqasim_sa.core.figures.catalogue import METHODS


def _same_file(filename: str, *methods: str) -> dict[str, str]:
    return dict.fromkeys(methods, filename)


# role -> method -> file name. A method publishes no other role, and may leave
# one out (an incomplete campaign, a canonical Morris production...).
_OUTPUTS: Mapping[str, Mapping[str, str]] = {
    "indicators": _same_file("indicators.parquet", *METHODS),
    "outputSummary": _same_file("output-summary.parquet", *METHODS),
    "dispersion": _same_file(
        "replication-dispersion.parquet", "grid", "discrete_oat", "canonical_morris"
    ),
    "sensitivity": {
        "discrete_oat": "discrete-oat-effects.parquet",
        "canonical_morris": "canonical-morris-ranking.parquet",
        "sobol": "sobol-indices.parquet",
        "multiscramble_sobol": "multiscramble-sobol-indices.parquet",
    },
    "convergence": {
        "canonical_morris": "canonical-morris-convergence.parquet",
        "multiscramble_sobol": "multiscramble-sobol-convergence.parquet",
    },
    "rankReversals": {"canonical_morris": "canonical-morris-rank-reversals.parquet"},
    "noiseFloor": {"canonical_morris": "noise-floor.parquet"},
    "replicationAllocation": {"canonical_morris": "replication-allocation.json"},
    "secondOrder": {"sobol": "sobol-second-order.parquet"},
    "sobolSummary": {"sobol": "sobol-summary.parquet"},
    "byScramble": {"multiscramble_sobol": "multiscramble-sobol-by-scramble.parquet"},
    "diagnostics": {"multiscramble_sobol": "multiscramble-sobol-diagnostics.parquet"},
    "levelSummary": _same_file(
        "level-summary.parquet", "grid", "sobol", "multiscramble_sobol"
    ),
    "varianceShare": _same_file(
        "factor-variance-share.parquet", "grid", "sobol", "multiscramble_sobol"
    ),
    "convergenceEvidence": _same_file(
        "convergence-evidence.parquet", "canonical_morris", "multiscramble_sobol"
    ),
    "governedReport": _same_file("governed-report.json", *METHODS),
    "capturedRunSet": _same_file("captured-run-set.json", *METHODS),
}

OUTPUT_FILENAMES = frozenset(
    filename for files in _OUTPUTS.values() for filename in files.values()
)


def output_filename(role: str, method: str) -> str:
    """The file name of the output ``role`` of ``method``."""

    try:
        return _OUTPUTS[role][method]
    except KeyError:
        raise ValueError(
            f"no analysis output {role!r} for method {method!r}"
        ) from None


def analyze_payload(status: str, **values: object) -> dict:
    """The JSON of ``eqasim-sa analyze``: one shape, whatever the outcome.

    Every key starts at its value for a failure; ``values`` overrides them and
    an unknown key is a ``TypeError``. ``outputs`` maps each published role to
    the absolute path of its file.
    """

    payload: dict = {
        "status": status,
        "outputs": {},
        "runs": 0,
        "indicators": 0,
        "values": 0,
        "completionRate": None,
        "expected": 0,
        "completed": 0,
        "missing": 0,
        "failed": 0,
        "sensitivityMethod": None,
        "inferenceStatus": None,
        "analyses": {},
        "warnings": [],
        "error": None,
    }
    unknown = sorted(set(values) - set(payload))
    if unknown:
        raise TypeError(f"unknown analyze payload keys: {', '.join(unknown)}")
    payload.update(values)
    return payload
