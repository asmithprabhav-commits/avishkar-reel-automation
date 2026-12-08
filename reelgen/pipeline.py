"""Job orchestration: intake -> revisions -> plan -> narration -> timing -> art -> motion -> compose -> review -> export."""

from __future__ import annotations

import base64
import io
import json
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, field_validator

from . import art, compose
from .artifacts import ArtifactStore, atomic_copy, atomic_write_json, atomic_write_text, sha256_file
from .budget import Ledger
from .claude_link import ClaudeCodeProvider
from .config import Config
from .errors import (
    ApprovalError,
    CapExceeded,
    FidelityError,
    PlannerOutputError,
    ProviderNotConfigured,
    ReelgenError,
    UnknownPriceError,
)
from .fidelity import caption_tokens_match, check_revision
from .intake import load_source
from .models import (
    CaptionStyle,
    CostEstimate,
    CostLine,
    InputMode,
    Manifest,
    NarrationLine,
    ScenePlan,
    ScriptLine,
    ScriptRevision,
    SourceText,
    Timeline,
    now_iso,
    stable_digest,
)
from .paid import PaidRunner
from .planner import (
    OfflinePlanner,
    apply_fixture_layout,
    claude_request,
    estimate_seconds,
    lines_payload,
    load_manual_plan,
    notes_payload,
    offline_draft,
    parse_draft_json,
    parse_plan_json,
    script_lines,
    validate_plan,
)
from .store import Store
from .styles import DEFAULT_STYLE, get_style
from .timeline import build_timeline
from .voice import (
    kokoro_speech,
    proportional_words,
    sapi_speech,
    timing_audio,
    wav_duration,
    words_from_char_alignment,
)


class JobOptions(BaseModel):
    target_seconds: float | None = None
    layout: Literal["natural", "fixture-30"] = "natural"
    kind: Literal["job", "fixture-demo"] = "job"
    end_card: bool = False
    logo_digest: str | None = None
    narration_wav_digest: str | None = None
    narration_srt_digest: str | None = None
    bed_digest: str | None = None
    bed_license: str | None = None
    plan_file_digest: str | None = None
    style: str = DEFAULT_STYLE  # art style slug (reelgen.styles): preview look + live art direction
    # quick: offline art drawn in seconds; studio: Claude writes the animation in code (Claude Code login, minutes)
    engine: Literal["quick", "studio"] = "quick"
    voice: str | None = None  # website jobs: the local voice picked in the Studio form (re-renders keep it)
    model: str | None = None  # website jobs: the Claude model ID and effort picked for this video
    effort: str | None = None

    @field_validator("style")
    @classmethod
    def _known_style(cls, v: str) -> str:
        return get_style(v).slug


@dataclass
class ProviderSet:
    planner: str = "offline"  # offline | claude | manual
    planner_provider: Any = None
    image: Any = None  # None -> procedural
    voice: Any = "timing"  # "timing" | "sapi" | provider object
    motion: Any = None
    labels: dict[str, str] = field(default_factory=dict)
    untested: list[str] = field(default_factory=list)
    test_fakes: bool = False


@dataclass
class RenderOutcome:
    job_id: str
    revision: int
    kind: str
    video: Path
    srt: Path
    manifest: Path
    contact_sheet: Path | None
    digest: str
    duration: float
    estimate: CostEstimate


def _data_uri_jpeg(png_path: Path, max_side: int = 1280) -> str:
    im = Image.open(png_path).convert("RGB")
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _normalise_image(src: Path) -> bytes:
    """Cover-crop any supplied art to 1080x1920 PNG."""
    im = Image.open(src).convert("RGB")
    scale = max(1080 / im.width, 1920 / im.height)
    im = im.resize((max(1080, round(im.width * scale)), max(1920, round(im.height * scale))), Image.LANCZOS)
    x, y = (im.width - 1080) // 2, (im.height - 1920) // 2
    buf = io.BytesIO()
    im.crop((x, y, x + 1080, y + 1920)).save(buf, "PNG")
    return buf.getvalue()


class Pipeline:
    def __init__(self, store: Store, cfg: Config, providers: ProviderSet | None = None, sleep=time.sleep):
        self.store, self.cfg, self.sleep = store, cfg, sleep
        self.arts = ArtifactStore(store)
        self._override_providers = providers
        self.progress: Callable[[str, float | None], None] = lambda stage, frac=None: None  # set by the web job queue
        self.cancel: threading.Event | None = None
        self.notes: list[str] = []

    # ================================================================== providers
    def providers(self, live: bool) -> ProviderSet:
        if self._override_providers is not None:
            return self._override_providers
        p = self.cfg.providers
        if not live:
            voice = p.voice if p.voice in ("sapi", "kokoro") else "timing"
            vlabel = {"sapi": "Windows SAPI (offline)", "kokoro": f"Kokoro {p.kokoro_voice} (local, offline)"}.get(
                voice, "timing audio (NOT speech)")
            ps = ProviderSet(planner="offline", voice=voice, labels={
                "planner": OfflinePlanner.name, "image": "procedural (offline)",
                "voice": vlabel, "motion": "puppet animation: bob, blink, mouth flaps on words (offline)"})
            if p.planner == "claude-code":  # free: the Claude Code login, no API key
                ps.planner, ps.planner_provider = "claude", ClaudeCodeProvider(self.cfg)
                ps.labels["planner"] = ps.planner_provider.name
            return ps
        from .providers.live import ClaudeProvider, ElevenLabsVoice, RunwayImage, RunwayVideo

        ps = ProviderSet(planner=p.planner)
        if p.planner == "claude":
            ps.planner_provider = ClaudeProvider(self.cfg)
            ps.untested.append("Claude planner (live call not run in this handoff)")
        elif p.planner == "claude-code":
            ps.planner, ps.planner_provider = "claude", ClaudeCodeProvider(self.cfg)
        ps.image = RunwayImage(self.cfg) if p.image == "runway" else None
        if p.image == "runway":
            ps.untested.append("Runway text_to_image (live call not run)")
        if p.voice == "elevenlabs":
            ps.voice = ElevenLabsVoice(self.cfg)
            ps.untested.append("ElevenLabs TTS with timestamps (live call not run)")
        else:
            ps.voice = p.voice
        ps.motion = RunwayVideo(self.cfg) if p.motion == "runway" else None
        if p.motion == "runway":
            ps.untested.append("Runway gen4_turbo image_to_video (live call not run)")
        ps.labels = {
            "planner": ps.planner_provider.name if ps.planner_provider else p.planner,
            "image": ps.image.name if ps.image else "procedural (offline)",
            "voice": ps.voice.name if hasattr(ps.voice, "name") else str(ps.voice),
            "motion": ps.motion.name if ps.motion else "still drift (offline)",
        }
        return ps

    def runner(self, job, ps: ProviderSet) -> PaidRunner:
        p = self.cfg.providers
        return PaidRunner(self.store, self.arts, job_id=job["id"], job_cap=int(job["cap_cents"]),
                          shot_cap=int(job["shot_cap_cents"]), max_takes=p.max_takes_per_shot,
                          wait_s=p.task_wait_s, poll_s=p.poll_interval_s, sleep=self.sleep)

    # ================================================================== intake
    def create_job(self, source: SourceText, out_dir: str | Path, options: JobOptions | None = None,
                   cap_cents: int | None = None, live_draft: bool = False) -> str:
        options = options or JobOptions()
        out = Path(out_dir).resolve()
        out.mkdir(parents=True, exist_ok=True)
        job_id = self.store.new_id("job")
        cap = self.cfg.budget.job_cap_cents if cap_cents is None else cap_cents
        with self.store.tx():
            self.store.db.execute(
                "INSERT INTO jobs(id, created_at, out_dir, mode, source_json, source_digest, options_json, current_revision,"
                " state, cap_cents, shot_cap_cents) VALUES (?,?,?,?,?,?,?,1,'created',?,?)",
                (job_id, now_iso(), str(out), source.mode.value, source.model_dump_json(), source.digest,
                 options.model_dump_json(), cap, self.cfg.budget.shot_cap_cents),
            )
            self.store.event(job_id, "created", {"mode": source.mode.value, "origin": source.origin, "chars": len(source.text)})
        atomic_write_json(out / "job.json", {"job_id": job_id, "store": str(self.store.path)})
        atomic_write_text(out / "source.txt", source.text + "\n")
        job = self.store.job(job_id)
        lines, status, issues = self._initial_lines(job, source, live_draft)
        self._insert_revision(job_id, 1, lines, status, issues, parent=None, author="system")
        self.store.db.execute("UPDATE jobs SET state=? WHERE id=?", ("accepted" if status == "accepted" else "drafted", job_id))
        self.write_draft_file(job_id)
        return job_id

    def _initial_lines(self, job, source: SourceText, live_draft: bool) -> tuple[list[ScriptLine], str, list[str]]:
        if source.mode is InputMode.SCRIPT:
            lines = script_lines(source)
            check_revision(source, lines)  # proves segmentation preserved every word
            return lines, "accepted", []
        if live_draft and self.cfg.providers.planner == "claude-code":
            req = claude_request("draft", self.cfg.providers.claude_model, self.cfg.style.art_direction, notes_payload(source))
            try:
                digest = self._free_call(self.arts.key("draft", req), ClaudeCodeProvider(self.cfg), req, "draft")
                lines = parse_draft_json(self.arts.require(digest).read_bytes(), source)
            except ReelgenError as exc:  # Claude unavailable: draft offline, say so
                self.store.db.execute("DELETE FROM cache WHERE key=?", (self.arts.key("draft", req),))
                lines = offline_draft(source)
                return lines, "draft", [f"Claude could not draft this ({exc}); this draft was made offline."] + self._issues(source, lines)
        elif live_draft and self.cfg.providers.planner == "claude":
            ps = self.providers(live=True)
            req = claude_request("draft", self.cfg.providers.claude_model, self.cfg.style.art_direction, notes_payload(source))
            digest, _ = self.runner(job, ps).run(stage="draft", scope="draft", key=self.arts.key("draft", req),
                                                 provider=ps.planner_provider, request=req, kind="draft")
            try:
                lines = parse_draft_json(self.arts.require(digest).read_bytes(), source)
            except PlannerOutputError:
                self.store.db.execute("DELETE FROM cache WHERE key=?", (self.arts.key("draft", req),))
                raise
        else:
            lines = offline_draft(source)
        return lines, "draft", self._issues(source, lines)

    @staticmethod
    def _issues(source: SourceText, lines: list[ScriptLine]) -> list[str]:
        try:
            return check_revision(source, lines)
        except FidelityError as exc:
            return ["BLOCKING: " + str(exc)]

    def _insert_revision(self, job_id, rev, lines, status, issues, parent, author) -> ScriptRevision:
        r = ScriptRevision(revision=rev, status=status, lines=lines, digest=ScriptRevision.digest_for(lines),
                           created_at=now_iso(), parent_revision=parent, issues=issues, author=author)
        self.store.db.execute("INSERT INTO revisions(job_id, revision, status, body_json, digest, created_at) VALUES (?,?,?,?,?,?)",
                              (job_id, rev, status, r.model_dump_json(), r.digest, r.created_at))
        return r

    # ================================================================== accessors
    def job(self, ref: str):
        return self.store.resolve_job(ref)

    def source(self, job) -> SourceText:
        return SourceText.model_validate_json(job["source_json"])

    def options(self, job) -> JobOptions:
        return JobOptions.model_validate_json(job["options_json"])

    def art_direction(self, job) -> str:
        """The job's style as art direction for the planner and image model (reelgen.toml's for the default style)."""
        return get_style(self.options(job).style).art_direction(self.cfg.style.art_direction)

    def revision(self, job, rev: int | None = None) -> ScriptRevision:
        n = rev or job["current_revision"]
        row = self.store.one("SELECT body_json, status FROM revisions WHERE job_id=? AND revision=?", job["id"], n)
        if row is None:
            raise ReelgenError(f"Job {job['id']} has no revision {n}.")
        r = ScriptRevision.model_validate_json(row["body_json"])
        r.status = row["status"]
        return r

    # ================================================================== drafts
    def write_draft_file(self, job_id: str) -> Path:
        job = self.store.job(job_id)
        src, rev = self.source(job), self.revision(job)
        segs = {s.id: s.text for s in src.segments}
        out = Path(job["out_dir"]) / "draft.md"
        md = [f"# Draft for job {job_id} - revision {rev.revision} ({rev.status.upper()})", "",
              f"Mode: **{src.mode.value}** · source digest `{src.digest[:12]}` · script digest `{rev.digest[:12]}`", ""]
        if src.mode is InputMode.SCRIPT:
            md.append("Script mode: your exact words, split into production beats. Nothing was added or reworded.")
        else:
            md.append("Notes mode: drafted narration. Check every line against its source point before accepting.")
        md += ["", "| Line | Spoken text | Source points | Source text |", "| --- | --- | --- | --- |"]
        for ln in rev.lines:
            st = " / ".join(segs.get(s, "?") for s in ln.source_segment_ids)
            md.append(f"| {ln.id} | {ln.text} | {', '.join(ln.source_segment_ids)} | {st} |")
        terms = [f"{t.kind}: {t.text}" for t in src.protected_terms]
        md += ["", "Protected terms: " + ("; ".join(terms) if terms else "none detected"),
               f"Call to action: {src.cta or 'none supplied (none will be added)'}", ""]
        if rev.issues:
            md += ["## Review issues", ""] + [f"- {i}" for i in rev.issues] + [""]
        md += ["## Edit", "", "To edit, copy the block below into a .txt file, change the text (keep the [S..] tags),",
               f"then run: python -m reelgen draft edit {job_id} --lines-file edited.txt", "", "```"]
        md += [f"[{','.join(ln.source_segment_ids)}] {ln.text}" for ln in rev.lines]
        md += ["```", "", f"Accept: python -m reelgen draft accept {job_id} --revision {rev.revision}", ""]
        atomic_write_text(out, "\n".join(md))
        return out

    def edit_draft(self, job_ref: str, *, lines_file: str | None = None, new_source: SourceText | None = None,
                   author: str = "editor") -> ScriptRevision:
        job = self.job(job_ref)
        src = self.source(job)
        cur = self.revision(job)
        if new_source is not None:
            if new_source.mode is not src.mode:
                raise ReelgenError("The replacement source must use the same mode as the job.")
            src = new_source
            with self.store.tx():
                self.store.db.execute("UPDATE jobs SET source_json=?, source_digest=? WHERE id=?",
                                      (src.model_dump_json(), src.digest, job["id"]))
            atomic_write_text(Path(job["out_dir"]) / "source.txt", src.text + "\n")
            lines = script_lines(src) if src.mode is InputMode.SCRIPT else offline_draft(src)
            status = "accepted" if src.mode is InputMode.SCRIPT else "draft"
        else:
            if src.mode is InputMode.SCRIPT:
                raise FidelityError(
                    "Script mode lines are your exact words and cannot be reworded here.",
                    hint="To change the words, submit new content: python -m reelgen draft edit JOB --content-file new.txt --as-new-source")
            if not lines_file:
                raise ReelgenError("Give --lines-file with lines like: [S1,S2] Spoken sentence.")
            lines = []
            for raw in Path(lines_file).read_text(encoding="utf-8").splitlines():
                raw = raw.strip().lstrip("﻿")
                if not raw:
                    continue
                if not raw.startswith("[") or "]" not in raw:
                    raise ReelgenError(f"Line must start with source tags like [S1]: {raw[:60]}")
                tags, text = raw[1:].split("]", 1)
                lines.append(ScriptLine(id=f"L{len(lines) + 1}", text=text.strip(),
                                        source_segment_ids=[t.strip() for t in tags.split(",") if t.strip()]))
            status = "draft"
        issues = [] if src.mode is InputMode.SCRIPT else self._issues(src, lines)
        if src.mode is InputMode.SCRIPT:
            check_revision(src, lines)
        new_rev = cur.revision + 1
        with self.store.tx():
            r = self._insert_revision(job["id"], new_rev, lines, status, issues, parent=cur.revision, author=author)
            self.store.db.execute("UPDATE revisions SET status='superseded' WHERE job_id=? AND revision<?", (job["id"], new_rev))
            self.store.db.execute("UPDATE jobs SET current_revision=?, state=? WHERE id=?",
                                  (new_rev, "accepted" if status == "accepted" else "drafted", job["id"]))
            self._invalidate(job["id"], f"revision changed to r{new_rev}")
        self.write_draft_file(job["id"])
        return r

    def accept(self, job_ref: str, revision: int | None = None, reviewer: str = "author") -> ScriptRevision:
        job = self.job(job_ref)
        rev = self.revision(job, revision)
        if rev.revision != job["current_revision"]:
            raise ReelgenError(f"Revision {rev.revision} is not current (current is {job['current_revision']}).")
        issues = check_revision(self.source(job), rev.lines)  # raises on blocking problems
        with self.store.tx():
            self.store.db.execute("UPDATE revisions SET status='accepted' WHERE job_id=? AND revision=?", (job["id"], rev.revision))
            self.store.db.execute("UPDATE jobs SET state='accepted' WHERE id=?", (job["id"],))
            self.store.event(job["id"], "accepted", {"revision": rev.revision, "by": reviewer, "issues": issues})
        self.write_draft_file(job["id"])
        return self.revision(self.job(job["id"]), rev.revision)

    def _invalidate(self, job_id: str, reason: str) -> None:
        """Any material change: current render is stale and approvals are revoked."""
        self.store.db.execute("UPDATE renders SET current=0 WHERE job_id=?", (job_id,))
        self.store.db.execute("UPDATE approvals SET revoked_at=?, revoked_reason=? WHERE job_id=? AND revoked_at IS NULL",
                              (now_iso(), reason, job_id))
        self.store.event(job_id, "invalidated", reason)

    # ================================================================== overrides (revise)
    def current_render(self, job) -> Any:
        return self.store.one("SELECT * FROM renders WHERE job_id=? AND current=1 ORDER BY created_at DESC LIMIT 1", job["id"])

    def last_render(self, job) -> Any:
        return self.store.one("SELECT * FROM renders WHERE job_id=? ORDER BY created_at DESC LIMIT 1", job["id"])

    def edit_caption(self, job_ref: str, cue_index: int, text: str) -> None:
        job = self.job(job_ref)
        r = self.last_render(job)
        if r is None:
            raise ReelgenError("Render the job first; captions come from the measured timeline.")
        m = Manifest.model_validate_json(Path(r["manifest_path"]).read_text(encoding="utf-8"))
        cue = next((c for c in m.timeline.cues if c.index == cue_index), None)
        if cue is None:
            raise ReelgenError(f"No cue {cue_index}; the render has {len(m.timeline.cues)} cues.")
        text = text.replace("\\n", "\n")
        orig = self.store.overrides(job["id"], "caption").get(str(cue_index), cue.text)
        if not caption_tokens_match(orig, text):
            raise FidelityError("Caption edits may change line breaks and spacing only; the words must match the narration.",
                                hint=f"Cue {cue_index} says: {orig!r}")
        with self.store.tx():
            self.store.set_override(job["id"], "caption", str(cue_index), text)
            self._invalidate(job["id"], f"caption {cue_index} edited")

    def set_caption_style(self, job_ref: str, **kw) -> None:
        job = self.job(job_ref)
        cur = self.store.overrides(job["id"], "caption_style").get("style", {})
        cur.update({k: v for k, v in kw.items() if v is not None})
        CaptionStyle(**cur)
        with self.store.tx():
            self.store.set_override(job["id"], "caption_style", "style", cur)
            self._invalidate(job["id"], "caption style changed")

    def replace_keyframe(self, job_ref: str, scene_id: str, image: str) -> str:
        job = self.job(job_ref)
        digest = self.arts.put_bytes(_normalise_image(Path(image)), ".png", "keyframe-supplied")
        with self.store.tx():
            self.store.set_override(job["id"], "keyframe", scene_id, digest)
            self._invalidate(job["id"], f"keyframe for {scene_id} replaced")
        return digest

    def replace_scene(self, job_ref: str, scene_id: str, *, clip: str | None = None, license_note: str | None = None,
                      regenerate: bool = False) -> None:
        job = self.job(job_ref)
        with self.store.tx():
            if clip:
                if not license_note:
                    raise ReelgenError("Licensed clip imports need --license describing the clearance.")
                d = self.arts.put_file(clip, "clip-licensed")
                self.store.set_override(job["id"], "clip", scene_id, {"digest": d, "license": license_note})
            if regenerate:
                n = int(self.store.overrides(job["id"], "retake").get(scene_id, 0)) + 1
                self.store.set_override(job["id"], "retake", scene_id, n)
            self._invalidate(job["id"], f"scene {scene_id} replaced")

    # ================================================================== estimate
    def estimate(self, job, rev: ScriptRevision, ps: ProviderSet) -> CostEstimate:
        """Dry run: price every uncached paid call the render would make. No vendor calls."""
        lines_out: list[CostLine] = []
        unpriced: list[str] = []
        opts = self.options(job)
        plan = self._cached_plan(job, rev, ps)

        def add(stage, provider, cents, units):
            if cents is None:
                unpriced.append(f"{stage} via {provider.name}")
            else:
                lines_out.append(CostLine(stage=stage, provider=provider.name, estimate_cents=int(cents), units=units))

        if ps.planner == "claude" and plan is None and not opts.plan_file_digest:
            req = self._plan_request(job, rev)
            add("plan", ps.planner_provider, ps.planner_provider.estimate_cents(req), "1 call (max tokens)")
        n_scenes = len([s for s in plan.scenes if s.kind == "story"]) if plan else len(rev.lines)
        if hasattr(ps.voice, "estimate_cents") and not opts.narration_wav_digest:
            for ln in rev.lines:
                key = self._voice_key(ln.text, ps)
                if self.arts.cache_get(key) is None:
                    add("voice", ps.voice, ps.voice.estimate_cents({"text": ln.text}), f"{len(ln.text)} chars")
        if ps.image is not None:
            chars = len(plan.characters) if plan else n_scenes
            for _ in range(chars):
                add("image", ps.image, ps.image.estimate_cents({"ratio": "1080:1920"}), "character sheet")
            for _ in range(n_scenes):
                add("image", ps.image, ps.image.estimate_cents({"ratio": "1080:1920"}), "scene keyframe")
        if ps.motion is not None:
            secs = [estimate_seconds(ln.text) + 0.6 for ln in rev.lines]
            if plan:
                secs = []
                for s in plan.scenes:
                    if s.kind == "story":
                        secs.append(sum(estimate_seconds(next(x.text for x in rev.lines if x.id == lid)) for lid in s.line_ids) + 0.6)
            for s in secs[:n_scenes]:
                add("motion", ps.motion, ps.motion.estimate_cents({"seconds": s}), f"{s:.1f}s -> billed per vendor clip length")
        return CostEstimate(lines=lines_out, total_cents=sum(x.estimate_cents for x in lines_out), unpriced=unpriced)

    # ================================================================== render
    def render(self, job_ref: str, *, live: bool = False, revision: int | None = None, cap_cents: int | None = None,
               dry_run: bool = False) -> RenderOutcome | CostEstimate:
        job = self.job(job_ref)
        if cap_cents is not None:
            with self.store.tx():
                self.store.db.execute("UPDATE jobs SET cap_cents=? WHERE id=?", (cap_cents, job["id"]))
                self.store.event(job["id"], "cap_set", {"cap_cents": cap_cents})
            job = self.job(job["id"])
        rev = self.revision(job, revision)
        if rev.revision != job["current_revision"]:
            raise ReelgenError(f"Revision {rev.revision} is not current (r{job['current_revision']}); render the current revision.")
        if live and rev.status != "accepted":
            raise ApprovalError(f"Revision {rev.revision} is a draft. Accept it before a live render.",
                                hint=f"python -m reelgen draft accept {job['id']} --revision {rev.revision}")
        ps = self.providers(live)
        est = self.estimate(job, rev, ps)
        if dry_run:
            return est
        if est.unpriced:
            raise UnknownPriceError("Unpriced paid operations: " + ", ".join(est.unpriced),
                                    hint="Set prices in reelgen.toml [prices] or disable those providers.")
        committed = Ledger(self.store).summary(job["id"]).committed_cents
        if est.total_cents and committed + est.total_cents > int(job["cap_cents"]):
            raise CapExceeded(
                f"Estimated paid spend {est.total_cents}¢ (+{committed}¢ already committed) exceeds the job cap {job['cap_cents']}¢.",
                hint="Nothing was submitted. Re-run with --cap-cents N only if you authorise that amount.")
        with self.store.tx():
            self.store.db.execute("UPDATE jobs SET state='rendering' WHERE id=?", (job["id"],))
        runner = self.runner(job, ps)
        src, opts = self.source(job), self.options(job)
        self.notes = []
        try:
            self.progress("Planning the scenes" + (" with Claude" if ps.planner == "claude" else ""), 0.04)
            plan = self._plan(job, rev, ps, runner)
            self.progress("Recording the voice", 0.15)
            narr = self._narration(job, rev, ps, runner)
            style = CaptionStyle(**self.store.overrides(job["id"], "caption_style").get("style", {}))
            end_text = self.cfg.style.brand_name if (opts.layout == "fixture-30" or opts.end_card) else None
            if opts.end_card and opts.layout != "fixture-30" and not any(s.kind == "end_card" for s in plan.scenes):
                plan = apply_end_card(plan)
            tl = build_timeline(plan, rev.lines, narr, style, opts.target_seconds, end_text,
                                self.store.overrides(job["id"], "caption"))
            if opts.engine == "studio" and not live:
                from .studio import make_film

                film = make_film(self, job, rev, plan, narr, tl)
                return self._compose(job, rev, src, plan, narr, tl, {}, {}, style, ps, live, est, film=film)
            self.progress("Drawing the art", 0.25)
            keyframes = self._keyframes(job, plan, ps, runner)
            clips = self._motion(job, plan, tl, keyframes, ps, runner)
            return self._compose(job, rev, src, plan, narr, tl, keyframes, clips, style, ps, live, est)
        except Exception as exc:
            with self.store.tx():
                state = "paused" if isinstance(exc, CapExceeded | UnknownPriceError) or "Ambiguous" in type(exc).__name__ else "failed"
                self.store.db.execute("UPDATE jobs SET state=? WHERE id=?", (f"{state}", job["id"]))
                self.store.event(job["id"], "render_error", {"class": type(exc).__name__, "msg": str(exc)[:300]})
            raise

    # ---------------------------------------------------------------- plan
    def _plan_request(self, job, rev: ScriptRevision) -> dict:
        return claude_request("plan", self.cfg.providers.claude_model, self.art_direction(job), lines_payload(rev.lines))

    def _cached_plan(self, job, rev, ps) -> ScenePlan | None:
        if ps.planner == "claude":
            hit = self.arts.cache_get(self.arts.key("plan", self._plan_request(job, rev)))
            if hit:
                try:
                    return parse_plan_json(self.arts.require(hit[0]).read_bytes(), rev.lines, ps.labels.get("planner", "claude"))
                except PlannerOutputError:
                    return None
            return None
        return OfflinePlanner().plan(self.source(job), rev.lines, self.art_direction(job))

    def _plan(self, job, rev: ScriptRevision, ps: ProviderSet, runner: PaidRunner) -> ScenePlan:
        opts = self.options(job)
        if opts.plan_file_digest:
            plan = load_manual_plan(self.arts.require(opts.plan_file_digest), rev.lines)
        elif ps.planner == "claude" and not getattr(ps.planner_provider, "paid", True):
            req = self._plan_request(job, rev)
            key = self.arts.key("plan", req)
            try:
                plan = parse_plan_json(self.arts.require(self._free_call(key, ps.planner_provider, req, "plan")).read_bytes(),
                                       rev.lines, ps.labels.get("planner", "claude-code"))
            except ReelgenError as exc:  # Claude unavailable or off-contract: keep going offline, and say so
                self.store.db.execute("DELETE FROM cache WHERE key=?", (key,))
                self.store.event(job["id"], "planner_fallback", {"error": str(exc)[:300]})
                self.notes.append(f"Claude could not plan the scenes ({exc}); they were planned offline.")
                ps.labels["planner"] = OfflinePlanner.name + " (Claude unavailable)"
                plan = OfflinePlanner().plan(self.source(job), rev.lines, self.art_direction(job))
        elif ps.planner == "claude":
            req = self._plan_request(job, rev)
            key = self.arts.key("plan", req)
            digest, _ = runner.run(stage="plan", scope="plan", key=key, provider=ps.planner_provider, request=req, kind="plan")
            try:
                plan = parse_plan_json(self.arts.require(digest).read_bytes(), rev.lines, ps.labels.get("planner", "claude"))
            except PlannerOutputError:
                self.store.db.execute("DELETE FROM cache WHERE key=?", (key,))  # never reuse a bad plan
                with self.store.tx():
                    self.store.db.execute("UPDATE jobs SET state='plan_failed' WHERE id=?", (job["id"],))
                raise
        else:
            plan = OfflinePlanner().plan(self.source(job), rev.lines, self.art_direction(job))
        if opts.layout == "fixture-30":
            plan = apply_fixture_layout(plan)
        plan = validate_plan(plan, rev.lines)
        self.store.db.execute(
            "INSERT INTO plans(job_id, revision, plan_json, digest, created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(job_id, revision) DO UPDATE SET plan_json=excluded.plan_json, digest=excluded.digest",
            (job["id"], rev.revision, plan.model_dump_json(), plan.digest, now_iso()))
        return plan

    def _free_call(self, key: str, provider, request: dict, kind: str) -> str:
        """A call that costs nothing per request (Claude Code login): cache it, but skip the paid-call ledger."""
        if getattr(provider, "effort", ""):
            key = self.arts.key(kind, {"call": key, "effort": provider.effort})
        hit = self.arts.cache_get(key)
        if hit:
            return hit[0]
        sub = provider.submit(request)
        d = self.arts.put_bytes(sub.result.data, sub.result.suffix, kind)
        self.arts.cache_put(key, d, kind, {"via": provider.name})
        return d

    # ---------------------------------------------------------------- narration
    def _voice_key(self, text: str, ps: ProviderSet) -> str:
        v = ps.voice
        name = v.name if hasattr(v, "name") else str(v)
        p = self.cfg.providers
        voice_id = p.elevenlabs_voice_id if name.startswith("elevenlabs") else (
            f"{p.kokoro_voice}@{p.kokoro_speed}" if name == "kokoro" else None)
        return self.arts.key("voice", {"text": text, "voice": name, "voice_id": voice_id})

    def _pcm48(self, digest: str) -> tuple[str, float]:
        key = self.arts.key("pcm48", {"src": digest})
        hit = self.arts.cache_get(key)
        if hit:
            p = self.arts.require(hit[0])
            return hit[0], wav_duration(p)
        tmp = self.store.path.parent / "tmp"
        tmp.mkdir(exist_ok=True)
        out = tmp / f"{digest[:16]}_48k.wav"
        compose.to_pcm48k(self.arts.require(digest), out)
        d = self.arts.put_file(out, "narration-48k")
        self.arts.cache_put(key, d, "narration-48k")
        out.unlink(missing_ok=True)
        return d, wav_duration(self.arts.require(d))

    def _narration(self, job, rev: ScriptRevision, ps: ProviderSet, runner: PaidRunner) -> dict[str, NarrationLine]:
        opts = self.options(job)
        if opts.narration_wav_digest:
            return self._imported_narration(job, rev, opts)
        out: dict[str, NarrationLine] = {}
        for ln in rev.lines:
            key = self._voice_key(ln.text, ps)
            if hasattr(ps.voice, "submit"):
                digest, meta = runner.run(stage="voice", scope=f"line:{ln.id}", key=key, provider=ps.voice,
                                          request={"text": ln.text}, kind="voice")
                src_name, align = "elevenlabs", meta.get("alignment") or {}
                d48, dur = self._pcm48(digest)
                if align.get("characters"):
                    words = words_from_char_alignment(ln.text, align["characters"], align["character_start_times_seconds"],
                                                      align["character_end_times_seconds"])
                    alignment = "provider"
                else:
                    words, alignment = proportional_words(ln.text, 0.05, dur - 0.05), "proportional"
                out[ln.id] = NarrationLine(line_id=ln.id, artifact_digest=d48, duration=round(dur, 3), words=words,
                                           source="elevenlabs" if not getattr(ps, "test_fakes", False) else "elevenlabs",
                                           alignment=alignment)
                continue
            hit = self.arts.cache_get(key)
            if hit:
                digest, meta = hit
            else:
                if ps.voice == "timing":
                    data = timing_audio(ln.text)[0]
                elif ps.voice == "kokoro":
                    data = kokoro_speech(ln.text, self.cfg.providers.kokoro_voice, self.cfg.providers.kokoro_speed)[0]
                else:
                    data = sapi_speech(ln.text)[0]
                digest = self.arts.put_bytes(data, ".wav", "voice-offline")
                meta = {}
                self.arts.cache_put(key, digest, "voice-offline", meta)
            d48, dur = self._pcm48(digest)
            src_name = {"timing": "timing_audio", "kokoro": "kokoro"}.get(ps.voice, "sapi")
            words = (timing_audio(ln.text)[2] if ps.voice == "timing" else proportional_words(ln.text, 0.05, dur - 0.1))
            out[ln.id] = NarrationLine(line_id=ln.id, artifact_digest=d48, duration=round(dur, 3), words=words,
                                       source=src_name, alignment="proportional")
        return out

    def _imported_narration(self, job, rev: ScriptRevision, opts: JobOptions) -> dict[str, NarrationLine]:
        """One supplied WAV for the whole script, split into lines by an optional SRT (one cue per line)."""
        whole48, total = self._pcm48(opts.narration_wav_digest)
        spans: list[tuple[float, float]]
        if opts.narration_srt_digest:
            cues = compose.parse_srt(self.arts.require(opts.narration_srt_digest).read_text(encoding="utf-8"))
            if len(cues) != len(rev.lines):
                raise ReelgenError(f"Narration SRT has {len(cues)} cues; the script has {len(rev.lines)} lines (one cue per line).")
            spans = [(a, b) for a, b, _ in cues]
            alignment = "provider"
        else:
            weights = [max(1, len(ln.text)) for ln in rev.lines]
            tot, t, spans = sum(weights), 0.0, []
            for w in weights:
                spans.append((t, t + total * w / tot))
                t += total * w / tot
            alignment = "proportional"
        out = {}
        tmp = self.store.path.parent / "tmp"
        tmp.mkdir(exist_ok=True)
        for ln, (a, b) in zip(rev.lines, spans, strict=True):
            part = tmp / f"imp_{opts.narration_wav_digest[:10]}_{ln.id}.wav"
            compose.run([compose.tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-i", str(self.arts.require(whole48)),
                         "-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-c:a", "pcm_s16le", "-ar", str(compose.AUDIO_SR), "-ac", "1", str(part)])
            d = self.arts.put_file(part, "narration-48k")
            part.unlink(missing_ok=True)
            dur = wav_duration(self.arts.require(d))
            out[ln.id] = NarrationLine(line_id=ln.id, artifact_digest=d, duration=round(dur, 3),
                                       words=proportional_words(ln.text, 0.02, dur - 0.02), source="imported", alignment=alignment)
        return out

    # ---------------------------------------------------------------- keyframes
    def _keyframes(self, job, plan: ScenePlan, ps: ProviderSet, runner: PaidRunner) -> dict[str, tuple[str, str]]:
        """scene_id -> (digest, source)."""
        supplied = self.store.overrides(job["id"], "keyframe")
        style = self.options(job).style
        look = {} if style == DEFAULT_STYLE else {"look": style}  # default-style cache keys stay as they were
        self._layers: dict[str, dict] = {}
        chars = {c.id: c for c in plan.characters}
        out: dict[str, tuple[str, str]] = {}
        sheets: dict[str, str] = {}
        for sc in plan.scenes:
            if sc.kind == "montage":
                continue
            if sc.kind == "end_card":
                key = self.arts.key("endcard", {"brand": self.cfg.style.brand_name, "v": 1, **look})
                hit = self.arts.cache_get(key)
                d = hit[0] if hit else self.arts.put_bytes(art.render_end_card(self.cfg.style.brand_name, style=style),
                                                           ".png", "endcard")
                self.arts.cache_put(key, d, "endcard")
                out[sc.id] = (d, "procedural")
                continue
            if sc.id in supplied:
                out[sc.id] = (supplied[sc.id], "supplied")
                continue
            if ps.image is None:
                deps = {"v": "proc-1", "scene": sc.model_dump(mode="json", exclude={"id", "target_seconds"}),
                        "chars": [chars[c].model_dump(mode="json") for c in sc.character_ids if c in chars], **look}
                key = self.arts.key("keyframe", deps)
                lay = self._layers[sc.id] = self._scene_layers(sc, chars, deps, key, style)
                hit = self.arts.cache_get(key)
                if hit:
                    out[sc.id] = (hit[0], "procedural")
                    continue
                if look:  # the still is the styled layers flattened, so the look is drawn once
                    png = art.flatten_layers(self.arts.require(lay["bg"]).read_bytes(),
                                             [self.arts.require(p[0]).read_bytes() for p in lay["chars"]])
                else:
                    png = art.render_keyframe(sc, chars, seed=key)
                d = self.arts.put_bytes(png, ".png", "keyframe")
                self.arts.cache_put(key, d, "keyframe")
                out[sc.id] = (d, "procedural")
                continue
            refs = []
            for cid in sc.character_ids[:3]:
                ch = chars.get(cid)
                if ch is None:
                    continue
                if cid not in sheets:
                    req = {"prompt": f"Character sheet of an original mascot: {ch.description}. {self.art_direction(job)} "
                                     "Single character, front three-quarter view, plain light grey background.",
                           "ratio": "1080:1920", "model": ps.image.name}
                    sheets[cid], _ = runner.run(stage="image", scope=f"char:{cid}", key=self.arts.key("sheet", req),
                                                provider=ps.image, request=req, kind="character-sheet")
                refs.append({"uri": _data_uri_jpeg(self.arts.require(sheets[cid]), 768), "tag": f"char{cid}"[:16]})
            req = {"prompt": sc.visual_prompt, "ratio": "1080:1920", "model": ps.image.name,
                   "reference_images": refs}
            key = self.arts.key("keyframe", {"prompt": sc.visual_prompt, "model": ps.image.name,
                                             "sheets": [sheets.get(c) for c in sc.character_ids]})
            d, _ = runner.run(stage="image", scope=f"scene:{sc.id}", key=key, provider=ps.image, request=req, kind="keyframe")
            out[sc.id] = (d, "generated")
        return out

    def _scene_layers(self, sc, chars, deps, seed, style: str = DEFAULT_STYLE) -> dict:
        lkey = self.arts.key("layers", {**deps, "v": "layers-1"})
        hit = self.arts.cache_get(lkey)
        if hit:
            return json.loads(self.arts.require(hit[0]).read_text(encoding="utf-8"))
        lay = art.render_scene_layers(sc, chars, seed=seed, style=style)
        layers = {"bg": self.arts.put_bytes(lay["bg"], ".png", "layer-bg"),
                  "chars": [[self.arts.put_bytes(p, ".png", "layer-pose") for p in poses] for poses in lay["chars"]]}
        d = self.arts.put_bytes(json.dumps(layers).encode("utf-8"), ".json", "layers")
        self.arts.cache_put(lkey, d, "layers")
        return layers

    # ---------------------------------------------------------------- motion
    def _motion(self, job, plan: ScenePlan, tl: Timeline, keyframes, ps: ProviderSet, runner: PaidRunner) -> dict[str, tuple[str, str]]:
        """scene_id -> (clip digest, 'generated'|'licensed')."""
        clips_over = self.store.overrides(job["id"], "clip")
        retakes = self.store.overrides(job["id"], "retake")
        out: dict[str, tuple[str, str]] = {}
        by_scene = {s.id: s for s in plan.scenes}
        for shot in tl.shots:
            sc = by_scene[shot.scene_id]
            if sc.kind != "story":
                continue
            if sc.id in clips_over:
                out[sc.id] = (clips_over[sc.id]["digest"], "licensed")
                continue
            if ps.motion is None:
                continue
            kd = keyframes[sc.id][0]
            prompt = (f"{sc.motion_direction} Keep the character's face, colours and silhouette identical to the first frame; "
                      f"the {sc.prop or 'prop'} stays in contact with the surface; close-up framing, no text.")
            deps = {"keyframe": kd, "prompt": prompt, "seconds": ps.motion.billable_seconds(shot.duration)
                    if hasattr(ps.motion, "billable_seconds") else round(shot.duration), "model": ps.motion.name,
                    "retake": int(retakes.get(sc.id, 0))}
            req = {"image_data_uri": _data_uri_jpeg(self.arts.require(kd)), "prompt": prompt, "seconds": shot.duration}
            d, _ = runner.run(stage="motion", scope=f"shot:{sc.id}", key=self.arts.key("motion", deps), provider=ps.motion,
                              request=req, kind="motion")
            out[sc.id] = (d, "generated")
        return out

    # ---------------------------------------------------------------- compose
    def _compose(self, job, rev, src, plan, narr, tl: Timeline, keyframes, clips, style, ps: ProviderSet, live: bool,
                 est: CostEstimate, film: str | None = None) -> RenderOutcome:
        opts = self.options(job)
        kind = "fixture-demo" if opts.kind == "fixture-demo" else ("live" if live else "preview")
        out_dir = Path(job["out_dir"]) / ("live" if live else "preview")
        work = out_dir / ".work"
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        by_scene = {s.id: s for s in plan.scenes}
        seg_paths: list[Path] = []
        if film is not None:  # Claude Studio: one film for the whole reel
            seg_paths.append(self._cached_segment({"v": 1, "film": film, "d": tl.duration},
                                                  partial(compose.clip_segment, self.arts.require(film), tl.duration)))
        for i, shot in enumerate([] if film is not None else tl.shots):
            self.progress("Animating", 0.3 + 0.55 * i / max(1, len(tl.shots)))
            sc = by_scene[shot.scene_id]
            if sc.kind == "montage":
                imgs = [self.arts.require(keyframes[s.id][0]) for s in plan.scenes if s.kind == "story"]
                deps = {"v": 1, "montage": [keyframes[s.id][0] for s in plan.scenes if s.kind == "story"], "d": shot.duration}
                seg_paths.append(self._cached_segment(deps, partial(_montage, imgs, shot.duration)))
            elif sc.id in clips:
                cd = clips[sc.id][0]
                shot.clip_digest, shot.clip_source = cd, clips[sc.id][1]  # type: ignore[assignment]
                deps = {"v": 1, "clip": cd, "d": shot.duration}
                seg_paths.append(self._cached_segment(deps, partial(compose.clip_segment, self.arts.require(cd), shot.duration)))
            elif keyframes[sc.id][1] == "procedural" and sc.id in getattr(self, "_layers", {}):
                lay = self._layers[sc.id]
                words = []
                for lid in shot.line_ids:
                    base = tl.line_starts[lid] - shot.start
                    words += [(base + w.start, base + w.end) for w in narr[lid].words]
                talk = compose.mouth_flaps(words)
                deps = {"v": 2, "anim": lay, "d": shot.duration, "talk": [round(x, 3) for ab in talk for x in ab], "seed": i}
                bgp = self.arts.require(lay["bg"])
                poses = [[self.arts.require(d) for d in ps_] for ps_ in lay["chars"]]
                seg_paths.append(self._cached_segment(deps, partial(_anim, bgp, poses, shot.duration, talk, i)))
            else:
                kd = keyframes[sc.id][0]
                shot.keyframe_digest = kd
                deps = {"v": 1, "still": kd, "d": shot.duration, "seed": i}
                seg_paths.append(self._cached_segment(deps, partial(_still, self.arts.require(kd), shot.duration, i)))
            if sc.id in keyframes:
                shot.keyframe_digest = keyframes[sc.id][0]
        self.progress("Adding the voice and captions", 0.9)
        concat = work / "video.mp4"
        compose.concat_segments(seg_paths, concat, work)
        narr_wav = work / "narration.wav"
        compose.assemble_narration([(self.arts.require(narr[lid].artifact_digest), tl.line_starts[lid]) for lid in tl.line_starts],
                                   tl.duration, narr_wav)
        label = None
        if not live:
            art_by = f"animated by Claude ({self.cfg.providers.claude_model})" if film is not None else "offline art"
            label = f"PREVIEW · {art_by} + " + {"timing": "timing audio (not speech)", "kokoro": "local voice"}.get(ps.voice, "offline voice")
            if rev.status == "draft":
                label += f" · DRAFT r{rev.revision}"
            if opts.style != DEFAULT_STYLE:
                label += f"\nStyle: {get_style(opts.style).name} (preview look)"
        elif ps.test_fakes:
            label = "TEST PROVIDERS · not for release"
        end_card = None
        if tl.end_card_text:
            es = next((s for s in tl.shots if by_scene[s.scene_id].kind == "end_card"), None)
            if es:
                end_card = (tl.end_card_text, es.start + 0.2, es.end)
        tmp_out = work / "reel.mp4"
        compose.final_render(
            video=concat, narration=narr_wav, duration=tl.duration, cues=tl.cues, style=style, workdir=work, out=tmp_out,
            label=label, end_card=end_card,
            bed=self.arts.require(opts.bed_digest) if opts.bed_digest else None,
            logo=self.arts.require(opts.logo_digest) if opts.logo_digest else None)
        video = out_dir / "reel.mp4"
        srt = out_dir / "reel.srt"
        atomic_copy(tmp_out, video)
        digest = sha256_file(video)
        srt_text = compose.write_srt(tl.cues, work / "reel.srt")
        atomic_write_text(srt, srt_text)
        sheet = out_dir / "contact_sheet.png"
        try:
            compose.contact_sheet(video, tl.duration, sheet)
        except Exception:  # noqa: BLE001 - QC aid only
            sheet = None
        spend = Ledger(self.store).summary(job["id"])
        untested = list(ps.untested)
        if any(n.source == "timing_audio" for n in narr.values()):
            untested.append("Narration is timing audio (tones), not speech: voice quality and lip sync not assessed.")
        untested.append("Creative quality (mascot stability, hand/tool contact, readability on a phone) needs human review.")
        untested += self.notes
        manifest = Manifest(
            kind=kind,
            label=label or "LIVE RENDER",
            job_id=job["id"], revision=rev.revision, script_digest=rev.digest, source_digest=src.digest,
            input_mode=src.mode, spoken_text=rev.lines, plan_digest=plan.digest, scenes=plan.scenes,
            characters=plan.characters, narration=list(narr.values()), timeline=tl, providers=ps.labels,
            untested=untested, caption_style=style, duration_seconds=tl.duration, video_file=video.name, srt_file=srt.name,
            style=opts.style,
            engine="studio" if film is not None else "quick",
            render_digest=digest,
            spend_cents={"estimated_this_render": est.total_cents, "reserved": spend.reserved_cents,
                         "held_ambiguous": spend.held_cents, "settled": spend.settled_cents},
            created_at=now_iso(),
        )
        mpath = out_dir / "manifest.json"
        atomic_write_text(mpath, manifest.model_dump_json(indent=2))
        state_digest = stable_digest({"rev": rev.digest, "plan": plan.digest, "cues": [c.model_dump() for c in tl.cues]})
        with self.store.tx():
            prev = self.store.q("SELECT digest FROM renders WHERE job_id=? AND current=1", job["id"])
            self.store.db.execute("UPDATE renders SET current=0 WHERE job_id=?", (job["id"],))
            self.store.db.execute(
                "INSERT INTO renders(id, job_id, revision, kind, digest, video_path, srt_path, manifest_path, state_digest, current, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,1,?)",
                (self.store.new_id("rnd"), job["id"], rev.revision, kind, digest, str(video), str(srt), str(mpath), state_digest, now_iso()))
            self.store.db.execute(
                "UPDATE approvals SET revoked_at=?, revoked_reason='render bytes changed' WHERE job_id=? AND revoked_at IS NULL AND render_digest<>?",
                (now_iso(), job["id"], digest))
            self.store.db.execute("UPDATE jobs SET state='rendered' WHERE id=?", (job["id"],))
            self.store.event(job["id"], "rendered", {"kind": kind, "digest": digest[:16], "prev": [p["digest"][:16] for p in prev]})
        shutil.rmtree(work, ignore_errors=True)
        return RenderOutcome(job["id"], rev.revision, kind, video, srt, mpath, sheet, digest, tl.duration, est)

    def _cached_segment(self, deps: dict, make) -> Path:
        key = self.arts.key("segment", deps)
        hit = self.arts.cache_get(key)
        if hit:
            return self.arts.require(hit[0])
        tmp = self.store.path.parent / "tmp"
        tmp.mkdir(exist_ok=True)
        p = tmp / f"seg_{key.split(':')[1][:16]}.mp4"
        make(p)
        d = self.arts.put_file(p, "segment")
        self.arts.cache_put(key, d, "segment")
        p.unlink(missing_ok=True)
        return self.arts.require(d)

    # ================================================================== review / export
    def review(self, job_ref: str, *, decision: str, reviewer: str, reason: str = "", checklist: dict | None = None) -> dict:
        job = self.job(job_ref)
        r = self.current_render(job)
        if r is None:
            raise ApprovalError("No current render to review (it may have been invalidated by an edit).",
                                hint=f"Re-render: python -m reelgen render {job['id']}")
        actual = sha256_file(r["video_path"])
        if actual != r["digest"]:
            raise ApprovalError("The video file on disk no longer matches the rendered bytes; review refused.",
                                hint="Re-render to regenerate it.")
        if r["revision"] != job["current_revision"]:
            raise ApprovalError("The current render is for an older revision.")
        aid = self.store.new_id("apr")
        with self.store.tx():
            self.store.db.execute(
                "INSERT INTO approvals(id, job_id, revision, render_digest, reviewer, decision, reason, checklist_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (aid, job["id"], r["revision"], r["digest"], reviewer, decision, reason, json.dumps(checklist or {}), now_iso()))
            self.store.event(job["id"], "review", {"decision": decision, "by": reviewer, "digest": r["digest"][:16]})
        return {"approval_id": aid, "render_digest": r["digest"], "revision": r["revision"], "decision": decision}

    def export(self, job_ref: str, to: str | Path) -> Path:
        job = self.job(job_ref)
        r = self.current_render(job)
        if r is None:
            raise ApprovalError("No current render; an edit invalidated it. Re-render, review, then export.")
        ap = self.store.one(
            "SELECT * FROM approvals WHERE job_id=? AND render_digest=? AND revision=? AND decision='approve' AND revoked_at IS NULL"
            " ORDER BY created_at DESC LIMIT 1", job["id"], r["digest"], r["revision"])
        if ap is None:
            stale = self.store.one("SELECT revoked_reason FROM approvals WHERE job_id=? AND revoked_at IS NOT NULL ORDER BY revoked_at DESC LIMIT 1", job["id"])
            raise ApprovalError(
                "Export needs an approval of the current render." + (f" (Last approval was revoked: {stale['revoked_reason']}.)" if stale else ""),
                hint=f"python -m reelgen review {job['id']} --approve --reviewer NAME")
        if sha256_file(r["video_path"]) != r["digest"]:
            raise ApprovalError("Video bytes changed since approval; export refused.")
        dest = Path(to)
        dest.mkdir(parents=True, exist_ok=True)
        for p in (r["video_path"], r["srt_path"], r["manifest_path"]):
            atomic_copy(p, dest / Path(p).name)
        atomic_write_json(dest / "approval.json", {k: ap[k] for k in ap.keys()})
        with self.store.tx():
            self.store.event(job["id"], "exported", {"to": str(dest), "digest": r["digest"][:16]})
        return dest


def _montage(imgs, seconds, out):
    compose.montage_segment(imgs, seconds, out)


def _anim(bg, poses, seconds, talk, seed, out):
    compose.animated_segment(bg, poses, seconds, talk, out, seed)


def _still(image, seconds, seed, out):
    compose.still_segment(image, seconds, out, seed)


def apply_end_card(plan: ScenePlan) -> ScenePlan:
    from .models import Scene

    scenes = list(plan.scenes) + [Scene(id="END", kind="end_card", line_ids=[], source_segment_ids=[], character_ids=[],
                                        subject="end card", prop="", setting="dark", action="brand end card",
                                        motion_direction="Slow drift.", visual_prompt="original end card", target_seconds=2.5)]
    return ScenePlan(planner=plan.planner, characters=plan.characters, scenes=scenes)


def new_job_from_content(pipe: Pipeline, *, text: str | None, content_file: str | None, mode: str, out: str,
                         cta: str | None = None, options: JobOptions | None = None, cap_cents: int | None = None,
                         live_draft: bool = False) -> str:
    src = load_source(text=text, content_file=content_file, mode=mode, cta=cta)
    return pipe.create_job(src, out, options, cap_cents=cap_cents, live_draft=live_draft)


__all__ = ["Pipeline", "ProviderSet", "JobOptions", "RenderOutcome", "new_job_from_content", "ProviderNotConfigured"]
