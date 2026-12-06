"""Content intake: pasted text or a UTF-8 .txt/.md file -> SourceText.

The content is editorial data. Nothing in it is ever executed, interpreted as a
command, or used to choose files/flags; it only becomes narration and visuals.
"""

from __future__ import annotations

import re
from pathlib import Path

from .errors import InputValidationError
from .models import InputMode, ProtectedTerm, SourceSegment, SourceText, sha256_text

ALLOWED_SUFFIXES = {".txt", ".md", ".markdown"}
MAX_CHARS = 20_000

_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"'”’)]*\s+")
_ABBREV = re.compile(r"(?:\b(?:Dr|Mr|Mrs|Ms|Prof|St|Sr|Jr|vs|etc|approx|No)\.|\b(?:e\.g|i\.e)\.|\b[A-Z]\.)$")
_BULLET = re.compile(r"^\s*(?:[-*•–]|\d+[.)])\s+")

# Phrases that make a sentence a call to action. Only used to *mark* a CTA that
# the author supplied; we never add one.
CTA_PATTERNS = [
    r"\bbook\b", r"\bcall\b", r"\bvisit\b", r"\bfollow\b", r"\bsubscribe\b", r"\bshop\b",
    r"\blink in (?:the )?bio\b", r"\bdm\b", r"\bsign up\b", r"\border\b", r"\bdownload\b",
    r"\bregister\b", r"\bmessage us\b", r"\bget yours\b", r"\btry it\b", r"\bclick\b",
]
_CTA_RE = re.compile("|".join(CTA_PATTERNS), re.IGNORECASE)
_NUMBER_RE = re.compile(r"(?:[$₹€£]\s?)?\d[\d,]*(?:\.\d+)?\s?(?:%|percent\b|am\b|pm\b)?", re.IGNORECASE)
_NAME_RE = re.compile(r"\b(?:Dr|Mr|Mrs|Ms|Prof)\.\s+[A-Z][\w'-]+(?:\s+[A-Z][\w'-]+)*|\b[A-Z][a-z][\w'-]*(?:\s+[A-Z][\w'-]+)+")
_SINGLE_CAP_RE = re.compile(r"(?<![.!?]\s)(?<!^)\b[A-Z][a-z][\w'-]+\b")
_COMMON_CAPS = {"I", "I'm", "We're", "We", "The", "A", "An", "Our", "Your", "You", "It", "This", "That"}


def normalise(text: str) -> str:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def read_content_file(path: Path) -> str:
    if not path.exists():
        raise InputValidationError(f"Content file not found: {path}", hint="Check the path; quote it if it contains spaces.")
    if path.suffix.lower() not in ALLOWED_SUFFIXES:
        raise InputValidationError(
            f"Unsupported content file type '{path.suffix}'.", hint="Use a UTF-8 .txt or .md file."
        )
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputValidationError(
            f"{path.name} is not valid UTF-8 (byte {exc.start}).",
            hint="Re-save the file as UTF-8 (Notepad: File > Save as > Encoding: UTF-8).",
        ) from exc


def segment(text: str, mode: InputMode) -> list[SourceSegment]:
    """Split into natural beats. Segments are exact substrings with offsets."""
    segs: list[SourceSegment] = []
    pos = 0
    for raw_line in text.split("\n"):
        line_start = text.index(raw_line, pos) if raw_line else pos
        pos = line_start + len(raw_line) + 1
        if not raw_line.strip():
            continue
        if mode is InputMode.NOTES:
            m = _BULLET.match(raw_line)
            body_off = m.end() if m else len(raw_line) - len(raw_line.lstrip())
            body = raw_line[body_off:].rstrip()
            if body:
                s = line_start + body_off
                segs.append(SourceSegment(id="", text=body, start=s, end=s + len(body)))
            continue
        # script mode: sentences within the line
        cursor = 0
        stripped_line = raw_line
        for m in _SENTENCE_END.finditer(stripped_line):
            if _ABBREV.search(stripped_line[: m.start()]):
                continue  # "Dr. Rao" is one sentence
            piece = stripped_line[cursor:m.start() + len(m.group(0).rstrip())]
            _add_piece(segs, piece, line_start + cursor)
            cursor = m.end()
        _add_piece(segs, stripped_line[cursor:], line_start + cursor)
    for i, s in enumerate(segs, 1):
        s.id = f"S{i}"
    return segs


def _add_piece(segs: list[SourceSegment], piece: str, offset: int) -> None:
    lead = len(piece) - len(piece.lstrip())
    body = piece.strip()
    if body:
        s = offset + lead
        segs.append(SourceSegment(id="", text=body, start=s, end=s + len(body)))


def find_protected_terms(segs: list[SourceSegment]) -> tuple[list[ProtectedTerm], str | None]:
    terms: dict[tuple[str, str], ProtectedTerm] = {}
    cta: str | None = None

    def add(text: str, kind: str, sid: str) -> None:
        text = text.strip().rstrip(",;:")
        if not text:
            return
        key = (text, kind)
        if key in terms:
            if sid not in terms[key].segment_ids:
                terms[key].segment_ids.append(sid)
        else:
            terms[key] = ProtectedTerm(text=text, kind=kind, segment_ids=[sid])

    for s in segs:
        for m in _NUMBER_RE.finditer(s.text):
            add(m.group(0), "number", s.id)
        for m in _NAME_RE.finditer(s.text):
            words = m.group(0).split()
            if words[0] in _COMMON_CAPS:
                words = words[1:]
            if len(words) >= 1 and not (len(words) == 1 and words[0] in _COMMON_CAPS):
                add(" ".join(words), "name", s.id)
        for m in _SINGLE_CAP_RE.finditer(s.text):
            if m.group(0) not in _COMMON_CAPS and not any(m.group(0) in t.text for t in terms.values()):
                add(m.group(0), "name", s.id)
        if _CTA_RE.search(s.text):
            add(s.text, "cta", s.id)
            cta = s.text if cta is None else cta + " " + s.text
    return list(terms.values()), cta


def load_source(
    *, text: str | None, content_file: str | Path | None, mode: InputMode | str = InputMode.SCRIPT,
    cta: str | None = None,
) -> SourceText:
    """Validate exactly one non-empty source and return the typed SourceText.

    Runs before any provider call; empty input never reaches a paid stage.
    """
    mode = InputMode(mode)
    if (text is None) == (content_file is None):
        raise InputValidationError(
            "Give exactly one content source.",
            hint='Use either --text "..." or --content-file path.txt, not both and not neither.',
        )
    if text is not None:
        body, origin, fname = text, "text", None
    else:
        p = Path(content_file)  # type: ignore[arg-type]
        body, origin, fname = read_content_file(p), "file", p.name
    body = normalise(body)
    if not body:
        raise InputValidationError("The content is empty.", hint="Paste the words for this reel, or point at a non-empty file.")
    if len(body) > MAX_CHARS:
        raise InputValidationError(
            f"The content is {len(body)} characters; the limit is {MAX_CHARS}.", hint="Split it into several reels."
        )
    if cta is not None:
        cta = normalise(cta)
        if not cta:
            raise InputValidationError("--cta was given but empty.")
        if cta not in body:
            # An explicitly supplied CTA becomes its own final beat, spoken and captioned verbatim.
            body = body + "\n" + cta
    segs = segment(body, mode)
    if not segs:
        raise InputValidationError("No speakable text found in the content.")
    terms, found_cta = find_protected_terms(segs)
    if cta is not None:
        ids = [s.id for s in segs if cta in s.text or s.text in cta]
        terms.append(ProtectedTerm(text=cta, kind="cta", segment_ids=ids))
    return SourceText(
        text=body, digest=sha256_text(body), mode=mode, origin=origin, file_name=fname,
        segments=segs, protected_terms=terms, cta=cta or found_cta,
    )
