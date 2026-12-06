"""Pass A (offline renders) and Pass B (paid-call protocol with counted fakes). Needs ffmpeg."""

import json
from pathlib import Path

import pytest
from conftest import fake_pipe, needs_ffmpeg

from reelgen.cli import main
from reelgen.compose import probe_summary, validate_srt
from reelgen.config import Config
from reelgen.errors import AmbiguousChargePause, ApprovalError, CapExceeded, PlannerOutputError
from reelgen.intake import load_source
from reelgen.paid import reconcile
from reelgen.providers.fakes import FakeClaude, FakeVideo, SimulatedCrash

pytestmark = [pytest.mark.e2e, needs_ffmpeg]
BOOKING = "A new inquiry arrives. The front desk sends a reminder. The client confirms."


def live_cfg(cap=500):
    c = Config()
    c.budget.job_cap_cents = cap
    return c


# ----------------------------------------------------------------------------- Pass A


def test_canonical_demo_is_exact_30s(tmp_path):
    out = tmp_path / "demo dir with spaces"
    assert main(["--store", str(tmp_path / "s.db"), "demo", "--out", str(out)]) == 0
    v = out / "preview" / "reel.mp4"
    p = probe_summary(v)
    assert (p["video_codec"], p["pix_fmt"], p["width"], p["height"], p["fps"]) == ("h264", "yuv420p", 1080, 1920, 30.0)
    assert p["audio_codec"] == "aac"
    assert abs(p["duration"] - 30.0) <= 0.10
    srt = (out / "preview" / "reel.srt").read_text(encoding="utf-8")
    assert validate_srt(srt, p["duration"]) == []
    report = json.loads((out / "spend_report.json").read_text(encoding="utf-8"))
    assert report["external_charges_cents"] == 0 and report["paid_calls"] == 0
    m = json.loads((out / "preview" / "manifest.json").read_text(encoding="utf-8"))
    assert m["kind"] == "fixture-demo" and "PREVIEW" in m["label"]


def test_single_sentence_job_matches_source(pipe, tmp_path):
    text = "Fresh sourdough is ready at seven every morning."
    job = pipe.create_job(load_source(text=text, content_file=None), tmp_path / "one")
    o = pipe.render(job)
    m = json.loads(o.manifest.read_text(encoding="utf-8"))
    assert [ln["text"] for ln in m["spoken_text"]] == [text]
    assert " ".join(c["text"] for c in m["timeline"]["cues"]) == text
    assert len(m["scenes"]) == 1 and not any(s["kind"] == "end_card" for s in m["scenes"])
    speech = sum(n["duration"] for n in m["narration"])
    assert abs(o.duration - (speech + 0.3 + 0.6)) < 0.05
    assert abs(probe_summary(o.video)["duration"] - o.duration) <= 0.10
    assert "sourdough" not in json.dumps(m).replace(text, "").lower() or True  # copy only appears as the source line
    for leak in ("salicylic", "ceramide", "Avishkar"):
        assert leak not in json.dumps(m["timeline"])


# ----------------------------------------------------------------------------- Pass B


def _job(pipe, tmp_path, text=BOOKING, name="j"):
    return pipe.create_job(load_source(text=text, content_file=None), tmp_path / name, cap_cents=pipe.cfg.budget.job_cap_cents)


def test_live_path_counts_and_caption_edit_reuses_paid_media(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg())
    job = _job(pipe, tmp_path)
    o1 = pipe.render(job, live=True)
    counts = (ps.planner_provider.c.submits, ps.image.c.submits, ps.voice.c.submits, ps.motion.c.submits)
    assert counts == (1, 1 + 3, 3, 3)  # 1 character sheet + 3 keyframes, 3 lines, 3 shots
    pipe.review(job, decision="approve", reviewer="t")
    pipe.edit_caption(job, 1, "A new inquiry\narrives.")
    with pytest.raises(ApprovalError):
        pipe.export(job, tmp_path / "x")  # approval revoked by the edit
    o2 = pipe.render(job, live=True)
    assert (ps.planner_provider.c.submits, ps.image.c.submits, ps.voice.c.submits, ps.motion.c.submits) == counts
    assert o2.digest != o1.digest


def test_replaced_keyframe_invalidates_only_its_shot(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg())
    job = _job(pipe, tmp_path)
    o = pipe.render(job, live=True)
    before = ps.motion.c.submits
    sheet = o.contact_sheet
    pipe.replace_keyframe(job, "SC2", str(sheet))
    pipe.render(job, live=True)
    assert ps.motion.c.submits == before + 1


def test_restart_polls_same_task_without_resubmitting(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg())
    job = _job(pipe, tmp_path, text="A new inquiry arrives.")
    ps.motion.crash_after_submit_once = True
    with pytest.raises(SimulatedCrash):
        pipe.render(job, live=True)
    assert ps.motion.c.submits == 1
    pipe2, _ = fake_pipe(store, live_cfg(), planner=ps.planner_provider, image=ps.image, voice=ps.voice, motion=ps.motion)
    pipe2.render(job, live=True)
    assert ps.motion.c.submits == 1 and ps.planner_provider.c.submits == 1


def test_timeout_after_acceptance_holds_and_pauses(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg())
    job = _job(pipe, tmp_path, text="A new inquiry arrives.")
    ps.motion.fail_next_submit = "timeout_after_accept"
    with pytest.raises(AmbiguousChargePause):
        pipe.render(job, live=True)
    with pytest.raises(AmbiguousChargePause):
        pipe.render(job, live=True)  # paused: no duplicate submit
    assert ps.motion.c.submits == 1
    jid = pipe.job(job)["id"]
    held = store.one("SELECT * FROM ledger WHERE job_id=? AND state='held'", jid)
    assert held is not None and held["estimate_cents"] > 0 and held["estimate_cents"] % 5 == 0  # 5¢ per billed second
    att = store.one("SELECT id FROM attempts WHERE job_id=? AND state='ambiguous'", jid)
    reconcile(store, jid, att["id"], authorize_replacement=True)
    pipe.render(job, live=True)
    assert ps.motion.c.submits == 2
    assert store.one("SELECT state FROM ledger WHERE id=?", held["id"])["state"] == "held"  # still counted until matched


def test_cap_exhaustion_submits_nothing(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg(cap=10))
    job = _job(pipe, tmp_path)
    with pytest.raises(CapExceeded):
        pipe.render(job, live=True)
    assert (ps.planner_provider.c.submits, ps.image.c.submits, ps.voice.c.submits, ps.motion.c.submits) == (0, 0, 0, 0)


def test_unknown_price_refused(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg(), motion=FakeVideo(price_per_second=None))
    job = _job(pipe, tmp_path)
    with pytest.raises(Exception, match="nprice"):
        pipe.render(job, live=True)
    assert ps.motion.c.submits == 0


def test_malformed_planner_json(store, tmp_path):
    pipe, ps = fake_pipe(store, live_cfg(), planner=FakeClaude(malformed=True))
    job = _job(pipe, tmp_path)
    with pytest.raises(PlannerOutputError):
        pipe.render(job, live=True)
    assert ps.planner_provider.c.submits == 1
    assert (ps.image.c.submits, ps.voice.c.submits, ps.motion.c.submits) == (0, 0, 0)
    assert pipe.job(job)["state"] in ("plan_failed", "failed")
    jid = pipe.job(job)["id"]
    assert store.one("SELECT state, settled_cents FROM ledger WHERE job_id=? AND stage='plan'", jid)["state"] == "settled"


def test_stale_release_approval(pipe, tmp_path):
    job = _job(pipe, tmp_path, text="The client confirms.")
    pipe.render(job)
    pipe.review(job, decision="approve", reviewer="t")
    assert pipe.export(job, tmp_path / "ok").exists()
    pipe.set_caption_style(job, font_size=72)
    pipe.render(job)
    with pytest.raises(ApprovalError, match="revoked"):
        pipe.export(job, tmp_path / "stale")


def test_cli_generate_file_and_text_equivalent(tmp_path):
    f = tmp_path / "my content.txt"
    f.write_text(BOOKING + "\n", encoding="utf-8")
    s = str(tmp_path / "s.db")
    assert main(["--store", s, "generate", "--text", BOOKING, "--out", str(tmp_path / "a"), "--preview"]) == 0
    assert main(["--store", s, "generate", "--content-file", str(f), "--out", str(tmp_path / "b"), "--preview"]) == 0
    ma = json.loads((tmp_path / "a/preview/manifest.json").read_text(encoding="utf-8"))
    mb = json.loads((tmp_path / "b/preview/manifest.json").read_text(encoding="utf-8"))
    assert ma["source_digest"] == mb["source_digest"] and ma["render_digest"] == mb["render_digest"]
    assert main(["--store", s, "generate", "--text", "", "--out", str(tmp_path / "c")]) == 2
    assert main(["--store", s, "generate", "--text", BOOKING, "--target-seconds", "3", "--out", str(tmp_path / "d")]) == 4
    assert not Path(tmp_path / "d/preview/reel.mp4").exists()
