"""Data passed between compatibility layers. Never carry a credential value."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelReference:
    model_id: str
    base_url: str
    key_env: str | None
