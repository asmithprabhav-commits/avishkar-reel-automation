"""Background job queue for the website: one render at a time, with live progress.

Requests return at once with a job ID; a single worker thread renders in order (renders are heavy, and
Claude Studio runs a whole Claude Code session). Progress lives in memory; the job store keeps the result.
"""

from __future__ import annotations

import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from .errors import DurationError, ReelgenError


@dataclass
class Task:
    job_id: str
    action: str  # render | accept
    engine: str
    state: str = "queued"  # queued | running | done | failed | cancelled
    stage: str = "Waiting in line"
    progress: float = 0.0
    error: str | None = None
    hint: str | None = None
    log: deque = field(default_factory=lambda: deque(maxlen=40))
    queued_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)

    def update(self, stage: str, frac: float | None = None) -> None:
        if stage != self.stage:
            self.log.append({"t": round(time.time() - (self.started_at or self.queued_at), 1), "text": stage})
        self.stage = stage
        if frac is not None:
            self.progress = max(self.progress, min(1.0, float(frac)))

    def view(self, position: int | None) -> dict:
        now = time.time()
        return {"state": self.state, "action": self.action, "engine": self.engine, "stage": self.stage,
                "progress": round(self.progress, 3), "error": self.error, "hint": self.hint, "log": list(self.log)[-14:],
                "queue_position": position,
                "elapsed": round((self.finished_at or now) - (self.started_at or now), 1) if self.started_at else 0.0}


class JobQueue:
    def __init__(self, run: Callable[[Task], None]):
        self._run = run
        self._tasks: dict[str, Task] = {}
        self._queue: deque[Task] = deque()
        self._cv = threading.Condition()
        threading.Thread(target=self._worker, name="avishkar-render-worker", daemon=True).start()

    def submit(self, job_id: str, action: str, engine: str) -> Task:
        with self._cv:
            cur = self._tasks.get(job_id)
            if cur is not None and cur.state in ("queued", "running"):
                raise ReelgenError("This video is already being made.", hint="Wait for it to finish, or cancel it.")
            task = Task(job_id, action, engine)
            self._tasks[job_id] = task
            self._queue.append(task)
            self._cv.notify()
            return task

    def get(self, job_id: str) -> dict | None:
        with self._cv:
            t = self._tasks.get(job_id)
            if t is None:
                return None
            pos = next((i + 1 for i, q in enumerate(self._queue) if q is t), None)
            return t.view(pos)

    def cancel(self, job_id: str) -> bool:
        with self._cv:
            t = self._tasks.get(job_id)
            if t is None or t.state not in ("queued", "running"):
                return False
            t.cancel.set()
            if t.state == "queued":
                self._queue.remove(t)
                t.state, t.stage, t.finished_at = "cancelled", "Cancelled", time.time()
            return True

    def busy(self) -> bool:
        with self._cv:
            return any(t.state in ("queued", "running") for t in self._tasks.values())

    def _worker(self) -> None:
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait()
                task = self._queue.popleft()
                task.state, task.started_at = "running", time.time()
            task.update("Starting", 0.01)
            try:
                self._run(task)
                task.state = "cancelled" if task.cancel.is_set() else "done"
                task.update("Cancelled" if task.cancel.is_set() else "Done", 1.0)
            except DurationError as exc:
                task.state, task.error, task.hint = "failed", str(exc), exc.hint
            except ReelgenError as exc:
                cancelled = task.cancel.is_set()
                task.state = "cancelled" if cancelled else "failed"
                task.error = None if cancelled else str(exc)
                task.hint = None if cancelled else exc.hint
                task.stage = "Cancelled" if cancelled else task.stage
            except Exception as exc:  # noqa: BLE001 - report, keep the worker alive
                traceback.print_exc()
                task.state, task.error = "failed", f"{type(exc).__name__}: {exc}"
            finally:
                task.finished_at = time.time()
