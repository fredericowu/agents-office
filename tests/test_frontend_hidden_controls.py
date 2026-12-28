"""WALK, CINEMA and SOURCE are hidden, not removed (card 4445bf3b); /broadcast/ keeps the cinematic view."""
from pathlib import Path

F = Path(__file__).resolve().parents[1] / "agents_office" / "frontend"


def test_controls_are_hidden_by_css_but_still_in_the_page():
    html, css = (F / "index.html").read_text(), (F / "style.css").read_text()
    for needle in ('data-mode="walk"', 'id="btnCine"', 'id="srcSel"'):
        assert needle in html
    hide = css[css.index("Controls hidden for now"):]
    for sel in ('[data-mode="walk"]', "#btnView", "#btnCine", "#srcSel"):
        assert sel in hide
    assert "body:not(.broadcast)" in hide


def test_keys_and_pad_cannot_reach_the_hidden_features():
    js = (F / "app.js").read_text()
    assert "const OFFER = { walk: BROADCAST, cinema: BROADCAST };" in js
    assert "if (mode === 'fly') { if (OFFER.walk) toggleWalk(); }" in js
    assert "function toggleCine() { if (!OFFER.cinema) return;" in js
    assert "if (m === 'walk' && !OFFER.walk) return;" in js
