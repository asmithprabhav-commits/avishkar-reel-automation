"""Local-only web UI: python -m reelgen serve  ->  http://127.0.0.1:8765

Binds to 127.0.0.1 only. Free preview renders only; live (paid) renders stay on the CLI
where the spend cap is typed explicitly.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .config import load_config
from .errors import DurationError, ReelgenError
from .intake import load_source
from .pipeline import JobOptions, Pipeline
from .store import Store
from .styles import STYLES, get_style

RENDER_LOCK = threading.Lock()
VOICES = {"af_heart", "af_bella", "af_nicole", "am_michael", "am_adam", "bf_emma", "bm_george"}
MEDIA = {"reel.mp4", "reel.srt", "contact_sheet.png", "manifest.json"}

PAGE_FILE = Path(__file__).parent / "assets" / "ui.html"


class App:
    def __init__(self, store_path: str | None, config_path: str | None, runs_dir: Path):
        self.store_path, self.config_path, self.runs = store_path, config_path, runs_dir

    def pipe(self, voice: str | None = None) -> Pipeline:
        cfg = load_config(self.config_path)
        if voice == "none":
            cfg.providers.voice = "timing"
        elif voice:
            if voice not in VOICES:
                raise ReelgenError(f"Unknown voice '{voice}'.")
            cfg.providers.voice, cfg.providers.kokoro_voice = "kokoro", voice
        return Pipeline(Store(self.store_path), cfg)

    def job_view(self, pipe: Pipeline, job_id: str) -> dict:
        job = pipe.job(job_id)
        rev = pipe.revision(job)
        r = pipe.current_render(job)
        v = {"job_id": job["id"], "revision": rev.revision, "status": rev.status, "issues": rev.issues,
             "style": pipe.options(job).style,
             "lines": [{"id": ln.id, "text": ln.text, "sources": ",".join(ln.source_segment_ids)} for ln in rev.lines],
             "video": None}
        if r is not None:
            base = f"/media/{job['id']}"
            v.update(video=f"{base}/reel.mp4", srt=f"{base}/reel.srt", sheet=f"{base}/contact_sheet.png",
                     duration=json.loads(Path(r["manifest_path"]).read_text(encoding="utf-8"))["duration_seconds"])
        return v


MAX_BODY = 1_000_000


def make_handler(app: App, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class H(BaseHTTPRequestHandler):
        def end_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def _trusted(self, post: bool) -> bool:
            """Block DNS rebinding (Host check) and cross-site requests from other web pages (Origin/content type)."""
            if self.headers.get("Host", "") not in allowed_hosts:
                return False
            if not post:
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
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):  # noqa: N802
            path = unquote(urlparse(self.path).path)
            if not self._trusted(post=False):
                return self._json(403, {"error": "forbidden"})
            if path == "/":
                b = PAGE_FILE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            self._guard(lambda: self._get(path))

        def do_POST(self):  # noqa: N802
            path = urlparse(self.path).path
            if not self._trusted(post=True):
                return self._json(403, {"error": "forbidden: requests must come from the local page"})
            self._guard(lambda: self._post(path, self._body()))

        def _guard(self, fn):
            try:
                fn()
            except DurationError as e:
                self._json(422, {"error": str(e), "hint": e.hint})
            except ReelgenError as e:
                self._json(400, {"error": str(e), "hint": e.hint})
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self._json(500, {"error": f"{type(e).__name__}: {e}"})

        def _get(self, path: str):
            pipe = app.pipe()
            if path == "/api/styles":
                return self._json(200, [st.as_dict() for st in STYLES.values()])
            if path == "/api/jobs":
                rows = pipe.store.q("SELECT id, mode, state, current_revision, options_json FROM jobs ORDER BY created_at DESC LIMIT 30")
                return self._json(200, [{"id": r["id"], "mode": r["mode"], "state": r["state"], "rev": r["current_revision"],
                                         "style": json.loads(r["options_json"]).get("style", "avishkar")} for r in rows])
            if path.startswith("/api/job/"):
                return self._json(200, app.job_view(pipe, path.rsplit("/", 1)[1]))
            if path.startswith("/media/"):
                parts = path.split("/")
                if len(parts) != 4 or parts[3] not in MEDIA:
                    return self._json(404, {"error": "not found"})
                r = pipe.current_render(pipe.job(parts[2]))
                if r is None:
                    return self._json(404, {"error": "no current render"})
                return self._file(Path(r["video_path"]).parent / parts[3])
            self._json(404, {"error": "not found"})

        def _file(self, p: Path):
            data = p.read_bytes()
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if p.suffix == ".srt":
                ctype = "text/plain; charset=utf-8"
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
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
            self.end_headers()
            self.wfile.write(chunk)

        def _post(self, path: str, body: dict):
            pipe = app.pipe(body.get("voice") if path in ("/api/generate", "/api/accept") else None)
            if path == "/api/generate":
                src = load_source(text=body.get("text"), content_file=None, mode=body.get("mode") or "script")
                opts = JobOptions(target_seconds=body.get("target_seconds"), style=get_style(body.get("style")).slug)
                with RENDER_LOCK:
                    out = app.runs / time.strftime("%Y%m%d-%H%M%S")
                    job_id = pipe.create_job(src, out, opts)
                    pipe.render(job_id)
                return self._json(200, app.job_view(pipe, job_id))
            if path == "/api/accept":
                pipe.accept(body["job"])
                with RENDER_LOCK:
                    pipe.render(body["job"])
                return self._json(200, app.job_view(pipe, body["job"]))
            if path == "/api/approve":
                return self._json(200, pipe.review(body["job"], decision="approve", reviewer="Asmith (local UI)"))
            self._json(404, {"error": "not found"})

    return H


def serve(port: int, store_path: str | None, config_path: str | None, runs_dir: str) -> None:
    runs = Path(runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(App(store_path, config_path, runs), port))
    print(f"Reel generator UI: http://127.0.0.1:{port}  (local only; Ctrl+C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
