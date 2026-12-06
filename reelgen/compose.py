"""FFmpeg composition. External tools are always run with an argument list (no shell).

Robust path handling: ffmpeg runs with ``cwd`` set to a per-render work folder,
and the filtergraph only references *relative* file names in that folder (font,
caption text files). Input media are passed as separate argv entries, so
Windows paths with spaces or colons never enter the filtergraph. Option values
that must be embedded are escaped with ``escape_filter_value``.
"""

from __future__ import annotations

import array
import io
import json
import re
import shutil
import subprocess
import wave
from pathlib import Path

from PIL import Image

from .errors import DependencyMissing, RenderError
from .models import CaptionCue, CaptionStyle

FPS = 30
W, H = 1080, 1920
AUDIO_SR = 48000
FONT_DIR = Path(__file__).parent / "assets" / "fonts"
BUNDLED_FONT = FONT_DIR / "LilitaOne-Regular.ttf"
FALLBACK_FONTS = [Path(r"C:\Windows\Fonts\arialbd.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")]


def snap(t: float) -> float:
    """Round a time to the nearest frame boundary."""
    return round(round(t * FPS) / FPS, 6)


def frames(seconds: float) -> int:
    return int(round(seconds * FPS))


# ----------------------------------------------------------------------------- tools


def tool(name: str) -> str:
    p = shutil.which(name)
    if not p:
        raise DependencyMissing(
            f"'{name}' was not found on PATH.",
            hint="Install FFmpeg (winget install Gyan.FFmpeg), then open a new terminal so PATH refreshes.",
        )
    return p


def run(args: list[str], cwd: Path | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
    r = subprocess.run(args, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    if r.returncode != 0:
        tail = "\n".join(r.stderr.strip().splitlines()[-12:])
        raise RenderError(f"{Path(args[0]).name} failed (exit {r.returncode}):\n{tail}")
    return r


def font_path() -> tuple[Path, str]:
    if BUNDLED_FONT.exists():
        return BUNDLED_FONT, "bundled Lilita One (SIL OFL 1.1)"
    for f in FALLBACK_FONTS:
        if f.exists():
            return f, f"fallback system font {f.name} (not redistributed)"
    raise DependencyMissing("No caption font found.", hint="Restore reelgen/assets/fonts/LilitaOne-Regular.ttf.")


def escape_filter_value(value: str) -> str:
    """Escape a value for an ffmpeg filter option, then for the filtergraph level.

    Level 1 (option value): backslash, colon and single quote.
    Level 2 (filtergraph): backslash, single quote, brackets, comma, semicolon.
    """
    v = value.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    out = []
    for ch in v:
        if ch in "\\'[],;":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def ffmpeg_caps() -> dict:
    exe = tool("ffmpeg")
    r = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    v = subprocess.run([exe, "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.splitlines()[0]
    m = re.search(r"version n?(\d+)\.(\d+)", v)
    major_minor = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return {"version": v, "drawtext": " drawtext " in r.stdout, "libx264": True, "major_minor": major_minor}


# ----------------------------------------------------------------------------- segments


def still_segment(image: Path, seconds: float, out: Path, seed: int = 0) -> None:
    """Gentle drift over a still keyframe (free preview motion)."""
    n = frames(seconds)
    d = max(seconds, 0.5)
    sx = 1 if seed % 2 == 0 else -1
    vf = (f"scale=1188:2112,crop=1080:1920:x='54+{sx}*44*sin(2*PI*t/{d * 2:.3f})':"
          f"y='96+26*sin(2*PI*t/{d * 1.6:.3f})',fps={FPS},format=yuv420p")
    run([tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(image),
         "-vf", vf, "-frames:v", str(n), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
         "-r", str(FPS), "-an", str(out)])


def animated_segment(bg: Path, chars: list[list[Path]], seconds: float, talk: list[tuple[float, float]], out: Path,
                     seed: int = 0) -> None:
    """Free puppet animation: each character bobs and sways, blinks, and flaps its mouth on narrated words.

    ``chars`` holds per-character [mouth-closed, mouth-open, eyes-closed] full-frame RGBA poses.
    ``talk`` holds mouth-open intervals (seconds, relative to this segment) for the speaking character.
    """
    n = frames(seconds)
    args = [tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(bg)]
    for poses in chars:
        for p in poses:
            args += ["-loop", "1", "-framerate", str(FPS), "-i", str(p)]
    talk_expr = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in talk) or "0"
    graph, cur, idx = [], "0:v", 1
    for i, _poses in enumerate(chars):
        ph = (seed * 1.7 + i * 2.1) % 6.28
        x = f"'14*sin(2*PI*0.55*t+{ph:.2f})'"
        y = f"'-16*abs(sin(2*PI*0.9*t+{ph:.2f}))'"
        blink = f"'lt(mod(t+{(seed + i) * 0.83 % 3:.2f},3.4),0.13)'"
        speak = f"'{talk_expr}'" if i == 0 else "'0'"
        for j, en in enumerate(("'1'", speak, blink)):
            nxt = f"v{i}_{j}"
            graph.append(f"[{cur}][{idx + j}:v]overlay=x={x}:y={y}:enable={en}:format=auto[{nxt}]")
            cur = nxt
        idx += 3
    sx = 1 if seed % 2 == 0 else -1
    d = max(seconds, 0.5)
    graph.append(f"[{cur}]scale=1188:2112,crop=1080:1920:x='54+{sx}*30*sin(2*PI*t/{d * 2:.3f})':"
                 f"y='96+18*sin(2*PI*t/{d * 1.6:.3f})',fps={FPS},format=yuv420p[v]")
    args += ["-filter_complex", ";".join(graph), "-map", "[v]", "-frames:v", str(n), "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), "-an", str(out)]
    run(args)


def mouth_flaps(words: list[tuple[float, float]], flap: float = 0.17) -> list[tuple[float, float]]:
    """Open/close the mouth roughly every ``flap`` seconds while each word is spoken."""
    out = []
    for a, b in words:
        k = max(1, round((b - a) / flap))
        step = (b - a) / k
        for j in range(k):
            out.append((a + j * step, a + j * step + step * 0.6))
    return out


def clip_segment(clip: Path, seconds: float, out: Path) -> None:
    """Fit any clip to 1080x1920@30 and exactly ``seconds`` (hold last frame if short)."""
    n = frames(seconds)
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},"
          f"tpad=stop_mode=clone:stop_duration={seconds:.3f},trim=end_frame={n},setpts=PTS-STARTPTS,format=yuv420p")
    run([tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-i", str(clip), "-vf", vf, "-frames:v", str(n),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), "-an", str(out)])


def montage_segment(images: list[Path], seconds: float, out: Path) -> None:
    n_total = frames(seconds)
    k = max(1, len(images))
    per = [n_total // k + (1 if i < n_total % k else 0) for i in range(k)]
    args = [tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error"]
    for img in images:
        args += ["-loop", "1", "-framerate", str(FPS), "-i", str(img)]
    parts = []
    for i, nf in enumerate(per):
        parts.append(f"[{i}:v]scale=1188:2112,crop=1080:1920:x='54+60*n/{max(1, nf)}':y=96,trim=end_frame={nf},"
                     f"setpts=PTS-STARTPTS,format=yuv420p[m{i}]")
    graph = ";".join(parts) + ";" + "".join(f"[m{i}]" for i in range(k)) + f"concat=n={k}:v=1:a=0[v]"
    args += ["-filter_complex", graph, "-map", "[v]", "-frames:v", str(n_total), "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), "-an", str(out)]
    run(args)


def concat_segments(segments: list[Path], out: Path, workdir: Path) -> None:
    lst = workdir / "segments.txt"
    lines = []
    for i, s in enumerate(segments):
        local = workdir / f"seg_{i:03d}.mp4"
        if local.exists():
            local.unlink()
        shutil.copyfile(s, local)
        lines.append(f"file '{local.name}'")
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run([tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst.name,
         "-c", "copy", str(out)], cwd=workdir)


# ----------------------------------------------------------------------------- audio


def to_pcm48k(src: Path, out: Path) -> None:
    run([tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", str(AUDIO_SR),
         "-c:a", "pcm_s16le", str(out)])


def assemble_narration(parts: list[tuple[Path, float]], total: float, out: Path) -> None:
    """Place 48 kHz mono PCM WAV parts at start times. Lines never overlap, so we copy samples."""
    n = int(round(total * AUDIO_SR))
    buf = array.array("h", bytes(n * 2))
    for path, start in parts:
        with wave.open(str(path), "rb") as w:
            if w.getframerate() != AUDIO_SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
                raise RenderError(f"Narration part {path.name} is not 48 kHz mono 16-bit.")
            data = array.array("h", w.readframes(w.getnframes()))
        a = int(round(start * AUDIO_SR))
        b = min(n, a + len(data))
        if b > a:
            buf[a:b] = data[: b - a]
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(AUDIO_SR)
        w.writeframes(buf.tobytes())
    out.write_bytes(bio.getvalue())


# ----------------------------------------------------------------------------- captions


def wrap_caption(text: str, max_chars: int, max_lines: int) -> list[str]:
    if "\n" in text:
        return [ln.strip() for ln in text.split("\n") if ln.strip()]
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def caption_filters(cues: list[CaptionCue], style: CaptionStyle, workdir: Path, label: str | None,
                    end_card: tuple[str, float, float] | None) -> list[str]:
    """drawtext filters; every text comes from a UTF-8 file with expansion disabled (no escaping of content)."""
    filters = []
    line_h = int(style.font_size * 1.32)
    for cue in cues:
        lines = wrap_caption(cue.text, style.max_chars_per_line, style.max_lines)
        y0 = int(H * style.y_fraction)
        for j, ln in enumerate(lines):
            name = f"cue_{cue.index:04d}_{j}.txt"
            (workdir / name).write_text(ln, encoding="utf-8")
            filters.append(
                f"drawtext=fontfile=font.ttf:textfile={name}:expansion=none:fontsize={style.font_size}:fontcolor=white:"
                f"box=1:boxcolor=black@{style.box_opacity:.2f}:boxborderw=18:borderw=3:bordercolor=black@0.6:"
                f"x=(w-text_w)/2:y={y0 + j * (line_h + 14)}:enable='between(t,{cue.start:.3f},{cue.end - 0.001:.3f})'"
            )
    if end_card:
        text, a, b = end_card
        (workdir / "endcard.txt").write_text(text, encoding="utf-8")
        filters.append(f"drawtext=fontfile=font.ttf:textfile=endcard.txt:expansion=none:fontsize=132:fontcolor=white:"
                       f"x=(w-text_w)/2:y=h*0.58:enable='between(t,{a:.3f},{b:.3f})'")
    if label:
        (workdir / "label.txt").write_text(label, encoding="utf-8")
        filters.append("drawtext=fontfile=font.ttf:textfile=label.txt:expansion=none:fontsize=34:fontcolor=white@0.85:"
                       "box=1:boxcolor=0xC0392B@0.75:boxborderw=12:x=(w-text_w)/2:y=60")
    return filters


def final_render(*, video: Path, narration: Path, duration: float, cues: list[CaptionCue], style: CaptionStyle,
                 workdir: Path, out: Path, label: str | None, end_card: tuple[str, float, float] | None = None,
                 bed: Path | None = None, bed_volume_db: float = -20.0, logo: Path | None = None) -> None:
    font, _ = font_path()
    shutil.copyfile(font, workdir / "font.ttf")
    filters = caption_filters(cues, style, workdir, label, end_card)
    inputs = [str(video), str(narration)]
    graph = [f"[0:v]{','.join(filters) if filters else 'null'}[vc]"]
    # Narration at a standard social-video loudness (about -16 LUFS, peaks under -1.5 dBTP).
    graph.append(f"[1:a]loudnorm=I=-16:TP=-1.5:LRA=11,aformat=sample_rates={AUDIO_SR}:channel_layouts=mono[nv]")
    vlabel = "vc"
    idx = 2
    if bed is not None:
        inputs.append(str(bed))
        graph.append(f"[{idx}:a]aformat=sample_rates={AUDIO_SR}:channel_layouts=mono,volume={bed_volume_db}dB,"
                     f"atrim=0:{duration:.3f},afade=t=out:st={max(0.0, duration - 1.0):.3f}:d=1[bed]")
        graph.append("[nv][bed]amix=inputs=2:duration=first:normalize=0[am]")
        alabel = "am"
        idx += 1
    else:
        alabel = "nv"
    if logo is not None:
        inputs.append(str(logo))
        graph.append(f"[{idx}:v]scale=200:-1[lg]")
        graph.append(f"[{vlabel}][lg]overlay=W-w-48:150[vl]")
        vlabel = "vl"
        idx += 1
    graph.append(f"[{alabel}]aformat=sample_rates={AUDIO_SR}:channel_layouts=stereo,apad,atrim=0:{duration:.3f}[aout]")
    graph_text = ";".join(graph)
    args = [tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error"]
    for i, p in enumerate(inputs):
        if bed is not None and i == 2:
            args += ["-stream_loop", "-1"]
        args += ["-i", p]
    if len(graph_text) > 7000:  # keep well under the Windows command-line limit
        (workdir / "filter.txt").write_text(graph_text, encoding="utf-8")
        mm = ffmpeg_caps()["major_minor"]
        args += (["-/filter_complex", "filter.txt"] if mm >= (7, 1) else ["-filter_complex_script", "filter.txt"])
    else:
        args += ["-filter_complex", graph_text]
    args += ["-map", f"[{vlabel}]", "-map", "[aout]", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
             "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-ar", str(AUDIO_SR),
             "-t", f"{duration:.3f}", "-movflags", "+faststart", "-map_metadata", "-1", "-fflags", "+bitexact",
             "-flags:v", "+bitexact", "-flags:a", "+bitexact", str(out)]
    run(args, cwd=workdir)


# ----------------------------------------------------------------------------- SRT


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(cues: list[CaptionCue], path: Path) -> str:
    blocks = [f"{i}\n{srt_time(c.start)} --> {srt_time(c.end)}\n{c.text}\n" for i, c in enumerate(cues, 1)]
    text = "\n".join(blocks)
    path.write_text(text, encoding="utf-8", newline="\n")
    return text


_SRT_TIME = re.compile(r"(\d\d):(\d\d):(\d\d),(\d\d\d)")


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    out = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        a, b = lines[1].split(" --> ")

        def secs(x: str) -> float:
            m = _SRT_TIME.match(x.strip())
            if not m:
                raise ValueError(f"bad SRT time {x!r}")
            h, mi, s, ms = map(int, m.groups())
            return h * 3600 + mi * 60 + s + ms / 1000

        out.append((secs(a), secs(b), "\n".join(lines[2:])))
    return out


def validate_srt(text: str, duration: float) -> list[str]:
    problems = []
    cues = parse_srt(text)
    if not cues:
        problems.append("SRT has no cues")
    prev_end = 0.0
    for i, (a, b, _) in enumerate(cues, 1):
        if b <= a:
            problems.append(f"cue {i}: end <= start")
        if a < prev_end - 1e-6:
            problems.append(f"cue {i}: overlaps previous cue")
        if b > duration + 0.001:
            problems.append(f"cue {i}: ends after the video ({b:.3f} > {duration:.3f})")
        prev_end = b
    return problems


# ----------------------------------------------------------------------------- probe / QC


def probe(path: Path) -> dict:
    r = run([tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    return json.loads(r.stdout)


def probe_summary(path: Path) -> dict:
    p = probe(path)
    v = next((s for s in p["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in p["streams"] if s["codec_type"] == "audio"), None)
    num, den = (v["avg_frame_rate"].split("/") if v else ("0", "1"))
    return {
        "video_codec": v and v["codec_name"], "pix_fmt": v and v.get("pix_fmt"), "width": v and v["width"],
        "height": v and v["height"], "fps": round(int(num) / max(1, int(den)), 3) if v else 0,
        "audio_codec": a and a["codec_name"], "audio_channels": a and a.get("channels"),
        "duration": float(p["format"]["duration"]),
        "video_duration": float(v["duration"]) if v and "duration" in v else None,
    }


def contact_sheet(video: Path, duration: float, out: Path, points: list[float] | None = None) -> list[float]:
    pts = points or [0.5, duration * 0.25, duration / 2, duration * 0.75, max(0.0, duration - 0.5)]
    thumbs = []
    for t in pts:
        r = subprocess.run([tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video),
                            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=120)
        if r.returncode == 0 and r.stdout:
            thumbs.append(Image.open(io.BytesIO(r.stdout)).convert("RGB").resize((270, 480)))
    sheet = Image.new("RGB", (270 * max(1, len(thumbs)) + 10 * (len(thumbs) + 1), 500), (20, 20, 24))
    for i, th in enumerate(thumbs):
        sheet.paste(th, (10 + i * 280, 10))
    sheet.save(out)
    return pts
