"""Timeline from *measured* narration. Never truncates speech to hit a target."""

from __future__ import annotations

import math

from .compose import snap
from .errors import DurationError
from .models import CaptionCue, CaptionStyle, NarrationLine, ScenePlan, ScriptLine, Shot, Timeline

LEAD_IN = 0.30
LINE_GAP = 0.20  # between lines inside one scene
SCENE_GAP = 0.35  # breath at a scene change
TAIL = 0.60
SLOT_LEAD = 0.25  # fixture slots: speech starts this far into the slot
SLOT_MARGIN = 0.20


def natural_duration(plan: ScenePlan, narr: dict[str, NarrationLine]) -> float:
    total = LEAD_IN
    story = [s for s in plan.scenes if s.kind == "story"]
    for i, sc in enumerate(story):
        total += sum(narr[lid].duration for lid in sc.line_ids) + LINE_GAP * (len(sc.line_ids) - 1)
        if i < len(story) - 1:
            total += SCENE_GAP
    total += TAIL
    total += sum(s.target_seconds or 0 for s in plan.scenes if s.kind != "story")
    return total


def build_timeline(plan: ScenePlan, lines: list[ScriptLine], narr: dict[str, NarrationLine], style: CaptionStyle,
                   target_seconds: float | None = None, end_card_text: str | None = None,
                   caption_overrides: dict[str, str] | None = None) -> Timeline:
    fixed = any(s.target_seconds for s in plan.scenes if s.kind == "story")
    story = [s for s in plan.scenes if s.kind == "story"]
    line_starts: dict[str, float] = {}
    shots: list[Shot] = []
    t = 0.0
    if fixed:
        for sc in story:
            slot = float(sc.target_seconds or 5.0)
            speech = sum(narr[lid].duration for lid in sc.line_ids) + LINE_GAP * (len(sc.line_ids) - 1)
            if speech + SLOT_LEAD + SLOT_MARGIN > slot:
                need = speech + SLOT_LEAD + SLOT_MARGIN
                raise DurationError(
                    f"Scene {sc.id} narration is {speech:.2f}s; it does not fit its {slot:.1f}s fixture slot.",
                    needed_seconds=need, target_seconds=slot,
                    choices=["Shorten that line in the fixture, or render without the fixture layout."])
            cur = t + SLOT_LEAD
            for lid in sc.line_ids:
                line_starts[lid] = round(cur, 3)
                cur += narr[lid].duration + LINE_GAP
            shots.append(Shot(id=f"SH{len(shots) + 1}", scene_id=sc.id, line_ids=sc.line_ids, start=snap(t), end=snap(t + slot)))
            t += slot
    else:
        natural = natural_duration(plan, narr)
        extra = 0.0
        if target_seconds is not None:
            if natural > target_seconds + 0.05:
                longer = math.ceil(natural)
                raise DurationError(
                    f"The narration needs about {natural:.1f}s, but the target is {target_seconds:.1f}s "
                    f"({natural - target_seconds:.1f}s over). The script was not changed.",
                    needed_seconds=natural, target_seconds=target_seconds,
                    choices=[
                        f"Longer cut: re-run with --target-seconds {longer} (or omit --target-seconds to fit the speech).",
                        "Shorter script: edit the words yourself, e.g. python -m reelgen draft edit <job> --content-file shorter.txt --as-new-source",
                    ])
            extra = max(0.0, target_seconds - natural)
        hold = extra / max(1, len(story))  # spread spare time as holds after each scene
        t = 0.0
        for i, sc in enumerate(story):
            start = t
            cur = t + (LEAD_IN if i == 0 else 0.0)
            for j, lid in enumerate(sc.line_ids):
                line_starts[lid] = round(cur, 3)
                cur += narr[lid].duration + (LINE_GAP if j < len(sc.line_ids) - 1 else 0.0)
            end = cur + (SCENE_GAP if i < len(story) - 1 else TAIL) + hold
            shots.append(Shot(id=f"SH{len(shots) + 1}", scene_id=sc.id, line_ids=sc.line_ids, start=snap(start), end=snap(end)))
            t = snap(end)
    for sc in plan.scenes:
        if sc.kind != "story":
            d = float(sc.target_seconds or 3.0)
            shots.append(Shot(id=f"SH{len(shots) + 1}", scene_id=sc.id, line_ids=[], start=snap(t), end=snap(t + d)))
            t = snap(t + d)
    duration = snap(t)
    cues = build_cues(lines, narr, line_starts, shots, style, caption_overrides or {})
    return Timeline(duration=duration, line_starts=line_starts, shots=shots, cues=cues, end_card_text=end_card_text)


def build_cues(lines: list[ScriptLine], narr: dict[str, NarrationLine], line_starts: dict[str, float], shots: list[Shot],
               style: CaptionStyle, overrides: dict[str, str]) -> list[CaptionCue]:
    """Short readable chunks timed to words; ordered and non-overlapping."""
    cap = style.max_chars_per_line * style.max_lines
    raw: list[tuple[float, float, str, str]] = []
    for ln in lines:
        nl = narr[ln.id]
        base = line_starts[ln.id]
        chunk: list = []
        for w in nl.words:
            text = " ".join(x.word for x in chunk + [w])
            if chunk and (len(text) > cap or chunk[-1].word[-1:] in ".!?" or
                          (chunk[-1].word[-1:] in ",;:" and len(" ".join(x.word for x in chunk)) > cap * 0.45)):
                raw.append((base + chunk[0].start, base + chunk[-1].end, " ".join(x.word for x in chunk), ln.id))
                chunk = []
            chunk.append(w)
        if chunk:
            raw.append((base + chunk[0].start, base + chunk[-1].end, " ".join(x.word for x in chunk), ln.id))
    shot_end = {lid: s.end for s in shots for lid in s.line_ids}
    cues: list[CaptionCue] = []
    for i, (a, b, text, lid) in enumerate(raw):
        nxt = raw[i + 1][0] if i + 1 < len(raw) else None
        end = b + 0.35
        if nxt is not None:
            end = min(end, nxt)
        end = min(end, shot_end.get(lid, end))
        end = max(end, a + 0.4) if nxt is None or a + 0.4 <= nxt else nxt
        start = max(a, cues[-1].end if cues else 0.0)
        idx = len(cues) + 1
        cues.append(CaptionCue(index=idx, start=round(start, 3), end=round(end, 3), text=text, line_id=lid))
    for c in cues:
        if str(c.index) in overrides:
            c.text = overrides[str(c.index)]
    return cues
