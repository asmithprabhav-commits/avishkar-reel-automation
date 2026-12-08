"""Shared, typed contracts for every stage.

Everything persisted (DB JSON columns, manifests) is one of these models, so a
teammate working on art/motion or audio/render reads and writes the same shapes.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_digest(obj: object) -> str:
    """Digest of a JSON-able object with sorted keys (cache keys, plan digests)."""
    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    blob = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_text(blob)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- source


class InputMode(StrEnum):
    SCRIPT = "script"
    NOTES = "notes"


class SourceSegment(Strict):
    id: str  # "S1", "S2", ...
    text: str  # exact substring of the source text
    start: int  # char offsets into SourceText.text
    end: int


class ProtectedTerm(Strict):
    text: str
    kind: Literal["name", "number", "cta", "term"]
    segment_ids: list[str]


class SourceText(Strict):
    text: str  # normalised (BOM removed, CRLF->LF, outer whitespace trimmed)
    digest: str  # sha256 of ``text`` as UTF-8
    mode: InputMode
    origin: Literal["text", "file"]
    file_name: str | None = None
    segments: list[SourceSegment]
    protected_terms: list[ProtectedTerm] = Field(default_factory=list)
    cta: str | None = None  # exact CTA text found in content or supplied by --cta


# --------------------------------------------------------------------------- script


class ScriptLine(Strict):
    id: str  # "L1"...
    text: str
    source_segment_ids: list[str]
    note: str | None = None  # drafter note: ambiguity, missing fact, etc.


class ScriptRevision(Strict):
    revision: int
    status: Literal["draft", "accepted", "superseded"]
    lines: list[ScriptLine]
    digest: str
    created_at: str
    parent_revision: int | None = None
    issues: list[str] = Field(default_factory=list)  # surfaced for editorial review
    author: str = "system"

    @staticmethod
    def digest_for(lines: list[ScriptLine]) -> str:
        return stable_digest([ln.model_dump(mode="json") for ln in lines])


# --------------------------------------------------------------------------- plan


Archetype = Literal[
    "message", "clock", "check", "drop", "coin", "phone", "person", "brush", "spark", "leaf", "star", "box"
]


class Character(Strict):
    id: str  # "C1"
    name: str
    archetype: Archetype
    description: str
    palette: list[str]  # hex colours, primary first
    material: str = "glossy translucent"
    sheet_digest: str | None = None  # generated/supplied character sheet
    rights: Literal["generated", "procedural", "supplied", "licensed"] = "procedural"


class Scene(Strict):
    id: str  # "SC1"
    kind: Literal["story", "montage", "end_card"] = "story"
    line_ids: list[str]
    source_segment_ids: list[str]
    character_ids: list[str]
    subject: str
    prop: str
    setting: str
    action: str
    framing: str = "close-up, character fills the lower two thirds, caption-safe band clear"
    motion_direction: str
    visual_prompt: str
    target_seconds: float | None = None  # fixture slots only; live jobs follow narration


class ScenePlan(Strict):
    planner: str
    characters: list[Character]
    scenes: list[Scene]

    @property
    def digest(self) -> str:
        return stable_digest(self)


# --------------------------------------------------------------------------- media + timeline


class WordTiming(Strict):
    word: str
    start: float
    end: float


class NarrationLine(Strict):
    line_id: str
    artifact_digest: str
    duration: float  # measured from the audio file
    words: list[WordTiming]
    source: Literal["timing_audio", "sapi", "kokoro", "elevenlabs", "imported"]
    alignment: Literal["provider", "proportional"]


class Keyframe(Strict):
    scene_id: str
    artifact_digest: str
    source: Literal["procedural", "generated", "supplied"]
    prompt: str


class Shot(Strict):
    id: str  # "SH1"
    scene_id: str
    line_ids: list[str]
    start: float
    end: float
    keyframe_digest: str | None = None
    clip_digest: str | None = None  # motion take or licensed clip
    clip_source: Literal["none", "generated", "licensed"] = "none"
    take: int = 0

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)


class CaptionCue(Strict):
    index: int
    start: float
    end: float
    text: str  # may contain "\n" for display wrapping
    line_id: str | None = None


class CaptionStyle(Strict):
    font_size: int = 68
    y_fraction: float = 0.70  # top of caption block as fraction of frame height
    max_chars_per_line: int = 22
    max_lines: int = 2
    box_opacity: float = 0.55


class Timeline(Strict):
    duration: float
    line_starts: dict[str, float]
    shots: list[Shot]
    cues: list[CaptionCue]
    end_card_text: str | None = None


# --------------------------------------------------------------------------- money + review


class CostLine(Strict):
    stage: str
    provider: str
    estimate_cents: int
    units: str


class CostEstimate(Strict):
    lines: list[CostLine]
    total_cents: int
    unpriced: list[str] = Field(default_factory=list)


class Approval(Strict):
    reviewer: str
    created_at: str
    revision: int
    render_digest: str
    decision: Literal["approve", "reject"]
    reason: str = ""


class Manifest(Strict):
    """Written beside every render. ``preview`` renders are labelled in-picture too."""

    kind: Literal["preview", "live", "fixture-demo"]
    label: str
    job_id: str
    revision: int
    script_digest: str
    source_digest: str
    input_mode: InputMode
    spoken_text: list[ScriptLine]
    plan_digest: str
    scenes: list[Scene]
    characters: list[Character]
    narration: list[NarrationLine]
    timeline: Timeline
    providers: dict[str, str]
    untested: list[str] = Field(default_factory=list)
    caption_style: CaptionStyle
    duration_seconds: float
    video_file: str
    srt_file: str
    render_digest: str
    spend_cents: dict[str, int]
    created_at: str
    style: str = "avishkar"  # art style slug (reelgen.styles)
    engine: str = "quick"  # quick (offline art) | studio (animated by Claude in code)
