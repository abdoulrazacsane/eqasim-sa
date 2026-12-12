"""Names of the files an analysis generation may contain."""

OUTPUT_FILENAMES = frozenset(
    {
        "indicators.parquet",
        "replication-dispersion.parquet",
        "discrete-oat-effects.parquet",
        "canonical-morris-ranking.parquet",
        "canonical-morris-convergence.parquet",
        "canonical-morris-rank-reversals.parquet",
        "noise-floor.parquet",
        "replication-allocation.json",
        "sobol-indices.parquet",
        "sobol-second-order.parquet",
        "sobol-summary.parquet",
        "multiscramble-sobol-indices.parquet",
        "multiscramble-sobol-by-scramble.parquet",
        "multiscramble-sobol-convergence.parquet",
        "multiscramble-sobol-diagnostics.parquet",
        "output-summary.parquet",
        "level-summary.parquet",
        "factor-variance-share.parquet",
        "convergence-evidence.parquet",
        "governed-report.json",
        "captured-run-set.json",
    }
)
