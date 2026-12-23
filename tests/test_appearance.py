from fastapi.testclient import TestClient

from papermap import themes
from papermap.web.app import create_app
from .test_pipeline import make_pipeline
from .test_web import _token

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


def test_sidebar_links_have_visible_icon_geometry(config, registry):
    import re

    pipe, _ = make_pipeline(config, registry)
    with TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765") as client:
        for route in ("/", "/settings"):
            sidebar = client.get(route).text.split("<aside ", 1)[1].split("</aside>", 1)[0]
            assert re.search(r'<svg class="ic"[^>]*>', sidebar)
            assert not re.search(r'<svg class="ic"[^>]*>\s*</svg>', sidebar)
            if route == "/":
                marks = sidebar.split('href="/reading-marks"', 1)[1].split("</a>", 1)[0]
                assert '<path ' in marks


def test_white_mode_and_background_picture(config, registry):
    pipe, _ = make_pipeline(config, registry)
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    tok = _token(c)
    assert c.post("/api/appearance", json={"csrf": tok, "mode": "white"}).json()["mode"] == "white"
    page = c.get("/").text
    assert 'data-appearance="white"' in page and "data-bg" not in page
    assert ':root[data-appearance="white"][data-palette]' in themes.css()

    bad = c.post("/api/appearance/background", data={"csrf": tok}, files={"file": ("x.txt", b"hello")}).json()
    assert not bad["ok"]
    ok = c.post("/api/appearance/background", data={"csrf": tok}, files={"file": ("x.png", PNG)}).json()
    assert ok["ok"] and ok["bg"] == "background.png" and ok["bg_v"] == 1
    assert c.get("/theme/background").content == PNG
    assert "--bg-image:url('/theme/background?v=1');--bg-veil:80%" in c.get("/").text
    assert c.post("/api/appearance", json={"csrf": tok, "bg_veil": 500}).json()["bg_veil"] == 95

    gone = c.post("/api/appearance/background", data={"csrf": tok}).json()
    assert gone["bg"] == "" and c.get("/theme/background").status_code == 404
    assert c.post("/api/appearance/background", data={"csrf": "nope"}).status_code in (400, 403)


def test_glass_level_survives_other_appearance_changes(config, registry):
    pipe, _ = make_pipeline(config, registry)
    web = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    token = _token(web)
    assert 'data-glass="clear"' in web.get("/").text
    for level in ("mist", "balanced", "clear", "crystal"):
        assert web.post("/api/appearance", json={"csrf": token, "glass": level}).json()["glass"] == level
    assert web.post("/api/appearance", json={"csrf": token, "mode": "dark"}).json()["glass"] == "crystal"
    assert 'data-glass="crystal"' in web.get("/settings?section=appearance").text
    assert themes.normalize({"glass": "unknown"})["glass"] == "clear"


def test_desktop_gradient_presets_persist_and_share_titlebar_colors(config, registry):
    pipe, _ = make_pipeline(config, registry)
    web = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    csrf = _token(web)
    page = web.get("/settings?section=appearance").text
    assert page.count('data-gradient-pick') == len(themes.GRADIENTS) == 12
    assert len(themes.PALETTES) == 25
    for key in themes.GRADIENTS:
        assert f'data-palette-pick="{key}"' in page
        assert themes.normalize({"palette": key})["palette"] == key
        for dark in (True, False):
            assert all(color in themes.css() for color in themes.cap_colors(key, dark))
    assert web.post("/api/appearance", json={"csrf": csrf, "palette": "aurora"}).json()["palette"] == "aurora"
    home = web.get("/").text
    assert 'data-palette="aurora"' in home and 'data-resize-pane="papers"' in home
    group = home.split('data-nav-group="research"', 1)[1].split('</details>', 1)[0]
    assert all(f'href="{path}"' in group for path in ('/review','/tracking','/projects'))
