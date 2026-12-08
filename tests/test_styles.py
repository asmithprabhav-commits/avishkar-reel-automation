"""Art styles: the toonshorts style menu, the free preview looks, and the style carried through a job."""

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from PIL import Image

from reelgen import art
from reelgen.config import Config
from reelgen.errors import ReelgenError
from reelgen.intake import load_source
from reelgen.looks import LOOKS, get_look
from reelgen.models import Character
from reelgen.pipeline import JobOptions
from reelgen.server import App, make_handler
from reelgen.styles import DEFAULT_STYLE, STYLES, TOONSHORTS_SLUGS, get_style

SKILL = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "toonshorts"


def test_style_menu_matches_the_vendored_toonshorts_skill():
    assert len(TOONSHORTS_SLUGS) == 17 and next(iter(STYLES)) == DEFAULT_STYLE
    assert (SKILL / "SKILL.md").exists() and (SKILL / "LICENSE").exists()
    for slug in TOONSHORTS_SLUGS:
        assert (SKILL / "references" / "styles" / f"{slug}.md").exists(), slug
        assert (SKILL / "examples" / slug / "film.html").exists(), slug
    assert set(LOOKS) == set(STYLES)


def test_style_validation_and_art_direction(pipe, tmp_path):
    assert JobOptions().style == DEFAULT_STYLE
    assert JobOptions.model_validate_json('{"target_seconds": null}').style == DEFAULT_STYLE  # jobs made before styles
    assert JobOptions(style=" Pencil ").style == "pencil"
    with pytest.raises(ReelgenError, match="Unknown style"):
        JobOptions(style="anime-but-not-a-slug")
    src = load_source(text="A new inquiry arrives.", content_file=None, mode="script")
    plain = pipe.job(pipe.create_job(src, tmp_path / "a"))
    pencil = pipe.job(pipe.create_job(src, tmp_path / "b", JobOptions(style="pencil")))
    assert pipe.art_direction(plain) == Config().style.art_direction
    direction = pipe.art_direction(pencil)
    assert direction.startswith(get_style("pencil").direction) and "No text" in direction


@pytest.fixture(scope="module")
def pieces():
    """One background and one character pose at output size, made the way art.py makes them."""
    import random

    ch = Character(id="C1", name="Clock", archetype="clock", description="d", palette=["#58b7ff", "#ffffff"])
    bg = art._final(art._background("desk", random.Random("s")), "RGB")
    layer = Image.new("RGBA", (art.W * art.SS, art.H * art.SS), (0, 0, 0, 0))
    cx, cy, r = art.W * art.SS * 0.46, art.H * art.SS * 0.42, art.W * art.SS * 0.27
    art._character(layer, ch, cx, cy, r, "phone", random.Random("s"))
    return bg, art._final(layer, "RGBA"), (cx / art.SS, cy / art.SS, r / art.SS)


@pytest.mark.parametrize("slug", TOONSHORTS_SLUGS)
def test_look_keeps_frame_and_transparency_and_is_deterministic(slug, pieces):
    bg, layer, geom = pieces
    look = get_look(slug)
    out_bg = look.bg(bg.copy(), "desk", "seed")
    out_char = look.finish_char(layer.copy(), "seed", geom)
    assert out_bg.size == out_char.size == (1080, 1920)
    assert out_bg.mode == "RGB" and out_char.mode == "RGBA"
    assert out_bg.tobytes() != bg.tobytes()
    a = out_char.getchannel("A")
    assert a.getpixel((5, 5)) == 0 and a.getpixel((1075, 1915)) == 0  # still transparent around the character
    assert a.getpixel((int(geom[0]), int(geom[1]))) > 0  # and visible on it (X-ray is see-through by design)
    assert look.finish_char(layer.copy(), "seed", geom).tobytes() == out_char.tobytes()  # poses stay in step


def test_default_look_is_untouched(pieces):
    bg, layer, geom = pieces
    look = get_look(DEFAULT_STYLE)
    assert look.is_default and look.finish_char(layer, "s", geom) is layer


@pytest.fixture
def server(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(App(str(tmp_path / "s.db"), None, tmp_path / "runs"), port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield port
    srv.shutdown()


def _call(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
    c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_ui_lists_styles_and_rejects_unknown_ones(server):
    status, styles = _call(server, "GET", "/api/v1/styles")
    assert status == 200 and [s["slug"] for s in styles] == list(STYLES)
    assert all(s["name"] and s["group"] and s["looks_like"] and s["suits"] for s in styles)
    status, err = _call(server, "POST", "/api/v1/jobs", {"text": "A new inquiry arrives.", "style": "nope", "voice": "none"})
    assert status == 400 and "Unknown style" in err["error"]


@needs_ffmpeg
@pytest.mark.e2e
def test_styled_preview_records_style_and_labels_it(pipe, tmp_path):
    src = load_source(text="A new inquiry arrives on your phone.", content_file=None, mode="script")
    job = pipe.create_job(src, tmp_path / "pop", JobOptions(style="popart"))
    o = pipe.render(job)
    m = json.loads(o.manifest.read_text(encoding="utf-8"))
    assert m["style"] == "popart" and "Style: Pop art / comic (preview look)" in m["label"]
    assert m["scenes"][0]["visual_prompt"].startswith(get_style("popart").direction)
    # the same words in the default style make different art, and the default label is unchanged
    plain = pipe.render(pipe.create_job(src, tmp_path / "plain"))
    pm = json.loads(plain.manifest.read_text(encoding="utf-8"))
    assert pm["style"] == DEFAULT_STYLE and "Style:" not in pm["label"] and plain.digest != o.digest
