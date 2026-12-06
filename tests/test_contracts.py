"""Intake, fidelity, planning and timing contracts (no ffmpeg needed)."""

import pytest

from reelgen.compose import escape_filter_value, validate_srt, write_srt
from reelgen.errors import DurationError, FidelityError, InputValidationError
from reelgen.fidelity import check_notes_draft, check_script_fidelity
from reelgen.intake import load_source
from reelgen.models import CaptionStyle, NarrationLine, ScriptLine
from reelgen.planner import OfflinePlanner, offline_draft, script_lines
from reelgen.timeline import build_timeline
from reelgen.voice import timing_audio

BOOKING = "A new inquiry arrives. The front desk sends a reminder. The client confirms."


def test_exactly_one_nonempty_source(tmp_path):
    with pytest.raises(InputValidationError):
        load_source(text=None, content_file=None)
    with pytest.raises(InputValidationError):
        load_source(text="a", content_file="x.txt")
    with pytest.raises(InputValidationError):
        load_source(text="   \n ", content_file=None)
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(InputValidationError):
        load_source(text=None, content_file=bad)


def test_pasted_text_equals_utf8_file(tmp_path):
    f = tmp_path / "my content.txt"
    f.write_bytes(("\ufeff" + BOOKING + "\r\n").encode("utf-8"))
    a = load_source(text=BOOKING, content_file=None)
    b = load_source(text=None, content_file=f)
    assert a.digest == b.digest and a.segments == b.segments


def test_script_segments_preserve_words_and_order():
    src = load_source(text=BOOKING, content_file=None)
    lines = script_lines(src)
    assert [ln.text for ln in lines] == ["A new inquiry arrives.", "The front desk sends a reminder.", "The client confirms."]
    check_script_fidelity(src, lines)
    with pytest.raises(FidelityError):
        check_script_fidelity(src, lines[:2] + [ScriptLine(id="L3", text="The client happily confirms.", source_segment_ids=["S3"])])


def test_abbreviation_not_split_and_terms_found():
    src = load_source(text="Dr. Meera Rao joins on 14 March. Book via the link in bio.", content_file=None)
    assert len(src.segments) == 2
    kinds = {(t.kind, t.text) for t in src.protected_terms}
    assert ("number", "14") in kinds and any(k == "name" and "Meera Rao" in t for k, t in kinds)
    assert src.cta == "Book via the link in bio."


def test_notes_name_number_coverage_and_no_added_cta(tmp_path):
    src = load_source(text="- Dr. Meera Rao joins the Pune clinic on 14 March\n- first consultation is 30% off",
                      content_file=None, mode="notes")
    lines = offline_draft(src)
    assert check_notes_draft(src, lines) == []
    with pytest.raises(FidelityError, match="unsupported"):
        check_notes_draft(src, [lines[0], ScriptLine(id="L2", text="First consultation is 40% off.", source_segment_ids=["S2"])])
    with pytest.raises(FidelityError, match="call to action"):
        check_notes_draft(src, lines + [ScriptLine(id="L3", text="Book now.", source_segment_ids=["S2"])])
    with pytest.raises(FidelityError, match="not covered"):
        check_notes_draft(src, lines[:1])


def test_unrelated_copy_gets_input_specific_visuals():
    src = load_source(text=BOOKING, content_file=None)
    plan = OfflinePlanner().plan(src, script_lines(src), "style")
    assert [s.subject for s in plan.scenes] == ["Message", "Reminder", "Confirmation"]
    blob = plan.model_dump_json().lower()
    for leak in ("salicylic", "azelaic", "glycolic", "niacinamide", "ceramide", "skin", "avishkar"):
        assert leak not in blob


def test_one_beat_vs_multi_beat_scene_count():
    one = load_source(text="Fresh sourdough is ready at seven every morning.", content_file=None)
    assert len(OfflinePlanner().plan(one, script_lines(one), "s").scenes) == 1
    multi = load_source(text=BOOKING, content_file=None)
    assert len(OfflinePlanner().plan(multi, script_lines(multi), "s").scenes) == 3


def _narr(lines):
    out = {}
    for ln in lines:
        _, d, w = timing_audio(ln.text)
        out[ln.id] = NarrationLine(line_id=ln.id, artifact_digest="x", duration=d, words=w, source="timing_audio", alignment="proportional")
    return out


def test_duration_follows_speech_and_overlong_script_is_not_truncated():
    src = load_source(text=BOOKING, content_file=None)
    lines = script_lines(src)
    plan = OfflinePlanner().plan(src, lines, "s")
    narr = _narr(lines)
    tl = build_timeline(plan, lines, narr, CaptionStyle())
    assert abs(tl.duration - (sum(n.duration for n in narr.values()) + 0.3 + 0.35 * 2 + 0.6)) < 0.05
    assert " ".join(c.text for c in tl.cues).split() == " ".join(ln.text for ln in lines).split()
    with pytest.raises(DurationError) as ei:
        build_timeline(plan, lines, narr, CaptionStyle(), target_seconds=2.0)
    assert ei.value.needed_seconds > 2.0 and len(ei.value.choices) == 2
    padded = build_timeline(plan, lines, narr, CaptionStyle(), target_seconds=12.0)
    assert abs(padded.duration - 12.0) < 0.05


def test_srt_and_filter_escaping(tmp_path):
    src = load_source(text=BOOKING, content_file=None)
    lines = script_lines(src)
    tl = build_timeline(OfflinePlanner().plan(src, lines, "s"), lines, _narr(lines), CaptionStyle())
    text = write_srt(tl.cues, tmp_path / "a.srt")
    assert validate_srt(text, tl.duration) == []
    assert escape_filter_value(r"C:\My Files\a,b'c.ttf") == r"C\\:\\\\My Files\\\\a\,b\\\'c.ttf"
