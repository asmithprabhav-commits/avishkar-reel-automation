"""Provider interfaces shared by offline, fake and live adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class PaidResult:
    data: bytes
    suffix: str  # ".png", ".mp4", ".wav", ".json"
    cost_cents: int | None = None  # actual cost if the vendor reports it
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Submitted:
    """Async vendors return a task ID; sync vendors return the result directly."""

    task_id: str | None = None
    result: PaidResult | None = None


class PaidProvider(Protocol):
    name: str  # e.g. "runway:gen4_turbo"
    paid: bool

    def estimate_cents(self, request: dict) -> int | None: ...

    def submit(self, request: dict) -> Submitted:
        """Raise ProviderRejected if definitely not accepted; ProviderAmbiguous if unsure."""

    def poll(self, task_id: str) -> PaidResult | None:
        """None while pending. Raise ProviderTaskFailed on vendor-side failure."""
