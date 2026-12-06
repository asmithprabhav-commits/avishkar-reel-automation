"""Editorial fidelity checks. They are aids to human review, not a substitute."""

from __future__ import annotations

import re

from .errors import FidelityError
from .intake import _CTA_RE, _NUMBER_RE
from .models import InputMode, ScriptLine, SourceText

_TOKEN = re.compile(r"\w+(?:['’]\w+)*|[^\w\s]", re.UNICODE)


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(text)


def check_script_fidelity(source: SourceText, lines: list[ScriptLine]) -> None:
    """Script mode: ordered word+punctuation equality; only whitespace may differ."""
    want = tokens(source.text)
    got = tokens(" ".join(ln.text for ln in lines))
    if want == got:
        return
    i = next((k for k, (a, b) in enumerate(zip(want, got, strict=False)) if a != b), min(len(want), len(got)))
    ctx_w = " ".join(want[max(0, i - 4): i + 4])
    ctx_g = " ".join(got[max(0, i - 4): i + 4])
    raise FidelityError(
        f"Script mode must keep your exact words. First difference at token {i + 1}: "
        f"source '…{ctx_w}…' vs script '…{ctx_g}…'.",
        hint="Edit the source itself (reelgen draft edit --as-new-source) or switch to --mode notes.",
    )


def _numbers(text: str) -> set[str]:
    return {re.sub(r"\s+", "", m.group(0)).lower() for m in _NUMBER_RE.finditer(text)}


def check_notes_draft(source: SourceText, lines: list[ScriptLine]) -> list[str]:
    """Notes mode. Raises on hard failures; returns review issues to surface in the draft.

    Hard failures: an unmapped source point, a dropped protected name/figure/CTA,
    a figure absent from the source (unsupported factual addition), or a CTA the
    author did not supply.
    """
    errors: list[str] = []
    issues: list[str] = []
    seg_ids = {s.id for s in source.segments}
    covered = {sid for ln in lines for sid in ln.source_segment_ids}
    unknown = covered - seg_ids
    if unknown:
        errors.append(f"Lines cite unknown source points: {sorted(unknown)}")
    missing = [s.id for s in source.segments if s.id not in covered]
    if missing:
        errors.append(f"Source points not covered by any line: {missing}")
    draft = " ".join(ln.text for ln in lines)
    for t in source.protected_terms:
        if t.kind in ("name", "number", "term") and t.text not in draft:
            errors.append(f"Protected {t.kind} '{t.text}' is missing or altered.")
        if t.kind == "cta" and t.text.rstrip(".!") not in draft:
            errors.append(f"Supplied call to action '{t.text}' is missing or altered.")
    added_numbers = _numbers(draft) - _numbers(source.text)
    if added_numbers:
        errors.append(f"Figures not in the source (unsupported additions): {sorted(added_numbers)}")
    if source.cta is None and _CTA_RE.search(draft):
        errors.append("The draft adds a call to action, but none was supplied.")
    src_caps = set(re.findall(r"\b[A-Z][\w'-]+", source.text))
    new_caps = {w for w in re.findall(r"(?<=[a-z,;] )[A-Z][\w'-]+", draft) if w not in src_caps}
    if new_caps:
        issues.append(f"Review possible new names/claims not in the notes: {sorted(new_caps)}")
    for ln in lines:
        if ln.note:
            issues.append(f"{ln.id}: {ln.note}")
    if errors:
        raise FidelityError("Notes draft failed checks:\n  - " + "\n  - ".join(errors),
                            hint="Edit the draft lines (reelgen draft edit) and accept again.")
    return issues


def check_revision(source: SourceText, lines: list[ScriptLine]) -> list[str]:
    if source.mode is InputMode.SCRIPT:
        check_script_fidelity(source, lines)
        return []
    return check_notes_draft(source, lines)


def caption_tokens_match(original: str, edited: str) -> bool:
    """Caption edits may change wrapping/whitespace only."""
    return tokens(original) == tokens(edited)
