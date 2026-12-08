"""Procedural keyframes for the free preview path.

Draws original mascot characters (shared glossy, translucent material, readable
silhouettes, big eyes) in a close-up setting chosen from the scene plan. Output
is a 1080x1920 PNG with no text; captions and logos are added by the compositor.
"""

from __future__ import annotations

import io
import math
import random

from PIL import Image, ImageDraw, ImageFilter

from .looks import Look, get_look
from .models import Character, Scene
from .styles import DEFAULT_STYLE

W, H = 1080, 1920
SS = 2  # supersampling factor for smooth edges


def _hex(c: str, a: int = 255) -> tuple[int, int, int, int]:
    c = c.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), a)


def _mix(c1, c2, t: float):
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(len(c1)))


def _vgrad(w: int, h: int, top, bottom) -> Image.Image:
    g = Image.new("RGBA", (1, 256))
    for y in range(256):
        g.putpixel((0, y), _mix(top, bottom, y / 255))
    return g.resize((w, h), Image.BILINEAR)


SETTINGS = {
    "skin": (("#f6c9a8", "#d99a78"), "#b9785a"),
    "desk": (("#dfe9f5", "#a9bed6"), "#7a5a43"),
    "screen": (("#1d2b4f", "#0d1428"), "#2f4a8a"),
    "kitchen": (("#fbe7c6", "#e9b98a"), "#8a5a3b"),
    "outdoor": (("#bfe6ff", "#7cc8a0"), "#4f9a5f"),
    "clinic": (("#e8f6f4", "#b5dcd6"), "#5d8f8a"),
    "studio": (("#3b2f5c", "#14102a"), "#5a4a8a"),
    "dark": (("#1a1a24", "#050508"), "#30304a"),
}


def _background(setting: str, rng: random.Random, look: Look | None = None) -> Image.Image:
    (top, bot), accent = SETTINGS.get(setting, SETTINGS["studio"])
    if look is not None and look.scheme is not None:
        (top, bot), accent = look.scheme(setting, ((top, bot), accent))
    w, h = W * SS, H * SS
    bg = _vgrad(w, h, _hex(top), _hex(bot))
    d = ImageDraw.Draw(bg, "RGBA")
    if setting == "skin":
        # macro skin: soft pores and highlights, a curved surface line
        for _ in range(260):
            x, y = rng.randrange(w), rng.randrange(h)
            r = rng.randrange(3, 9) * SS
            d.ellipse((x - r, y - r, x + r, y + r), fill=_hex(accent, rng.randrange(25, 70)))
        for _ in range(14):
            x, y = rng.randrange(w), rng.randrange(h)
            r = rng.randrange(60, 160) * SS
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 240, 225, 28))
        d.ellipse((-w * 0.4, h * 0.62, w * 1.4, h * 1.6), fill=_hex("#e8ad8a", 150))
    elif setting == "desk":
        d.rectangle((0, h * 0.66, w, h), fill=_hex(accent, 255))
        d.rectangle((0, h * 0.66, w, h * 0.675), fill=_hex("#9b7556"))
        for i in range(3):  # wall frames / shelves, out of focus
            x = w * (0.1 + 0.3 * i)
            d.rounded_rectangle((x, h * 0.12, x + w * 0.2, h * 0.26), radius=20 * SS, fill=(255, 255, 255, 60))
        d.rounded_rectangle((w * 0.68, h * 0.55, w * 0.95, h * 0.67), radius=16 * SS, fill=_hex("#30343c", 230))  # monitor
    elif setting == "screen":
        for i in range(7):
            y = h * (0.08 + 0.09 * i)
            left = i % 2 == 0
            x0 = w * (0.08 if left else 0.38)
            d.rounded_rectangle((x0, y, x0 + w * 0.54, y + h * 0.06), radius=36 * SS,
                                fill=_hex("#3d5fae" if left else "#2f9e7a", 120))
    elif setting == "kitchen":
        d.rectangle((0, h * 0.68, w, h), fill=_hex(accent))
        for i in range(6):
            d.rectangle((w * i / 6, 0, w * i / 6 + 4 * SS, h * 0.68), fill=(255, 255, 255, 40))
    elif setting == "outdoor":
        d.ellipse((-w * 0.3, h * 0.66, w * 1.3, h * 1.4), fill=_hex(accent))
        d.ellipse((w * 0.7, h * 0.06, w * 0.92, h * 0.18), fill=(255, 245, 200, 200))
    elif setting == "clinic":
        d.rectangle((0, h * 0.7, w, h), fill=_hex(accent, 200))
        d.rounded_rectangle((w * 0.08, h * 0.1, w * 0.4, h * 0.3), radius=24 * SS, fill=(255, 255, 255, 90))
    else:  # studio / dark: bokeh
        for _ in range(40):
            x, y = rng.randrange(w), rng.randrange(int(h * 0.8))
            r = rng.randrange(20, 90) * SS
            d.ellipse((x - r, y - r, x + r, y + r), fill=_hex(accent, rng.randrange(30, 90)))
    blur = 10 if look is None else look.blur
    return bg.filter(ImageFilter.GaussianBlur(blur * SS)) if blur else bg


def _body_shape(d: ImageDraw.ImageDraw, arche: str, cx: float, cy: float, r: float, fill, outline) -> None:
    ow = int(7 * SS)
    if arche == "drop":
        d.polygon([(cx, cy - r * 1.55), (cx - r * 0.78, cy - r * 0.35), (cx + r * 0.78, cy - r * 0.35)], fill=fill)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill, outline=outline, width=ow)
    elif arche == "message":
        d.rounded_rectangle((cx - r * 1.2, cy - r * 0.85, cx + r * 1.2, cy + r * 0.85), radius=r * 0.22, fill=fill, outline=outline, width=ow)
        d.line([(cx - r * 1.1, cy - r * 0.75), (cx, cy + r * 0.05), (cx + r * 1.1, cy - r * 0.75)], fill=outline, width=ow)
    elif arche in ("clock", "coin", "check", "person", "spark"):
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill, outline=outline, width=ow)
        if arche == "clock":
            for k in range(12):
                a = k * math.pi / 6
                d.line([(cx + math.cos(a) * r * 0.82, cy + math.sin(a) * r * 0.82),
                        (cx + math.cos(a) * r * 0.93, cy + math.sin(a) * r * 0.93)], fill=outline, width=ow)
        if arche == "coin":
            d.ellipse((cx - r * 0.82, cy - r * 0.82, cx + r * 0.82, cy + r * 0.82), outline=outline, width=ow)
        if arche == "person":
            d.ellipse((cx - r * 0.35, cy - r * 1.18, cx + r * 0.2, cy - r * 0.78), fill=outline)
    elif arche == "phone":
        d.rounded_rectangle((cx - r * 0.72, cy - r * 1.25, cx + r * 0.72, cy + r * 1.25), radius=r * 0.28, fill=fill, outline=outline, width=ow)
    elif arche == "leaf":
        d.ellipse((cx - r * 0.75, cy - r * 1.2, cx + r * 0.75, cy + r * 1.05), fill=fill, outline=outline, width=ow)
        d.line([(cx, cy + r * 1.3), (cx, cy - r * 0.9)], fill=outline, width=ow)
    elif arche == "star":
        pts = []
        for k in range(10):
            a = -math.pi / 2 + k * math.pi / 5
            rr = r * (1.15 if k % 2 == 0 else 0.62)
            pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
        d.polygon(pts, fill=fill, outline=outline)
    else:  # box / brush / default
        d.rounded_rectangle((cx - r, cy - r * 0.95, cx + r, cy + r * 0.95), radius=r * 0.3, fill=fill, outline=outline, width=ow)


def _prop(d: ImageDraw.ImageDraw, prop: str, hx: float, hy: float, s: float, colour) -> tuple[float, float]:
    """Draw the prop held at (hx, hy). Returns its contact point."""
    p = prop.lower()
    dark = (40, 40, 52, 255)
    if "brush" in p:
        d.line([(hx, hy), (hx + s * 0.9, hy + s * 1.1)], fill=_hex("#c98b4a"), width=int(18 * SS))
        tip = (hx + s * 1.0, hy + s * 1.25)
        d.ellipse((tip[0] - s * 0.28, tip[1] - s * 0.2, tip[0] + s * 0.28, tip[1] + s * 0.26), fill=_hex("#fff1c9"))
        return tip
    if "device" in p or "roller" in p or "tool" in p:
        d.rounded_rectangle((hx - s * 0.2, hy, hx + s * 0.35, hy + s * 1.1), radius=s * 0.15, fill=_hex("#e6eef7"), outline=dark, width=int(5 * SS))
        d.ellipse((hx - s * 0.05, hy + s * 0.9, hx + s * 0.2, hy + s * 1.15), fill=colour)
        return hx + s * 0.07, hy + s * 1.15
    if "note" in p or "reminder" in p or "paper" in p or "card" in p:
        d.rounded_rectangle((hx - s * 0.1, hy - s * 0.7, hx + s * 0.8, hy + s * 0.25), radius=s * 0.08, fill=_hex("#fff7b0"), outline=dark, width=int(4 * SS))
        for k in range(3):
            y = hy - s * 0.5 + k * s * 0.22
            d.line([(hx + s * 0.05, y), (hx + s * 0.65, y)], fill=(120, 110, 60, 255), width=int(5 * SS))
        return hx + s * 0.35, hy + s * 0.25
    if "bell" in p:
        d.pieslice((hx - s * 0.4, hy - s * 0.4, hx + s * 0.4, hy + s * 0.5), 180, 360, fill=_hex("#f2c14e"), outline=dark)
        d.rectangle((hx - s * 0.45, hy + s * 0.05, hx + s * 0.45, hy + s * 0.12), fill=_hex("#d9a531"))
        return hx, hy + s * 0.12
    if "magnif" in p or "lens" in p:
        d.ellipse((hx, hy - s * 0.6, hx + s * 0.6, hy), outline=dark, width=int(10 * SS))
        d.line([(hx, hy), (hx - s * 0.3, hy + s * 0.35)], fill=dark, width=int(12 * SS))
        return hx + s * 0.3, hy - s * 0.3
    if "phone" in p:
        d.rounded_rectangle((hx - s * 0.2, hy - s * 0.6, hx + s * 0.3, hy + s * 0.3), radius=s * 0.08, fill=dark)
        d.rectangle((hx - s * 0.14, hy - s * 0.5, hx + s * 0.24, hy + s * 0.18), fill=_hex("#7fd3ff"))
        return hx, hy + s * 0.3
    if "bread" in p or "food" in p:
        d.ellipse((hx - s * 0.5, hy - s * 0.2, hx + s * 0.6, hy + s * 0.35), fill=_hex("#d89a52"), outline=dark, width=int(4 * SS))
        return hx, hy + s * 0.35
    # default: a glowing spark
    d.ellipse((hx - s * 0.25, hy - s * 0.25, hx + s * 0.25, hy + s * 0.25), fill=(255, 255, 220, 230))
    return hx, hy


def _character(img: Image.Image, ch: Character, cx: float, cy: float, r: float, prop: str, rng: random.Random,
               goggles: bool = False, mouth: str = "smile", eyes: str = "open") -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer, "RGBA")
    base = _hex(ch.palette[0], 225)  # translucent material
    rim = _mix(_hex(ch.palette[0]), (20, 20, 40, 255), 0.45)
    # soft contact shadow
    d.ellipse((cx - r * 0.9, cy + r * 1.05, cx + r * 0.9, cy + r * 1.3), fill=(0, 0, 0, 60))
    _body_shape(d, ch.archetype, cx, cy, r, base, rim)
    # inner glow and specular highlight (shared glossy material)
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow, "RGBA")
    gd.ellipse((cx - r * 0.55, cy - r * 0.75, cx + r * 0.1, cy - r * 0.2), fill=(255, 255, 255, 120))
    gd.ellipse((cx + r * 0.25, cy + r * 0.2, cx + r * 0.75, cy + r * 0.7), fill=(255, 255, 255, 30))
    glow = glow.filter(ImageFilter.GaussianBlur(14 * SS))
    layer = Image.alpha_composite(layer, glow)
    d = ImageDraw.Draw(layer, "RGBA")
    # arms + prop (right hand holds the prop, contact below-right)
    shoulder = (cx + r * 0.85, cy + r * 0.1)
    hand = (cx + r * 1.35, cy + r * 0.55)
    d.line([shoulder, hand], fill=rim, width=int(22 * SS))
    d.ellipse((hand[0] - r * 0.12, hand[1] - r * 0.12, hand[0] + r * 0.12, hand[1] + r * 0.12), fill=base, outline=rim, width=int(5 * SS))
    lhand = (cx - r * 1.25, cy + r * 0.35)
    d.line([(cx - r * 0.85, cy + r * 0.1), lhand], fill=rim, width=int(22 * SS))
    d.ellipse((lhand[0] - r * 0.12, lhand[1] - r * 0.12, lhand[0] + r * 0.12, lhand[1] + r * 0.12), fill=base, outline=rim, width=int(5 * SS))
    accent = _hex(ch.palette[1] if len(ch.palette) > 1 else "#ffffff")
    contact = _prop(d, prop, hand[0], hand[1], r * 0.7, accent)
    # eyes look toward the contact point
    dx = (contact[0] - cx) / max(1.0, abs(contact[0] - cx) + abs(contact[1] - cy))
    dy = (contact[1] - cy) / max(1.0, abs(contact[0] - cx) + abs(contact[1] - cy))
    for side in (-1, 1):
        ex, ey = cx + side * r * 0.36, cy - r * 0.18
        if eyes == "closed":
            d.arc((ex - r * 0.22, ey - r * 0.12, ex + r * 0.22, ey + r * 0.16), 10, 170, fill=rim, width=int(9 * SS))
        else:
            d.ellipse((ex - r * 0.24, ey - r * 0.3, ex + r * 0.24, ey + r * 0.3), fill=(255, 255, 255, 255), outline=rim, width=int(4 * SS))
            px, py = ex + dx * r * 0.1, ey + dy * r * 0.12
            d.ellipse((px - r * 0.12, py - r * 0.14, px + r * 0.12, py + r * 0.14), fill=(25, 25, 40, 255))
            d.ellipse((px - r * 0.05, py - r * 0.1, px + r * 0.01, py - r * 0.03), fill=(255, 255, 255, 255))
        d.arc((ex - r * 0.25, ey - r * 0.5, ex + r * 0.25, ey - r * 0.28), 200, 340, fill=rim, width=int(8 * SS))
    if goggles:
        d.rounded_rectangle((cx - r * 0.7, cy - r * 0.52, cx + r * 0.7, cy + r * 0.16), radius=r * 0.3, outline=(60, 60, 80, 255), width=int(12 * SS))
        d.rounded_rectangle((cx - r * 0.66, cy - r * 0.48, cx + r * 0.66, cy + r * 0.12), radius=r * 0.28, fill=(200, 240, 255, 60))
    if mouth == "open":
        d.ellipse((cx - r * 0.17, cy + r * 0.12, cx + r * 0.17, cy + r * 0.44), fill=(60, 20, 35, 255), outline=(40, 25, 35, 255), width=int(5 * SS))
        d.ellipse((cx - r * 0.1, cy + r * 0.3, cx + r * 0.1, cy + r * 0.42), fill=(235, 110, 120, 255))
    else:
        d.arc((cx - r * 0.25, cy + r * 0.08, cx + r * 0.25, cy + r * 0.42), 15, 165, fill=(40, 25, 35, 255), width=int(9 * SS))
    img.alpha_composite(layer)


def render_keyframe(scene: Scene, characters: dict[str, Character], seed: str, style: str = DEFAULT_STYLE) -> bytes:
    if not get_look(style).is_default:
        lay = render_scene_layers(scene, characters, seed, style)
        return flatten_layers(lay["bg"], [poses[0] for poses in lay["chars"]])
    rng = random.Random(seed)
    img = _background(scene.setting, rng)
    chars = [characters[c] for c in scene.character_ids if c in characters] or list(characters.values())[:1]
    goggles = "goggle" in (scene.prop + scene.visual_prompt).lower()
    if len(chars) == 1:
        _character(img, chars[0], W * SS * 0.46, H * SS * 0.42, W * SS * 0.27, scene.prop, rng, goggles)
    else:  # group action: smaller characters sharing the frame
        n = min(len(chars), 4)
        for i, ch in enumerate(chars[:n]):
            cx = W * SS * (0.22 + 0.56 * i / max(1, n - 1))
            cy = H * SS * (0.38 + 0.08 * (i % 2))
            _character(img, ch, cx, cy, W * SS * 0.13, scene.prop, rng, goggles)
    out = img.convert("RGB").resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _placements(scene: Scene, characters: dict[str, Character]):
    chars = [characters[c] for c in scene.character_ids if c in characters] or list(characters.values())[:1]
    if len(chars) == 1:
        return [(chars[0], W * SS * 0.46, H * SS * 0.42, W * SS * 0.27)]
    n = min(len(chars), 4)
    return [(ch, W * SS * (0.22 + 0.56 * i / max(1, n - 1)), H * SS * (0.38 + 0.08 * (i % 2)), W * SS * 0.13)
            for i, ch in enumerate(chars[:n])]


def _png(img: Image.Image, mode: str = "RGB") -> bytes:
    return _encode(_final(img, mode), mode)


def _final(img: Image.Image, mode: str) -> Image.Image:
    return img.convert(mode).resize((W, H), Image.LANCZOS)


def _encode(img: Image.Image, mode: str) -> bytes:
    buf = io.BytesIO()
    img.convert(mode).save(buf, "PNG", optimize=mode == "RGB")
    return buf.getvalue()


def render_scene_layers(scene: Scene, characters: dict[str, Character], seed: str, style: str = DEFAULT_STYLE) -> dict:
    """Background plus, per character, transparent full-frame poses: mouth closed, mouth open, eyes closed.

    The compositor animates these (bob/sway, blinks, mouth flaps on each narrated word). ``style`` picks the
    preview look (see reelgen.looks); every pose of a character gets the same seeded treatment.
    """
    look = get_look(style)
    rng = random.Random(seed)
    bg = _background(scene.setting, rng, look)
    goggles = "goggle" in (scene.prop + scene.visual_prompt).lower()
    chars = []
    for ch, cx, cy, r in _placements(scene, characters):
        poses = []
        for mouth, eyes in (("smile", "open"), ("open", "open"), ("smile", "closed")):
            layer = Image.new("RGBA", bg.size, (0, 0, 0, 0))
            _character(layer, ch, cx, cy, r, scene.prop, random.Random(seed + ch.id), goggles, mouth, eyes)
            if look.is_default:
                poses.append(_png(layer, "RGBA"))
            else:
                poses.append(_encode(look.finish_char(_final(layer, "RGBA"), seed + ch.id, (cx / SS, cy / SS, r / SS)), "RGBA"))
        chars.append(poses)
    if look.is_default:
        return {"bg": _png(bg), "chars": chars}
    return {"bg": _encode(look.bg(_final(bg, "RGB"), scene.setting, seed), "RGB"), "chars": chars}


def flatten_layers(bg_png: bytes, pose_pngs: list[bytes]) -> bytes:
    """One still (the keyframe) from a background and the first pose of each character."""
    img = Image.open(io.BytesIO(bg_png)).convert("RGBA")
    for p in pose_pngs:
        img.alpha_composite(Image.open(io.BytesIO(p)).convert("RGBA"))
    return _encode(img.convert("RGB"), "RGB")


def render_end_card(brand: str, seed: str = "end", style: str = DEFAULT_STYLE) -> bytes:
    """Original Avishkar end card background (brand text is drawn by the compositor)."""
    look = get_look(style)
    rng = random.Random(seed)
    img = _background("dark", rng, look)
    d = ImageDraw.Draw(img, "RGBA")
    cx, cy, r = W * SS / 2, H * SS * 0.40, W * SS * 0.16
    for k in range(6):
        a = k * math.pi / 3
        d.ellipse((cx + math.cos(a) * r - r * 0.45, cy + math.sin(a) * r - r * 0.45,
                   cx + math.cos(a) * r + r * 0.45, cy + math.sin(a) * r + r * 0.45), fill=(120, 110, 255, 70))
    d.ellipse((cx - r * 0.6, cy - r * 0.6, cx + r * 0.6, cy + r * 0.6), fill=(255, 200, 90, 220))
    out = img.convert("RGB").resize((W, H), Image.LANCZOS)
    if not look.is_default:
        out = look.bg(out, "dark", seed)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def render_character_sheet(ch: Character) -> bytes:
    rng = random.Random(ch.id + ch.name)
    img = Image.new("RGBA", (W * SS, H * SS), (236, 236, 242, 255))
    _character(img, ch, W * SS * 0.46, H * SS * 0.42, W * SS * 0.27, "spark", rng)
    out = img.convert("RGB").resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()
