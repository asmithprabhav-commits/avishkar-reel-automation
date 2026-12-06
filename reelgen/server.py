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

RENDER_LOCK = threading.Lock()
VOICES = {"af_heart", "af_bella", "af_nicole", "am_michael", "am_adam", "bf_emma", "bm_george"}
MEDIA = {"reel.mp4", "reel.srt", "contact_sheet.png", "manifest.json"}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Avishkar reel generator</title>
<style>
body{font-family:system-ui,Segoe UI,sans-serif;margin:0;background:#14121c;color:#eee}
main{display:grid;grid-template-columns:minmax(320px,1fr) 380px;gap:24px;padding:24px;max-width:1200px;margin:auto}
h1{font-size:20px;margin:0 0 12px}textarea{width:100%;height:220px;background:#221f2e;color:#eee;border:1px solid #444;border-radius:8px;padding:10px;font-size:15px}
.row{display:flex;gap:12px;align-items:center;margin:10px 0;flex-wrap:wrap}button{background:#7c6cff;color:#fff;border:0;border-radius:8px;padding:10px 16px;font-size:15px;cursor:pointer}
button.alt{background:#333}button:disabled{opacity:.5}select,input{background:#221f2e;color:#eee;border:1px solid #444;border-radius:6px;padding:6px}
video{width:360px;aspect-ratio:9/16;background:#000;border-radius:12px}#msg{white-space:pre-wrap;color:#ffcf6b;min-height:1.2em}
table{border-collapse:collapse;width:100%;font-size:14px}td{border-top:1px solid #333;padding:6px;vertical-align:top}.muted{color:#999;font-size:13px}
a{color:#a99bff}
</style></head><body><main><section>
<h1>Avishkar reel generator · local preview</h1>
<textarea id="text" placeholder="Paste the words for this reel..."></textarea>
<div class="row"><input type="file" id="file" accept=".txt,.md">
<label>Mode <select id="mode"><option value="script">script (exact words)</option><option value="notes">notes (draft from points)</option></select></label>
<label>Voice <select id="voice">
<option value="af_heart">Heart (female, US)</option><option value="af_bella">Bella (female, US)</option>
<option value="af_nicole">Nicole (female, US, soft)</option><option value="am_michael">Michael (male, US)</option>
<option value="am_adam">Adam (male, US)</option><option value="bf_emma">Emma (female, UK)</option>
<option value="bm_george">George (male, UK)</option><option value="none">No voice (timing tones)</option></select></label>
<label>Target s <input id="target" type="number" min="1" step="1" style="width:70px" placeholder="auto"></label></div>
<div class="row"><button id="go">Generate preview</button><span class="muted">Free and offline: local art + local voice. Live renders: use the CLI with --cap-cents.</span></div>
<div id="msg"></div><div id="draft"></div>
<h1 style="margin-top:24px">Jobs</h1><div id="jobs" class="muted"></div>
</section><aside><video id="vid" controls playsinline></video>
<div class="row"><button class="alt" id="accept" disabled>Accept draft</button><button class="alt" id="approve" disabled>Approve render</button></div>
<div id="links" class="muted"></div></aside></main>
<script>
let job=null;const $=id=>document.getElementById(id);
$('file').onchange=async e=>{const f=e.target.files[0];if(f){$('text').value=await f.text();}};
async function api(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const j=await r.json();if(!r.ok)throw j;return j;}
function show(j){job=j.job_id;let h='<table>';for(const l of j.lines){h+=`<tr><td>${l.id}</td><td>${esc(l.text)}</td><td class=muted>${l.sources}</td></tr>`}h+='</table>';
if(j.issues.length)h+='<p>Review issues:<br>'+j.issues.map(esc).join('<br>')+'</p>';h+=`<p class=muted>Job ${j.job_id} · revision ${j.revision} · ${j.status}</p>`;$('draft').innerHTML=h;
$('accept').disabled=j.status==='accepted';$('approve').disabled=!j.video;
if(j.video){$('vid').src=j.video+'?t='+Date.now();$('links').innerHTML=`<a href="${j.video}" download>reel.mp4</a> · <a href="${j.srt}">reel.srt</a> · <a href="${j.sheet}" target=_blank>contact sheet</a> · ${j.duration}s`;}}
function esc(s){return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
$('go').onclick=async()=>{$('go').disabled=true;$('msg').textContent='Rendering preview (about 10-30 s)...';
try{const t=$('target').value;show(await api('/api/generate',{text:$('text').value,mode:$('mode').value,voice:$('voice').value,target_seconds:t?Number(t):null}));$('msg').textContent='';}
catch(e){$('msg').textContent=(e.error||'Failed')+(e.hint?'\\n'+e.hint:'');}finally{$('go').disabled=false;jobs();}};
$('accept').onclick=async()=>{try{show(await api('/api/accept',{job}));$('msg').textContent='Draft accepted.'}catch(e){$('msg').textContent=e.error+(e.hint?'\\n'+e.hint:'')}};
$('approve').onclick=async()=>{try{const r=await api('/api/approve',{job});$('msg').textContent='Approved render '+r.render_digest.slice(0,12)}catch(e){$('msg').textContent=e.error+(e.hint?'\\n'+e.hint:'')}};
async function jobs(){const j=await api('/api/jobs');$('jobs').innerHTML=j.map(x=>`<div><a href="#" onclick="load('${x.id}');return false">${x.id}</a> ${x.mode} r${x.rev} ${x.state}</div>`).join('');}
async function load(id){show(await api('/api/job/'+id));}
jobs();
</script></body></html>"""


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
                b = PAGE.encode("utf-8")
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
            if path == "/api/jobs":
                rows = pipe.store.q("SELECT id, mode, state, current_revision FROM jobs ORDER BY created_at DESC LIMIT 30")
                return self._json(200, [{"id": r["id"], "mode": r["mode"], "state": r["state"], "rev": r["current_revision"]} for r in rows])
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
            pipe = app.pipe(body.get("voice") if path == "/api/generate" else None)
            if path == "/api/generate":
                src = load_source(text=body.get("text"), content_file=None, mode=body.get("mode") or "script")
                opts = JobOptions(target_seconds=body.get("target_seconds"))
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
