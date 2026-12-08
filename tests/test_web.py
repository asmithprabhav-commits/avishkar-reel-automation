"""Avishkar Video Generator backend: settings, the Claude Code link, Claude Studio prep, and the job queue.

No test runs the real Claude Code: the CLI is replaced by a stand-in, so nothing here uses a Claude plan.
"""

import http.client
import json
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import needs_ffmpeg

from reelgen import claude_link, studio
from reelgen.config import Config
from reelgen.errors import ReelgenError
from reelgen.intake import load_source
from reelgen.pipeline import JobOptions, Pipeline
from reelgen.planner import OfflinePlanner
from reelgen.server import App, make_handler
from reelgen.settings import WebSettings, apply_settings, load_settings, save_settings

# --------------------------------------------------------------------------- settings


def test_settings_validate_save_and_map_to_config(tmp_path):
    db = tmp_path / "s.db"
    s = load_settings(db, Config())
    assert s.claude == "claude-code" and s.claude_model == "claude-opus-5-5"
    with pytest.raises(ReelgenError, match="model ID"):
        WebSettings(claude_model="opus 5.5; rm -rf /")
    with pytest.raises(ReelgenError, match="No program"):
        WebSettings(claude_cli=str(tmp_path / "missing.exe"))
    save_settings(db, s.model_copy(update={"claude_model": "claude-sonnet-5-5", "default_style": "pencil"}))
    again = load_settings(db, Config())
    assert again.claude_model == "claude-sonnet-5-5" and again.default_style == "pencil"

    cfg = Config()
    cfg.providers.planner, cfg.providers.image, cfg.providers.motion = "claude", "runway", "runway"  # a paid reelgen.toml
    web = apply_settings(cfg, again, voice="none")
    assert web.providers.planner == "claude-code" and web.providers.claude_model == "claude-sonnet-5-5"
    assert web.providers.image == "offline" and web.providers.motion == "none" and web.providers.voice == "timing"
    assert apply_settings(cfg, again.model_copy(update={"claude": "off"})).providers.planner == "offline"
    assert cfg.providers.planner == "claude"  # the original config is untouched


# --------------------------------------------------------------------------- Claude Code link


class FakeCLI:
    """Stands in for `claude -p`: records the call and answers like the real CLI's --output-format json."""

    def __init__(self, structured=None, error=None):
        self.structured, self.error, self.calls = structured, error, []

    def __call__(self, args, **kw):
        self.calls.append((args, kw))
        if self.error:
            out = {"type": "result", "subtype": "success", "is_error": True, "result": self.error}
        else:
            out = {"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(self.structured),
                   "structured_output": self.structured, "modelUsage": {args[args.index("--model") + 1]: {}}}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(out) + "\n", stderr="")


@pytest.fixture
def fake_cli(monkeypatch, tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    monkeypatch.setenv("CLAUDE_CLI", str(exe))
    monkeypatch.setenv("CLAUDECODE", "1")  # as if started from inside a Claude Code session

    def install(fake):
        monkeypatch.setattr(claude_link.subprocess, "run", fake)
        return fake
    return install


def test_run_json_uses_the_login_not_a_key_and_strips_session_markers(fake_cli):
    fake = fake_cli(FakeCLI({"status": "ready"}))
    r = claude_link.test_connection("claude-sonnet-5-5")
    assert r["ok"] and r["answered_by"] == ["claude-sonnet-5-5"]
    args, kw = fake.calls[0]
    assert args[1] == "-p" and args[args.index("--model") + 1] == "claude-sonnet-5-5"
    assert args[args.index("--tools") + 1] == "" and "--safe-mode" in args and "--json-schema" in args
    assert "CLAUDECODE" not in kw["env"] and "ANTHROPIC_API_KEY" not in kw["env"]
    assert kw["input"] == "Reply with the word ready."  # the prompt goes on stdin, never the command line


def test_run_json_reports_login_problems_with_a_hint(fake_cli):
    fake_cli(FakeCLI(error="Not logged in · Please run /login"))
    with pytest.raises(claude_link.ClaudeCLIError) as e:
        claude_link.run_json("hi", system="s", model="claude-opus-5-5")
    assert "log in" in e.value.hint


def _claude_plan(lines):
    """What Claude's structured plan output looks like for these lines."""
    src = load_source(text=" ".join(ln.text for ln in lines), content_file=None, mode="script")
    plan = OfflinePlanner().plan(src, lines, "style")
    return {"characters": [c.model_dump(include={"id", "name", "archetype", "description", "palette"}) for c in plan.characters],
            "scenes": [{**s.model_dump(include={"line_ids", "character_ids", "subject", "prop", "setting", "action",
                                                "motion_direction"}), "visual_prompt": "Claude's picture"} for s in plan.scenes]}


def test_claude_code_planner_is_free_cached_and_falls_back(fake_cli, store, tmp_path):
    cfg = Config()
    cfg.providers.planner = "claude-code"
    pipe = Pipeline(store, cfg)
    src = load_source(text="A new inquiry arrives. The client confirms.", content_file=None, mode="script")
    job = pipe.job(pipe.create_job(src, tmp_path / "a"))
    rev = pipe.revision(job)
    fake = fake_cli(FakeCLI(_claude_plan(rev.lines)))
    ps = pipe.providers(live=False)
    assert ps.planner == "claude" and ps.planner_provider.paid is False and ps.labels["planner"] == "claude-code:claude-opus-5-5"
    plan = pipe._plan(job, rev, ps, pipe.runner(job, ps))
    assert plan.scenes[0].visual_prompt == "Claude's picture" and len(fake.calls) == 1
    pipe._plan(job, rev, ps, pipe.runner(job, ps))
    assert len(fake.calls) == 1  # cached
    assert not store.q("SELECT 1 FROM attempts")  # never in the paid-call ledger
    assert pipe.estimate(job, rev, ps).total_cents == 0

    other = pipe.job(pipe.create_job(load_source(text="Totally different words here.", content_file=None, mode="script"), tmp_path / "b"))
    fake_cli(FakeCLI(error="Not logged in · Please run /login"))
    pipe.notes = []
    plan2 = pipe._plan(other, pipe.revision(other), ps, pipe.runner(other, ps))
    assert plan2.planner == OfflinePlanner.name and "Claude could not plan" in pipe.notes[0]


def test_notes_are_drafted_by_claude_or_offline_with_a_note(fake_cli, store, tmp_path):
    cfg = Config()
    cfg.providers.planner = "claude-code"
    pipe = Pipeline(store, cfg)
    src = load_source(text="- Dr. Meera Rao joins on 14 March\n- 30% off the first visit", content_file=None, mode="notes")
    fake_cli(FakeCLI({"lines": [{"text": "Dr. Meera Rao joins on 14 March.", "source_segment_ids": ["S1"], "note": None},
                                {"text": "Your first visit is 30% off.", "source_segment_ids": ["S2"], "note": None}]}))
    rev = pipe.revision(pipe.job(pipe.create_job(src, tmp_path / "n", live_draft=True)))
    assert rev.status == "draft" and rev.lines[1].text == "Your first visit is 30% off."
    fake_cli(FakeCLI(error="Not logged in · Please run /login"))
    other = load_source(text="- the Pune clinic opens on Mondays\n- parking is free", content_file=None, mode="notes")
    rev2 = pipe.revision(pipe.job(pipe.create_job(other, tmp_path / "n2", live_draft=True)))
    assert rev2.lines and "made offline" in " ".join(rev2.issues)


# --------------------------------------------------------------------------- Claude Studio prep


def test_studio_workspace_has_timings_brief_and_style_guide(pipe, tmp_path):
    src = load_source(text="A new inquiry arrives on your phone. The client confirms.", content_file=None, mode="script")
    job = pipe.job(pipe.create_job(src, tmp_path / "s", JobOptions(style="papercut", engine="studio")))
    rev = pipe.revision(job)
    plan = OfflinePlanner().plan(src, rev.lines, "x")
    from reelgen.models import CaptionStyle, NarrationLine, WordTiming
    from reelgen.timeline import build_timeline

    narr = {ln.id: NarrationLine(line_id=ln.id, artifact_digest="x", duration=2.0, source="timing_audio", alignment="proportional",
                                 words=[WordTiming(word=w, start=i * 0.3, end=i * 0.3 + 0.25) for i, w in enumerate(ln.text.split())])
            for ln in rev.lines}
    tl = build_timeline(plan, rev.lines, narr, CaptionStyle())
    doc = studio.voice_doc(rev, narr, tl)
    assert doc["film_duration"] == round(tl.duration, 3) and doc["lines"][1]["start"] == round(tl.line_starts["L2"], 3)
    ws = studio.prepare_workspace(tmp_path / "ws", "papercut", doc, studio.brief("papercut", rev, plan, doc))
    voice = json.loads((ws / "voice.js").read_text(encoding="utf-8").removeprefix("window.VOICE = ").rstrip().rstrip(";"))
    assert voice["lines"][0]["text"] == rev.lines[0].text
    b = (ws / "BRIEF.md").read_text(encoding="utf-8")
    assert "Paper cutout" in b and rev.lines[1].text in b and "No text" in b
    for f in ("film.html", "tools/render.js", "tools/still.js", "lib/timing.js", "docs/build-rules.md", "docs/style-papercut.md"):
        assert (ws / f).exists(), f


def test_studio_refuses_cleanly_when_the_engine_is_missing(pipe, tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "engine_status", lambda: {"ready": False, "missing": ["Node.js 18 or newer"]})
    src = load_source(text="One line.", content_file=None, mode="script")
    job = pipe.job(pipe.create_job(src, tmp_path / "x", JobOptions(engine="studio")))
    with pytest.raises(ReelgenError, match="Node.js"):
        studio.make_film(pipe, job, pipe.revision(job), OfflinePlanner().plan(src, pipe.revision(job).lines, "x"), {}, type(
            "T", (), {"duration": 1.0, "line_starts": {}})())


# --------------------------------------------------------------------------- website backend, end to end


@pytest.fixture
def site(tmp_path):
    app = App(str(tmp_path / "store" / "s.db"), None, tmp_path / "runs")
    save_settings(app.store_path, WebSettings(claude="off"))  # no Claude in tests
    srv = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(app, port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield port
    srv.shutdown()


def call(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    h = {"Host": f"127.0.0.1:{port}"}
    if body is not None:
        h.update({"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
    c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    raw = r.read()
    return r.status, (json.loads(raw) if r.getheader("Content-Type", "").startswith("application/json") else raw)


def test_settings_api_round_trip(site):
    status, s = call(site, "GET", "/api/v1/settings")
    assert status == 200 and s["settings"]["claude"] == "off" and "claude-opus-5-5" in s["model_suggestions"]
    status, s = call(site, "PUT", "/api/v1/settings", {"claude_model": "claude-haiku-5-5", "default_engine": "quick"})
    assert status == 200 and s["settings"]["claude_model"] == "claude-haiku-5-5"
    assert call(site, "PUT", "/api/v1/settings", {"claude_model": "not a model!"})[0] == 400
    assert call(site, "PUT", "/api/v1/settings", {"default_effort": "extreme"})[0] == 400
    assert call(site, "PUT", "/api/v1/settings", {"drive_link": "javascript:alert(1)"})[0] == 400
    assert call(site, "PUT", "/api/v1/settings", {"drive_folder": "relative/folder"})[0] == 400
    status, e = call(site, "POST", "/api/v1/jobs", {"text": "Hello there.", "engine": "studio", "voice": "none"})
    assert status == 400 and "Claude" in e["error"]  # Claude Studio needs the Claude connection
    status, eng = call(site, "GET", "/api/v1/engine")
    assert status == 200 and {"ready", "missing", "node", "browser", "packages"} <= set(eng)


@needs_ffmpeg
@pytest.mark.e2e
def test_job_queue_makes_a_video_with_progress_and_approval(site, tmp_path):
    status, j = call(site, "POST", "/api/v1/jobs", {"text": "A new inquiry arrives. The client confirms.", "style": "stick",
                                                    "voice": "none", "engine": "quick"})
    assert status == 202 and j["task"]["state"] in ("queued", "running")
    seen, t0 = set(), time.time()
    while time.time() - t0 < 180:
        _, j = call(site, "GET", f"/api/v1/jobs/{j['job_id']}")
        seen.add(j["task"]["stage"])
        if j["task"]["state"] not in ("queued", "running"):
            break
        time.sleep(0.4)
    assert j["task"]["state"] == "done", j["task"]
    assert j["video"] and j["style"] == "stick" and j["engine"] == "quick" and j["duration"] > 2
    assert any(s.startswith("Animating") or s.startswith("Drawing") for s in seen)
    status, poster = call(site, "GET", j["poster"])
    assert status == 200 and poster[:3] == b"\xff\xd8\xff"  # a JPEG
    _, lib = call(site, "GET", "/api/v1/jobs")
    assert lib[0]["id"] == j["job_id"] and lib[0]["style_name"] == "Stick figure" and lib[0]["poster"]
    status, r = call(site, "POST", f"/api/v1/jobs/{j['job_id']}/approve", {})
    assert status == 200 and r["decision"] == "approve"
    again = call(site, "GET", f"/api/v1/jobs/{j['job_id']}")[1]
    assert again["approved"] is True
    assert again["saved_to"] is None  # nothing is copied anywhere until Save is pressed
    url = f"/api/v1/jobs/{j['job_id']}/save"
    status, err = call(site, "POST", url, {})
    assert status == 400 and "not connected" in err["error"]
    drive = tmp_path / "drive"
    drive.mkdir()
    assert call(site, "PUT", "/api/v1/settings", {"drive_folder": str(drive)})[0] == 200
    assert not list(drive.iterdir())
    status, r2 = call(site, "POST", url, {})
    saved = Path(r2["saved_to"])
    assert status == 200 and saved.parent == drive and saved.stat().st_size > 10_000 and saved.with_suffix(".srt").exists()
    assert saved.name.endswith(f"({j['job_id'][-6:]}).mp4") and "A new inquiry arrives" in saved.name
    assert call(site, "GET", f"/api/v1/jobs/{j['job_id']}")[1]["saved_to"] == str(saved)
    assert lib[0]["video"] == again["video"]
    assert call(site, "POST", f"/api/v1/jobs/{j['job_id']}/cancel", {})[0] == 400  # nothing running
    assert call(site, "GET", "/api/v1/health")[1]["app"] == "Avishkar Video Generator"


def test_chosen_model_and_effort_reach_claude(fake_cli):
    fake = fake_cli(FakeCLI({"status": "ready"}))
    cfg = apply_settings(Config(), WebSettings(default_effort="high"), model="claude-sonnet-5-5", effort="low")
    claude_link.ClaudeCodeProvider(cfg).submit({"user": "u", "system": "s", "schema": {"type": "object"}})
    args = fake.calls[0][0]
    assert args[args.index("--model") + 1] == "claude-sonnet-5-5" and args[args.index("--effort") + 1] == "low"
    claude_link.run_json("hi", system="s", model="claude-opus-5-5")
    assert "--effort" not in fake.calls[1][0]  # default effort: the flag is left out
    assert apply_settings(Config(), WebSettings(default_effort="high")).providers.claude_effort == "high"
    with pytest.raises(ReelgenError, match="Unknown effort"):
        JobOptions(effort="x") and claude_link.check_effort("x")
