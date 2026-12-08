"""Free preview looks for the toonshorts styles, drawn with Pillow only.

A look restyles the two pieces the compositor animates:

* ``scheme`` and ``blur`` steer how :mod:`reelgen.art` draws the setting behind the characters;
* ``bg(rgb, setting, seed)`` finishes the 1080x1920 background;
* ``char(rgba, seed)`` finishes one 1080x1920 character pose (transparent around the character).

Every effect is seeded, so a character's three poses (mouth closed, mouth open, eyes closed) get the same
treatment and only the face changes between them. These are quick approximations of each style's
signature for previews; the hand-built film for a style comes from the toonshorts skill in
``.claude/skills/toonshorts``.
"""

from __future__ import annotations

import colorsys
import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat

from .styles import DEFAULT_STYLE, get_style

W, H = 1080, 1920
INK = (22, 20, 28)
Scheme = tuple[tuple[str, str], str]  # ((top, bottom), accent) hex colours of a setting
Geom = tuple[float, float, float]  # a character's centre x, centre y and body radius, in output pixels


# =========================================================================== colour helpers


def _rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _hex(rgb) -> str:
    r, g, b = (max(0, min(255, int(round(v)))) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _mix(a, b, t: float) -> tuple[int, ...]:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _hsv(c: str, sat: float = 1.0, val: float = 1.0) -> str:
    r, g, b = (v / 255 for v in _rgb(c))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    r, g, b = colorsys.hsv_to_rgb(h, min(1.0, s * sat), min(1.0, v * val))
    return _hex((r * 255, g * 255, b * 255))


def _scheme_map(fn: Callable[[str], str]) -> Callable[[str, Scheme], Scheme]:
    return lambda setting, sc: ((fn(sc[0][0]), fn(sc[0][1])), fn(sc[1]))


# =========================================================================== image helpers


@lru_cache(maxsize=24)
def _noise(seed: str, scale: int = 1, blur: float = 0.0, size: tuple[int, int] = (W, H)) -> Image.Image:
    """Deterministic noise (L). ``scale`` draws it smaller and enlarges it: softer and cheaper. Treat as read-only."""
    w, h = max(1, size[0] // scale), max(1, size[1] // scale)
    n = Image.frombytes("L", (w, h), random.Random(seed).randbytes(w * h))
    if blur:
        n = ImageOps.autocontrast(n.filter(ImageFilter.GaussianBlur(blur)))
    return n.resize(size, Image.BILINEAR) if scale > 1 else n


def _levels(lum: Image.Image, lo: int, hi: int) -> Image.Image:
    return lum.point(lambda v: int(lo + (hi - lo) * v / 255))


def _rgb3(lum: Image.Image) -> Image.Image:
    return Image.merge("RGB", (lum, lum, lum))


def _multiply(img: Image.Image, tex) -> Image.Image:
    if isinstance(tex, tuple):
        tex = Image.new("RGB", img.size, tex)
    elif tex.mode == "L":
        tex = _rgb3(tex)
    return ImageChops.multiply(img, tex)


@lru_cache(maxsize=8)
def _paper_tex(seed: str, lo: int) -> Image.Image:
    tex = _levels(_noise(seed + "paper", scale=2, blur=0.8), lo, 255)
    d = ImageDraw.Draw(tex)
    rng = random.Random(seed + "fibre")
    for _ in range(140):  # paper fibres
        x, y, a = rng.uniform(0, W), rng.uniform(0, H), rng.uniform(0, math.pi)
        ln = rng.uniform(8, 26)
        d.line([(x, y), (x + math.cos(a) * ln, y + math.sin(a) * ln)], fill=lo - 6, width=1)
    return _rgb3(tex)


def _paper(img: Image.Image, seed: str, lo: int = 226) -> Image.Image:
    return ImageChops.multiply(img, _paper_tex(seed, lo))


def _grain(img: Image.Image, seed: str, amount: float = 0.08) -> Image.Image:
    return Image.blend(img, _rgb3(_noise(seed + "grain")), amount)


def _vignette(img: Image.Image, strength: float = 0.5) -> Image.Image:
    g = Image.radial_gradient("L").resize(img.size, Image.BILINEAR)
    mask = g.point(lambda v: int(255 * (1 - strength * max(0.0, (v - 120) / 135) ** 1.5)))
    return _multiply(img, mask)


def _scanlines(img: Image.Image, period: int = 4, dark: float = 0.84) -> Image.Image:
    m = Image.new("L", img.size, 255)
    d = ImageDraw.Draw(m)
    for y in range(0, img.size[1], period):
        d.line([(0, y), (img.size[0], y)], fill=int(255 * dark))
    return _multiply(img, m)


def _bloom(img: Image.Image, radius: float = 14, threshold: int = 160, amount: float = 0.8) -> Image.Image:
    bright = img.point(lambda v: int(max(0, v - threshold) * 255 / (255 - threshold) * amount))
    return ImageChops.screen(img, bright.filter(ImageFilter.GaussianBlur(radius)))


def _chroma(img: Image.Image, dx: int = 3) -> Image.Image:
    r, g, b = img.split()
    return Image.merge("RGB", (_shift(r, dx, 0, edge=True), g, _shift(b, -dx, 0, edge=True)))


def _flat(img: Image.Image, n: int) -> Image.Image:
    return img.quantize(n, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).convert("RGB")


def _edges(img: Image.Image, th: int = 30, grow: int = 0) -> Image.Image:
    e = img.convert("L").filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > th else 0)
    for _ in range(grow):
        e = e.filter(ImageFilter.MaxFilter(3))
    return e


def _shift(img: Image.Image, dx: int, dy: int, edge: bool = False) -> Image.Image:
    """Move without wrapping round the frame."""
    out = img.copy() if edge else Image.new(img.mode, img.size, 0)
    out.paste(img, (dx, dy))
    return out


def _ink_over(img: Image.Image, mask: Image.Image, colour=INK, alpha: int = 255) -> Image.Image:
    m = mask.point(lambda v: v * alpha // 255)
    return Image.composite(Image.new("RGB", img.size, colour), img, m)


def _gradient(top, bottom, size=(W, H)) -> Image.Image:
    g = Image.new("RGB", (1, 256))
    for y in range(256):
        g.putpixel((0, y), _mix(top, bottom, y / 255))
    return g.resize(size, Image.BILINEAR)


# ---- alpha helpers for character poses


def _alpha(layer: Image.Image) -> Image.Image:
    return layer.getchannel("A")


def _grow(a: Image.Image, r: float) -> Image.Image:
    return a.filter(ImageFilter.GaussianBlur(r)).point(lambda v: 0 if v < 30 else min(255, (v - 30) * 12))


def _shrink(a: Image.Image, r: float) -> Image.Image:
    return a.filter(ImageFilter.GaussianBlur(r)).point(lambda v: max(0, (v - 215) * 255 // 40))


def _flatten(layer: Image.Image, colour=(128, 128, 128)) -> Image.Image:
    base = Image.new("RGB", layer.size, colour)
    base.paste(layer.convert("RGB"), mask=_alpha(layer))
    return base


def _join(rgb: Image.Image, a: Image.Image) -> Image.Image:
    out = rgb.convert("RGBA")
    out.putalpha(a)
    return out


def _under(layer: Image.Image, colour, mask: Image.Image) -> Image.Image:
    base = Image.new("RGBA", layer.size, tuple(colour) + (255,))
    base.putalpha(mask)
    return Image.alpha_composite(base, layer)


def _outline(layer: Image.Image, r: float, colour=INK) -> Image.Image:
    return _under(layer, colour, _grow(_alpha(layer), r))


def _shadow(layer: Image.Image, dx: int, dy: int, blur: float = 0, opacity: float = 0.45, colour=(0, 0, 0)) -> Image.Image:
    a = _shift(_alpha(layer), dx, dy)
    if blur:
        a = a.filter(ImageFilter.GaussianBlur(blur))
    return _under(layer, colour, a.point(lambda v: int(v * opacity)))


def _crescent(a: Image.Image, d: int) -> Image.Image:
    """The lower-right band of a shape: where one hard shadow tone goes."""
    return ImageChops.subtract(a, _shift(a, -d, -d)).filter(ImageFilter.GaussianBlur(1))


def _split(layer: Image.Image) -> tuple[Image.Image, Image.Image]:
    """(solid body, soft contact shadow). The glossy material is ~88% opaque; restyled bodies are solid."""
    a = _alpha(layer)
    lum = layer.convert("RGB").convert("L")
    shadow_m = ImageChops.multiply(a.point(lambda v: 255 if v < 100 else 0), lum.point(lambda v: 255 if v < 40 else 0))
    body_a = ImageChops.subtract(a, ImageChops.multiply(a, shadow_m)).point(lambda v: min(255, v * 255 // 215))
    body, shadow = layer.copy(), layer.copy()
    body.putalpha(body_a)
    shadow.putalpha(ImageChops.multiply(a, shadow_m))
    return body, shadow


# ---- drawn textures


def _halftone(img: Image.Image, pitch: int, colour, strength: float = 1.0, min_dark: float = 0.2,
              mask: Image.Image | None = None) -> Image.Image:
    """Dots sized by darkness, on a staggered grid (RGBA layer)."""
    lum = img.convert("L")
    cols, rows = W // pitch + 2, H // pitch + 2
    px = lum.resize((cols, rows), Image.BOX).load()
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    for j in range(rows):
        for i in range(cols):
            dark = 1 - px[i, j] / 255
            if dark < min_dark:
                continue
            r = pitch * 0.62 * math.sqrt(dark) * strength
            cx, cy = i * pitch + (pitch / 2 if j % 2 else 0), j * pitch
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=tuple(colour) + (255,))
    if mask is not None:
        out.putalpha(ImageChops.multiply(_alpha(out), mask))
    return out


def _hatch(lum: Image.Image, seed: str, levels=((185, 40, 14), (135, -40, 12), (85, 15, 9)),
           colour=(55, 55, 62), width: int = 2, alpha: int = 190) -> Image.Image:
    """Pencil hatching: one set of slightly wobbly lines per darkness level (RGBA layer)."""
    rng = random.Random(seed + "hatch")
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    diag = int(math.hypot(W, H))
    for th, ang, gap in levels:
        lines = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(lines)
        a = math.radians(ang)
        dx, dy = math.cos(a), math.sin(a)
        for k in range(-diag // 2, diag // 2, gap):
            ox, oy = W / 2 - dy * k, H / 2 + dx * k
            pts = []
            for s in range(-diag // 2, diag // 2 + 1, 90):
                j = rng.uniform(-1.6, 1.6)
                pts.append((ox + dx * s - dy * j, oy + dy * s + dx * j))
            d.line(pts, fill=alpha, width=width)
        m = lum.point(lambda v, th=th: 255 if v < th else 0).filter(ImageFilter.GaussianBlur(1.2))
        layer = Image.new("RGBA", (W, H), tuple(colour) + (0,))
        layer.putalpha(ImageChops.multiply(lines, m))
        out = Image.alpha_composite(out, layer)
    return out


def _strokes(img: Image.Image, seed: str, n: int, length: float, width: float,
             mask: Image.Image | None = None) -> Image.Image:
    """Oil-paint dabs: short thick strokes that take their colour from the picture and follow a flow field."""
    rng = random.Random(seed + "strokes")
    out = img.copy()
    d = ImageDraw.Draw(out)
    px = img.load()
    mpx = mask.load() if mask is not None else None
    for _ in range(n):
        x, y = rng.randrange(W), rng.randrange(H)
        if mpx is not None and mpx[x, y] < 128:
            continue
        r, g, b = px[x, y][:3]
        k = rng.uniform(0.9, 1.1)
        a = math.sin(x * 0.006) * 1.3 + math.cos(y * 0.004) * 1.1 + rng.uniform(-0.3, 0.3)
        ln = length * rng.uniform(0.6, 1.2) / 2
        dx, dy = math.cos(a) * ln, math.sin(a) * ln
        d.line([(x - dx, y - dy), (x + dx, y + dy)], fill=(int(r * k), int(g * k), int(b * k)),
               width=max(2, int(width * rng.uniform(0.7, 1.2))))
    return out


def _impasto(img: Image.Image, strength: float = 0.6) -> Image.Image:
    """Light the paint ridges from the top left."""
    h = ImageOps.autocontrast(img.convert("L").filter(ImageFilter.EMBOSS), cutoff=1)
    return Image.blend(img, ImageChops.soft_light(img, _rgb3(h)), strength)


def _weave(img: Image.Image, period: int = 7, depth: float = 0.9) -> Image.Image:
    m = Image.new("L", img.size, 255)
    d = ImageDraw.Draw(m)
    for x in range(0, W, period):
        d.line([(x, 0), (x, H)], fill=int(255 * depth))
    for y in range(0, H, period):
        d.line([(0, y), (W, y)], fill=int(255 * (depth + 0.04)))
    return _multiply(img, m)


def _torn(x0, y0, x1, y1, rng: random.Random, step: float = 16, amp: float = 7) -> list[tuple[float, float]]:
    pts = []
    for (ax, ay), (bx, by) in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
        n = max(2, int(math.hypot(bx - ax, by - ay) / step))
        nx, ny = (ay - by), (bx - ax)
        nl = math.hypot(nx, ny) or 1
        for i in range(n):
            t, j = i / n, rng.uniform(-amp, amp)
            pts.append((ax + (bx - ax) * t + nx / nl * j, ay + (by - ay) * t + ny / nl * j))
    return pts


def _rot_rect(cx, cy, w, h, ang) -> list[tuple[float, float]]:
    c, s = math.cos(ang), math.sin(ang)
    return [(cx + x * c - y * s, cy + x * s + y * c) for x, y in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))]


@lru_cache(maxsize=4)
def _mono(size: int):
    for name in ("consola.ttf", "DejaVuSansMono.ttf", "Menlo.ttc", "LiberationMono-Regular.ttf", "cour.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


RAMP = " .:-=+*#%@"


def _ascii(img: Image.Image, cell=(18, 28), alpha: Image.Image | None = None, gain: float = 1.0) -> Image.Image:
    """Draw the picture as coloured monospace characters (RGBA layer)."""
    cw, ch = cell
    cols, rows = W // cw, H // ch
    small = img.resize((cols, rows), Image.BOX).load()
    am = alpha.resize((cols, rows), Image.BOX).load() if alpha is not None else None
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    font = _mono(int(ch * 0.92))
    top = (H - rows * ch) // 2
    for j in range(rows):
        for i in range(cols):
            if am is not None and am[i, j] < 110:
                continue
            r, g, b = small[i, j][:3]
            lum = (0.3 * r + 0.59 * g + 0.11 * b) / 255
            if am is not None:  # a solid character: dense glyphs on blacked-out cells
                d.rectangle((i * cw, top + j * ch, i * cw + cw - 1, top + j * ch + ch - 1), fill=(8, 12, 10, 255))
                k = 4 + int(lum * (len(RAMP) - 5) + 0.5)
            else:
                k = int(lum * (len(RAMP) - 1) + 0.5)
            m = max(r, g, b, 1)
            boost = min(255 / m, 3.0) * gain
            d.text((i * cw, top + j * ch), RAMP[k], font=font, fill=(int(r * boost), int(g * boost), int(b * boost), 255))
    return out


# =========================================================================== the looks


@dataclass(frozen=True)
class Look:
    slug: str
    bg: Callable[[Image.Image, str, str], Image.Image] = lambda img, setting, seed: img
    char: Callable[[Image.Image, str, Geom], Image.Image] = lambda layer, seed, geom: layer
    scheme: Callable[[str, Scheme], Scheme] | None = None
    blur: float = 10  # focus blur of the setting, at art.py's supersampled scale
    shadow: bool = True  # keep the soft contact shadow under the restyled character

    @property
    def is_default(self) -> bool:
        return self.slug == DEFAULT_STYLE

    def finish_char(self, layer: Image.Image, seed: str, geom: Geom) -> Image.Image:
        if self.is_default:
            return layer
        body, shadow = _split(layer)
        out = self.char(body, seed, geom)
        return Image.alpha_composite(shadow, out) if self.shadow else out


CENTRE = (W * 0.46, H * 0.42)  # where art.py puts a single character


# ---- pop art / comic


def _popart_bg(img, setting, seed):
    img = _flat(ImageEnhance.Color(img).enhance(1.6), 5)
    d = ImageDraw.Draw(img, "RGBA")
    cx, cy = CENTRE
    for k in range(16):  # starburst behind the action
        a0, a1 = k * math.pi / 8, k * math.pi / 8 + math.pi / 16
        d.polygon([(cx, cy), (cx + math.cos(a0) * 2400, cy + math.sin(a0) * 2400),
                   (cx + math.cos(a1) * 2400, cy + math.sin(a1) * 2400)], fill=(255, 255, 255, 55))
    dots = _halftone(img, 16, (40, 20, 60), strength=0.75, min_dark=0.25)
    img = Image.alpha_composite(img.convert("RGBA"), dots).convert("RGB")
    return _paper(img, seed, lo=232)


def _popart_char(layer, seed, geom):
    a = _alpha(layer)
    x = _flat(ImageEnhance.Color(_flatten(layer)).enhance(1.7), 6)
    shade = _crescent(a, int(geom[2] * 0.28))
    dots = _halftone(Image.new("L", (W, H), 90), 12, INK, strength=0.8, mask=shade)
    x = Image.alpha_composite(x.convert("RGBA"), dots).convert("RGB")
    out = _outline(_join(x, a), 9)
    return _shadow(out, 14, 16, opacity=0.95, colour=INK)


# ---- clay


def _clay_bg(img, setting, seed):
    img = Image.blend(img, Image.new("RGB", (W, H), (226, 196, 160)), 0.25)
    d = ImageDraw.Draw(img)
    d.rectangle((0, H * 0.66, W, H), fill=(196, 150, 108))  # the tabletop
    img = img.filter(ImageFilter.GaussianBlur(10))
    table = Image.new("L", (W, H), 0)
    ImageDraw.Draw(table).rectangle((0, H * 0.66, W, H), fill=255)
    img = Image.composite(_multiply(img, _levels(_noise(seed + "wood", 3, 1.0), 215, 255)), img, table)
    return _vignette(_grain(img, seed, 0.04), 0.35)


def _clay_char(layer, seed, geom):
    a = _alpha(layer)
    x = _flatten(layer).point(lambda v: min(v, 228))  # matte: no glossy hot spots
    x = ImageEnhance.Color(ImageEnhance.Contrast(x).enhance(0.9)).enhance(1.15)
    x = _flat(x.filter(ImageFilter.GaussianBlur(2.5)), 8).filter(ImageFilter.GaussianBlur(2))
    bump = ImageOps.autocontrast(_noise(seed + "bump", scale=4, blur=1.5).filter(ImageFilter.EMBOSS))
    x = Image.blend(x, ImageChops.soft_light(x, _rgb3(bump)), 0.7)
    rng = random.Random(seed + "prints")
    prints = Image.new("L", (W, H), 128)
    pd = ImageDraw.Draw(prints)
    cx, cy, r = geom
    for _ in range(3):  # fingerprints pressed into the clay
        px, py = cx + rng.uniform(-0.6, 0.6) * r, cy + rng.uniform(-0.5, 0.6) * r
        for k in range(2, 9):
            pd.ellipse((px - k * 7, py - k * 5, px + k * 7, py + k * 5), outline=150, width=2)
    prints = prints.filter(ImageFilter.EMBOSS)
    x = Image.blend(x, ImageChops.soft_light(x, _rgb3(prints)), 0.5)
    occl = ImageChops.subtract(a, _shrink(a, 22)).filter(ImageFilter.GaussianBlur(9))
    x = Image.composite(_multiply(x, (165, 150, 140)), x, occl)
    return _join(x, a.filter(ImageFilter.GaussianBlur(1.5)))


# ---- X-ray scan


def _xray_bg(img, setting, seed):
    img = _gradient((6, 22, 34), (2, 6, 10))
    d = ImageDraw.Draw(img, "RGBA")
    for x in range(0, W, 54):
        d.line([(x, 0), (x, H)], fill=(40, 140, 170, 38), width=2)
    for y in range(0, H, 54):
        d.line([(0, y), (W, y)], fill=(40, 140, 170, 38), width=2)
    band = Image.new("L", (W, H), 0)
    ImageDraw.Draw(band).rectangle((0, H * 0.27, W, H * 0.30), fill=150)
    band = band.filter(ImageFilter.GaussianBlur(40))
    img = Image.composite(Image.new("RGB", (W, H), (90, 230, 255)), img, band)
    return _vignette(_scanlines(img, 5, 0.8), 0.6)


def _gear(d: ImageDraw.ImageDraw, cx, cy, r, teeth=10, fill=255, width=4):
    pts = []
    for k in range(teeth * 4):
        a = k * math.pi * 2 / (teeth * 4)
        rr = r * (1.18 if (k // 2) % 2 == 0 else 1.0)
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    d.polygon(pts, outline=fill, width=width)
    d.ellipse((cx - r * 0.3, cy - r * 0.3, cx + r * 0.3, cy + r * 0.3), outline=fill, width=width)


def _xray_char(layer, seed, geom):
    a = _alpha(layer)
    flat = _flatten(layer)
    lines = ImageChops.lighter(ImageChops.subtract(_grow(a, 3), a), ImageChops.multiply(_edges(flat, 22, 1), a))
    box = a.getbbox()
    if box:  # a mechanism inside the body
        x0, y0, x1, y1 = box
        mech = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mech)
        r = (x1 - x0) * 0.13
        _gear(md, (x0 + x1) / 2 - r * 0.9, (y0 + y1) * 0.5 + r * 0.6, r, 10, 200, 4)
        _gear(md, (x0 + x1) / 2 + r * 1.25, (y0 + y1) * 0.5 + r * 1.6, r * 0.7, 8, 200, 4)
        lines = ImageChops.lighter(lines, ImageChops.multiply(mech, _shrink(a, 4)))
    glow = lines.filter(ImageFilter.GaussianBlur(9)).point(lambda v: min(255, v * 2))
    core = a.point(lambda v: v * 50 // 255)
    out_a = ImageChops.lighter(ImageChops.lighter(core, glow.point(lambda v: v * 170 // 255)), lines)
    colour = Image.composite(Image.new("RGB", (W, H), (200, 252, 255)), Image.new("RGB", (W, H), (40, 200, 255)), lines)
    return _join(colour, out_a)


# ---- paper cutout


def _papercut_bg(img, setting, seed):
    rng = random.Random(seed + "hills")
    img = _flat(img, 5).convert("RGBA")
    base = img.getpixel((W // 2, int(H * 0.5)))[:3]
    for k in range(3):
        y0 = H * (0.60 + 0.11 * k)
        ph, amp = rng.uniform(0, 6), rng.uniform(30, 60)
        pts = [(x, y0 + math.sin(x / 140 + ph) * amp + rng.uniform(-4, 4)) for x in range(-20, W + 40, 20)]
        poly = pts + [(W + 40, H + 40), (-20, H + 40)]
        col = _mix(_mix(base, (250, 240, 220), 0.45 - 0.12 * k), (60, 40, 30), 0.12 * k)
        sh = Image.new("L", (W, H), 0)
        ImageDraw.Draw(sh).polygon([(x, y - 14) for x, y in poly], fill=110)
        img = Image.composite(Image.new("RGBA", (W, H), (30, 20, 10, 255)), img, sh.filter(ImageFilter.GaussianBlur(12)))
        piece = Image.new("L", (W, H), 0)
        ImageDraw.Draw(piece).polygon(poly, fill=255)
        img = Image.composite(Image.new("RGBA", (W, H), col + (255,)), img, piece)
        ImageDraw.Draw(img).line(pts, fill=_mix(col, (255, 255, 255), 0.55), width=3)
    return _paper(img.convert("RGB"), seed, lo=218)


def _papercut_char(layer, seed, geom):
    a = _alpha(layer)
    x = _paper(_flat(_flatten(layer), 6), seed, lo=220)
    out = _under(_join(x, a), (247, 240, 226), _grow(a, 5))
    return _shadow(out, 12, 18, blur=12, opacity=0.42)


# ---- pencil


def _pencil_bg(img, setting, seed):
    lum = ImageOps.autocontrast(img.convert("L"), cutoff=2)
    page = Image.new("RGB", (W, H), (244, 240, 230)).convert("RGBA")
    page = Image.alpha_composite(page, _hatch(lum, seed, levels=((105, 40, 20), (60, -40, 17), (25, 15, 13)), alpha=105))
    return _paper(page.convert("RGB"), seed, lo=222)


def _pencil_char(layer, seed, geom):
    a = _alpha(layer)
    lum = _flatten(layer, (255, 255, 255)).convert("L")
    paper = Image.new("RGBA", (W, H), (244, 240, 230, 255))
    paper.putalpha(a)
    shade = _hatch(lum, seed + "c", levels=((170, 40, 11), (115, -40, 9), (70, 15, 7)), alpha=210)
    shade.putalpha(ImageChops.multiply(_alpha(shade), a))
    out = Image.alpha_composite(paper, shade)
    lines = ImageChops.lighter(ImageChops.subtract(_grow(a, 3), _shrink(a, 1)), ImageChops.multiply(_edges(_flatten(layer), 34, 1), a))
    dark = lum.point(lambda v: 255 if v < 55 else 0)
    for dx, dy, op in ((0, 0, 235), (2, 1, 110)):  # a second, offset pass like a real pencil line
        m = _shift(ImageChops.lighter(lines, ImageChops.multiply(dark, a)), dx, dy).point(lambda v, op=op: v * op // 255)
        ink = Image.new("RGBA", (W, H), (48, 48, 56, 0))
        ink.putalpha(m)
        out = Image.alpha_composite(out, ink)
    return out


# ---- miniature town


def _minitown_bg(img, setting, seed):
    rng = random.Random(seed + "town")
    d = ImageDraw.Draw(img, "RGBA")
    roofs = [(214, 90, 80), (90, 120, 200), (240, 170, 70), (120, 170, 110), (200, 110, 160)]
    y = H * 0.30
    while y < H * 1.05:
        s = 16 + (y - H * 0.30) * 0.075
        d.rectangle((0, y + s * 0.95, W, y + s * 1.15), fill=(120, 124, 132, 200))  # street
        x = -rng.uniform(0, s)
        while x < W:
            k = rng.random()
            if k < 0.62:
                wall = _mix((250, 244, 232), rng.choice(roofs), 0.15)
                d.rectangle((x, y + s * 0.25, x + s, y + s * 0.9), fill=wall + (255,))
                d.polygon([(x - s * 0.08, y + s * 0.28), (x + s / 2, y - s * 0.12), (x + s * 1.08, y + s * 0.28)], fill=rng.choice(roofs))
                d.rectangle((x + s * 0.4, y + s * 0.55, x + s * 0.6, y + s * 0.9), fill=(80, 70, 70, 255))
            elif k < 0.88:
                d.ellipse((x, y + s * 0.85, x + s * 0.9, y + s * 1.0), fill=(0, 0, 0, 50))
                d.ellipse((x, y + s * 0.1, x + s * 0.9, y + s * 0.95), fill=(70, 160 + rng.randrange(40), 80, 255))
            x += s * rng.uniform(1.25, 1.8)
        y += s * 1.3
    img = ImageEnhance.Color(img).enhance(1.35)
    blurred = img.filter(ImageFilter.GaussianBlur(14))
    mask = Image.new("L", (1, 256))
    for i in range(256):  # sharp band around the character, blurred above and below
        t = abs(i / 255 - 0.46) / 0.46
        mask.putpixel((0, i), int(255 * min(1.0, max(0.0, (t - 0.25) / 0.45))))
    return Image.composite(blurred, img, mask.resize((W, H), Image.BILINEAR))


def _minitown_char(layer, seed, geom):
    a = _alpha(layer)
    x = ImageEnhance.Contrast(ImageEnhance.Color(_flatten(layer)).enhance(1.3)).enhance(1.08)
    return _join(x, a)


# ---- toy bricks


TOY = [(196, 40, 28), (245, 205, 48), (13, 105, 172), (40, 127, 71), (242, 243, 243), (27, 42, 52), (218, 133, 65),
       (164, 189, 71), (228, 205, 158), (109, 110, 108), (107, 50, 155), (107, 194, 232), (255, 152, 208)]


def _nearest(c) -> tuple[int, int, int]:
    return min(TOY, key=lambda t: (t[0] - c[0]) ** 2 * 0.3 + (t[1] - c[1]) ** 2 * 0.59 + (t[2] - c[2]) ** 2 * 0.11)


def _brick(d: ImageDraw.ImageDraw, x0, y0, cell, c):
    dark, light = _mix(c, (0, 0, 0), 0.32), _mix(c, (255, 255, 255), 0.35)
    d.rectangle((x0, y0, x0 + cell - 1, y0 + cell - 1), fill=c + (255,), outline=dark + (255,), width=2)
    d.line([(x0 + 2, y0 + 2), (x0 + cell - 3, y0 + 2)], fill=light + (255,), width=2)
    r, cx, cy = cell * 0.29, x0 + cell / 2, y0 + cell / 2
    d.ellipse((cx - r + 2, cy - r + 3, cx + r + 2, cy + r + 3), fill=dark + (255,))
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=c + (255,), outline=dark + (255,), width=1)
    d.arc((cx - r * 0.7, cy - r * 0.7, cx + r * 0.7, cy + r * 0.7), 190, 260, fill=light + (255,), width=2)


def _bricks_bg(img, setting, seed):
    img = img.convert("RGBA")
    plate = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(plate)
    base = _nearest(img.getpixel((W // 2, int(H * 0.85)))[:3])
    cell = 44
    for y in range(int(H * 0.70) // cell * cell, H, cell):
        for x in range(0, W, cell):
            _brick(d, x, y, cell, base)
    img = Image.alpha_composite(img, plate.filter(ImageFilter.GaussianBlur(4)))
    return ImageEnhance.Contrast(img.convert("RGB")).enhance(1.05)


def _bricks_char(layer, seed, geom, cell: int = 30):
    a = _alpha(layer)
    prem = _flatten(layer, (0, 0, 0))
    cols, rows = math.ceil(W / cell), math.ceil(H / cell)
    sm = prem.resize((cols, rows), Image.BOX).load()
    am = a.resize((cols, rows), Image.BOX).load()
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    for j in range(rows):
        for i in range(cols):
            av = am[i, j]
            if av < 110:
                continue
            c = tuple(min(255, int(v * 255 / av)) for v in sm[i, j][:3])
            _brick(d, i * cell, j * cell, cell, _nearest(c))
    return _shadow(out, 0, 10, blur=8, opacity=0.35)


# ---- oil paint


def _oil_bg(img, setting, seed):
    img = _strokes(img, seed, 9000, 46, 16)
    return _weave(_impasto(img, 0.65), 7, 0.9)


def _oil_char(layer, seed, geom):
    a = _alpha(layer)
    x = _strokes(_flatten(layer), seed, 7000, 18, 7, mask=_shrink(a, 6))
    x = _impasto(x, 0.55)
    return _join(x, a)


# ---- stick figure

ACCENT = (255, 96, 64)


def _stick_bg(img, setting, seed):
    img = Image.new("RGB", (W, H), (245, 242, 235))
    d = ImageDraw.Draw(img)
    d.ellipse((W * 0.14, H * 0.69, W * 0.82, H * 0.77), fill=ACCENT)  # the one accent colour
    d.line([(-10, H * 0.73), (W + 10, H * 0.73)], fill=INK, width=8)
    grey = (150, 148, 145)
    if setting == "outdoor":
        d.ellipse((W * 0.70, H * 0.08, W * 0.88, H * 0.18), outline=grey, width=6)
        d.arc((-W * 0.3, H * 0.62, W * 0.7, H * 0.9), 200, 340, fill=grey, width=6)
    else:
        d.rectangle((W * 0.64, H * 0.10, W * 0.90, H * 0.25), outline=grey, width=6)
        d.line([(W * 0.77, H * 0.10), (W * 0.77, H * 0.25)], fill=grey, width=5)
        d.line([(W * 0.64, H * 0.175), (W * 0.90, H * 0.175)], fill=grey, width=5)
        d.rectangle((W * 0.08, H * 0.12, W * 0.30, H * 0.22), outline=grey, width=6)
    return img


def _stick_char(layer, seed, geom):
    a = _alpha(layer)
    flat = _flatten(layer)
    white = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    white.putalpha(a)
    lum = flat.convert("L")
    inner = ImageChops.lighter(_edges(flat, 40, 2), lum.point(lambda v: 255 if v < 55 else 0))
    lines = ImageChops.lighter(ImageChops.subtract(_grow(a, 7), _shrink(a, 1)), ImageChops.multiply(inner, a))
    ink = Image.new("RGBA", (W, H), INK + (0,))
    ink.putalpha(lines)
    return Image.alpha_composite(_under(white, INK, _grow(a, 7)), ink)


# ---- kinetic type

BOLD = {"skin": (255, 79, 139), "desk": (45, 91, 255), "screen": (123, 63, 228), "kitchen": (255, 122, 26),
        "outdoor": (61, 220, 151), "clinic": (0, 190, 190), "studio": (255, 210, 63), "dark": (30, 30, 36)}


def _type_bg(img, setting, seed):
    rng = random.Random(seed + "type")
    base = BOLD.get(setting, BOLD["studio"])
    img = Image.new("RGB", (W, H), base)
    d = ImageDraw.Draw(img, "RGBA")
    ghost = _mix(base, (0, 0, 0), 0.10) + (255,)
    y = 40
    while y < H:  # ghost rows: the shapes of words, never letters
        x = rng.uniform(-60, 40)
        while x < W:
            w = rng.uniform(120, 360)
            d.rounded_rectangle((x, y, x + w, y + 92), radius=30, fill=ghost)
            x += w + rng.uniform(30, 60)
        y += 150
    cx, cy = CENTRE
    for r in (W * 0.34, W * 0.46, W * 0.58):
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 255, 255, 90), width=12)
    for _ in range(70):
        col = rng.choice([(255, 255, 255, 230), INK + (230,), _mix(base, (255, 255, 255), 0.6) + (230,)])
        d.polygon(_rot_rect(rng.uniform(0, W), rng.uniform(0, H), rng.uniform(14, 30), rng.uniform(26, 50),
                            rng.uniform(0, math.pi)), fill=col)
    return img


def _type_char(layer, seed, geom):
    a = _alpha(layer)
    x = _flat(ImageEnhance.Color(_flatten(layer)).enhance(1.4), 5)
    return _shadow(_outline(_join(x, a), 9), 16, 18, opacity=1.0, colour=INK)


# ---- old ink cartoon


def _film(img, seed):
    rng = random.Random(seed + "film")
    img = _grain(img, seed, 0.10)
    d = ImageDraw.Draw(img, "RGBA")
    for _ in range(5):  # scratches
        x = rng.uniform(0, W)
        d.line([(x, rng.uniform(0, H * 0.3)), (x + rng.uniform(-6, 6), rng.uniform(H * 0.6, H))], fill=(255, 250, 235, 70), width=2)
    for _ in range(60):  # dust
        x, y, r = rng.uniform(0, W), rng.uniform(0, H), rng.uniform(1.5, 4)
        d.ellipse((x - r, y - r, x + r, y + r), fill=(25, 20, 15, 120) if rng.random() < 0.6 else (255, 250, 235, 110))
    img = _vignette(img, 0.7)
    gate = Image.new("L", (W, H), 0)
    ImageDraw.Draw(gate).rounded_rectangle((-40, -40, W + 40, H + 40), radius=150, outline=255, width=60)
    return Image.composite(Image.new("RGB", (W, H), (14, 10, 8)), img, gate.filter(ImageFilter.GaussianBlur(6)))


def _ink_bg(img, setting, seed):
    img = Image.blend(ImageEnhance.Color(img).enhance(0.4), Image.new("RGB", (W, H), (238, 222, 190)), 0.55)
    img = _flat(_multiply(img, (255, 238, 205)), 6)
    img = _ink_over(img, _edges(img, 8, 1), alpha=200)
    return _film(img, seed)


def _ink_char(layer, seed, geom):
    a = _alpha(layer)
    x = _flat(_multiply(ImageEnhance.Color(_flatten(layer)).enhance(0.7), (255, 238, 205)), 5)
    x = Image.composite(_multiply(x, (150, 140, 130)), x, _crescent(a, int(geom[2] * 0.22)))
    x = _ink_over(x, ImageChops.multiply(_edges(x, 40, 1), a))
    out = _outline(_join(x, a), 5)
    return _under(out, INK, _shift(_grow(a, 6), 3, 3).point(lambda v: v * 150 // 255))  # nib swells lower right


# ---- collage


def _collage_bg(img, setting, seed):
    rng = random.Random(seed + "collage")
    src = img
    out = Image.new("RGB", (W, H), (233, 227, 213))
    d = ImageDraw.Draw(out)
    for y in range(30, H, 26):  # newsprint: rows of word-shaped dashes, never letters
        x = rng.uniform(10, 40)
        while x < W - 30:
            w = rng.uniform(18, 80)
            d.rectangle((x, y, x + w, y + 8), fill=(165, 160, 150))
            x += w + rng.uniform(10, 18)
    out = out.convert("RGBA")
    fills = ["kraft", "photo", "graph", "dots", "photo"]
    for kind in fills:
        x0, y0 = rng.uniform(-100, W * 0.55), rng.uniform(-60, H * 0.85)
        x1, y1 = x0 + rng.uniform(W * 0.45, W * 0.8), y0 + rng.uniform(H * 0.18, H * 0.35)
        if kind == "kraft":
            tex = _multiply(Image.new("RGB", (W, H), (200, 164, 108)), _levels(_noise(seed + "kr", 2, 0.8), 210, 255))
        elif kind == "graph":
            tex = Image.new("RGB", (W, H), (246, 248, 250))
            gd = ImageDraw.Draw(tex)
            for gx in range(0, W, 28):
                gd.line([(gx, 0), (gx, H)], fill=(170, 200, 230), width=1)
            for gy in range(0, H, 28):
                gd.line([(0, gy), (W, gy)], fill=(170, 200, 230), width=1)
        elif kind == "dots":
            tex = Image.new("RGB", (W, H), (250, 246, 236))
            tex = Image.alpha_composite(tex.convert("RGBA"), _halftone(Image.new("L", (W, H), 150), 18, (230, 80, 90))).convert("RGB")
        else:  # a halftone-printed scrap of the scene
            tex = Image.alpha_composite(_flat(src, 4).convert("RGBA"), _halftone(src, 12, (40, 40, 60), 0.6, 0.35)).convert("RGB")
        poly = _torn(x0, y0, x1, y1, rng)
        piece = Image.new("L", (W, H), 0)
        ImageDraw.Draw(piece).polygon(poly, fill=255)
        rot = rng.uniform(-6, 6)
        piece = piece.rotate(rot, center=((x0 + x1) / 2, (y0 + y1) / 2))
        sh = _shift(piece, 9, 12).filter(ImageFilter.GaussianBlur(8)).point(lambda v: v * 100 // 255)
        out = Image.composite(Image.new("RGBA", (W, H), (0, 0, 0, 255)), out, sh)
        out = Image.composite(Image.new("RGBA", (W, H), (252, 250, 244, 255)), out, _grow(piece, 4))
        out = Image.composite(tex.convert("RGBA"), out, piece)
    d = ImageDraw.Draw(out, "RGBA")
    for _ in range(4):  # tape
        d.polygon(_rot_rect(rng.uniform(0, W), rng.uniform(0, H), rng.uniform(150, 240), 46, rng.uniform(-0.8, 0.8)),
                  fill=(255, 250, 215, 140))
    return _grain(out.convert("RGB"), seed, 0.05)


def _collage_char(layer, seed, geom):
    a = _alpha(layer)
    x = _flat(_flatten(layer), 6)
    x = Image.alpha_composite(x.convert("RGBA"), _halftone(x, 10, (30, 30, 45), 0.55, 0.4, mask=a)).convert("RGB")
    jag = _noise(seed + "jag", scale=3, blur=1.0).point(lambda v: 255 if v > 100 else 0)
    rim = ImageChops.lighter(_grow(a, 5), ImageChops.multiply(_grow(a, 11), jag))
    out = _under(_join(x, a), (251, 249, 242), rim.filter(ImageFilter.GaussianBlur(0.8)))
    return _shadow(out, 10, 14, blur=8, opacity=0.4)


# ---- watercolour


def _watercolour_bg(img, setting, seed):
    rng = random.Random(seed + "wc")
    x = ImageEnhance.Color(Image.blend(img, Image.new("RGB", (W, H), (250, 247, 240)), 0.5)).enhance(1.5)
    x = _flat(x.filter(ImageFilter.GaussianBlur(5)), 7)
    pool = x.convert("L").filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > 3 else 0).filter(ImageFilter.GaussianBlur(3))
    x = Image.composite(_multiply(x, (215, 210, 220)), x, pool)
    x = _multiply(x, _levels(_noise(seed + "gran", 2, 0.7), 236, 255))  # granulation
    x = x.filter(ImageFilter.GaussianBlur(2.2))
    blooms = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(blooms)
    for _ in range(7):  # back-runs (blooms)
        cx, cy, r = rng.uniform(0, W), rng.uniform(0, H), rng.uniform(60, 160)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=60)
    x = Image.composite(Image.new("RGB", (W, H), (255, 255, 255)), x, blooms.filter(ImageFilter.GaussianBlur(14)))
    return _paper(x, seed, lo=226)


def _watercolour_char(layer, seed, geom):
    a = _alpha(layer)
    x = Image.blend(_flatten(layer, (255, 255, 255)), Image.new("RGB", (W, H), (255, 255, 255)), 0.15)
    x = x.filter(ImageFilter.GaussianBlur(2.4))
    pool = ImageChops.subtract(a, _shrink(a, 7)).filter(ImageFilter.GaussianBlur(3))
    x = Image.composite(_multiply(x, (190, 185, 200)), x, pool)
    x = _paper(_multiply(x, _levels(_noise(seed + "gran", 2, 0.7), 238, 255)), seed, lo=230)
    out = _join(x, a.filter(ImageFilter.GaussianBlur(1.8)))
    broken = _noise(seed + "pen", scale=4, blur=1.5).point(lambda v: 255 if v > 95 else 0)
    line = ImageChops.multiply(ImageChops.subtract(_grow(a, 2), _shrink(a, 1)), broken)
    line = ImageChops.lighter(line, ImageChops.multiply(_edges(_flatten(layer), 45), a))
    pen = Image.new("RGBA", (W, H), (58, 56, 80, 0))
    pen.putalpha(_shift(line, 3, -2).point(lambda v: v * 210 // 255))
    return Image.alpha_composite(out, pen)


# ---- ASCII terminal


def _ascii_bg(img, setting, seed):
    term = Image.new("RGB", (W, H), (8, 12, 10))
    glyphs = _ascii(ImageEnhance.Brightness(img).enhance(0.75), (15, 24), gain=0.55)
    out = Image.alpha_composite(term.convert("RGBA"), glyphs).convert("RGB")
    d = ImageDraw.Draw(out)
    d.rounded_rectangle((24, 150, W - 24, H - 150), radius=18, outline=(60, 200, 120), width=3)  # terminal window
    d.line([(24, 205), (W - 24, 205)], fill=(60, 200, 120), width=3)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse((50 + i * 40, 166, 74 + i * 40, 190), fill=c)
    return _vignette(_scanlines(_bloom(out, 8, 120, 0.9), 4, 0.8), 0.5)


def _ascii_char(layer, seed, geom):
    a = _alpha(layer)
    glyphs = _ascii(_flatten(layer), (15, 24), alpha=a, gain=1.0)
    glow = glyphs.filter(ImageFilter.GaussianBlur(6))
    glow.putalpha(_alpha(glow).point(lambda v: v * 120 // 255))
    return Image.alpha_composite(glow, glyphs)


# ---- retro anime lo-fi


def _lofi_bg(img, setting, seed):
    rng = random.Random(seed + "lofi")
    night = _multiply(ImageEnhance.Brightness(img).enhance(0.55), (120, 105, 200))
    d = ImageDraw.Draw(night, "RGBA")
    for _ in range(4):  # distant lit windows
        bx, by = rng.uniform(0, W * 0.8), rng.uniform(H * 0.05, H * 0.45)
        for i in range(rng.randrange(6, 14)):
            x, y = bx + (i % 4) * 34, by + (i // 4) * 48
            if rng.random() < 0.7:
                d.rectangle((x, y, x + 18, y + 26), fill=(255, 205, 120, 200))
    mx, my, mr = W * 0.78, H * 0.13, W * 0.13
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse((mx - mr * 1.9, my - mr * 1.9, mx + mr * 1.9, my + mr * 1.9), fill=120)
    night = Image.composite(Image.new("RGB", (W, H), (190, 170, 255)), night, glow.filter(ImageFilter.GaussianBlur(70)))
    d = ImageDraw.Draw(night, "RGBA")
    d.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(255, 244, 214, 255))
    for _ in range(260):  # rain
        x, y, ln = rng.uniform(0, W), rng.uniform(0, H), rng.uniform(30, 70)
        d.line([(x, y), (x - ln * 0.25, y + ln)], fill=(200, 210, 255, 60), width=2)
    night = night.point(lambda v: int(18 + v * 0.93))  # lifted blacks
    night = _bloom(night, 16, 150, 0.9)
    return _grain(_scanlines(_chroma(night, 3), 3, 0.86), seed, 0.06)


def _lofi_char(layer, seed, geom):
    a = _alpha(layer)
    x = _multiply(ImageEnhance.Brightness(_flatten(layer)).enhance(0.8), (185, 170, 255))
    rim = ImageChops.subtract(a, _shift(a, -12, 8)).filter(ImageFilter.GaussianBlur(2))
    x = Image.composite(Image.new("RGB", (W, H), (255, 236, 190)), x, rim.point(lambda v: v * 220 // 255))
    return _join(x, a)


# ---- cel-shaded anime


def _cel_bg(img, setting, seed):
    rng = random.Random(seed + "cel")
    img = _flat(img, 7)
    if setting in ("outdoor", "studio"):
        img = _gradient((255, 178, 110), (255, 132, 150))
        d = ImageDraw.Draw(img)
        for _ in range(5):  # flat-toned cumulus
            cx, cy, s = rng.uniform(0, W), rng.uniform(H * 0.05, H * 0.5), rng.uniform(70, 150)
            for _ in range(6):  # shadow tone first, then the lit tops
                ox, oy, r = rng.uniform(-1.6, 1.6) * s, rng.uniform(-0.5, 0.3) * s, s * rng.uniform(0.6, 1.0)
                d.ellipse((cx + ox - r, cy + oy - r + s * 0.18, cx + ox + r, cy + oy + r + s * 0.18), fill=(232, 150, 170))
            for _ in range(6):
                ox, oy, r = rng.uniform(-1.6, 1.6) * s, rng.uniform(-0.5, 0.3) * s, s * rng.uniform(0.6, 1.0)
                d.ellipse((cx + ox - r, cy + oy - r, cx + ox + r, cy + oy + r), fill=(255, 240, 225))
        d.rectangle((0, H * 0.70, W, H), fill=(110, 150, 120))
        d.line([(0, H * 0.70), (W, H * 0.70)], fill=(42, 31, 51), width=5)
    warm = _gradient((255, 200, 140), (255, 140, 170))
    img = Image.blend(img, ImageChops.soft_light(img, warm), 0.6)
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse((-W * 0.3, -H * 0.12, W * 0.5, H * 0.25), fill=170)
    return Image.composite(Image.new("RGB", (W, H), (255, 246, 220)), img, glow.filter(ImageFilter.GaussianBlur(90)))


def _cel_char(layer, seed, geom):
    a = _alpha(layer)
    x = _flat(_flatten(layer).point(lambda v: min(v, 235)), 5)
    tone = _crescent(a, int(geom[2] * 0.3)).point(lambda v: 255 if v > 100 else 0)  # exactly one hard shadow
    x = Image.composite(_multiply(x, (190, 165, 205)), x, tone)
    x = _ink_over(x, ImageChops.multiply(_edges(x, 36), a), (42, 31, 51))
    return _outline(_join(x, a), 6, (42, 31, 51))


# ---- 3D roundfolk


def _roundfolk_bg(img, setting, seed):
    img = ImageEnhance.Brightness(img).enhance(1.06)
    img = Image.blend(img, ImageChops.soft_light(img, _gradient((255, 236, 190), (230, 210, 180))), 0.5)
    return _flat(img, 12).filter(ImageFilter.GaussianBlur(1.5))


def _roundfolk_char(layer, seed, geom):
    a = _alpha(layer)
    flat = _flatten(layer)
    x = _flat(flat.point(lambda v: min(v, 235)), 6)
    for d, k in ((0.34, (225, 220, 230)), (0.16, (190, 185, 205))):  # soft four-band toon light
        x = Image.composite(_multiply(x, k), x, _crescent(a, int(geom[2] * d)).point(lambda v: 255 if v > 100 else 0))
    cx, cy, r = geom
    face = Image.new("L", (W, H), 0)  # the flat white sticker face
    ImageDraw.Draw(face).ellipse((cx - r * 0.7, cy - r * 0.62, cx + r * 0.7, cy + r * 0.56), fill=255)
    face = ImageChops.multiply(face, _shrink(a, 6))
    lum = flat.convert("L")
    body_lum = ImageStat.Stat(lum, mask=a).median[0]
    features = ImageChops.multiply(lum.point(lambda v: 255 if v < body_lum * 0.42 else 0), face)
    x = Image.composite(Image.new("RGB", (W, H), (250, 250, 246)), x, face)
    x = _ink_over(x, ImageChops.lighter(features, ImageChops.subtract(_grow(face, 3), face)), (27, 27, 34))
    return _outline(_join(x, a), 4, (27, 27, 34))


# =========================================================================== registry

_warm = _scheme_map(lambda c: _hex(_mix(_rgb(c), (236, 205, 170), 0.35)))
_sat = _scheme_map(lambda c: _hsv(c, 1.5, 1.05))
_light = _scheme_map(lambda c: _hex(_mix(_rgb(c), (255, 255, 255), 0.2)))
_studio = _scheme_map(lambda c: _hex(_mix(_rgb(c), (225, 228, 235), 0.4)))

LOOKS: dict[str, Look] = {lk.slug: lk for lk in [
    Look(DEFAULT_STYLE),
    Look("popart", _popart_bg, _popart_char, _sat, blur=3),
    Look("clay", _clay_bg, _clay_char, _warm, blur=18),
    Look("xray", _xray_bg, _xray_char, shadow=False),
    Look("papercut", _papercut_bg, _papercut_char, _light, blur=2),
    Look("pencil", _pencil_bg, _pencil_char, blur=4),
    Look("minitown", _minitown_bg, _minitown_char, _sat, blur=0),
    Look("bricks", _bricks_bg, _bricks_char, _studio, blur=16),
    Look("oilpaint", _oil_bg, _oil_char, _scheme_map(lambda c: _hsv(c, 1.25)), blur=4),
    Look("stick", _stick_bg, _stick_char),
    Look("type", _type_bg, _type_char),
    Look("ink", _ink_bg, _ink_char, blur=3),
    Look("collage", _collage_bg, _collage_char, blur=2),
    Look("watercolour", _watercolour_bg, _watercolour_char, _light, blur=4),
    Look("ascii", _ascii_bg, _ascii_char, _sat, blur=4, shadow=False),
    Look("lofi", _lofi_bg, _lofi_char, blur=8),
    Look("cel", _cel_bg, _cel_char, blur=3),
    Look("roundfolk", _roundfolk_bg, _roundfolk_char, _warm, blur=14),
]}


def get_look(slug: str | None) -> Look:
    return LOOKS[get_style(slug).slug]
