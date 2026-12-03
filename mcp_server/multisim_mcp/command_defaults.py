"""Defaults and input limits shared by commands and their runtime implementations."""

from typing import Final

DEFAULT_APPROVAL_TTL_SECONDS: Final = 900
DEFAULT_SEARCH_PLAN_APPROVAL_TTL_SECONDS: Final = 900
DEFAULT_WORKBENCH_API_HOST: Final = "127.0.0.1"
DEFAULT_WORKBENCH_API_PORT: Final = 8787
MAX_MESSAGE_CHARS: Final = 262_144
