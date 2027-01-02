"""The ``cinematic`` flag (GFX > Cinematic tier): off by default, then no option is offered and its files 404; on, they are served."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents_office import local
from agents_office.serve import CINEMATIC_FILES, DJ_FILES, Features

F = Path(__file__).resolve().parents[1] / "agents_office" / "frontend"
PORT = 9571


def _client(tmp_path, **kw):
    cfg = local.LocalConfig(tmp_path, port=PORT, use_keyring=False, **kw)
    return TestClient(local.build_local_app(cfg), base_url=f"http://127.0.0.1:{PORT}")


def test_flag_defaults_off_and_is_public():
    assert Features().cinematic is False and Features().public()["cinematic"] is False
    assert Features(cinematic=True).public() == {"dj": True, "cinematic": True}


def test_hidden_set_follows_the_flag_independently_of_dj():
    assert frozenset(CINEMATIC_FILES) <= Features().hidden()
    assert not frozenset(CINEMATIC_FILES) & Features(cinematic=True).hidden()
    assert frozenset(DJ_FILES) <= Features(dj=False, cinematic=True).hidden()
    assert not frozenset(DJ_FILES) & Features(cinematic=False).hidden()


def test_every_cinematic_file_exists_in_the_bundle():
    assert len(CINEMATIC_FILES) == 12
    for rel in CINEMATIC_FILES:
        assert (F / rel).is_file(), rel


def test_cinematic_is_off_by_default_in_config(tmp_path):
    assert local.LocalConfig(tmp_path).cinematic is False
    assert local.config_from_env({}, data_dir=str(tmp_path)).cinematic is False
    assert local.config_from_env({"AGENTS_OFFICE_CINEMATIC": "1"}, data_dir=str(tmp_path)).cinematic is True


@pytest.mark.parametrize("rel", CINEMATIC_FILES)
def test_flag_off_the_files_404(tmp_path, rel):
    with _client(tmp_path) as c:
        assert c.get("/api/features").json()["cinematic"] is False
        assert c.get("/" + rel).status_code == 404
        assert c.get("/./" + rel).status_code == 404
        assert c.get("/dj.js").status_code in (200, 404)   # the dj flag is untouched by this one


@pytest.mark.parametrize("rel", CINEMATIC_FILES)
def test_flag_on_the_files_are_served(tmp_path, rel):
    with _client(tmp_path, cinematic=True) as c:
        assert c.get("/api/features").json()["cinematic"] is True
        r = c.get("/" + rel)
        assert r.status_code == 200 and len(r.content) > 0


def test_page_markup_never_names_the_option():
    """The GFX option is appended by app.js only when the flag is on; both HTML entries stay untouched."""
    js = (F / "app.js").read_text()
    assert "cinematic: !!(d && d.cinematic === true)" in js          # a server that says nothing keeps it off
    assert re.search(r"if \(fl\.cinematic\).*o\.value = 'cinematic'", js)
    assert 'value="cinematic"' not in (F / "index.html").read_text()
