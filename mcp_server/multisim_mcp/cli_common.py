"""Shared CLI input, output and runtime import helpers."""

from __future__ import annotations

import contextlib
import importlib
import sys
from pathlib import Path
from typing import Any

from .command_defaults import MAX_MESSAGE_CHARS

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


def _read_bounded_utf8(path: str, field_name: str) -> str:
    source = Path(path).expanduser().resolve()
    try:
        with source.open("rb") as handle:
            raw = handle.read(MAX_MESSAGE_CHARS * 4 + 1)
    except OSError as exc:
        raise ValueError(f"cannot read {field_name}: {exc}") from exc
    if len(raw) > MAX_MESSAGE_CHARS * 4:
        raise ValueError(f"{field_name} exceeds the size limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError(f"{field_name} must be UTF-8") from exc
    if len(text) > MAX_MESSAGE_CHARS:
        raise ValueError(f"{field_name} exceeds the size limit")
    return text
