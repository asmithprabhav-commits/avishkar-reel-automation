"""Offline fakes of the paid vendors, with call counters and failure injection.

Used by tests and CI to exercise the exact paid-call protocol (reserve, submit,
persist task ID, poll, settle, ambiguous hold) without network access or spend.
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

from ..errors import ProviderAmbiguous, ProviderTaskFailed
from ..voice import timing_audio
from .base import PaidResult, Submitted


class SimulatedCrash(BaseException):
    """Stands in for the process dying (not an Exception, so nothing catches it)."""


@dataclass
class Counters:
    submits: int = 0
    polls: int = 0
    log: list[str] = field(default_factory=list)


class _FakeAsync:
    paid = True
    suffix = ".bin"

    def __init__(self, name: str, price: int | None):
        self.name = name
        self.price = price
        self.c = Counters()
        self.tasks: dict[str, dict] = {}
        self.fail_next_submit: str | None = None  # "timeout_after_accept" | None
        self.crash_after_submit_once = False
        self.polls_until_done = 1

    def estimate_cents(self, request: dict) -> int | None:
        return self.price

    def submit(self, request: dict) -> Submitted:
        self.c.submits += 1
        tid = f"task_{self.c.submits:03d}"
        self.tasks[tid] = {"request": request, "polls": 0}
        self.c.log.append(f"submit {tid}")
        if self.fail_next_submit == "timeout_after_accept":
            self.fail_next_submit = None
            raise ProviderAmbiguous("simulated: vendor accepted, response timed out (no task id)")
        return Submitted(task_id=tid)

    def poll(self, task_id: str) -> PaidResult | None:
        self.c.polls += 1
        if self.crash_after_submit_once:
            self.crash_after_submit_once = False
            raise SimulatedCrash("simulated crash while waiting for the task")
        t = self.tasks.get(task_id)
        if t is None:
            # a restarted process: the vendor still knows the task
            t = self.tasks.setdefault(task_id, {"request": None, "polls": 0})
        t["polls"] += 1
        if t["polls"] < self.polls_until_done:
            return None
        return self.make(t["request"], task_id)

    def make(self, request, task_id) -> PaidResult:  # pragma: no cover
        raise NotImplementedError


class FakeImage(_FakeAsync):
    suffix = ".png"

    def __init__(self, price: int | None = 8):
        super().__init__("fake-runway:gen4_image", price)

    def make(self, request, task_id) -> PaidResult:
        im = Image.new("RGB", (1080, 1920), (40, 60, 90))
        d = ImageDraw.Draw(im)
        seed = sum(map(ord, (request or {}).get("prompt", task_id)))
        d.ellipse((240, 500, 840, 1100), fill=(80 + seed % 150, 120, 200 - seed % 100))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return PaidResult(buf.getvalue(), ".png", meta={"task_id": task_id})


class FakeVideo(_FakeAsync):
    """Returns a real (free) MP4 made from the prompt image, so composition is exercised."""

    suffix = ".mp4"

    def __init__(self, price_per_second: int | None = 5):
        super().__init__("fake-runway:gen4_turbo", price_per_second)

    @staticmethod
    def billable_seconds(seconds: float) -> int:
        import math

        return int(min(10, max(2, math.ceil(seconds))))

    def estimate_cents(self, request: dict) -> int | None:
        return None if self.price is None else self.price * self.billable_seconds(request["seconds"])

    def make(self, request, task_id) -> PaidResult:
        secs = self.billable_seconds((request or {}).get("seconds", 5))
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "in.jpg"
            uri = (request or {}).get("image_data_uri")
            if uri:
                img.write_bytes(base64.b64decode(uri.split(",", 1)[1]))
            else:
                Image.new("RGB", (720, 1280), (30, 30, 30)).save(img)
            out = Path(td) / "clip.mp4"
            subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(img),
                            "-vf", "scale=720:1280,zoompan=z='min(zoom+0.0015,1.1)':d=1:s=720x1280:fps=24,format=yuv420p",
                            "-t", str(secs), "-c:v", "libx264", "-preset", "ultrafast", str(out)], check=True)
            return PaidResult(out.read_bytes(), ".mp4", meta={"task_id": task_id})


class FakeVoice:
    paid = True
    suffix = ".wav"

    def __init__(self, cents_per_line: int | None = 1):
        self.name = "fake-elevenlabs"
        self.price = cents_per_line
        self.c = Counters()

    def estimate_cents(self, request: dict) -> int | None:
        return self.price

    def submit(self, request: dict) -> Submitted:
        self.c.submits += 1
        data, _dur, words = timing_audio(request["text"])
        chars, starts, ends = [], [], []
        for i, w in enumerate(words):
            if i:
                chars.append(" ")
                starts.append(words[i - 1].end)
                ends.append(w.start)
            step = (w.end - w.start) / max(1, len(w.word))
            for k, ch in enumerate(w.word):
                chars.append(ch)
                starts.append(w.start + k * step)
                ends.append(w.start + (k + 1) * step)
        return Submitted(result=PaidResult(data, ".wav", meta={"alignment": {
            "characters": chars, "character_start_times_seconds": starts, "character_end_times_seconds": ends}}))

    def poll(self, task_id: str):
        raise ProviderTaskFailed("sync", charged=False)


class FakeClaude:
    """Returns a valid plan built by the offline planner, or malformed JSON on demand."""

    paid = True
    suffix = ".json"

    def __init__(self, price: int | None = 3, malformed: bool = False):
        self.name = "fake-claude"
        self.price = price
        self.malformed = malformed
        self.c = Counters()

    def estimate_cents(self, request: dict) -> int | None:
        return self.price

    def submit(self, request: dict) -> Submitted:
        self.c.submits += 1
        if self.malformed:
            return Submitted(result=PaidResult(b'{"characters": [ {"id": "C1", "name": ', ".json", cost_cents=self.price))
        lines = [json.loads(x) for x in request["user"].strip().splitlines()[1:-1]]
        if request["kind"] == "draft":
            pts = lines
            body = {"lines": [{"text": p["point"].rstrip(".") + ".", "source_segment_ids": [p["id"]], "note": None} for p in pts]}
            return Submitted(result=PaidResult(json.dumps(body).encode(), ".json", cost_cents=self.price))
        chars = [{"id": "C1", "name": "Guide", "archetype": "spark", "description": "original guide mascot", "palette": ["#88ccff", "#ffffff"]}]
        scenes = [{"line_ids": [ln["id"]], "character_ids": ["C1"], "subject": "guide", "prop": "card", "setting": "studio",
                   "action": "points", "motion_direction": "gentle bob", "visual_prompt": f"guide illustrating: {ln['text']}"}
                  for ln in lines]
        return Submitted(result=PaidResult(json.dumps({"characters": chars, "scenes": scenes}).encode(), ".json", cost_cents=self.price))

    def poll(self, task_id: str):
        raise ProviderTaskFailed("sync", charged=False)
