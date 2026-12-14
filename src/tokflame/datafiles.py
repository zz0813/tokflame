"""Read the TOML data files shipped in `tokflame/data/` (model prices, agent file paths)."""

from __future__ import annotations

import tomllib
from functools import cache
from importlib.resources import files
from typing import Any


@cache
def load_data_file(name: str) -> dict[str, Any]:
    """Parsed contents of `tokflame/data/<name>`; raises if the packaged file is missing."""
    raw = files("tokflame").joinpath("data", name).read_text(encoding="utf-8")
    return tomllib.loads(raw)


def str_tuple(value: object, *, where: str) -> tuple[str, ...]:
    """A list of strings from a data file as a tuple, or a clear error naming the bad entry."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"tokflame data file: {where} must be a list of strings")
    return tuple(value)
