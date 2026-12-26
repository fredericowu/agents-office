"""The tower display name's validator: ``clean_tower_name`` and its length cap.

The rule is the one ``the_aw_office_app.tower`` documents (trimmed, 1-40 characters, no control characters); the
app-side ``tower_name`` / ``workspace_label`` stay in the app because they read the request scope.
"""

from __future__ import annotations

import unicodedata

MAX_LEN = 40
MAX_STACKED_MARKS = 3          # consecutive combining marks (categories Mn, Mc, Me) allowed after NFC
_REFUSED_CATEGORIES = ("Cc", "Cf", "Cs", "Zl", "Zp")
_REFUSED_CHARS = ("<", ">")


def clean_tower_name(value: object) -> str:
    """The NFC-normalised, trimmed override, or ``""`` when absent/invalid (-> use the default).

    Refused: control, format (bidi override, zero-width), surrogate and line/paragraph separator characters,
    ``<`` and ``>``, and runs of more than ``MAX_STACKED_MARKS`` combining marks. This is the display-name rule only:
    the world validator keeps its own, older check (``world._text_ok``).
    """
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFC", value).strip()
    if not text or len(text) > MAX_LEN:
        return ""
    run = 0
    for ch in text:
        if unicodedata.category(ch) in _REFUSED_CATEGORIES or ch in _REFUSED_CHARS:
            return ""
        run = run + 1 if unicodedata.category(ch)[0] == "M" else 0
        if run > MAX_STACKED_MARKS:
            return ""
    return text
