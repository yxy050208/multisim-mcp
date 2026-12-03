"""Hashed artifact manifests for native SPICE batch runs."""

import hashlib
from pathlib import Path

from .eda_core import Artifact, ArtifactSet, CircuitDesign, _derived_identifier


_ARTIFACT_TYPES = {
    ".cir": ("netlist", "text/x-spice"),
    ".csv": ("data", "text/csv"),
    ".log": ("log", "text/plain"),
    ".raw": ("simulation-data", "application/octet-stream"),
    ".out": ("simulation-data", "text/plain"),
    ".txt": ("commands", "text/plain"),
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def simulation_artifact_set(producer: str, design: CircuitDesign, root: Path, paths: list[Path]) -> ArtifactSet:
    artifacts: list[Artifact] = []
    for index, path in enumerate(sorted(paths, key=lambda item: item.name), start=1):
        if not path.is_file():
            continue
        kind, media_type = _ARTIFACT_TYPES.get(path.suffix.casefold(), ("artifact", "application/octet-stream"))
        artifacts.append(
            Artifact(
                artifact_id=_derived_identifier(design.design_id, "simulate", index),
                name=path.name,
                kind=kind,
                location=str(path),
                media_type=media_type,
                size=path.stat().st_size,
                sha256=_sha256(path),
            )
        )
    return ArtifactSet(
        artifact_set_id=_derived_identifier(design.design_id, "simulate", hashlib.sha256(str(root).encode()).hexdigest()[:12]),
        design_id=design.design_id,
        producer=producer,
        artifacts=tuple(artifacts),
        metadata={"output_directory": str(root), "storage_location": str(root)},
    )
