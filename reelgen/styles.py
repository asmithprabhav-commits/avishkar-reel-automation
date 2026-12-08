"""Art styles a job can be rendered in: the Avishkar default plus the 17 toonshorts styles.

The toonshorts skill (MIT, vendored in ``.claude/skills/toonshorts``) defines the styles and keeps a build
guide for each in ``references/styles/<slug>.md``. Here each style has:

* the words shown in the Reel Studio dropdown and by ``python -m reelgen styles``;
* ``direction``: the art direction handed to the Claude planner and the image model on live renders;
* a free preview look, drawn offline by :mod:`reelgen.looks` (an approximation of the style's signature,
  not the hand-built toonshorts film).
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import ReelgenError

DEFAULT_STYLE = "avishkar"

_RULES = ("Original characters only, no real people, brands or logos. Portrait 9:16 close-up with the lower 30% kept "
          "clear for captions. No text, letters or speech balloons in the image.")


@dataclass(frozen=True)
class ArtStyle:
    slug: str
    name: str
    group: str
    looks_like: str
    suits: str
    direction: str | None  # None: use reelgen.toml [style] art_direction

    def art_direction(self, configured: str) -> str:
        return configured if self.direction is None else f"{self.direction} {_RULES}"

    def as_dict(self) -> dict:
        return {"slug": self.slug, "name": self.name, "group": self.group, "looks_like": self.looks_like, "suits": self.suits}


def _s(slug, name, group, looks_like, suits, direction):
    return ArtStyle(slug, name, group, looks_like, suits, direction)


FLAT, HAND, CRAFT, MOOD = "Flat and graphic", "Drawn and painted", "Craft, toy and 3D", "Mood and tech"

STYLES: dict[str, ArtStyle] = {s.slug: s for s in [
    _s(DEFAULT_STYLE, "Avishkar mascots", "Default",
       "Glossy translucent 3D-style mascots, soft studio light, big eyes",
       "Brand explainers, clinic and business stories", None),
    # ---- the 17 toonshorts styles (slugs match .claude/skills/toonshorts/references/styles/<slug>.md)
    _s("popart", "Pop art / comic", FLAT,
       "Loud flat colours, thick black outlines, halftone dots, comic starbursts",
       "Loud gags with one big moment, reaction faces",
       "Pop art comic-book style: loud flat primary colours, thick black ink outlines heavier on the lower right, "
       "halftone dot shading, slightly off-register print, a starburst or speed lines behind the key action."),
    _s("stick", "Stick figure", FLAT,
       "Clean black lines, off-white flat room, one accent colour",
       "Explainers, how-to and why, everyday office or home gags",
       "Minimal stick-figure explainer style: even thick round-capped black lines, round white heads with small "
       "simple faces, an off-white flat room drawn with a few lines, a single warm accent colour."),
    _s("type", "Kinetic type", FLAT,
       "Bold flat colour, hard shadows, beat rings and confetti",
       "Hooks, lists, quotes, punchlines",
       "Bold kinetic-poster style: one saturated flat background colour, chunky flat shapes with hard black drop "
       "shadows, beat rings and confetti, big clean empty areas where the on-screen captions carry the words."),
    _s("collage", "Collage", FLAT,
       "Torn paper, halftone photo dots, newsprint, tape",
       "Punchy explainers, lists, history and news-style stories",
       "Cut-paper collage style: torn paper pieces with white fibre edges, halftone-dot printed shapes, newsprint "
       "and kraft paper, strips of tape, drop shadows under lifted pieces."),
    _s("cel", "Cel-shaded anime", FLAT,
       "Clean ink outlines, flat fills with one hard shadow, golden-hour light",
       "Character moments, slice of life, reactions",
       "Cel-shaded anime style: clean dark ink outlines, flat colour fills with exactly one hard shadow tone, big "
       "expressive eyes, golden-hour light and flat-toned cumulus clouds."),
    _s("pencil", "Pencil", HAND,
       "Graphite lines and hatching on a sketchbook page",
       "Quiet clever stories where the drawing knows it is a drawing",
       "Pencil sketch style: wobbly tapered graphite lines and cross-hatching on an off-white sketchbook page, "
       "shading made only with hatching, paper grain showing through."),
    _s("ink", "Old ink cartoon", HAND,
       "Wobbly dip-pen lines, muted flat colours, aged film",
       "Slapstick, grumpy characters, nostalgia",
       "1930s rubber-hose cartoon style: wobbly dip-pen ink lines, muted flat colours with a hard shadow, "
       "aged film look with grain, dust, scratches and a soft vignette."),
    _s("watercolour", "Watercolour", HAND,
       "Soft bleeding washes, pooled pigment edges, loose ink lines",
       "Calm, emotional, nature, memories",
       "Watercolour illustration: soft bleeding washes with darker pooled pigment edges, granulation, paper whites "
       "left unpainted, loose broken ink lines, cold-press paper texture."),
    _s("oilpaint", "Oil paint", HAND,
       "Thick brush strokes with lit paint ridges on canvas",
       "Transformations, calm nature moments",
       "Impasto oil painting: thick visible brush strokes that follow the form, lit paint ridges, canvas weave "
       "showing through, rich painterly colour."),
    _s("clay", "Clay", CRAFT,
       "Soft modelling-clay figures on a tabletop, shallow focus",
       "Transformation gags, cute animals, food",
       "Claymation style: soft matte modelling-clay figures with fingerprints and slight bumps, warm tabletop set, "
       "shallow depth of field, gentle stop-motion lighting."),
    _s("papercut", "Paper cutout", CRAFT,
       "Layered craft paper with soft shadows between layers",
       "Folk tales, market life, storybook explainers",
       "Layered paper-cutout style: flat craft-paper pieces with hand-cut wobbly edges and pale cut rims, stacked "
       "in depth so each layer casts a soft shadow, warm key light, paper fibre texture."),
    _s("bricks", "Toy bricks", CRAFT,
       "Glossy toy bricks with studs, tabletop focus",
       "Build, break and rebuild gags, small creatures",
       "Generic toy-brick style: everything built from glossy plastic bricks with round studs and seams, "
       "tabletop studio soft boxes, shallow focus. No brand names or logos."),
    _s("minitown", "Miniature town", CRAFT,
       "Toy 3D town from above with strong tilt-shift blur",
       "Giant meets tiny world, city life, explainers about places",
       "Tilt-shift miniature style: a toy-like town seen from above with tiny houses, trees and people, saturated "
       "plastic colours, strong tilt-shift blur above and below a sharp focus band."),
    _s("roundfolk", "3D roundfolk", CRAFT,
       "Simple people with white sticker heads in a sunlit 3D world",
       "True stories, history, small comedies with people",
       "Simple 3D toon style: rounded characters with flat white sticker-like faces and dot eyes, soft four-band toon "
       "shading, thin constant ink outlines, sunlit world with soft ground shadows and gentle focus blur."),
    _s("lofi", "Retro anime lo-fi", MOOD,
       "90s anime night city, big moon, lit windows, rain, VHS grain",
       "Late-night mood pieces, rain, cats, wistful stories",
       "1990s anime lo-fi night scene: deep blue and purple night, a big moon rim-lighting the character, lit windows "
       "and soft neon glow, rain, VHS grain, scan lines and slight colour smear."),
    _s("xray", "X-ray scan", MOOD,
       "Glowing see-through outlines on near-black, gears inside, scan bar",
       "What is really inside, how things work",
       "X-ray scanner style: glowing cyan see-through outlines on near-black, faint inner volume, visible gears and "
       "mechanisms inside, a bright scan bar, grid and bloom."),
    _s("ascii", "ASCII terminal", MOOD,
       "The picture drawn in coloured monospace characters on a dark terminal",
       "Tech and AI topics, coder humour, retro computing",
       "ASCII-art terminal style: the whole picture built from coloured monospace characters on a dark terminal, "
       "glow, scan lines and a simple terminal window frame. No readable words."),
]}

TOONSHORTS_SLUGS = [s for s in STYLES if s != DEFAULT_STYLE]


def get_style(slug: str | None) -> ArtStyle:
    style = STYLES.get((slug or DEFAULT_STYLE).strip().lower())
    if style is None:
        raise ReelgenError(f"Unknown style '{slug}'.", hint="Choose one of: " + ", ".join(STYLES))
    return style
