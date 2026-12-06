"""Spend ledger: reserve before submit, settle after, hold when ambiguous.

States of a ledger row:
  reserved  money set aside for an attempt not yet resolved (counts against caps)
  held      ambiguous charge: vendor may have billed; operator must reconcile (counts)
  settled   final charge recorded in ``settled_cents`` (counts)
  released  no charge; reservation returned (does not count)
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import CapExceeded, UnknownPriceError
from .models import now_iso
from .store import Store

COUNTING = ("reserved", "held")


@dataclass
class SpendSummary:
    reserved_cents: int  # outstanding reservations (not yet charged)
    held_cents: int  # ambiguous, awaiting reconciliation
    settled_cents: int  # recorded charges

    @property
    def committed_cents(self) -> int:
        return self.reserved_cents + self.held_cents + self.settled_cents


class Ledger:
    def __init__(self, store: Store):
        self.store = store

    def summary(self, job_id: str | None = None, scope: str | None = None) -> SpendSummary:
        where, args = [], []
        if job_id:
            where.append("job_id=?")
            args.append(job_id)
        if scope:
            where.append("scope=?")
            args.append(scope)
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        rows = self.store.q(f"SELECT state, estimate_cents, settled_cents FROM ledger {clause}", *args)
        r = sum(x["estimate_cents"] for x in rows if x["state"] == "reserved")
        h = sum(x["estimate_cents"] for x in rows if x["state"] == "held")
        s = sum(x["settled_cents"] or 0 for x in rows if x["state"] == "settled")
        return SpendSummary(r, h, s)

    def reserve(
        self, *, job_id: str, scope: str, stage: str, provider: str, estimate_cents: int | None,
        job_cap: int, scope_cap: int | None, attempt_id: str,
    ) -> str:
        """Atomically check caps (including outstanding reservations) and reserve.

        Must be called inside ``store.tx()`` together with the attempt insert.
        """
        if estimate_cents is None:
            raise UnknownPriceError(
                f"No configured price for {provider} ({stage}); refusing a paid call with an unknown price.",
                hint="Set the price in reelgen.toml [prices], or disable the stage in [providers].",
            )
        if job_cap <= 0:
            raise CapExceeded(
                f"Paid stage '{stage}' is disabled: the job spend cap is 0.",
                hint="Pass --cap-cents N (an amount you have authorised) to enable paid stages.",
            )
        job_sum = self.summary(job_id).committed_cents
        if job_sum + estimate_cents > job_cap:
            raise CapExceeded(
                f"{stage} via {provider} needs up to {estimate_cents}¢; job already committed {job_sum}¢ of a {job_cap}¢ cap.",
                hint="Raise --cap-cents only with explicit authorisation, or reduce takes/shots.",
            )
        if scope_cap is not None and scope_cap > 0:
            s_sum = self.summary(job_id, scope).committed_cents
            if s_sum + estimate_cents > scope_cap:
                raise CapExceeded(
                    f"{scope}: {estimate_cents}¢ more would exceed the per-shot cap {scope_cap}¢ (already {s_sum}¢).",
                    hint="Accept an existing take, simplify the action, or raise shot_cap_cents.",
                )
        rid = self.store.new_id("res")
        t = now_iso()
        self.store.db.execute(
            "INSERT INTO ledger(id, job_id, attempt_id, scope, stage, provider, estimate_cents, settled_cents, state, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,NULL,'reserved',?,?)",
            (rid, job_id, attempt_id, scope, stage, provider, estimate_cents, t, t),
        )
        return rid

    def _set(self, rid: str, state: str, settled: int | None = None, note: str = "") -> None:
        self.store.db.execute(
            "UPDATE ledger SET state=?, settled_cents=?, note=CASE WHEN ?='' THEN note ELSE ? END, updated_at=? WHERE id=?",
            (state, settled, note, note, now_iso(), rid),
        )

    def settle(self, rid: str, cents: int, note: str = "") -> None:
        self._set(rid, "settled", cents, note)

    def release(self, rid: str, note: str = "") -> None:
        self._set(rid, "released", 0, note)

    def hold(self, rid: str, note: str = "") -> None:
        self._set(rid, "held", None, note)

    def rows(self, job_id: str | None = None) -> list:
        if job_id:
            return self.store.q("SELECT * FROM ledger WHERE job_id=? ORDER BY created_at", job_id)
        return self.store.q("SELECT * FROM ledger ORDER BY created_at")
