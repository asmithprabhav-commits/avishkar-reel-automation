"""Claude Studio: Claude writes the reel's animation in code, in the chosen style; the generator renders it.

The toonshorts kit (vendored in ``.claude/skills/toonshorts``) draws a film as a web page in headless Chrome
or Edge. For each job this module:

1. makes a workspace from the kit and the style's working example;
2. writes ``voice.js`` with the exact words and their measured timings, and ``BRIEF.md``;
3. runs Claude Code there (your Claude login, no API key) to turn the example into this story;
4. checks the page loads, renders it to a silent MP4, and hands it back to the pipeline, which adds the
   voice-over, burned-in captions and the preview label as usual.

Script fidelity, captions and timing stay with the pipeline: the film carries no text and no sound.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import claude_link, compose
from .errors import DependencyMissing, ReelgenError, RenderError
from .styles import DEFAULT_STYLE, get_style

SKILL_DIR = Path(os.environ.get("TOONSHORTS_DIR") or Path(__file__).resolve().parents[1] / ".claude" / "skills" / "toonshorts")
KIT = SKILL_DIR / "kits" / "base"
PROMPT_VERSION = 1
AGENT_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]
AGENT_ALLOWED = ["Read", "Write", "Edit", "Glob", "Grep",
                 "Bash(node tools/still.js:*)", "Bash(node tools/shoot.js:*)", "Bash(node tools/determinism.js:*)"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# =========================================================================== engine status and setup


def find_browser() -> str | None:
    """Chrome or Edge (both Chromium) for headless frame capture."""
    env = os.environ.get("CHROME")
    if env and Path(env).is_file():
        return env
    pf = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    candidates = [Path(b) / rel for b in pf if b for rel in (
        "Google/Chrome/Application/chrome.exe", "Chromium/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]
    candidates += [Path(p) for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                                     "/Applications/Chromium.app/Contents/MacOS/Chromium", "/usr/bin/google-chrome",
                                     "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser",
                                     "/snap/bin/chromium", "/usr/bin/microsoft-edge")]
    for c in candidates:
        if c.is_file():
            return str(c)
    for n in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge"):
        p = shutil.which(n)
        if p:
            return p
    return None


def _node() -> str | None:
    return shutil.which("node")


def _node_version(node: str | None) -> tuple[str | None, int]:
    if not node:
        return None, 0
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None, 0
    m = re.match(r"v(\d+)", v)
    return v, int(m.group(1)) if m else 0


def engine_status() -> dict:
    """Everything Claude Studio needs on this computer, and what is missing."""
    node = _node()
    nver, major = _node_version(node)
    browser = find_browser()
    packages = (KIT / "node_modules" / "three" / "package.json").exists() and (KIT / "node_modules" / "puppeteer-core" / "package.json").exists()
    ffmpeg = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
    missing = []
    if not SKILL_DIR.exists():
        missing.append("the toonshorts kit (.claude/skills/toonshorts)")
    if major < 18:
        missing.append("Node.js 18 or newer (winget install OpenJS.NodeJS.LTS)")
    if not browser:
        missing.append("Google Chrome or Microsoft Edge")
    if not ffmpeg:
        missing.append("FFmpeg (winget install Gyan.FFmpeg)")
    if not packages:
        missing.append("the animation engine's packages (press Install in Settings)")
    return {"ready": not missing, "missing": missing, "node": nver, "browser": browser, "packages": packages,
            "ffmpeg": ffmpeg, "kit": str(KIT)}


def install_packages() -> str:
    """npm ci in the kit (three + puppeteer-core, pinned by package-lock.json). About 55 MB, once per computer."""
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        raise DependencyMissing("npm was not found.", hint="Install Node.js 18 or newer (winget install OpenJS.NodeJS.LTS).")
    cmd = "ci" if (KIT / "package-lock.json").exists() else "install"
    r = subprocess.run([npm, cmd, "--no-audit", "--no-fund", "--loglevel=error"], cwd=str(KIT), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=900, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RenderError("Installing the animation engine failed:\n" + (r.stderr or r.stdout).strip()[-800:])
    return "installed"


# =========================================================================== workspace


def _link_dir(target: Path, link: Path) -> None:
    if link.exists() or not target.exists():
        return
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("node_modules", "out", "tools", "lib", "*.wav", "*.mp4"))
    elif src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def voice_doc(rev, narr, tl) -> dict:
    lines = []
    for i, ln in enumerate(rev.lines):
        start, n = tl.line_starts[ln.id], narr[ln.id]
        lines.append({"i": i, "shot": f"line{i + 1}", "text": ln.text, "start": round(start, 3),
                      "end": round(start + n.duration, 3),
                      "words": [{"w": w.word, "start": round(start + w.start, 3), "end": round(start + w.end, 3)} for w in n.words]})
    voice_end = max((ln["end"] for ln in lines), default=0.0)
    return {"engine": "avishkar-video-generator", "lang": "en", "estimated_timings": False,
            "duration": round(voice_end, 3), "film_duration": round(tl.duration, 3), "lines": lines}


def brief(style_slug: str, rev, plan, doc: dict) -> str:
    st = get_style(style_slug)
    by_line = {}
    for sc in plan.scenes:
        for lid in sc.line_ids:
            by_line[lid] = sc
    rows = []
    for ln, v in zip(rev.lines, doc["lines"], strict=True):
        sc = by_line.get(ln.id)
        idea = f"{sc.subject} with {sc.prop} ({sc.setting}): {sc.action}" if sc else ""
        rows.append(f"| {v['shot']} | {v['start']:.2f} s | {v['end']:.2f} s | {ln.text.replace('|', '/')} | {idea.replace('|', '/')} |")
    example = ("The style's working example is already in this folder (film.html, src/): keep its engine, helpers and "
               "look; replace its characters, scene and timeline with this story. Its notes are in docs/example-notes.md."
               if style_slug != DEFAULT_STYLE else
               "A starter film is in this folder (film.html, src/film.js, a 2D canvas): build the look in it.")
    guide = (f"The style guide is docs/style-{style_slug}.md and the page rules are docs/build-rules.md. Read both first."
             if style_slug != DEFAULT_STYLE else "The page rules are docs/build-rules.md. Read them first.")
    return f"""# Brief: animate this reel in the {st.name} style

You are making one animated film for a vertical reel (1080x1920, 30 fps), in this folder. The words below are
final and already recorded. The voice-over and the captions are added after you finish, so the film has no
text and no sound of its own.

## Words and timing

| shot | from | to | spoken words | picture idea (a starting point; improve it) |
|---|---|---|---|---|
{chr(10).join(rows)}

The film is {doc['film_duration']:.2f} s long. These timings are in `voice.js` (`window.VOICE`).

## Style

{st.name}: {st.looks_like}. {st.direction or 'Original expressive 3D-style mascot characters with a glossy, translucent look, soft studio light and big eyes.'}
{guide}
{example}

## Rules

- Timing: film.html loads `voice.js` and `lib/timing.js` with classic script tags before your code. Then
  `const T = Timing.create(window.VOICE, {{ hold: VOICE.film_duration - VOICE.duration }}); window.DUR = T.dur;`
  and take each shot's start and end from `T.shot('line1')` and so on, so the pictures follow the voice.
- No text, letters, numbers, logos, speech bubbles or captions in the picture. Captions are burned in later
  over y 1300-1650: keep faces and key action out of that band (x 90-990, y 300-1300 is the place for them).
- Original characters only: no brands, real people or other creators' characters. Show only what the words say.
- Every frame is a pure function of t (seeded randomness, no Date.now or Math.random for anything visible),
  no network, no downloaded images or fonts.
- Work only inside this folder.

## Checking your work

- `node tools/still.js film.html <t> out/still.jpg 0.5` draws one frame; read the JPG to look at it. Look at
  a frame in every shot, and fix what is wrong: unreadable at phone size, a small or clipped hero, empty or
  dark frames, anything that does not look like the {st.name} style.
- Run those commands exactly as written: you are already in this folder, and commands starting with `cd` are refused.
- Do not run tools/render.js. The generator renders the film after you finish.

When the film is right, reply with one short paragraph that describes it.
"""


def prepare_workspace(ws: Path, style_slug: str, doc: dict, brief_md: str) -> Path:
    if not KIT.exists():
        raise DependencyMissing("The toonshorts kit is missing.", hint="It should be in .claude/skills/toonshorts.")
    ws.mkdir(parents=True, exist_ok=True)
    for name in ("tools", "lib"):
        _copy(KIT / name, ws / name)
    _copy(KIT / "package.json", ws / "package.json")
    example = SKILL_DIR / "examples" / style_slug
    if style_slug != DEFAULT_STYLE and (example / "film.html").exists():
        _copy(example, ws)
        if (ws / "README.md").exists():
            (ws / "docs").mkdir(exist_ok=True)
            shutil.move(str(ws / "README.md"), str(ws / "docs" / "example-notes.md"))
        _copy(SKILL_DIR / "references" / "styles" / f"{style_slug}.md", ws / "docs" / f"style-{style_slug}.md")
    else:
        _copy(KIT / "film.html", ws / "film.html")
        _copy(KIT / "src", ws / "src")
    _copy(SKILL_DIR / "references" / "build-rules.md", ws / "docs" / "build-rules.md")
    _link_dir(KIT / "node_modules", ws / "node_modules")
    (ws / "voice.js").write_text("window.VOICE = " + json.dumps(doc, indent=1, ensure_ascii=False) + ";\n", encoding="utf-8")
    (ws / "BRIEF.md").write_text(brief_md, encoding="utf-8")
    (ws / "out").mkdir(exist_ok=True)
    return ws


# =========================================================================== running


def node_env() -> dict[str, str]:
    env = {"CHROME": find_browser() or "", "FFMPEG": shutil.which("ffmpeg") or "ffmpeg",
           "FFPROBE": shutil.which("ffprobe") or "ffprobe"}
    for f in (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arialbd.ttf",
              Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")):
        if f.exists():
            env["FONT"] = str(f)
            break
    return env


def _node_run(args: list[str], ws: Path, *, timeout: float, cancel: threading.Event | None = None,
              on_line=None) -> str:
    node = _node()
    if not node:
        raise DependencyMissing("Node.js was not found.", hint="Install Node.js 18 or newer (winget install OpenJS.NodeJS.LTS).")
    proc = subprocess.Popen([node, *args], cwd=str(ws), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", env={**os.environ, **node_env()}, creationflags=NO_WINDOW)
    out: list[str] = []
    t0 = time.monotonic()

    def watchdog():
        while proc.poll() is None:
            if (cancel is not None and cancel.is_set()) or time.monotonic() - t0 > timeout:
                proc.kill()
                return
            time.sleep(0.5)

    threading.Thread(target=watchdog, daemon=True).start()
    for line in proc.stdout:
        out.append(line)
        if on_line:
            on_line(line)
    proc.wait()
    text = "".join(out)
    if cancel is not None and cancel.is_set():
        raise ReelgenError("Cancelled.")
    if proc.returncode != 0:
        raise RenderError(f"node {' '.join(args[:2])} failed:\n" + text.strip()[-900:])
    return text


def make_film(pipe, job, rev, plan, narr, tl) -> str:
    """Artifact digest of a silent MP4 Claude animated for this revision (cached by everything it depends on)."""
    opts = pipe.options(job)
    model = claude_link.check_model_id(pipe.cfg.providers.claude_model)
    effort = claude_link.check_effort(pipe.cfg.providers.claude_effort)
    status = engine_status()
    if not status["ready"]:
        raise DependencyMissing("Claude Studio needs: " + "; ".join(status["missing"]) + ".",
                                hint="Open Settings to see what is missing, or use Quick preview.")
    doc = voice_doc(rev, narr, tl)
    key = pipe.arts.key("studio-film", {"v": PROMPT_VERSION, "style": opts.style, "model": model, "voice": doc,
                                        "plan": plan.digest, **({"effort": effort} if effort else {})})
    hit = pipe.arts.cache_get(key)
    if hit:
        return hit[0]
    ws = Path(job["out_dir"]) / "studio" / f"r{rev.revision}-{key.split(':')[1][:10]}"
    if ws.exists():  # an earlier, unfinished attempt: start clean, but keep the shared packages
        for child in ws.iterdir():
            if child.name == "node_modules":
                continue
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    prepare_workspace(ws, opts.style, doc, brief(opts.style, rev, plan, doc))
    pipe.store.event(job["id"], "studio_start", {"workspace": str(ws), "model": model, "style": opts.style})

    steps = {"n": 0}

    def on_event(text: str) -> None:
        steps["n"] += 1
        pipe.progress(f"Claude is animating: {text}", min(0.62, 0.2 + 0.01 * steps["n"]))

    pipe.progress(f"Claude ({model}) is reading the brief", 0.2)
    claude_link.run_agent(
        f"Read BRIEF.md in this folder and make the film it describes, in the {get_style(opts.style).name} style. "
        "Edit film.html and the files in src/ only, check your frames with tools/still.js, and stop when it is right.",
        cwd=ws, model=model, cli=pipe.cfg.providers.claude_cli or None, tools=AGENT_TOOLS, allowed=AGENT_ALLOWED,
        env=node_env(), on_event=on_event, cancel=pipe.cancel, effort=effort)

    pipe.progress("Checking the film loads", 0.64)
    _node_run(["tools/still.js", "film.html", f"{min(1.0, tl.duration / 2):.2f}", "out/_check.jpg", "0.3"], ws,
              timeout=180, cancel=pipe.cancel)

    def on_line(line: str) -> None:
        m = re.search(r"frame (\d+)/(\d+)", line)
        if m:
            i, n = int(m.group(1)), int(m.group(2))
            pipe.progress(f"Rendering frame {i} of {n}", 0.65 + 0.23 * i / max(1, n))

    pipe.progress("Rendering the frames", 0.65)
    log = _node_run(["tools/render.js", "film.html", "out/film.mp4"], ws, timeout=3600, cancel=pipe.cancel, on_line=on_line)
    film = ws / "out" / "film.mp4"
    if not film.exists():
        raise RenderError("The film did not render:\n" + log.strip()[-600:])
    m = re.search(r"DUR=([\d.]+)s", log)
    if m and abs(float(m.group(1)) - tl.duration) > 0.25:
        pipe.notes.append(f"The animated film is {float(m.group(1)):.2f} s; it was fitted to the {tl.duration:.2f} s voice-over.")
    compose.probe(film)  # a readable video, or RenderError
    d = pipe.arts.put_file(film, "studio-film")
    pipe.arts.cache_put(key, d, "studio-film", {"workspace": str(ws), "model": model})
    pipe.store.event(job["id"], "studio_done", {"digest": d[:16]})
    return d
