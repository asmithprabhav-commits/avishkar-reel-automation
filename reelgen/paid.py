"""The paid-call protocol used for every billable request.

1. Reuse a verified cached artifact keyed by the exact dependencies.
2. Resume: if an attempt already has a vendor task ID, poll that task; never resubmit.
3. Pause: if an attempt is ambiguous (maybe accepted, no task ID), stop until reconciled.
4. Reserve the maximum price and insert the attempt in ONE transaction (caps include
   outstanding reservations), then submit.
5. Persist the task ID immediately; poll; store output atomically; settle the charge.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .artifacts import ArtifactStore
from .budget import Ledger
from .errors import (
    AmbiguousChargePause,
    CapExceeded,
    ProviderAmbiguous,
    ProviderPending,
    ProviderRejected,
    ProviderTaskFailed,
    ReelgenError,
)
from .models import now_iso
from .providers.base import PaidProvider, PaidResult
from .store import Store

# attempt states
LIVE_STATES = ("submitting", "submitted")
COUNTED_TAKES = ("submitting", "submitted", "succeeded", "failed", "ambiguous", "abandoned")


class PaidRunner:
    def __init__(
        self, store: Store, arts: ArtifactStore, *, job_id: str, job_cap: int, shot_cap: int,
        max_takes: int = 2, wait_s: float = 900.0, poll_s: float = 6.0, sleep: Callable[[float], None] = time.sleep,
    ):
        self.store, self.arts, self.ledger = store, arts, Ledger(store)
        self.job_id, self.job_cap, self.shot_cap = job_id, job_cap, shot_cap
        self.max_takes, self.wait_s, self.poll_s, self.sleep = max_takes, wait_s, poll_s, sleep

    # ------------------------------------------------------------------ helpers
    def _attempts(self, key: str) -> list:
        return self.store.q("SELECT * FROM attempts WHERE job_id=? AND cache_key=? ORDER BY take", self.job_id, key)

    def _update(self, aid: str, **fields: object) -> None:
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.store.db.execute(f"UPDATE attempts SET {cols} WHERE id=?", (*fields.values(), aid))

    def estimate(self, provider: PaidProvider, request: dict) -> int | None:
        return provider.estimate_cents(request) if provider.paid else 0

    # ------------------------------------------------------------------ main entry
    def run(
        self, *, stage: str, scope: str, key: str, provider: PaidProvider, request: dict, kind: str,
        force_new_take: bool = False,
    ) -> tuple[str, dict]:
        if not force_new_take:
            hit = self.arts.cache_get(key)
            if hit is not None:
                return hit
        attempts = self._attempts(key)
        last = attempts[-1] if attempts else None
        if last is not None and not force_new_take:
            if last["state"] == "submitted" and last["task_id"]:
                return self._wait(last, provider, key, kind)
            if last["state"] in ("submitting", "ambiguous"):
                if last["state"] == "submitting":
                    # Crash between sending and recording the task ID: the vendor may have it.
                    self._mark_ambiguous(last["id"], last["reservation_id"], "process stopped before a task ID was recorded")
                raise AmbiguousChargePause(
                    f"{stage} attempt {last['id']} may have been accepted by {last['provider']} without a recorded task ID.",
                    hint=(
                        f"Check the vendor dashboard, then run one of:\n"
                        f"  python -m reelgen reconcile {self.job_id} --attempt {last['id']} --task-id <ID>\n"
                        f"  python -m reelgen reconcile {self.job_id} --attempt {last['id']} --charged-cents <N>\n"
                        f"  python -m reelgen reconcile {self.job_id} --attempt {last['id']} --not-charged\n"
                        f"  python -m reelgen reconcile {self.job_id} --attempt {last['id']} --authorize-replacement"
                    ),
                )
        # Takes are counted per shot (scope) for motion, so retakes and replaced keyframes share the limit.
        takes = self.store.one(
            f"SELECT COUNT(*) AS n FROM attempts WHERE job_id=? AND scope=? AND stage=? AND state IN ({','.join('?' * len(COUNTED_TAKES))})",
            self.job_id, scope, stage, *COUNTED_TAKES,
        )["n"]
        if provider.paid and stage == "motion" and takes >= self.max_takes:
            raise CapExceeded(
                f"{scope}: {takes} paid takes used (max {self.max_takes}).",
                hint="Simplify the action, supply a licensed clip (reelgen revise scene --clip), or raise max_takes_per_shot.",
            )
        return self._submit(stage, scope, key, provider, request, kind, take=len(attempts) + 1)

    # ------------------------------------------------------------------ submit / wait
    def _submit(self, stage, scope, key, provider, request, kind, take) -> tuple[str, dict]:
        aid = self.store.new_id("att")
        est = self.estimate(provider, request)
        t = now_iso()
        with self.store.tx():
            self.store.db.execute(
                "INSERT INTO attempts(id, job_id, stage, cache_key, scope, provider, take, state, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,'submitting',?,?)",
                (aid, self.job_id, stage, key, scope, provider.name, take, t, t),
            )
            rid = None
            if provider.paid:
                rid = self.ledger.reserve(
                    job_id=self.job_id, scope=scope, stage=stage, provider=provider.name, estimate_cents=est,
                    job_cap=self.job_cap, scope_cap=self.shot_cap if stage == "motion" else None, attempt_id=aid,
                )
                self.store.db.execute("UPDATE attempts SET reservation_id=? WHERE id=?", (rid, aid))
        self.store.event(self.job_id, "submit", {"attempt": aid, "stage": stage, "provider": provider.name, "reserved_cents": est})
        try:
            sub = provider.submit(request)
        except ProviderRejected as exc:
            if rid:
                self.ledger.release(rid, "rejected before acceptance")
            self._update(aid, state="failed", error_class="rejected", error_detail=str(exc)[:500])
            raise ReelgenError(f"{provider.name} rejected the {stage} request: {exc}") from exc
        except (ProviderAmbiguous, TimeoutError) as exc:
            self._mark_ambiguous(aid, rid, str(exc))
            raise AmbiguousChargePause(
                f"{stage}: {provider.name} timed out after the request was sent; it may have been accepted and billed.",
                hint=f"Reservation is held. Reconcile with: python -m reelgen reconcile {self.job_id} --attempt {aid} ...",
            ) from exc
        if sub.task_id:
            self._update(aid, state="submitted", task_id=sub.task_id)
            row = self.store.one("SELECT * FROM attempts WHERE id=?", aid)
            return self._wait(row, provider, key, kind)
        assert sub.result is not None
        return self._finish(aid, rid, est, sub.result, key, kind)

    def _mark_ambiguous(self, aid: str, rid: str | None, why: str) -> None:
        if rid:
            self.ledger.hold(rid, f"ambiguous: {why}"[:300])
        self._update(aid, state="ambiguous", error_class="ambiguous_charge", error_detail=why[:500])
        self.store.event(self.job_id, "ambiguous_charge", {"attempt": aid})

    def _wait(self, row, provider, key, kind) -> tuple[str, dict]:
        deadline = time.monotonic() + self.wait_s
        while True:
            try:
                res = provider.poll(row["task_id"])
            except ProviderTaskFailed as exc:
                est = self._reservation_amount(row["reservation_id"])
                if row["reservation_id"]:
                    if exc.charged:
                        self.ledger.settle(row["reservation_id"], est, "vendor task failed (charged)")
                    else:
                        self.ledger.release(row["reservation_id"], "vendor task failed (not charged)")
                self._update(row["id"], state="failed", error_class="task_failed", error_detail=str(exc)[:500])
                raise ReelgenError(f"{provider.name} task {row['task_id']} failed: {exc}",
                                   hint="Re-run to try another take (within max takes and caps).") from exc
            if res is not None:
                return self._finish(row["id"], row["reservation_id"], self._reservation_amount(row["reservation_id"]), res, key, kind)
            if time.monotonic() >= deadline:
                raise ReelgenError(
                    f"{provider.name} task {row['task_id']} still running.",
                    hint="Re-run the same command later; it resumes polling this task without resubmitting.",
                ) from ProviderPending()
            self.sleep(self.poll_s)

    def _reservation_amount(self, rid: str | None) -> int:
        if not rid:
            return 0
        r = self.store.one("SELECT estimate_cents FROM ledger WHERE id=?", rid)
        return int(r["estimate_cents"]) if r else 0

    def _finish(self, aid, rid, est, res: PaidResult, key, kind) -> tuple[str, dict]:
        digest = self.arts.put_bytes(res.data, res.suffix, kind)
        meta = dict(res.meta)
        meta["attempt_id"] = aid
        with self.store.tx():
            self.arts.cache_put(key, digest, kind, meta)
            if rid:
                cost = res.cost_cents if res.cost_cents is not None else est
                self.ledger.settle(rid, int(cost), "settled from vendor cost" if res.cost_cents is not None else "settled at reserved price")
            self._update(aid, state="succeeded")
        return digest, meta


def reconcile(store: Store, job_id: str, attempt_id: str, *, task_id: str | None = None, charged_cents: int | None = None,
              not_charged: bool = False, authorize_replacement: bool = False) -> str:
    """Operator resolution of an ambiguous attempt."""
    led = Ledger(store)
    a = store.one("SELECT * FROM attempts WHERE id=? AND job_id=?", attempt_id, job_id)
    if a is None:
        raise ReelgenError(f"No attempt {attempt_id} for job {job_id}.")
    if a["state"] not in ("ambiguous", "submitting"):
        raise ReelgenError(f"Attempt {attempt_id} is '{a['state']}', not ambiguous; nothing to reconcile.")
    rid = a["reservation_id"]
    t = now_iso()
    with store.tx():
        if task_id:
            store.db.execute("UPDATE attempts SET state='submitted', task_id=?, updated_at=? WHERE id=?", (task_id, t, attempt_id))
            if rid:
                store.db.execute("UPDATE ledger SET state='reserved', note='matched to vendor task', updated_at=? WHERE id=?", (t, rid))
            msg = f"Matched to vendor task {task_id}; the next run polls it (no resubmission)."
        elif charged_cents is not None:
            if rid:
                led.settle(rid, charged_cents, "operator matched charge; output not recovered")
            store.db.execute("UPDATE attempts SET state='failed', error_class='charged_no_output', updated_at=? WHERE id=?", (t, attempt_id))
            msg = f"Recorded {charged_cents}¢ settled. The next run may submit a new take (within caps)."
        elif not_charged:
            if rid:
                led.release(rid, "operator confirmed no charge")
            store.db.execute("UPDATE attempts SET state='failed', error_class='not_charged', updated_at=? WHERE id=?", (t, attempt_id))
            msg = "Reservation released. The next run may submit a new take."
        elif authorize_replacement:
            store.db.execute("UPDATE attempts SET state='abandoned', updated_at=? WHERE id=?", (t, attempt_id))
            msg = "Replacement authorised. The ambiguous reservation stays HELD (counted against caps) until matched."
        else:
            raise ReelgenError("Choose one of --task-id, --charged-cents, --not-charged, --authorize-replacement.")
        store.event(job_id, "reconcile", {"attempt": attempt_id, "result": msg})
    return msg
