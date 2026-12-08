"""Avishkar Video Generator: the local website and its backend.  python -m reelgen serve -> http://127.0.0.1:8765

* Binds to 127.0.0.1 only; Host and Origin checks block DNS rebinding and cross-site requests.
* REST API under /api/v1 (see the API page in the website). Writes take JSON only.
* Renders run in a background queue (reelgen.jobs), one at a time, with live progress.
* Claude is reached through the Claude Code login (reelgen.claude_link): no API keys, no paid calls.
"""

from __future__ import annotations

import io
import json
import mimetypes
import re
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import __version__, claude_link, studio
from .config import load_config
from .errors import DurationError, ReelgenError
from .intake import load_source
from .jobs import JobQueue, Task
from .models import InputMode
from .pipeline import JobOptions, Pipeline
from .settings import (
    VOICES,
    WebSettings,
    apply_settings,
    load_settings,
    save_settings,
)
from .store import Store, default_store_path
from .styles import STYLES, get_style

APP_NAME = "Avishkar Video Generator"
WEB_DIR = Path(__file__).parent / "assets" / "web"
MEDIA = {"reel.mp4", "reel.srt", "contact_sheet.png", "manifest.json", "poster.jpg"}
MAX_BODY = 1_000_000
CSP = ("default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
       "script-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2",
         ".svg": "image/svg+xml", ".html": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8"}
PREVIEW_TEXT = "A new inquiry arrives on your phone."


class App:
    def __init__(self, store_path: str | None, config_path: str | None, runs_dir: Path, warm_previews: bool = False):
        self.store_path = Path(store_path) if store_path else default_store_path()
        self.config_path, self.runs = config_path, Path(runs_dir)
        self.queue = JobQueue(self._run_task)
        self._preview_locks: dict[str, threading.Lock] = {s: threading.Lock() for s in STYLES}
        self.install = {"state": "idle", "error": None}
        if warm_previews:
            threading.Thread(target=self._warm_previews, daemon=True).start()

    # ------------------------------------------------------------------ settings and pipelines
    def settings(self) -> WebSettings:
        return load_settings(self.store_path, load_config(self.config_path))

    def pipe(self, voice: str | None = None, store: Store | None = None, model: str | None = None,
             effort: str | None = None) -> Pipeline:
        cfg = apply_settings(load_config(self.config_path), self.settings(), voice, model, effort)
        return Pipeline(store or Store(self.store_path), cfg)

    # ------------------------------------------------------------------ jobs
    def create(self, body: dict) -> str:
        s = self.settings()
        src = load_source(text=body.get("text"), content_file=None, mode=body.get("mode") or "script")
        voice = body.get("voice") or s.default_voice
        if voice not in VOICES:
            raise ReelgenError(f"Unknown voice '{voice}'.")
        engine = body.get("engine") or s.default_engine
        if engine not in ("quick", "studio"):
            raise ReelgenError(f"Unknown engine '{engine}'.", hint="Use quick or studio.")
        if engine == "studio":
            if s.claude != "claude-code":
                raise ReelgenError("Claude Studio needs the Claude connection.", hint="Turn on Claude in Settings.")
            st = studio.engine_status()
            if not st["ready"]:
                raise ReelgenError("Claude Studio is not ready on this computer: " + "; ".join(st["missing"]) + ".",
                                   hint="Open Settings to finish the setup, or use Quick preview.")
        model = claude_link.check_model_id(body.get("model") or s.claude_model)
        effort = claude_link.check_effort(s.default_effort if body.get("effort") is None else body.get("effort"))
        target = body.get("target_seconds")
        opts = JobOptions(target_seconds=float(target) if target else None, style=get_style(body.get("style") or s.default_style).slug,
                          engine=engine, voice=voice, model=model, effort=effort)
        pipe = self.pipe(voice, model=model, effort=effort)
        try:
            out = self.runs / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
            live_draft = src.mode is InputMode.NOTES and pipe.cfg.providers.planner == "claude-code"
            job_id = pipe.create_job(src, out, opts, live_draft=live_draft)
        finally:
            pipe.store.close()
        self.queue.submit(job_id, "render", engine)
        return job_id

    def accept(self, job_id: str) -> None:
        pipe = self.pipe()
        try:
            job = pipe.job(job_id)
            pipe.accept(job["id"])
            engine = pipe.options(job).engine
        finally:
            pipe.store.close()
        self.queue.submit(job["id"], "render", engine)

    def _run_task(self, task: Task) -> None:
        store = Store(self.store_path)
        try:
            opts = JobOptions.model_validate_json(store.job(task.job_id)["options_json"])
            pipe = self.pipe(opts.voice, store, opts.model, opts.effort)
            pipe.progress, pipe.cancel = task.update, task.cancel
            outcome = pipe.render(task.job_id)
            task.update("Making the thumbnail", 0.97)
            _poster(outcome.video)
        finally:
            store.close()

    # ------------------------------------------------------------------ Google Drive (only when Save is pressed)
    def drive_path(self, job) -> Path | None:
        """The file this job saves as in the Drive folder: one stable name per job. None until a folder is set."""
        folder = self.settings().drive_folder
        if not folder:
            return None
        words = " ".join(json.loads(job["source_json"])["text"].split()[:9])
        name = re.sub(r"[^\w .,'-]+", "", words).strip(" .") or "video"
        return Path(folder).expanduser() / f"{job['created_at'][:10]} {name} ({job['id'][-6:]}).mp4"

    def saved_to(self, job) -> str | None:
        p = self.drive_path(job)
        return str(p) if p is not None and p.exists() else None

    def save_to_drive(self, job_id: str) -> str:
        pipe = self.pipe()
        try:
            job = pipe.job(job_id)
            r = pipe.current_render(job)
            if r is None:
                raise ReelgenError("There is no finished video to save yet.")
            dest = self.drive_path(job)
            if dest is None or not dest.parent.is_dir():
                raise ReelgenError("Your Google Drive folder is not connected.",
                                   hint="Install Google Drive for desktop, then paste the folder's path in Settings.")
            try:
                shutil.copy2(r["video_path"], dest)
                shutil.copy2(r["srt_path"], dest.with_suffix(".srt"))
            except OSError as exc:
                raise ReelgenError(f"Could not save to {dest.parent}: {exc}") from exc
            pipe.store.event(job["id"], "saved_copy", {"path": str(dest)})
            return str(dest)
        finally:
            pipe.store.close()

    def job_view(self, pipe: Pipeline, job_id: str) -> dict:
        job = pipe.job(job_id)
        rev, opts, src = pipe.revision(job), pipe.options(job), pipe.source(job)
        st = get_style(opts.style)
        v = {"job_id": job["id"], "created_at": job["created_at"], "title": _title(src.text), "text": src.text,
             "mode": job["mode"], "style": st.slug, "style_name": st.name, "engine": opts.engine, "voice": opts.voice,
             "model": opts.model, "effort": opts.effort, "state": job["state"], "revision": rev.revision, "status": rev.status, "issues": rev.issues,
             "lines": [{"id": ln.id, "text": ln.text, "sources": ",".join(ln.source_segment_ids)} for ln in rev.lines],
             "video": None, "approved": False, "task": self.queue.get(job["id"])}
        r = pipe.current_render(job)
        if r is not None:
            base = f"/media/{job['id']}"
            manifest = json.loads(Path(r["manifest_path"]).read_text(encoding="utf-8"))
            v.update(video=f"{base}/reel.mp4", srt=f"{base}/reel.srt", sheet=f"{base}/contact_sheet.png",
                     poster=f"{base}/poster.jpg", manifest=f"{base}/manifest.json", duration=manifest["duration_seconds"],
                     planner=manifest["providers"].get("planner"), notes=manifest.get("untested", []),
                     saved_to=self.saved_to(job),
                     approved=pipe.store.one("SELECT 1 FROM approvals WHERE job_id=? AND render_digest=? AND decision='approve' "
                                             "AND revoked_at IS NULL", job["id"], r["digest"]) is not None)
        return v

    def jobs(self, pipe: Pipeline, limit: int = 60) -> list[dict]:
        rows = pipe.store.q("SELECT id, created_at, mode, state, current_revision, options_json, source_json FROM jobs "
                            "ORDER BY created_at DESC LIMIT ?", limit)
        out = []
        for r in rows:
            o = json.loads(r["options_json"])
            cur = pipe.store.one("SELECT video_path, manifest_path FROM renders WHERE job_id=? AND current=1", r["id"])
            dur = None
            if cur is not None:
                try:
                    dur = json.loads(Path(cur["manifest_path"]).read_text(encoding="utf-8"))["duration_seconds"]
                except (OSError, ValueError, KeyError):
                    pass
            style = STYLES.get(o.get("style", "avishkar"), STYLES["avishkar"])
            out.append({"id": r["id"], "created_at": r["created_at"], "title": _title(json.loads(r["source_json"])["text"]),
                        "mode": r["mode"], "state": r["state"], "rev": r["current_revision"], "style": style.slug,
                        "style_name": style.name, "engine": o.get("engine", "quick"), "duration": dur,
                        "poster": f"/media/{r['id']}/poster.jpg" if cur is not None else None,
                        "video": f"/media/{r['id']}/reel.mp4" if cur is not None else None, "task": self.queue.get(r["id"]),
                        "saved_to": self.saved_to(pipe.job(r["id"])) if cur is not None else None})
        return out

    # ------------------------------------------------------------------ status
    def health(self) -> dict:
        s = self.settings()
        cli = claude_link.find_cli(s.claude_cli or None)
        return {"app": APP_NAME, "version": __version__, "ffmpeg": bool(shutil.which("ffmpeg")),
                "claude": {"mode": s.claude, "model": s.claude_model, "cli": str(cli) if cli else None},
                "busy": self.queue.busy()}

    def start_install(self) -> None:
        if self.install["state"] == "running":
            return
        self.install = {"state": "running", "error": None}

        def go():
            try:
                studio.install_packages()
                self.install = {"state": "done", "error": None}
            except ReelgenError as exc:
                self.install = {"state": "failed", "error": str(exc)}

        threading.Thread(target=go, daemon=True).start()

    # ------------------------------------------------------------------ style previews
    def style_preview(self, slug: str) -> Path:
        slug = get_style(slug).slug
        d = self.store_path.parent / "style-previews"
        p = d / f"{slug}-v1.jpg"
        if p.exists():
            return p
        with self._preview_locks[slug]:
            if not p.exists():
                from PIL import Image

                from . import art
                from .planner import OfflinePlanner, script_lines

                src = load_source(text=PREVIEW_TEXT, content_file=None, mode="script")
                plan = OfflinePlanner().plan(src, script_lines(src), "preview")
                png = art.render_keyframe(plan.scenes[0], {c.id: c for c in plan.characters}, seed="style-preview", style=slug)
                d.mkdir(parents=True, exist_ok=True)
                img = Image.open(io.BytesIO(png)).convert("RGB").resize((360, 640), Image.LANCZOS)
                tmp = p.with_suffix(".tmp")
                img.save(tmp, "JPEG", quality=84, optimize=True)
                tmp.replace(p)
        return p

    def _warm_previews(self) -> None:
        for slug in STYLES:
            try:
                self.style_preview(slug)
            except Exception:  # noqa: BLE001 - previews are decoration
                traceback.print_exc()


def _title(text: str) -> str:
    t = " ".join(text.split())
    return t if len(t) <= 72 else t[:70].rstrip() + "…"


def _poster(video: Path) -> None:
    out = video.parent / "poster.jpg"
    try:
        subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", "1.0", "-i", str(video),
                        "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", str(out)], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass


def make_handler(app: App, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class H(BaseHTTPRequestHandler):
        server_version = "AvishkarVideoGenerator"
        sys_version = ""

        def end_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def _trusted(self, write: bool) -> bool:
            """Block DNS rebinding (Host check) and cross-site requests from other web pages (Origin/content type)."""
            if self.headers.get("Host", "") not in allowed_hosts:
                return False
            if not write:
                return True
            origin = self.headers.get("Origin")
            if origin is not None and origin not in allowed_origins:
                return False
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            return ctype == "application/json"  # forces a CORS preflight, which this server never approves

        def log_message(self, fmt, *args):  # quiet; no content in logs
            pass

        def _json(self, code: int, obj) -> None:
            b = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ReelgenError("Request too large.")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError as exc:
                raise ReelgenError("The request body is not valid JSON.") from exc
            if not isinstance(body, dict):
                raise ReelgenError("The request body must be a JSON object.")
            return body

        def do_GET(self):  # noqa: N802
            if not self._trusted(write=False):
                return self._json(403, {"error": "forbidden"})
            self._guard(lambda: self._get(unquote(urlparse(self.path).path)))

        def do_POST(self):  # noqa: N802
            self._write("POST")

        def do_PUT(self):  # noqa: N802
            self._write("PUT")

        def _write(self, method: str):
            if not self._trusted(write=True):
                return self._json(403, {"error": "forbidden: requests must come from the local page"})
            self._guard(lambda: self._post(method, urlparse(self.path).path, self._body()))

        def _guard(self, fn):
            try:
                fn()
            except DurationError as e:
                self._json(422, {"error": str(e), "hint": e.hint})
            except ReelgenError as e:
                self._json(404 if str(e).startswith("No job") else 400,
                           {"error": str(e), "hint": e.hint})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self._json(500, {"error": f"{type(e).__name__}: {e}"})

        # -------------------------------------------------------------- GET
        def _get(self, path: str):
            if path in ("/", "/index.html"):
                return self._file(WEB_DIR / "index.html", page=True)
            if path.startswith("/assets/"):
                return self._static(path[len("/assets/"):])
            if path.startswith("/media/"):
                return self._media(path)
            parts = [p for p in path.split("/") if p]
            if parts[:2] != ["api", "v1"]:
                return self._json(404, {"error": "not found"})
            r = parts[2:]
            if r == ["health"]:
                return self._json(200, app.health())
            if r == ["styles"]:
                return self._json(200, [{**s.as_dict(), "preview": f"/api/v1/styles/{s.slug}/preview.jpg"} for s in STYLES.values()])
            if len(r) == 3 and r[0] == "styles" and r[2] == "preview.jpg":
                return self._file(app.style_preview(r[1]), cache=True)
            if r == ["voices"]:
                return self._json(200, [{"id": k, "name": v} for k, v in VOICES.items()])
            if r == ["settings"]:
                s = app.settings()
                cli = claude_link.find_cli(s.claude_cli or None)
                return self._json(200, {"settings": s.model_dump(), "claude_cli_found": str(cli) if cli else None,
                                        "model_suggestions": claude_link.MODEL_SUGGESTIONS, "efforts": claude_link.EFFORTS})
            if r == ["engine"]:
                return self._json(200, {**studio.engine_status(), "install": app.install})
            pipe = app.pipe()
            try:
                if r == ["jobs"]:
                    return self._json(200, app.jobs(pipe))
                if len(r) == 2 and r[0] == "jobs":
                    return self._json(200, app.job_view(pipe, r[1]))
            finally:
                pipe.store.close()
            self._json(404, {"error": "not found"})

        def _media(self, path: str):
            parts = path.split("/")
            if len(parts) != 4 or parts[3] not in MEDIA:
                return self._json(404, {"error": "not found"})
            pipe = app.pipe()
            try:
                r = pipe.current_render(pipe.job(parts[2]))
            finally:
                pipe.store.close()
            if r is None:
                return self._json(404, {"error": "no current render"})
            f = Path(r["video_path"]).parent / parts[3]
            if not f.exists():
                return self._json(404, {"error": "not found"})
            return self._file(f)

        def _static(self, rel: str):
            root = WEB_DIR.resolve()
            f = (root / rel).resolve()
            if root not in f.parents or not f.is_file():
                return self._json(404, {"error": "not found"})
            return self._file(f, cache=True)

        def _file(self, p: Path, page: bool = False, cache: bool = False):
            data = p.read_bytes()
            ctype = TYPES.get(p.suffix) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if p.suffix == ".srt":
                ctype = "text/plain; charset=utf-8"
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes=") and not page:
                a, _, b = rng[6:].partition("-")
                start = int(a or 0)
                end = int(b) if b else len(data) - 1
                chunk = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{start + len(chunk) - 1}/{len(data)}")
            else:
                chunk = data
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(chunk)))
            if page:
                self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(chunk)

        # -------------------------------------------------------------- POST / PUT
        def _post(self, method: str, path: str, body: dict):
            parts = [p for p in path.split("/") if p]
            if parts[:2] != ["api", "v1"]:
                return self._json(404, {"error": "not found"})
            r = parts[2:]
            if method == "PUT" and r == ["settings"]:
                cur = app.settings().model_dump()
                cur.update({k: v for k, v in body.items() if k in cur})
                s = WebSettings.model_validate(cur)
                if body.get("drive_folder") and not Path(s.drive_folder).expanduser().is_dir():
                    raise ReelgenError(f"There is no folder at '{s.drive_folder}'.", hint="Copy the folder's path from File Explorer.")
                save_settings(app.store_path, s)
                return self._json(200, {"settings": s.model_dump()})
            if method != "POST":
                return self._json(405, {"error": "method not allowed"})
            if r == ["settings", "test-claude"]:
                s = app.settings()
                model = claude_link.check_model_id(body.get("model") or s.claude_model)
                return self._json(200, claude_link.test_connection(model, s.claude_cli or None))
            if r == ["engine", "install"]:
                app.start_install()
                return self._json(202, {"install": app.install})
            if r == ["jobs"]:
                job_id = app.create(body)
                pipe = app.pipe()
                try:
                    return self._json(202, app.job_view(pipe, job_id))
                finally:
                    pipe.store.close()
            if len(r) == 3 and r[0] == "jobs":
                job_id, action = r[1], r[2]
                if action == "save":
                    return self._json(200, {"saved_to": app.save_to_drive(job_id)})
                if action == "accept":
                    app.accept(job_id)
                elif action == "cancel":
                    if not app.queue.cancel(job_id):
                        raise ReelgenError("Nothing to cancel: this video is not being made.")
                elif action == "approve":
                    pipe = app.pipe()
                    try:
                        return self._json(200, pipe.review(job_id, decision="approve", reviewer="Avishkar Video Generator (local)"))
                    finally:
                        pipe.store.close()
                else:
                    return self._json(404, {"error": "not found"})
                pipe = app.pipe()
                try:
                    return self._json(200, app.job_view(pipe, job_id))
                finally:
                    pipe.store.close()
            self._json(404, {"error": "not found"})

    return H


def serve(port: int, store_path: str | None, config_path: str | None, runs_dir: str) -> None:
    runs = Path(runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    app = App(store_path, config_path, runs, warm_previews=True)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, port))
    s = app.settings()
    cli = claude_link.find_cli(s.claude_cli or None)
    print(f"{APP_NAME}: http://127.0.0.1:{port}  (this computer only; Ctrl+C to stop)", flush=True)
    print(f"  Claude: {'Claude Code login, model ' + s.claude_model if s.claude == 'claude-code' else 'off'}"
          f"{'' if cli or s.claude == 'off' else '  (Claude Code not found: see Settings)'}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
