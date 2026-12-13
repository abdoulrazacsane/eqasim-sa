"""Verified, read-only access to the published analysis generation."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa

from eqasim_sa.core.analysis_publication import MANIFEST_VERSION
from eqasim_sa.core.campaign_folder import ANALYSIS_DIRECTORY
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.utils.arrow import read_parquet

GENERATION_ID = re.compile(r"[0-9a-f]{64}")
MANIFEST_NAME = "analysis-generation.json"
MANIFEST_LAYOUT = "immutable-generation-v1"


@dataclass(frozen=True)
class PublishedAnalysis:
    campaign_root: Path
    generation_id: str
    method: str
    seed_role: str
    inference_status: str | None
    governed_report: dict
    outputs: Mapping[str, Path]
    _sha256: Mapping[str, str]

    def source_sha256(self, role: str) -> str:
        """The sha256 the manifest records for a published output (read-only)."""
        if role not in self._sha256:
            raise KeyError(f"analysis generation publishes no {role!r} output")
        return self._sha256[role]

    def table(self, role: str) -> pa.Table:
        """Read a published table, parsing the very bytes whose sha256 matched."""
        if role not in self.outputs:
            raise KeyError(f"analysis generation publishes no {role!r} output")
        data = _verified_bytes(role, self.outputs[role], self._sha256[role])
        return read_parquet(pa.BufferReader(data))

    def document(self, role: str) -> dict:
        """Read a published JSON document, parsing the bytes whose sha256 matched."""
        if role not in self.outputs:
            raise KeyError(f"analysis generation publishes no {role!r} output")
        data = _verified_bytes(role, self.outputs[role], self._sha256[role])
        return json.loads(data)


def _verified_bytes(role: str, path: Path, expected: str) -> bytes:
    data = path.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(
            f"{role} sha256 mismatch: manifest {expected}, file {actual} ({path})"
        )
    return data


def _recorded_method(manifest: dict) -> str | None:
    try:
        method = manifest["provenance"]["analysisOptions"]["method"]
    except (KeyError, TypeError):
        return None
    return method if isinstance(method, str) and method in METHODS else None


def _version_8_advice(method: str) -> str:
    # These plans seal the sha256 of eqasim-sa itself, and analyze refuses them
    # with any other eqasim-sa.
    if method in {"canonical_morris", "multiscramble_sobol"}:
        return (
            f"a {method} plan can only be analyzed by the eqasim-sa that made it: "
            "make a new plan in a new campaign_root, then run and analyze it"
        )
    # analyze refuses the execution evidence that 0.5.0 and earlier recorded.
    return (
        "rerun analyze; if the runs were made by eqasim-sa 0.5.0 or earlier, "
        "make a new plan in a new campaign_root, then run and analyze it"
    )


def load_published_analysis(campaign_root: Path) -> PublishedAnalysis:
    campaign_root = Path(campaign_root).resolve()
    manifest_path = campaign_root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"no {MANIFEST_NAME} in {campaign_root}: run `eqasim-sa analyze` first"
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    method = _recorded_method(manifest)
    if manifest.get("version") == 8 and method is not None:
        raise ValueError(
            "unsupported analysis manifest: version 8 was written by an earlier "
            f"eqasim-sa; {_version_8_advice(method)}"
        )
    if (
        manifest.get("version") != MANIFEST_VERSION
        or manifest.get("layout") != MANIFEST_LAYOUT
    ):
        raise ValueError(
            "unsupported analysis manifest: expected version "
            f"{MANIFEST_VERSION} and layout {MANIFEST_LAYOUT!r}, got "
            f"version {manifest.get('version')!r} and layout "
            f"{manifest.get('layout')!r}"
        )
    generation_id = manifest.get("generationId")
    # Same rule as analysis_publication: the id later names a directory that
    # plot renames and deletes, so it must be exactly a lowercase sha256.
    if type(generation_id) is not str or GENERATION_ID.fullmatch(generation_id) is None:
        raise ValueError(
            f"unsupported analysis manifest: invalid generationId {generation_id!r}"
        )
    generation_root = (
        campaign_root / ANALYSIS_DIRECTORY / "generations" / generation_id
    ).resolve()
    outputs: dict[str, Path] = {}
    hashes: dict[str, str] = {}
    for role, entry in manifest["outputs"].items():
        path = (campaign_root / entry["path"]).resolve()
        if not path.is_relative_to(generation_root):
            raise ValueError(
                f"unsupported analysis manifest: {role} path {entry['path']!r} is not "
                f"inside {ANALYSIS_DIRECTORY}/generations/{generation_id}/"
            )
        outputs[role] = path
        hashes[role] = entry["sha256"]
    if "governedReport" not in outputs:
        raise ValueError("analysis manifest publishes no governedReport")
    report = json.loads(
        _verified_bytes("governedReport", outputs["governedReport"], hashes["governedReport"])
    )
    options = manifest["provenance"]["analysisOptions"]
    return PublishedAnalysis(
        campaign_root=campaign_root,
        generation_id=generation_id,
        method=options["method"],
        seed_role=options["seedRole"],
        inference_status=manifest.get("inferenceStatus"),
        governed_report=report,
        outputs=outputs,
        _sha256=hashes,
    )
