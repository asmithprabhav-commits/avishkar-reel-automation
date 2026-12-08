"""Environment checks with actionable messages."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

from .config import SECRET_KEYS, Config, secret
from .store import default_store_path


def run_doctor(cfg: Config, store_path: Path | None = None) -> tuple[bool, list[tuple[str, str, str]]]:
    rows: list[tuple[str, str, str]] = []  # (status, check, detail)

    def add(ok: bool | None, name: str, detail: str) -> None:
        rows.append(("OK" if ok else ("WARN" if ok is None else "FAIL"), name, detail))

    v = sys.version_info
    add(v >= (3, 12), "Python", f"{sys.version.split()[0]} at {sys.executable}" + ("" if v[:2] == (3, 12) else " (3.12 preferred)"))
    add(sys.prefix != sys.base_prefix or None, "Virtual env", sys.prefix if sys.prefix != sys.base_prefix else "not in a venv (use .venv)")
    for mod in ("pydantic", "PIL"):
        add(importlib.util.find_spec(mod) is not None, f"package {mod}", "installed" if importlib.util.find_spec(mod) else "pip install -r requirements.txt")
    anth = importlib.util.find_spec("anthropic") is not None
    add(anth or None, "package anthropic (live planner)", "installed" if anth else "optional: pip install -r requirements-live.txt")
    for exe in ("ffmpeg", "ffprobe"):
        p = shutil.which(exe)
        add(p is not None, exe, p or "missing: winget install Gyan.FFmpeg, then open a new terminal")
    if shutil.which("ffmpeg"):
        from .compose import ffmpeg_caps, font_path

        caps = ffmpeg_caps()
        add(caps["drawtext"], "ffmpeg drawtext", caps["version"][:80] if caps["drawtext"] else "this build lacks drawtext (needs libfreetype)")
        try:
            f, desc = font_path()
            add(True, "caption font", desc)
        except Exception as exc:  # noqa: BLE001
            add(False, "caption font", str(exc))
    sp = store_path or default_store_path()
    synced = any(s in str(sp).lower() for s in ("onedrive", "dropbox", "google drive", "icloud"))
    add(not synced or None, "job store", f"{sp}" + (" (inside a synced folder: move it to a local disk)" if synced else ""))
    add(True, "config", cfg.source_path or "no reelgen.toml (defaults: offline providers, paid stages disabled)")
    p = cfg.providers
    for k in SECRET_KEYS:
        add(True if secret(k) else None, f"secret {k}", "set" if secret(k) else "not set")
    ant_profile = (Path.home() / ".config" / "anthropic").exists()
    needs: dict[str, list[str]] = {"planner": [], "image": [], "voice": [], "motion": []}
    if p.planner == "claude":
        if not anth:
            needs["planner"].append("pip install -r requirements-live.txt")
        if not (secret("ANTHROPIC_API_KEY") or ant_profile):
            needs["planner"].append("ANTHROPIC_API_KEY in .env (or `ant auth login`)")
    from .claude_link import find_cli

    cli = find_cli(p.claude_cli or None)
    add(True if cli else None, "Claude Code (website + claude-code planner)",
        f"{cli} · model {p.claude_model}" if cli else "not found: install Claude Code and log in (no API key needed)")
    if p.planner == "claude-code" and not cli:
        needs["planner"].append("Claude Code installed and logged in")
    from .studio import engine_status

    eng = engine_status()
    add(True if eng["ready"] else None, "Claude Studio engine", "ready" if eng["ready"] else "needs " + "; ".join(eng["missing"]))
    for stage, chosen in (("image", p.image), ("motion", p.motion)):
        if chosen == "runway" and not secret("RUNWAYML_API_SECRET"):
            needs[stage].append("RUNWAYML_API_SECRET in .env")
    if p.voice == "elevenlabs":
        if not secret("ELEVENLABS_API_KEY"):
            needs["voice"].append("ELEVENLABS_API_KEY in .env")
        if not p.elevenlabs_voice_id:
            needs["voice"].append("providers.elevenlabs_voice_id in reelgen.toml")
        if cfg.prices.elevenlabs_cents_per_1k_chars is None:
            needs["voice"].append("prices.elevenlabs_cents_per_1k_chars in reelgen.toml")
    chosen_names = {"planner": p.planner, "image": p.image, "voice": p.voice, "motion": p.motion}
    for stage, name in chosen_names.items():
        if name in ("offline", "timing", "sapi", "none", "manual") or (name == "claude-code" and not needs[stage]):
            add(True, f"live {stage} adapter", f"{name}: offline/free")
        elif needs[stage]:
            add(False, f"live {stage} adapter", f"{name}: UNCONFIGURED - needs " + "; ".join(needs[stage]))
        else:
            add(True, f"live {stage} adapter", f"{name}: configured, UNTESTED live")
    add(True, "spend cap", f"job_cap_cents={cfg.budget.job_cap_cents} (0 = all paid stages disabled)")
    ok = all(r[0] != "FAIL" for r in rows if not r[1].startswith("live "))
    return ok, rows
