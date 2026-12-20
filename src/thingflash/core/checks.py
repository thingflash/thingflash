from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Check:
    name: str
    status: str
    detail: str
    hint: str | None = None
    fixable: bool = False
    url: str | None = None
