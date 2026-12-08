"""Command line: python -m reelgen <command> ...

Content you pass is data for narration and visuals only; it is never executed.
"""

from __future__ import annotations

import argparse
import json
import sys
from importlib import resources
from pathlib import Path

from .budget import Ledger
from .config import load_config
from .errors import DurationError, ReelgenError
from .intake import load_source
from .models import CostEstimate, InputMode
from .paid import reconcile
from .pipeline import JobOptions, Pipeline, RenderOutcome
from .store import Store
from .styles import STYLES

CHECKLIST = [
    ("mascot", "Mascot stability: face, colours and silhouette stay consistent within and across shots"),
    ("contact", "Hand/tool contact: props touch the surface they act on; nothing floats or clips"),
    ("readability", "Readability: every caption readable on a phone at arm's length, with and without sound"),
    ("logo", "Logo: correct asset, size and placement (or none if not supplied)"),
    ("claims", "Approved claims: spoken words, captions and visuals imply no unapproved benefit or before/after"),
    ("copy", "Copy fidelity: narration and captions match the accepted script, including names, figures and CTA"),
]


def _out(msg: str = "") -> None:
    sys.stdout.write(msg + "\n")


def _fixture(name: str) -> str:
    return resources.files("reelgen").joinpath("fixtures", name).read_text(encoding="utf-8")


def _print_draft(pipe: Pipeline, job_id: str) -> None:
    job = pipe.job(job_id)
    src, rev = pipe.source(job), pipe.revision(job)
    segs = {s.id: s.text for s in src.segments}
    _out(f"Job {job_id} · revision {rev.revision} · {rev.status.upper()} · mode {src.mode.value}")
    for ln in rev.lines:
        _out(f"  {ln.id}  {ln.text}")
        if src.mode is InputMode.NOTES:
            for sid in ln.source_segment_ids:
                _out(f"        <- {sid}: {segs.get(sid, '?')}")
    if rev.issues:
        _out("  Review issues:")
        for i in rev.issues:
            _out(f"    - {i}")
    _out(f"  Draft file: {Path(job['out_dir']) / 'draft.md'}")


def _print_estimate(est: CostEstimate, cap: int) -> None:
    _out(f"Estimate (dry run, no vendor calls): {est.total_cents}¢ against a job cap of {cap}¢")
    for ln in est.lines:
        _out(f"  {ln.stage:<7} {ln.provider:<28} {ln.estimate_cents:>4}¢  {ln.units}")
    for u in est.unpriced:
        _out(f"  UNPRICED (refused): {u}")


def _print_render(o: RenderOutcome) -> None:
    _out(f"Rendered {o.kind} for job {o.job_id} revision {o.revision}: {o.duration:.3f}s")
    _out(f"  video:    {o.video}")
    _out(f"  captions: {o.srt}")
    _out(f"  manifest: {o.manifest}")
    if o.contact_sheet:
        _out(f"  contact sheet: {o.contact_sheet}")
    _out(f"  render digest: {o.digest}")
    _out(f"  next: python -m reelgen review {o.job_id} --approve --reviewer NAME   (see: python -m reelgen review --checklist)")


def _options_from_args(pipe: Pipeline, a) -> JobOptions:
    o = JobOptions(target_seconds=a.target_seconds, end_card=a.end_card, style=a.style)
    if a.logo:
        o.logo_digest = pipe.arts.put_file(a.logo, "logo")
    if a.narration_wav:
        o.narration_wav_digest = pipe.arts.put_file(a.narration_wav, "narration-import")
    if a.narration_srt:
        o.narration_srt_digest = pipe.arts.put_file(a.narration_srt, "narration-cues")
    if a.bed_audio:
        if not a.bed_license:
            raise ReelgenError("--bed-audio needs --bed-license describing the clearance.")
        o.bed_digest = pipe.arts.put_file(a.bed_audio, "bed-audio")
        o.bed_license = a.bed_license
    if a.plan_file:
        o.plan_file_digest = pipe.arts.put_file(a.plan_file, "plan-manual")
    return o


def _apply_asset_overrides(pipe: Pipeline, job_id: str, a) -> None:
    for spec in a.keyframe or []:
        scene, _, path = spec.partition("=")
        pipe.replace_keyframe(job_id, scene, path)
    for spec in a.clip or []:
        scene, _, path = spec.partition("=")
        pipe.replace_scene(job_id, scene, clip=path, license_note=a.clip_license)


def _render(pipe: Pipeline, job_id: str, *, live: bool, cap: int | None, dry_run: bool, revision: int | None = None):
    res = pipe.render(job_id, live=live, revision=revision, cap_cents=cap, dry_run=dry_run)
    if isinstance(res, CostEstimate):
        _print_estimate(res, int(pipe.job(job_id)["cap_cents"]))
    else:
        _print_render(res)
    return res


# ----------------------------------------------------------------------------- commands


def cmd_styles(pipe, a) -> int:
    group = None
    for st in STYLES.values():
        if st.group != group:
            group = st.group
            _out(f"\n{group}")
        _out(f"  {st.slug:<12} {st.name:<20} {st.looks_like}")
    _out("\nUse one with: python -m reelgen generate ... --style SLUG  (or the Style menu in `python -m reelgen serve`)")
    _out("Build guides for the 17 toonshorts styles: .claude/skills/toonshorts/references/styles/<slug>.md")
    return 0


def cmd_doctor(pipe, a) -> int:
    from .doctor import run_doctor

    ok, rows = run_doctor(pipe.cfg, pipe.store.path)
    for status, name, detail in rows:
        _out(f"[{status:<4}] {name:<34} {detail}")
    _out("All required checks passed." if ok else "Some required checks failed; see FAIL rows.")
    return 0 if ok else 5


def cmd_demo(pipe, a) -> int:
    src = load_source(text=_fixture("skincare_30s.txt"), content_file=None, mode="script")
    job_id = pipe.create_job(src, a.out, JobOptions(layout="fixture-30", kind="fixture-demo"), cap_cents=0)
    _out(f"Canonical fixture demo (offline, zero external charges). Job {job_id}")
    o = pipe.render(job_id, live=False)
    _print_render(o)
    spend = Ledger(pipe.store).summary(job_id)
    report = {"job_id": job_id, "external_charges_cents": spend.settled_cents, "reserved_cents": spend.reserved_cents,
              "held_cents": spend.held_cents, "paid_calls": len(Ledger(pipe.store).rows(job_id)),
              "providers": json.loads(Path(o.manifest).read_text(encoding="utf-8"))["providers"]}
    (Path(a.out) / "spend_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    _out(f"  spend report: {Path(a.out) / 'spend_report.json'} (settled {spend.settled_cents}¢, reserved {spend.reserved_cents}¢)")
    return 0


def cmd_generate(pipe, a) -> int:
    if a.preview and a.live:
        raise ReelgenError("Choose --preview or --live, not both.")
    live = bool(a.live)
    src = load_source(text=a.text, content_file=a.content_file, mode=a.mode, cta=a.cta)
    opts = _options_from_args(pipe, a)
    job_id = pipe.create_job(src, a.out, opts, cap_cents=a.cap_cents, live_draft=live and src.mode is InputMode.NOTES)
    _apply_asset_overrides(pipe, job_id, a)
    _print_draft(pipe, job_id)
    rev = pipe.revision(pipe.job(job_id))
    if live and rev.status != "accepted":
        _out("Notes draft created. Nothing paid has been generated beyond drafting. Review, edit or accept, then render live:")
        _out(f"  python -m reelgen draft accept {job_id} --revision {rev.revision}")
        _out(f"  python -m reelgen render {job_id} --live --revision {rev.revision} --cap-cents N")
        return 0
    try:
        _render(pipe, job_id, live=live, cap=None, dry_run=a.dry_run)
    except DurationError as exc:
        _out(f"Job {job_id} kept with your script unchanged.")
        raise exc
    if not live:
        _out(f"Live render of this exact revision later: python -m reelgen render {job_id} --live --revision {rev.revision} --cap-cents N")
    return 0


def cmd_draft(pipe, a) -> int:
    if a.draft_cmd == "show":
        _print_draft(pipe, pipe.job(a.job)["id"])
    elif a.draft_cmd == "edit":
        new_src = None
        if a.as_new_source:
            job = pipe.job(a.job)
            new_src = load_source(text=a.text, content_file=a.content_file, mode=job["mode"])
        elif a.text or a.content_file:
            raise ReelgenError("Use --as-new-source with --text/--content-file to replace the content.")
        r = pipe.edit_draft(a.job, lines_file=a.lines_file, new_source=new_src)
        _out(f"Created revision {r.revision} ({r.status}).")
        _print_draft(pipe, pipe.job(a.job)["id"])
    elif a.draft_cmd == "accept":
        r = pipe.accept(a.job, a.revision)
        _out(f"Accepted revision {r.revision} (digest {r.digest[:12]}).")
        _out(f"  Preview: python -m reelgen render {pipe.job(a.job)['id']}")
        _out(f"  Live:    python -m reelgen render {pipe.job(a.job)['id']} --live --revision {r.revision} --cap-cents N")
    return 0


def cmd_render(pipe, a) -> int:
    _render(pipe, pipe.job(a.job)["id"], live=a.live, cap=a.cap_cents, dry_run=a.dry_run, revision=a.revision)
    return 0


def cmd_estimate(pipe, a) -> int:
    _render(pipe, pipe.job(a.job)["id"], live=a.live, cap=None, dry_run=True)
    return 0


def cmd_inspect(pipe, a) -> int:
    if a.all or not a.job:
        for j in pipe.store.q("SELECT id, created_at, mode, state, current_revision, out_dir FROM jobs ORDER BY created_at"):
            _out(f"{j['id']}  {j['created_at']}  {j['mode']:<6} r{j['current_revision']}  {j['state']:<10} {j['out_dir']}")
        return 0
    job = pipe.job(a.job)
    _print_draft(pipe, job["id"])
    _out(f"State: {job['state']} · cap {job['cap_cents']}¢ · shot cap {job['shot_cap_cents']}¢ · out {job['out_dir']}")
    for r in pipe.store.q("SELECT * FROM renders WHERE job_id=? ORDER BY created_at", job["id"]):
        _out(f"  render {r['kind']:<12} r{r['revision']} {'CURRENT' if r['current'] else 'stale  '} {r['digest'][:16]} {r['video_path']}")
    for ap in pipe.store.q("SELECT * FROM approvals WHERE job_id=? ORDER BY created_at", job["id"]):
        st = f"REVOKED ({ap['revoked_reason']})" if ap["revoked_at"] else "valid"
        _out(f"  approval {ap['decision']} by {ap['reviewer']} r{ap['revision']} {ap['render_digest'][:16]} {st}")
    for at in pipe.store.q("SELECT * FROM attempts WHERE job_id=? ORDER BY created_at", job["id"]):
        _out(f"  attempt {at['id']} {at['stage']:<6} {at['scope']:<12} take {at['take']} {at['state']:<10} task={at['task_id'] or '-'}")
    for key in ("caption", "caption_style", "keyframe", "clip", "retake"):
        ov = pipe.store.overrides(job["id"], key)
        if ov:
            _out(f"  overrides[{key}]: {ov}")
    return 0


def _rerender_after(pipe, job_id: str, a) -> None:
    if getattr(a, "no_render", False):
        _out("Recorded. Re-render with: python -m reelgen render " + job_id)
        return
    last = pipe.last_render(pipe.job(job_id))
    _render(pipe, job_id, live=bool(last and last["kind"] == "live"), cap=None, dry_run=False)


def cmd_revise(pipe, a) -> int:
    job_id = pipe.job(a.job)["id"]
    if a.revise_cmd == "caption":
        pipe.edit_caption(job_id, a.cue, a.text)
    elif a.revise_cmd == "caption-style":
        pipe.set_caption_style(job_id, font_size=a.font_size, y_fraction=a.y, max_chars_per_line=a.max_chars)
    elif a.revise_cmd == "keyframe":
        pipe.replace_keyframe(job_id, a.scene, a.image)
    elif a.revise_cmd == "scene":
        if not (a.regenerate or a.clip):
            raise ReelgenError("Give --regenerate (new motion take) or --clip PATH --license TEXT.")
        pipe.replace_scene(job_id, a.scene, clip=a.clip, license_note=a.license, regenerate=a.regenerate)
    _out("Change recorded; previous approval (if any) revoked.")
    _rerender_after(pipe, job_id, a)
    return 0


def cmd_review(pipe, a) -> int:
    if a.checklist or not a.job:
        _out("Reviewer checklist (watch on a phone with sound, then again muted):")
        for k, txt in CHECKLIST:
            _out(f"  [{k}] {txt}")
        _out("Record a decision: python -m reelgen review JOB --approve|--reject --reviewer NAME [--reason TEXT] [--check KEY=yes|no ...]")
        return 0
    if a.approve == a.reject:
        raise ReelgenError("Choose exactly one of --approve or --reject.")
    checks = dict(c.split("=", 1) for c in (a.check or []))
    if a.approve and any(v.lower() in ("no", "fail", "n") for v in checks.values()):
        raise ReelgenError("A checklist item is marked 'no'; approval refused. Use --reject with a reason.")
    res = pipe.review(a.job, decision="approve" if a.approve else "reject", reviewer=a.reviewer, reason=a.reason or "",
                      checklist=checks)
    _out(f"{res['decision'].upper()} recorded for render {res['render_digest'][:16]} (revision {res['revision']}).")
    return 0


def cmd_export(pipe, a) -> int:
    dest = pipe.export(a.job, a.to)
    _out(f"Exported approved render to {dest}")
    return 0


def cmd_reconcile(pipe, a) -> int:
    _out(reconcile(pipe.store, pipe.job(a.job)["id"], a.attempt, task_id=a.task_id, charged_cents=a.charged_cents,
                   not_charged=a.not_charged, authorize_replacement=a.authorize_replacement))
    return 0


def cmd_spend(pipe, a) -> int:
    led = Ledger(pipe.store)
    jobs = [pipe.job(a.job)] if a.job else pipe.store.q("SELECT * FROM jobs ORDER BY created_at")
    _out(f"{'job':<18} {'estimated':>10} {'reserved':>9} {'held':>6} {'settled':>8} {'cap':>6}")
    for j in jobs:
        s = led.summary(j["id"])
        try:
            last_live = pipe.last_render(j)
            est = pipe.estimate(j, pipe.revision(j), pipe.providers(live=bool(last_live and last_live["kind"] == "live") or bool(a.live)))
            e = est.total_cents
        except ReelgenError:
            e = -1
        _out(f"{j['id']:<18} {e:>9}¢ {s.reserved_cents:>8}¢ {s.held_cents:>5}¢ {s.settled_cents:>7}¢ {j['cap_cents']:>5}¢")
        if a.job:
            for r in led.rows(j["id"]):
                _out(f"    {r['id']} {r['stage']:<6} {r['provider']:<26} {r['state']:<8} est {r['estimate_cents']}¢ settled {r['settled_cents']}¢ {r['note']}")
    _out("estimated = remaining uncached paid work for the next render; reserved = outstanding, not yet charged;")
    _out("held = ambiguous, awaiting reconciliation; settled = recorded charges (gross, even if credits cover them).")
    return 0


# ----------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m reelgen", description="Avishkar Video Generator")
    p.add_argument("--store", help="SQLite job store path (default: %%LOCALAPPDATA%%\\reelgen\\reelgen.db or $REELGEN_STORE)")
    p.add_argument("--config", help="reelgen.toml path (default: ./reelgen.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sv = sub.add_parser("serve", help="the Avishkar Video Generator website on http://127.0.0.1:PORT (this computer only)")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--runs", default="runs/web", help="folder for jobs created from the UI")

    sub.add_parser("doctor", help="check Python, venv, ffmpeg/ffprobe, font, store, providers")
    sub.add_parser("styles", help="list the art styles a reel can be generated in")

    d = sub.add_parser("demo", help="canonical 30 s skincare fixture, fully offline")
    d.add_argument("--out", default="runs/demo")

    g = sub.add_parser("generate", help="turn pasted text or a UTF-8 .txt/.md file into a reel")
    src = g.add_mutually_exclusive_group(required=True)
    src.add_argument("--text", help="the words for this reel (quote it)")
    src.add_argument("--content-file", help="UTF-8 .txt or .md file with the words or notes")
    g.add_argument("--mode", choices=["script", "notes"], default="script")
    g.add_argument("--preview", action="store_true", help="free offline render (default)")
    g.add_argument("--live", action="store_true", help="use configured paid providers within --cap-cents")
    g.add_argument("--out", required=True, help="job folder, e.g. runs/inquiry")
    g.add_argument("--target-seconds", type=float)
    g.add_argument("--style", choices=list(STYLES), default="avishkar", metavar="SLUG",
                   help="art style (list them with: python -m reelgen styles)")
    g.add_argument("--cta", help="explicit call to action to speak and caption (otherwise none is added)")
    g.add_argument("--end-card", action="store_true", help="append a brand end card")
    g.add_argument("--logo", help="optional logo PNG shown silently")
    g.add_argument("--keyframe", action="append", metavar="SCENE=PATH", help="supplied art for a scene, e.g. SC2=art.png")
    g.add_argument("--clip", action="append", metavar="SCENE=PATH", help="licensed clip for a scene")
    g.add_argument("--clip-license", help="clearance note for --clip")
    g.add_argument("--narration-wav", help="recorded narration for the whole script (WAV)")
    g.add_argument("--narration-srt", help="optional SRT with one cue per script line, timing --narration-wav")
    g.add_argument("--bed-audio", help="cleared music/ambience mixed beneath narration")
    g.add_argument("--bed-license", help="clearance note for --bed-audio")
    g.add_argument("--plan-file", help="manual scene plan JSON (when Claude API access is pending)")
    g.add_argument("--cap-cents", type=int, help="authorised maximum spend for this job, in US cents")
    g.add_argument("--dry-run", action="store_true", help="only estimate paid spend")

    dr = sub.add_parser("draft", help="show, edit or accept the script revision")
    dsub = dr.add_subparsers(dest="draft_cmd", required=True)
    x = dsub.add_parser("show")
    x.add_argument("job")
    x = dsub.add_parser("edit")
    x.add_argument("job")
    x.add_argument("--lines-file", help="notes mode: edited lines, each '[S1,S2] text'")
    x.add_argument("--as-new-source", action="store_true", help="replace the content itself")
    x.add_argument("--text")
    x.add_argument("--content-file")
    x = dsub.add_parser("accept")
    x.add_argument("job")
    x.add_argument("--revision", type=int)

    r = sub.add_parser("render", help="render the current revision (preview by default)")
    r.add_argument("job", help="job id (or unique prefix) or its --out folder")
    r.add_argument("--live", action="store_true")
    r.add_argument("--revision", type=int, help="must equal the current revision; guards against rendering a changed draft")
    r.add_argument("--cap-cents", type=int, help="authorised maximum for this job, in US cents")
    r.add_argument("--dry-run", action="store_true")

    e = sub.add_parser("estimate", help="dry-run price of the next render")
    e.add_argument("job")
    e.add_argument("--live", action="store_true")

    i = sub.add_parser("inspect", help="job state, revisions, renders, approvals, attempts")
    i.add_argument("job", nargs="?")
    i.add_argument("--all", action="store_true")

    rv = sub.add_parser("revise", help="caption edit, caption style, keyframe or scene replacement")
    rsub = rv.add_subparsers(dest="revise_cmd", required=True)
    x = rsub.add_parser("caption")
    x.add_argument("job")
    x.add_argument("--cue", type=int, required=True)
    x.add_argument("--text", required=True, help="same words; use \\n for a line break")
    x.add_argument("--no-render", action="store_true")
    x = rsub.add_parser("caption-style")
    x.add_argument("job")
    x.add_argument("--font-size", type=int)
    x.add_argument("--y", type=float, help="caption top as a fraction of height, e.g. 0.68")
    x.add_argument("--max-chars", type=int)
    x.add_argument("--no-render", action="store_true")
    x = rsub.add_parser("keyframe")
    x.add_argument("job")
    x.add_argument("--scene", required=True)
    x.add_argument("--image", required=True)
    x.add_argument("--no-render", action="store_true")
    x = rsub.add_parser("scene")
    x.add_argument("job")
    x.add_argument("--scene", required=True)
    x.add_argument("--regenerate", action="store_true", help="request a new motion take (paid, within caps)")
    x.add_argument("--clip", help="licensed clip to use instead")
    x.add_argument("--license", help="clearance note for --clip")
    x.add_argument("--no-render", action="store_true")

    rw = sub.add_parser("review", help="approve or reject the current render (bound to its exact bytes)")
    rw.add_argument("job", nargs="?")
    rw.add_argument("--approve", action="store_true")
    rw.add_argument("--reject", action="store_true")
    rw.add_argument("--reviewer", default="Asmith")
    rw.add_argument("--reason")
    rw.add_argument("--check", action="append", metavar="KEY=yes|no")
    rw.add_argument("--checklist", action="store_true", help="print the reviewer checklist")

    ex = sub.add_parser("export", help="copy the approved current render")
    ex.add_argument("job")
    ex.add_argument("--to", required=True)

    sp = sub.add_parser("spend", help="estimated, reserved, held and settled amounts")
    sp.add_argument("job", nargs="?")
    sp.add_argument("--live", action="store_true", help="estimate with live providers")

    x = sub.add_parser("reconcile", help="resolve an ambiguous paid attempt (maybe charged, no task ID)")
    x.add_argument("job")
    x.add_argument("--attempt", required=True)
    grp = x.add_mutually_exclusive_group(required=True)
    grp.add_argument("--task-id", help="vendor task found in the dashboard: poll it, do not resubmit")
    grp.add_argument("--charged-cents", type=int, help="vendor charged this much; output not recovered")
    grp.add_argument("--not-charged", action="store_true")
    grp.add_argument("--authorize-replacement", action="store_true", help="submit a new take; the hold stays counted")
    return p


def cmd_serve(pipe, a) -> int:
    from .server import serve

    serve(a.port, a.store, a.config, a.runs)
    return 0


COMMANDS = {"serve": cmd_serve, "styles": cmd_styles, "doctor": cmd_doctor, "demo": cmd_demo, "generate": cmd_generate, "draft": cmd_draft, "render": cmd_render,
            "estimate": cmd_estimate, "inspect": cmd_inspect, "revise": cmd_revise, "review": cmd_review,
            "export": cmd_export, "spend": cmd_spend, "reconcile": cmd_reconcile}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    a = build_parser().parse_args(argv)
    try:
        cfg = load_config(a.config)
        store = Store(a.store)
        pipe = Pipeline(store, cfg)
        return COMMANDS[a.cmd](pipe, a)
    except ReelgenError as exc:
        sys.stderr.write(f"error: {exc}\n")
        if exc.hint:
            sys.stderr.write(f"hint: {exc.hint}\n")
        return exc.exit_code
