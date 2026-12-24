"""The web page: sign-in, hooks, buttons, themes, and hostile text."""

from __future__ import annotations

import base64
import re

from conftest import make_engine
from test_service import DOWNLOAD_ID, download_folder, grab_message, import_message, lantern, queue_item
from upgradarr import __version__
from upgradarr.web import THEMES, create_app

PASSWORD = "correct-horse-battery"


def client_for(engine, cfg, auth=True):
    cfg.auth_enabled = auth
    cfg.password = PASSWORD if auth else ""
    return create_app(engine, cfg).test_client()


def basic(password=PASSWORD):
    return {"Authorization": "Basic " + base64.b64encode(f"upgradarr:{password}".encode()).decode()}


def test_pages_need_the_password_but_the_health_check_does_not():
    engine, _fake, _analyser, cfg = make_engine()
    web = client_for(engine, cfg)
    assert web.get("/").status_code == 401
    assert web.get("/", headers=basic("wrong")).status_code == 401
    assert web.get("/status", headers=basic("")).status_code == 401
    assert web.get("/", headers=basic()).status_code == 200
    assert web.get("/healthz").get_json()["ok"] is True
    assert web.get("/static/app.css").status_code == 200
    assert web.post("/hook/download", json={}).status_code == 401
    assert web.post("/hook/arr/radarr", json={"eventType": "Test"}).status_code == 401


def test_hooks_accept_the_token_header_or_the_webhook_password():
    engine, _fake, _analyser, cfg = make_engine()
    web = client_for(engine, cfg)
    assert web.post("/hook/arr/radarr", json={"eventType": "Test"}, headers=basic()).get_json()["ok"] is True
    answer = web.post("/hook/arr/RADARR", json={"eventType": "Test"}, headers={"X-Upgradarr-Token": PASSWORD})
    assert answer.status_code == 200
    assert web.post("/hook/arr/radarr", json={"eventType": "Test"}, headers={"X-Upgradarr-Token": "x"}).status_code == 401
    assert web.post("/hook/arr/lidarr", json={"eventType": "Test"}, headers=basic()).status_code == 404
    assert web.post("/hook/arr/radarr", data="not json", headers=basic()).status_code == 400
    assert web.post("/hook/download", json=[1, 2], headers=basic()).status_code == 400
    assert web.post("/hook/download", json={}, headers=basic()).get_json()["action"] == "continue"


def test_dashboard_and_detail_show_a_check(tmp_path):
    engine, fake, analyser, cfg = make_engine()
    lantern(fake, analyser)
    web = client_for(engine, cfg, auth=False)
    assert "Nothing checked yet" in web.get("/").get_data(as_text=True)
    web.post("/hook/arr/radarr", json=grab_message())
    engine.wait_idle()
    web.post("/hook/arr/radarr", json=import_message())
    engine.wait_idle()
    page = web.get("/").get_data(as_text=True)
    assert "The Lantern Keeper (1974)" in page and "Downgrade" in page and "Report only" in page
    assert "Waiting for you" not in page
    detail = web.get("/check/1").get_data(as_text=True)
    for words in ("Why", "Side by side", "heavily compressed", "x265 CRF 22", "TrueHD Atmos 7.1",
                  "recycle bin", "Remux-2160p", "cannot see the picture"):
        assert words in detail, words
    assert web.get("/check/999").status_code == 404
    assert "Downgrade" in web.get("/?verdict=downgrade").get_data(as_text=True)
    assert "The Lantern Keeper" not in web.get("/?verdict=suspicious").get_data(as_text=True)
    listed = web.get("/api/checks").get_json()
    assert listed[0]["verdict"] == "downgrade" and "detail" not in listed[0]


def test_theme_selector_has_sixteen_themes_and_each_has_colours():
    engine, _fake, _analyser, cfg = make_engine()
    web = client_for(engine, cfg, auth=False)
    page = web.get("/").get_data(as_text=True)
    options = re.findall(r'<option value="([a-z]+)">', page)
    assert len(THEMES) == 16 and options == [key for key, _ in THEMES]
    assert 'id="theme-select"' in page and "/static/theme.js?v=" in page
    css = web.get("/static/app.css").get_data(as_text=True)
    for key, _label in THEMES:
        assert f'[data-theme="{key}"]' in css, key
    assert "localStorage" in web.get("/static/theme.js").get_data(as_text=True)
    assert web.get("/static/logo.svg").status_code == 200
    assert 'class="zlogo"' in page and "Upgrad<span>arr</span>" in page
    assert [key for key, _ in THEMES][:3] == ["gold", "volt", "cyber"]
    assert "Brought to you" not in page and f"v{__version__}" in page


def test_hostile_release_names_are_shown_as_text_never_run(tmp_path):
    engine, fake, analyser, cfg = make_engine()
    lantern(fake, analyser)
    evil = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'
    fake.movies[7]["title"] = evil
    folder = download_folder(tmp_path)
    fake.queue.append({"id": 55, "movieId": 7, "downloadId": DOWNLOAD_ID, "title": evil, "outputPath": str(folder)})
    engine.handle_download_hook({"download_id": DOWNLOAD_ID, "path": str(folder), "name": evil})
    web = client_for(engine, cfg, auth=False)
    for url in ("/", "/check/1"):
        response = web.get(url)
        page = response.get_data(as_text=True)
        assert "<script>alert" not in page and "<img src=x" not in page
        assert "&lt;script&gt;alert(1)" in page
        policy = response.headers["Content-Security-Policy"]
        assert "script-src 'self'" in policy and "unsafe-inline" not in policy
        assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_buttons_need_the_form_token_and_the_same_site(tmp_path):
    engine, fake, analyser, cfg = make_engine("hold", dry_run=False)
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    engine.handle_download_hook({"download_id": DOWNLOAD_ID, "path": str(folder)})
    web = client_for(engine, cfg)
    page = web.get("/", headers=basic()).get_data(as_text=True)
    assert "Waiting for you" in page and "Reject and search again" in page and "Import anyway" in page
    held = web.get("/check/1", headers=basic()).get_data(as_text=True)
    assert "existing file has not been touched" in held and "The.Lantern.Keeper.1974" in held
    token = re.search(r'name="csrf" value="([0-9a-f]{64})"', page).group(1)
    fake.calls.clear()

    assert web.post("/check/1/reject", headers=basic()).status_code == 403
    assert web.post("/check/1/reject", data={"csrf": "0" * 64}, headers=basic()).status_code == 403
    assert web.post("/check/1/reject", data={"csrf": token}).status_code == 401
    elsewhere = {**basic(), "Origin": "http://evil.example"}
    assert web.post("/check/1/reject", data={"csrf": token}, headers=elsewhere).status_code == 403
    assert web.post("/check/1/reject", data={"csrf": token}, headers={**basic(), "Origin": "null"}).status_code == 403
    assert fake.calls == [] and engine.store.get_check(1)["state"] == "held"
    # A browser only sends the page's real address as Origin under this policy (found by a browser test).
    assert web.get("/", headers=basic()).headers["Referrer-Policy"] == "same-origin"

    fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    here = {**basic(), "Origin": "http://localhost"}
    done = web.post("/check/1/reject", data={"csrf": token}, headers=here)
    assert done.status_code == 302 and "/check/1" in done.headers["Location"]
    assert fake.writes == [("POST", "history/failed/900", {}, None)]
    assert engine.store.get_check(1)["state"] == "rejected"
    after = web.get("/check/1", headers=basic()).get_data(as_text=True)
    assert "still in your downloads folder" in after and "The.Lantern.Keeper.1974" in after, "says where the rejected download still is"
    assert "Waiting for you" not in web.get("/", headers=basic()).get_data(as_text=True)


def test_status_page_shows_settings_but_no_secrets():
    engine, fake, _analyser, cfg = make_engine("hold", dry_run=True)
    cfg.probe.ffprobe = "ffprobe-that-does-not-exist"
    web = client_for(engine, cfg)
    page = web.get("/status", headers=basic()).get_data(as_text=True)
    assert "Hold mode, dry run" in page and "radarr (radarr, http://radarr.test:1234)" in page
    assert "connected (radarr 7.0.3.10918)" in page
    assert "test-key" not in page and PASSWORD not in page
    assert "Check again" in page


def test_the_status_page_says_which_version_is_running(tmp_path):
    from upgradarr import __version__
    engine, _fake, _analyser, cfg = make_engine()
    page = create_app(engine, cfg).test_client().get("/status").get_data(as_text=True)
    assert f"Upgradarr version <b>{__version__}</b>" in page
    assert page.index("Upgradarr version") < page.index("Settings in use"), "at the top, not buried"


def test_a_count_panel_filters_the_waiting_list_too(tmp_path):
    engine, _fake, _analyser, cfg = make_engine()
    for verdict, title in (("sidegrade", "Quiet Harbour"), ("downgrade", "Paper Meadow")):
        engine.store.add_check({}, title=title, verdict=verdict, state="held", headline="x")
    web = create_app(engine, cfg).test_client()
    everything = web.get("/").get_data(as_text=True)
    assert "Quiet Harbour" in everything and "Paper Meadow" in everything and "Showing only" not in everything
    assert everything.index('class="tiles"') < everything.index("Waiting for you"), "panels at the top"
    only = web.get("/?verdict=sidegrade").get_data(as_text=True)
    assert "Quiet Harbour" in only and "Paper Meadow" not in only and "Showing only" in only and "Show all" in only
    none = web.get("/?verdict=suspicious").get_data(as_text=True)
    assert "Quiet Harbour" not in none and "Nothing of this kind is waiting for you." in none



def test_the_library_page_lists_filters_and_saves_as_a_spreadsheet():
    engine, _fake, _analyser, cfg = make_engine()
    web = client_for(engine, cfg, auth=False)
    start = web.get("/library").get_data(as_text=True)
    assert "Read my library" in start
    token = re.search(r'name="csrf" value="([^"]+)"', start).group(1)
    assert web.post("/library/scan", data={"csrf": token}).status_code == 302
    assert web.post("/library/scan").status_code == 403
    while engine.reading_library:
        pass
    row = {"key": "radarr:1", "app": "radarr", "kind": "radarr", "title": "Lantern <b>", "drive": "/a/Movies",
           "path": "/a/Movies/x/x.mkv", "stars": 2, "score": 5, "quality": "WEBDL-1080p", "resolution": "1920×800",
           "hdr": "SDR", "video": "x264", "audio": "AC3 5.1", "audio_languages": "eng", "subtitles": "eng",
           "size": 1, "size_text": "1 B", "bitrate": 1, "bitrate_text": "1 Mbit/s"}
    engine.store.save_library([row, {**row, "key": "radarr:2", "title": "Unknown", "stars": None}], [])
    page = web.get("/library").get_data(as_text=True)
    assert "Lantern &lt;b&gt;" in page and page.index("Lantern") < page.index("Unknown")
    assert "0 files match" in web.get("/library?kind=sonarr").get_data(as_text=True)
    assert "Lantern <b>" in web.get("/library.csv").get_data(as_text=True)
    assert web.get("/library/file?key=radarr:1").status_code == 200
    assert web.get("/library/file?key=nope").status_code == 404


def test_the_library_narrows_to_one_series_and_season():
    from upgradarr.library import choose, show_of
    base = {"kind": "sonarr", "drive": "/a", "stars": 3, "score": 0, "bitrate": 1, "size": 1, "quality": "",
            "resolution": "", "hdr": "", "video": "", "audio": "", "audio_languages": "", "path": ""}
    rows = [{**base, "title": t} for t in ("Lantern S01E01", "Lantern S02E01", "Harbour (2020) S01E01", "Lantern season 0")]
    assert show_of(rows[2]) == ("Harbour (2020)", 1) and show_of({**base, "kind": "radarr", "title": "X"}) == ("", None)
    assert [r["title"] for r in choose(rows, "", "", "", "name", "Lantern", "2")] == ["Lantern S02E01"]
    assert len(choose(rows, "", "", "", "title", "Lantern")) == 3


def test_library_headings_sort_both_ways_and_long_language_lists_are_cut():
    from upgradarr.library import choose, languages, next_sort
    base = {"kind": "radarr", "drive": "/a", "stars": 3, "score": 0, "bitrate": 1, "quality": "", "hdr": "",
            "video": "", "audio_languages": "", "path": ""}
    rows = [{**base, "title": "B", "size": 2, "resolution": "1920×1080", "audio": "TrueHD Atmos 7.1"},
            {**base, "title": "A", "size": 9, "resolution": "3840×2160", "audio": "EAC3 5.1"}]
    order = lambda sort: "".join(r["title"] for r in choose(rows, "", "", "", sort))
    assert [order("title"), order("-size"), order("size"), order("-picture"), order("-sound")] == ["AB", "AB", "BA", "AB", "BA"]
    assert next_sort("size", "worst") == "-size" and next_sort("size", "-size") == "size"
    assert next_sort("title", "worst") == "title" and next_sort("title", "title") == "-title"
    assert languages("fre/eng/eng/ger/ita/spa") == "eng, fre, ger, ita +1 more"
    from upgradarr.library import file_type
    assert file_type("Lantern.S01E01.2160p.ATVP.WEB-DL.DDP5.1-X") == "WEB-DL 2160p"
    assert file_type("Lantern.2020.1080p.BluRay.REMUX.AVC-X") == "Blu-ray Remux 1080p"
    assert file_type("Lantern") == ""


def test_library_filters_work_together_and_keep_their_choice_on_the_page():
    from upgradarr.library import narrow
    base = {"key": "radarr:1", "app": "radarr", "kind": "radarr", "drive": "/a", "path": "/a/x.mkv", "video": "x265",
            "audio_languages": "eng", "subtitles": "", "size": 1, "size_text": "1 B", "bitrate": 1, "bitrate_text": ""}
    a = {**base, "title": "Alpha", "stars": 5, "score": 60, "quality": "Remux-2160p", "resolution": "3840×1600",
         "hdr": "DV HDR10", "audio": "TrueHD Atmos 7.1"}
    b = {**base, "title": "Beta", "stars": 1, "score": 0, "quality": "WEBDL-720p", "resolution": "1280×720",
         "hdr": "SDR", "audio": "AAC 2"}
    names = lambda **picked: [r["title"] for r in narrow([a, b], picked)]
    assert names(type="remux", res="2160", hdr="dv", sound="lossless", score="high", stars="5") == ["Alpha"]
    assert names(type="webdl", res="720", hdr="sdr", sound="stereo", score="zero") == ["Beta"]
    assert names(type="nonsense") == ["Alpha", "Beta"]
    engine, _fake, _analyser, cfg = make_engine()
    engine.store.save_library([a, b], [])
    page = client_for(engine, cfg, auth=False).get("/library?type=remux&sound=atmos").get_data(as_text=True)
    assert "Alpha" in page and "Beta" not in page and '<option value="remux" selected>' in page


def test_a_folder_that_disagrees_with_the_title_is_flagged_for_films_only():
    from upgradarr.library import odd_match
    film = lambda title, path, kind="radarr": odd_match({"kind": kind, "title": title, "path": path})
    assert film("Lantern Donuts (2016)", "/m/The Harbour (2017)/h.mp4")
    assert film("Harbour (2025)", "/m/Harbour (2023)/h.mkv")
    assert film("Attack of the Lantern Donuts (2016)", "/m/The Lantern (2017)/h.mp4")
    assert not film("Harbour: The Long Way Home (2023)", "/m/Harbour (2023)/h.mkv")
    assert not film("The Harbour (2024)", "/m/Harbour (2023)/h.mkv")
    assert not film("Harbour (2025)", "/tv/Lantern (1999)/h.mkv", "sonarr")


def test_the_fix_match_page_searches_and_needs_the_box_ticked():
    engine, _fake, _analyser, cfg = make_engine()
    engine.clients["films"] = type("C", (), {"kind": "radarr", "lookup_movies": lambda self, term: [
        {"tmdbId": 2, "title": "Lantern", "year": 2022, "runtime": 117}]})()
    engine.store.save_library([{"key": "films:3", "app": "films", "kind": "radarr", "title": "Wrong", "drive": "/m",
                                "path": "/m/Lantern (2022)/l.mkv"}], [])
    web = client_for(engine, cfg, auth=False)
    page = web.get("/library/match?key=films:3").get_data(as_text=True)
    assert "Lantern (2022)" in page and "117 min" in page
    token = re.search(r'name="csrf" value="([^"]+)"', page)
    if token:                                   # the button only shows when changes are allowed
        done = web.post("/library/match", data={"csrf": token.group(1), "key": "films:3", "tmdb": "2"})
        assert "Tick" in done.headers["Location"]
    assert web.get("/library/match?key=nope").status_code == 404


def test_posters_are_passed_through_and_only_pictures_are_served():
    engine, _fake, _analyser, cfg = make_engine()
    engine.clients["films"] = type("C", (), {"poster": lambda self, n: b"\xff\xd8jpg" if n == 1 else b"<html>"})()
    web = client_for(engine, cfg, auth=False)
    got = web.get("/poster/films/1")
    assert got.status_code == 200 and got.mimetype == "image/jpeg" and "max-age" in got.headers["Cache-Control"]
    assert web.get("/poster/films/2").status_code == 404
    assert web.get("/poster/nope/1").status_code == 404


def test_the_ticked_buttons_do_nothing_until_confirmed():
    engine, _fake, _analyser, cfg = make_engine("hold", dry_run=False)
    seen = []
    engine.import_picked = lambda ids: (True, seen.append(("import", ids)) or "ok")
    engine.reject_picked = lambda ids, search=False, blocklist=False: (True, seen.append((search, blocklist)) or "ok")
    web = client_for(engine, cfg, auth=False)
    token = re.search(r'name="csrf" value="([^"]+)"', web.get("/settings").get_data(as_text=True)).group(1)
    send = lambda **more: web.post("/picked", data={"csrf": token, "pick": "1", **more})
    send(action="import")
    assert seen == []
    for action in ("import", "again", "stop", "ban"):
        send(action=action, sure="1")
    assert seen == [("import", [1]), (True, False), (False, False), (False, True)]


def test_a_name_and_logo_of_your_own_are_shown_only_when_set(monkeypatch):
    engine, _fake, _analyser, cfg = make_engine()
    monkeypatch.setenv("UPGRADARR_BRAND_NAME", "Lantern Co")
    monkeypatch.setenv("UPGRADARR_BRAND_LOGO", "data:image/svg+xml;base64,AAAA")
    page = client_for(engine, cfg, auth=False).get("/").get_data(as_text=True)
    assert "Brought to you by <b>Lantern Co</b>" in page and "data:image/svg+xml;base64,AAAA" in page
    monkeypatch.setenv("UPGRADARR_BRAND_LOGO", "https://example.invalid/x.png")
    assert "example.invalid" not in client_for(engine, cfg, auth=False).get("/").get_data(as_text=True)
