"""Live vendor adapters. UNTESTED against real accounts in this handoff (no credits authorised).

Facts checked against vendor docs on 2026-12-06:
* Runway: base https://api.dev.runwayml.com, header ``X-Runway-Version: 2024-11-06``, Bearer auth.
  POST /v1/image_to_video (gen4_turbo: ratio 720:1280 portrait, duration integer 2-10, promptImage
  HTTPS/data URI, promptText <= 1000 chars) -> {id}. POST /v1/text_to_image (gen4_image: ratio
  1080:1920 allowed, referenceImages <= 3 with optional tag). GET /v1/tasks/{id}: PENDING, THROTTLED,
  RUNNING, SUCCEEDED, FAILED, CANCELLED; ``output`` URLs expire (24-48 h) so we download at once.
  Poll no faster than every 5 s. No idempotency header is documented -> ambiguous-charge handling.
* ElevenLabs: POST /v1/text-to-speech/{voice_id}/with-timestamps, ``xi-api-key`` header, body
  {text, model_id, ...}; response {audio_base64, alignment{characters, character_start_times_seconds,
  character_end_times_seconds}}. Default output mp3_44100_128 (PCM/WAV 44.1k needs Pro tier).
* Claude: Messages API via the official SDK with output_config JSON schema.
"""

from __future__ import annotations

import base64
import json
import math
import socket
import urllib.error
import urllib.request

from ..config import Config, redact, secret
from ..errors import ProviderAmbiguous, ProviderNotConfigured, ProviderRejected, ProviderTaskFailed
from .base import PaidResult, Submitted

RUNWAY_BASE = "https://api.dev.runwayml.com"
RUNWAY_VERSION = "2024-11-06"
ELEVEN_BASE = "https://api.elevenlabs.io"


def _http_json(method: str, url: str, headers: dict, body: dict | None, timeout: float) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = redact(exc.read().decode("utf-8", "replace")[:400])
        if 400 <= exc.code < 500:
            raise ProviderRejected(f"HTTP {exc.code}: {detail}") from exc
        raise ProviderAmbiguous(f"HTTP {exc.code} after sending: {detail}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError | socket.gaierror):
            raise ProviderRejected(f"Could not connect: {exc.reason}") from exc
        raise ProviderAmbiguous(f"Network error after sending: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ProviderAmbiguous("Timed out waiting for the vendor's response") from exc


def _download(url: str, timeout: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - vendor HTTPS output URL
        return resp.read()


# ----------------------------------------------------------------------------- Runway


class _Runway:
    paid = True

    def __init__(self, cfg: Config):
        key = secret("RUNWAYML_API_SECRET")
        if not key:
            raise ProviderNotConfigured("Runway is selected but RUNWAYML_API_SECRET is not set.",
                                        hint="Add RUNWAYML_API_SECRET=... to .env (never commit it).")
        self._headers = {"Authorization": f"Bearer {key}", "X-Runway-Version": RUNWAY_VERSION}
        self.cfg = cfg

    def poll(self, task_id: str) -> PaidResult | None:
        t = _http_json("GET", f"{RUNWAY_BASE}/v1/tasks/{task_id}", self._headers, None, self.cfg.providers.request_timeout_s)
        st = t.get("status")
        if st in ("PENDING", "THROTTLED", "RUNNING"):
            return None
        if st == "SUCCEEDED":
            url = (t.get("output") or [None])[0]
            if not url:
                raise ProviderTaskFailed("SUCCEEDED without output URL", charged=True)
            data = _download(url, self.cfg.providers.request_timeout_s)
            return PaidResult(data=data, suffix=self.suffix, meta={"task_id": task_id, "vendor_status": st})
        # FAILED / CANCELLED: Runway refunds failed generations per its docs; we record conservatively
        raise ProviderTaskFailed(f"{st}: {t.get('failure') or t.get('failureCode')}", charged=False)


class RunwayImage(_Runway):
    suffix = ".png"

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.model = cfg.providers.runway_image_model
        self.name = f"runway:{self.model}"

    def estimate_cents(self, request: dict) -> int | None:
        p = self.cfg.prices
        if self.model == "gen4_image_turbo":
            return 2
        return p.runway_gen4_image_1080_cents if request.get("ratio") == "1080:1920" else p.runway_gen4_image_720_cents

    def submit(self, request: dict) -> Submitted:
        body = {"model": self.model, "promptText": request["prompt"][:1000], "ratio": request.get("ratio", "1080:1920")}
        if request.get("reference_images"):
            body["referenceImages"] = request["reference_images"][:3]
        if request.get("seed") is not None:
            body["seed"] = request["seed"]
        r = _http_json("POST", f"{RUNWAY_BASE}/v1/text_to_image", self._headers, body, self.cfg.providers.request_timeout_s)
        if not r.get("id"):
            raise ProviderAmbiguous("Accepted response without a task id")
        return Submitted(task_id=r["id"])


class RunwayVideo(_Runway):
    suffix = ".mp4"

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.model = cfg.providers.runway_video_model
        self.name = f"runway:{self.model}"

    @staticmethod
    def billable_seconds(seconds: float) -> int:
        return int(min(10, max(2, math.ceil(seconds))))

    def estimate_cents(self, request: dict) -> int | None:
        per = self.cfg.prices.runway_gen4_turbo_cents_per_second
        return None if per is None else per * self.billable_seconds(request["seconds"])

    def submit(self, request: dict) -> Submitted:
        body = {"model": self.model, "promptImage": request["image_data_uri"], "promptText": request["prompt"][:1000],
                "ratio": "720:1280", "duration": self.billable_seconds(request["seconds"])}
        if request.get("seed") is not None:
            body["seed"] = request["seed"]
        r = _http_json("POST", f"{RUNWAY_BASE}/v1/image_to_video", self._headers, body, self.cfg.providers.request_timeout_s)
        if not r.get("id"):
            raise ProviderAmbiguous("Accepted response without a task id")
        return Submitted(task_id=r["id"])


# ----------------------------------------------------------------------------- ElevenLabs


class ElevenLabsVoice:
    paid = True
    suffix = ".mp3"

    def __init__(self, cfg: Config):
        key = secret("ELEVENLABS_API_KEY")
        if not key:
            raise ProviderNotConfigured("ElevenLabs is selected but ELEVENLABS_API_KEY is not set.")
        if not cfg.providers.elevenlabs_voice_id:
            raise ProviderNotConfigured("Set providers.elevenlabs_voice_id in reelgen.toml (the project's voice).")
        self._headers = {"xi-api-key": key}
        self.cfg = cfg
        self.name = f"elevenlabs:{cfg.providers.elevenlabs_model_id}"

    def estimate_cents(self, request: dict) -> int | None:
        per_k = self.cfg.prices.elevenlabs_cents_per_1k_chars
        return None if per_k is None else max(1, math.ceil(len(request["text"]) * per_k / 1000))

    def submit(self, request: dict) -> Submitted:
        vid = self.cfg.providers.elevenlabs_voice_id
        body = {"text": request["text"], "model_id": self.cfg.providers.elevenlabs_model_id}
        if request.get("previous_text"):
            body["previous_text"] = request["previous_text"]
        if request.get("next_text"):
            body["next_text"] = request["next_text"]
        r = _http_json("POST", f"{ELEVEN_BASE}/v1/text-to-speech/{vid}/with-timestamps?output_format=mp3_44100_128",
                       self._headers, body, self.cfg.providers.request_timeout_s)
        if "audio_base64" not in r:
            raise ProviderAmbiguous("Response without audio")
        al = r.get("alignment") or {}
        return Submitted(result=PaidResult(data=base64.b64decode(r["audio_base64"]), suffix=".mp3",
                                           meta={"alignment": al}))

    def poll(self, task_id: str) -> PaidResult | None:  # synchronous vendor
        raise ProviderTaskFailed("ElevenLabs requests are synchronous; nothing to poll", charged=False)


# ----------------------------------------------------------------------------- Claude


class ClaudeProvider:
    paid = True
    suffix = ".json"
    INPUT_CENTS_PER_MTOK = 400  # claude-opus-5-5: $4 / MTok input
    OUTPUT_CENTS_PER_MTOK = 2000  # $20 / MTok output

    def __init__(self, cfg: Config, client=None):
        self.cfg = cfg
        self.model = cfg.providers.claude_model
        self.name = f"claude:{self.model}"
        self._client = client

    def client(self):
        if self._client is None:
            from ..planner import _anthropic

            anthropic = _anthropic()
            # max_retries=0: one ledger reservation per actual request; timeouts become ambiguous charges.
            self._client = anthropic.Anthropic(max_retries=0, timeout=self.cfg.providers.request_timeout_s)
        return self._client

    def estimate_cents(self, request: dict) -> int | None:
        if self.cfg.prices.claude_max_cents_per_call is not None:
            return self.cfg.prices.claude_max_cents_per_call
        if self.model != "claude-opus-5-5":
            return None  # unknown price for another model unless configured
        in_tok = (len(request["system"]) + len(request["user"]) + len(json.dumps(request["schema"]))) // 3 + 500
        return math.ceil((in_tok * self.INPUT_CENTS_PER_MTOK + request["max_tokens"] * self.OUTPUT_CENTS_PER_MTOK) / 1_000_000)

    def submit(self, request: dict) -> Submitted:
        from ..planner import _anthropic

        anthropic = _anthropic()
        try:
            resp = self.client().beta.messages.create(
                model=self.model,
                max_tokens=request["max_tokens"],
                system=request["system"],
                messages=[{"role": "user", "content": request["user"]}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": request["schema"]}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.APITimeoutError as exc:
            raise ProviderAmbiguous("Claude request timed out") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderAmbiguous(f"Claude connection error: {exc}") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderRejected("Claude rate limited (429)") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderRejected(f"Claude API error {exc.status_code}") from exc
        if resp.stop_reason == "refusal":
            raise ProviderTaskFailed("Claude declined the planning request", charged=True)
        text = next((b.text for b in resp.content if b.type == "text"), "")
        u = resp.usage
        cost = math.ceil((u.input_tokens * self.INPUT_CENTS_PER_MTOK + u.output_tokens * self.OUTPUT_CENTS_PER_MTOK) / 1_000_000)
        return Submitted(result=PaidResult(data=text.encode("utf-8"), suffix=".json", cost_cents=cost,
                                           meta={"stop_reason": resp.stop_reason, "model": resp.model}))

    def poll(self, task_id: str) -> PaidResult | None:
        raise ProviderTaskFailed("Claude requests are synchronous; nothing to poll", charged=False)
