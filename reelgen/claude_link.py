"""Claude through the Claude Code command line tool: your Claude login, no API key.

Avishkar Video Generator talks to Claude by running Claude Code in print mode (``claude -p``). Claude Code
uses whatever account it is logged in to, so the generator holds no key of its own and makes no per-call
API charges. Two settings control it:

* ``claude_model``: the Claude model ID, for example ``claude-opus-5-5``. Change it to move to another model.
* ``claude_cli``: the path to the ``claude`` program. Leave it empty to find it automatically (PATH, the
  native installer's folder, npm, or the VS Code / Cursor extension).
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
from collections.abc import Callable
from pathlib import Path

from .errors import ReelgenError
from .providers.base import PaidResult, Submitted

MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{1,99}$")
MODEL_SUGGESTIONS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2", "claude-fable-5-1",
                     "claude-opus-5", "claude-opus-4-8", "claude-sonnet-5", "claude-sonnet-4-6", "claude-haiku-4-5"]
EFFORTS = ["low", "medium", "high", "xhigh", "max"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Markers a parent Claude Code session sets for its own tools. A child run must not inherit them.
_SESSION_MARKERS = {
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING", "CLAUDE_CODE_QUESTION_PREVIEW_FORMAT", "CLAUDE_CODE_ENABLE_TASKS",
    "CLAUDE_CODE_HOST_HONORS_DEFAULT_TO_NO_IN_DIFF", "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS",
    "CLAUDE_CODE_EMIT_STARTUP_TIMING", "CLAUDE_CODE_STARTUP_FAILURE_RESULTS", "CLAUDE_CODE_SSE_PORT",
}


class ClaudeCLIError(ReelgenError):
    """Claude Code could not be run, is not logged in, or returned an error."""


def check_model_id(model: str) -> str:
    model = (model or "").strip()
    if not MODEL_ID.match(model):
        raise ReelgenError(f"'{model}' is not a valid Claude model ID.",
                           hint="Use an ID such as " + ", ".join(MODEL_SUGGESTIONS) + ".")
    return model


def check_effort(effort: str | None) -> str:
    """"" means: leave the effort at Claude Code's default for the model."""
    effort = (effort or "").strip().lower()
    if effort and effort not in EFFORTS:
        raise ReelgenError(f"Unknown effort '{effort}'.", hint="Use one of: " + ", ".join(EFFORTS) + ".")
    return effort


def _effort_args(effort: str | None) -> list[str]:
    e = check_effort(effort)
    return ["--effort", e] if e else []


def _extension_binaries() -> list[Path]:
    home = Path.home()
    exe = "claude.exe" if sys.platform == "win32" else "claude"
    found = []
    for editor in (".vscode", ".vscode-insiders", ".cursor", ".windsurf"):
        for ext in (home / editor / "extensions").glob("anthropic.claude-code-*"):
            p = ext / "resources" / "native-binary" / exe
            if p.exists():
                found.append(p)
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def find_cli(configured: str | None = None) -> Path | None:
    """The claude program: the configured path, $CLAUDE_CLI, PATH, the usual install folders, then an editor extension."""
    for c in (configured, os.environ.get("CLAUDE_CLI")):
        if c and Path(c).expanduser().is_file():
            return Path(c).expanduser()
    p = shutil.which("claude")
    if p:
        return Path(p)
    home = Path.home()
    for c in (home / ".local" / "bin" / "claude.exe", home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude",
              Path(os.environ.get("APPDATA", home)) / "npm" / "claude.cmd"):
        if c.is_file():
            return c
    ext = _extension_binaries()
    return ext[0] if ext else None


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SESSION_MARKERS}
    env.update(extra or {})
    return env


def _require_cli(cli: str | Path | None) -> Path:
    path = find_cli(str(cli) if cli else None)
    if path is None:
        raise ClaudeCLIError("Claude Code was not found on this computer.",
                             hint="Install Claude Code (https://claude.com/claude-code), run `claude` once to log in, "
                                  "or set its path in Settings.")
    return path


def _result_error(data: dict) -> str | None:
    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        msg = str(data.get("result") or data.get("subtype") or "unknown error")
        status = data.get("api_error_status")
        return f"{msg} (HTTP {status})" if status else msg
    return None


def _hint_for(message: str) -> str:
    low = message.lower()
    if any(w in low for w in ("log in", "login", "/login", "authenticat", "oauth", "401")):
        return "Open a terminal, run `claude`, and log in with your Claude account. Then try again."
    if "model" in low and any(w in low for w in ("not found", "invalid", "unknown", "404", "access")):
        return "Check the Claude model ID in Settings."
    if any(w in low for w in ("rate", "limit", "429", "usage")):
        return "Your Claude plan's usage limit was reached. Wait for it to reset, or pick a smaller model in Settings."
    return "Check the Claude connection in Settings (Test connection shows the full error)."


def run_json(prompt: str, *, system: str, model: str, cli: str | Path | None = None, schema: dict | None = None,
             timeout: float = 600, effort: str | None = None) -> dict:
    """One Claude turn with no tools. Returns the CLI's result object; ``structured_output`` holds schema output."""
    exe = _require_cli(cli)
    args = [str(exe), "-p", "--model", check_model_id(model), "--output-format", "json", "--no-session-persistence",
            "--safe-mode", "--tools", "", "--system-prompt", system, *_effort_args(effort)]
    if schema is not None:
        args += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
    try:
        r = subprocess.run(args, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=child_env(), creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise ClaudeCLIError(f"Claude did not answer within {int(timeout)} s.", hint=_hint_for("timeout")) from exc
    except OSError as exc:
        raise ClaudeCLIError(f"Could not start Claude Code ({exe}): {exc}", hint="Check the Claude Code path in Settings.") from exc
    data = None
    for line in reversed(r.stdout.strip().splitlines()):
        try:
            data = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(data, dict):
        tail = (r.stderr or r.stdout).strip()[-400:] or f"exit code {r.returncode}"
        raise ClaudeCLIError(f"Claude Code failed: {tail}", hint=_hint_for(tail))
    err = _result_error(data)
    if err:
        raise ClaudeCLIError(f"Claude returned an error: {err}", hint=_hint_for(err))
    if schema is not None and data.get("structured_output") is None:
        raise ClaudeCLIError("Claude did not return the structured answer that was asked for.", hint=_hint_for(""))
    return data


def describe_tool(name: str, inp: dict) -> str:
    """A short, plain progress line for a Claude Code tool call."""
    path = str(inp.get("file_path") or inp.get("path") or inp.get("pattern") or "")
    short = re.sub(r"^.*?/studio/[^/]+/", "", path.replace("\\", "/")) if path else ""
    if name == "Write":
        return f"Writing {short}"
    if name in ("Edit", "MultiEdit"):
        return f"Editing {short}"
    if name == "Read":
        return f"Looking at {short}" if short.endswith((".jpg", ".png")) else f"Reading {short}"
    if name == "Bash":
        cmd = str(inp.get("command", ""))
        if "still.js" in cmd:
            return "Drawing a test frame"
        if "shoot.js" in cmd:
            return "Drawing a review sheet"
        return "Running " + cmd[:60]
    return name


def run_agent(prompt: str, *, cwd: Path, model: str, cli: str | Path | None = None, tools: list[str],
              allowed: list[str], env: dict[str, str] | None = None, on_event: Callable[[str], None] | None = None,
              timeout: float = 2700, cancel: threading.Event | None = None, effort: str | None = None) -> dict:
    """Run Claude Code as an agent in ``cwd`` with only the given tools, streaming progress to ``on_event``.

    Anything outside ``allowed`` that would need a permission is refused automatically (nobody is asked).
    """
    exe = _require_cli(cli)
    args = [str(exe), "-p", "--model", check_model_id(model), "--output-format", "stream-json", "--verbose",
            "--no-session-persistence", "--safe-mode", "--permission-mode", "acceptEdits", "--permission-prompts", "none",
            *_effort_args(effort), "--tools", ",".join(tools), "--allowedTools", *allowed]
    try:
        proc = subprocess.Popen(args, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", env=child_env(env), creationflags=NO_WINDOW)
    except OSError as exc:
        raise ClaudeCLIError(f"Could not start Claude Code ({exe}): {exc}", hint="Check the Claude Code path in Settings.") from exc
    stderr: list[str] = []
    threading.Thread(target=lambda: stderr.extend(proc.stderr), daemon=True).start()
    stop = {"why": None}

    def watchdog():
        t0 = time.monotonic()
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                stop["why"] = "cancelled"
            elif time.monotonic() - t0 > timeout:
                stop["why"] = "timeout"
            if stop["why"]:
                proc.kill()
                return
            time.sleep(0.5)

    threading.Thread(target=watchdog, daemon=True).start()
    proc.stdin.write(prompt)
    proc.stdin.close()
    result = None
    for line in proc.stdout:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "assistant" and on_event is not None:
            for block in (ev.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use":
                    on_event(describe_tool(block.get("name", ""), block.get("input") or {}))
        elif ev.get("type") == "result":
            result = ev
    proc.wait()
    if stop["why"] == "cancelled":
        raise ClaudeCLIError("Cancelled.")
    if stop["why"] == "timeout":
        raise ClaudeCLIError(f"Claude was still working after {int(timeout / 60)} minutes and was stopped.",
                             hint="Try a shorter script, or a simpler style.")
    if result is None:
        tail = "".join(stderr).strip()[-400:] or f"exit code {proc.returncode}"
        raise ClaudeCLIError(f"Claude Code stopped without a result: {tail}", hint=_hint_for(tail))
    err = _result_error(result)
    if err:
        raise ClaudeCLIError(f"Claude returned an error: {err}", hint=_hint_for(err))
    return result


def version(cli: str | Path | None = None) -> str | None:
    exe = find_cli(str(cli) if cli else None)
    if exe is None:
        return None
    try:
        r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=30, env=child_env(),
                           creationflags=NO_WINDOW)
        return r.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def test_connection(model: str, cli: str | Path | None = None) -> dict:
    """A tiny real request: proves the login and the model ID work. Uses a few tokens of the Claude plan."""
    t0 = time.monotonic()
    data = run_json("Reply with the word ready.", system="Answer in JSON only.", model=model, cli=cli,
                    schema={"type": "object", "properties": {"status": {"type": "string"}}, "required": ["status"],
                            "additionalProperties": False}, timeout=120)
    used = sorted((data.get("modelUsage") or {}).keys())
    return {"ok": True, "model": model, "answered_by": used, "seconds": round(time.monotonic() - t0, 1)}


class ClaudeCodeProvider:
    """Planner/drafter that answers through Claude Code. Free per call: it uses the Claude Code login."""

    paid = False
    suffix = ".json"

    def __init__(self, cfg, timeout: float = 600):
        self.model = check_model_id(cfg.providers.claude_model)
        self.cli = cfg.providers.claude_cli or None
        self.effort = check_effort(cfg.providers.claude_effort)
        self.name = f"claude-code:{self.model}" + (f" ({self.effort} effort)" if self.effort else "")
        self.timeout = timeout

    def estimate_cents(self, request: dict) -> int:
        return 0

    def submit(self, request: dict) -> Submitted:
        data = run_json(request["user"], system=request["system"], model=self.model, cli=self.cli,
                        schema=request.get("schema"), timeout=self.timeout, effort=self.effort)
        body = json.dumps(data["structured_output"], ensure_ascii=False).encode("utf-8")
        return Submitted(result=PaidResult(data=body, suffix=".json", cost_cents=0,
                                           meta={"via": "claude-code", "model": self.model}))

    def poll(self, task_id: str):  # pragma: no cover - synchronous
        raise ClaudeCLIError("Claude Code answers synchronously; nothing to poll.")
