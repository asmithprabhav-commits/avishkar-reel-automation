"""Website settings, saved beside the job store as settings.json (never in Git, never holding secrets).

They override reelgen.toml for jobs made from the website: how Claude is reached and which model it uses,
plus the defaults the Studio form starts with. The website never makes paid API calls.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from .claude_link import check_effort, check_model_id
from .config import Config
from .errors import ReelgenError
from .styles import DEFAULT_STYLE, get_style

VOICES = {"af_heart": "Heart · female, US (warm)", "af_bella": "Bella · female, US", "af_nicole": "Nicole · female, US (soft)",
          "bf_emma": "Emma · female, UK", "am_michael": "Michael · male, US", "am_adam": "Adam · male, US",
          "bm_george": "George · male, UK", "none": "No voice (timing tones only)"}

_LOCK = threading.Lock()


class WebSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    claude: Literal["claude-code", "off"] = "claude-code"  # claude-code: your Claude Code login, no API key
    claude_model: str = "claude-opus-5-5"  # the Claude model ID used for planning, drafting and Claude Studio
    claude_cli: str = ""  # path to the claude program; empty = find it automatically
    plan_with_claude: bool = True  # quick previews: Claude plans the scenes (falls back to offline if unavailable)
    default_style: str = DEFAULT_STYLE
    default_voice: str = "af_heart"
    default_engine: Literal["quick", "studio"] = "quick"
    default_effort: str = ""  # low | medium | high | xhigh | max; empty = the model's default
    drive_folder: str = ""  # a Google Drive for desktop folder; videos go there only when you press Save
    drive_link: str = ""  # your online Drive folder, shown as a link on the Generated videos page

    @field_validator("drive_link")
    @classmethod
    def _link(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not v.startswith("https://drive.google.com/"):
            raise ReelgenError("The Drive link must start with https://drive.google.com/")
        return v

    @field_validator("drive_folder")
    @classmethod
    def _folder(cls, v: str) -> str:
        v = (v or "").strip().strip('"')
        if v and not Path(v).expanduser().is_absolute():  # existence is checked when saved: Drive may be closed
            raise ReelgenError(f"'{v}' is not a full folder path.",
                               hint="Open your folder in File Explorer (Google Drive for desktop) and copy its full path.")
        return v

    @field_validator("default_effort")
    @classmethod
    def _effort(cls, v: str) -> str:
        return check_effort(v)

    @field_validator("claude_model")
    @classmethod
    def _model(cls, v: str) -> str:
        return check_model_id(v)

    @field_validator("default_style")
    @classmethod
    def _style(cls, v: str) -> str:
        return get_style(v).slug

    @field_validator("default_voice")
    @classmethod
    def _voice(cls, v: str) -> str:
        if v not in VOICES:
            raise ReelgenError(f"Unknown voice '{v}'.")
        return v

    @field_validator("claude_cli")
    @classmethod
    def _cli(cls, v: str) -> str:
        v = (v or "").strip().strip('"')
        if v and not Path(v).expanduser().is_file():
            raise ReelgenError(f"No program at '{v}'.", hint="Leave it empty to find Claude Code automatically.")
        return v


def settings_path(store_path: Path) -> Path:
    return Path(store_path).parent / "settings.json"


def load_settings(store_path: Path, cfg: Config | None = None) -> WebSettings:
    p = settings_path(store_path)
    if p.exists():
        try:
            return WebSettings.model_validate(json.loads(p.read_text(encoding="utf-8")))
        except (ValueError, ReelgenError):
            pass  # a hand-edited or stale file: fall back to defaults rather than lock the user out
    s = WebSettings()
    if cfg is not None:  # first run: start from reelgen.toml's model
        try:
            s.claude_model = check_model_id(cfg.providers.claude_model)
        except ReelgenError:
            pass
    return s


def save_settings(store_path: Path, s: WebSettings) -> None:
    p = settings_path(store_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(s.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(p)


def apply_settings(cfg: Config, s: WebSettings, voice: str | None = None, model: str | None = None,
                   effort: str | None = None) -> Config:
    """reelgen.toml + website settings -> the config a website job runs with (never a paid provider)."""
    cfg = cfg.model_copy(deep=True)
    p = cfg.providers
    p.planner = "claude-code" if s.claude == "claude-code" and s.plan_with_claude else "offline"
    p.image, p.motion = "offline", "none"
    p.claude_model, p.claude_cli = model or s.claude_model, s.claude_cli
    p.claude_effort = s.default_effort if effort is None else effort
    v = voice or s.default_voice
    if v == "none":
        p.voice = "timing"
    elif v in VOICES:
        p.voice, p.kokoro_voice = "kokoro", v
    return cfg
