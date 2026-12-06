"""Error types. Every user-facing failure carries a short actionable message."""

from __future__ import annotations


class ReelgenError(Exception):
    """Base error; ``hint`` tells the operator what to do next."""

    exit_code = 1

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


class InputValidationError(ReelgenError):
    exit_code = 2


class FidelityError(ReelgenError):
    """Script words changed, or notes draft added/missed facts."""

    exit_code = 3


class DurationError(ReelgenError):
    """Narration cannot fit the requested target length. Carries an estimate and choices."""

    exit_code = 4

    def __init__(self, message: str, *, needed_seconds: float, target_seconds: float, choices: list[str]):
        super().__init__(message, hint="\n".join(choices))
        self.needed_seconds = needed_seconds
        self.target_seconds = target_seconds
        self.choices = choices


class DependencyMissing(ReelgenError):
    exit_code = 5


class BudgetError(ReelgenError):
    exit_code = 6


class UnknownPriceError(BudgetError):
    pass


class CapExceeded(BudgetError):
    pass


class AmbiguousChargePause(BudgetError):
    """A paid request may have been accepted without us recording a task ID."""

    exit_code = 7


class ProviderNotConfigured(ReelgenError):
    exit_code = 8


class PlannerOutputError(ReelgenError):
    """Planner (Claude or manual manifest) returned output that fails the contract."""

    exit_code = 9


class ApprovalError(ReelgenError):
    exit_code = 10


class RenderError(ReelgenError):
    exit_code = 11


# --- Provider-level outcomes used by the paid-call protocol -----------------


class ProviderRejected(Exception):
    """The vendor definitely did not accept the request (no charge)."""


class ProviderAmbiguous(Exception):
    """The request may have been accepted (and billed) but we have no task ID/result."""


class ProviderTaskFailed(Exception):
    """The vendor accepted the task and reported failure."""

    def __init__(self, message: str, charged: bool = True):
        super().__init__(message)
        self.charged = charged


class ProviderPending(Exception):
    """Task still running when our wait budget elapsed; resume later polls the same task."""
