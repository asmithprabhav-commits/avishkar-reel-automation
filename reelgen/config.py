"""Project configuration (reelgen.toml) and secrets (environment / .env).

Secrets are only read from the environment or a local ``.env`` file, never from
the TOML, never logged, and never written to manifests.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SECRET_KEYS = ("ANTHROPIC_API_KEY", "RUNWAYML_API_SECRET", "ELEVENLABS_API_KEY")


class Prices(BaseModel):
    """Integer US cents. ``None`` means unknown: the paid stage is refused, not guessed.

    Verified against vendor pages on 2026-12-06 (re-check before raising caps):
    Runway: 1 credit = $0.01; gen4_turbo 5 credits/s; gen4_image 8 credits per
    1080p image (5 at 720p); gen4_image_turbo 2 credits.
    ElevenLabs and Claude depend on plan/usage, so set them from your own account.
    """

    model_config = ConfigDict(extra="forbid")
    runway_gen4_turbo_cents_per_second: int | None = 5
    runway_gen4_image_1080_cents: int | None = 8
    runway_gen4_image_720_cents: int | None = 5
    elevenlabs_cents_per_1k_chars: int | None = None
    claude_max_cents_per_call: int | None = None  # worst case for one planning call


class Providers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # claude-code: Claude through the Claude Code CLI login (no API key, no per-call charge);
    # claude: the Anthropic API with ANTHROPIC_API_KEY (paid per call, within --cap-cents)
    planner: Literal["offline", "claude-code", "claude", "manual"] = "offline"
    image: Literal["offline", "runway"] = "offline"
    voice: Literal["timing", "sapi", "kokoro", "elevenlabs"] = "timing"
    kokoro_voice: str = "af_heart"  # local Kokoro voice (Apache-2.0), e.g. af_heart, am_michael, bf_emma
    kokoro_speed: float = 1.0
    motion: Literal["none", "runway"] = "none"
    claude_model: str = "claude-opus-5-5"  # the Claude model ID; change it here (or in the website's Settings)
    claude_cli: str = ""  # path to the claude program; empty = find it automatically
    claude_effort: str = ""  # claude-code only: low | medium | high | xhigh | max; empty = the model's default
    runway_image_model: Literal["gen4_image", "gen4_image_turbo"] = "gen4_image"
    runway_video_model: Literal["gen4_turbo"] = "gen4_turbo"
    elevenlabs_voice_id: str | None = None
    elevenlabs_model_id: str = "eleven_multilingual_v2"
    max_takes_per_shot: int = 2
    request_timeout_s: float = 120.0
    task_wait_s: float = 900.0
    poll_interval_s: float = 6.0  # Runway asks for >= 5 s between polls


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_cap_cents: int = 0  # 0 disables every paid stage
    shot_cap_cents: int = 60  # per shot, across takes


class Style(BaseModel):
    model_config = ConfigDict(extra="forbid")
    art_direction: str = (
        "Original expressive 3D-style mascot characters with a shared glossy translucent material, "
        "soft studio key light from upper left, readable silhouettes, big expressive eyes, macro close-up "
        "framing in portrait 9:16 with the lower caption band kept clear. No text in the image."
    )
    brand_name: str = "Avishkar"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providers: Providers = Field(default_factory=Providers)
    prices: Prices = Field(default_factory=Prices)
    budget: Budget = Field(default_factory=Budget)
    style: Style = Field(default_factory=Style)
    source_path: str | None = None


def load_dotenv(path: Path) -> None:
    """Minimal .env reader (KEY=VALUE). Existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path: str | Path | None = None) -> Config:
    p = Path(path) if path else Path(os.environ.get("REELGEN_CONFIG", "reelgen.toml"))
    load_dotenv(p.parent / ".env" if path else Path(".env"))
    if not p.exists():
        return Config()
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    cfg = Config.model_validate(data)
    cfg.source_path = str(p)
    return cfg


def secret(name: str) -> str | None:
    v = os.environ.get(name)
    return v if v else None


def redact(text: str) -> str:
    for k in SECRET_KEYS:
        v = os.environ.get(k)
        if v and len(v) > 6:
            text = text.replace(v, f"<{k}:redacted>")
    return text
