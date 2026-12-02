"""Shared CLI output contracts and quiet runtime imports."""

from __future__ import annotations

import contextlib
import importlib
import sys
from typing import Any

SCHEMA_VERSION = 1


def _cli_error(
    command: str,
    exc: BaseException,
    *,
    schema_version: int = SCHEMA_VERSION,
    **extra: Any,
) -> dict[str, Any]:
    """Return the stable JSON error envelope used by CLI commands.

    ``type`` and ``message`` remain in the nested error object for 1.2 clients;
    the API contract adds ``code`` and ``retryable`` without changing exit codes.
    """

    from .api_contract import build_error_envelope

    payload = build_error_envelope(
        exc,
        command=command,
        schema_version=schema_version,
    )
    payload.update(extra)
    return payload


def _load_module(name: str) -> Any:
    """Keep third-party import chatter away from stdout protocols."""
    with contextlib.redirect_stdout(sys.stderr):
        return importlib.import_module(name)
