from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class NormalizedProviderEvent:
    type: str
    provider: str
    thread_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    raw: Any = None
