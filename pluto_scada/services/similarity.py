"""Arabic-aware fuzzy matching used by the spare-parts picker.

The storekeeper types "بلية" or "رولمان" or a part of the name and the system proposes the
closest items instead of forcing him to scroll a long catalogue or type the exact name.
Only the standard library is used (difflib + a small Arabic normaliser).
"""

from __future__ import annotations

import difflib
import re

_DIACRITICS = re.compile(r"[\u0617-\u061A\u064B-\u0652\u0670\u0640]")
_TRANSLATE = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ئ": "ي",
        "ؤ": "و",
        "ة": "ه",
        "ﻻ": "لا",
    }
)


def normalize_ar(text: str | None) -> str:
    """Lower-case, strip Arabic diacritics/tatweel, unify letter shapes and collapse spaces."""
    if not text:
        return ""
    out = _DIACRITICS.sub("", text.strip().translate(_TRANSLATE))
    out = re.sub(r"[^\w\u0600-\u06FF]+", " ", out)
    return re.sub(r"\s+", " ", out).strip().lower()


def similarity(query: str, *candidates: str | None) -> float:
    """Return 0..1 similarity between the typed query and any of the candidate strings."""
    q = normalize_ar(query)
    if not q:
        return 0.0
    best = 0.0
    q_tokens = set(q.split())
    for cand in candidates:
        c = normalize_ar(cand)
        if not c:
            continue
        ratio = difflib.SequenceMatcher(None, q, c).ratio()
        c_tokens = set(c.split())
        overlap = len(q_tokens & c_tokens) / max(1, len(q_tokens))
        # typing the beginning of the name should rank high ("رولمان" -> "رولمان بلي 6205")
        starts = 1.0 if c.startswith(q[: max(3, len(q))]) else 0.0
        contained = 1.0 if q in c else 0.0
        score = 0.45 * ratio + 0.25 * overlap + 0.20 * contained + 0.10 * starts
        best = max(best, score)
    return round(min(1.0, best), 4)


def rank(query: str, items: list[dict], *, limit: int = 10, min_score: float = 0.45) -> list[dict]:
    """Attach a `score` to each item (matched on name_ar + code) and return the best matches."""
    scored = []
    for item in items:
        score = similarity(query, item.get("name_ar"), item.get("code"))
        if score >= min_score:
            scored.append({**item, "score": score})
    scored.sort(key=lambda x: (x["score"], x.get("qty", 0)), reverse=True)
    return scored[:limit]
