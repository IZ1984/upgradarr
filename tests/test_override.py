"""Downloads that Radarr or Sonarr finished but refuse to import, and the user's own buttons."""

from __future__ import annotations

import re

import pytest

from conftest import make_engine
from test_service import DOWNLOAD_ID, NAME, download_folder, lantern
from upgradarr.arr import ArrClient, ArrError
from upgradarr.config import ConfigError, InstanceConfig, load_config
from upgradarr.web import create_app

REASON = "Not an upgrade for existing movie file(s). Existing quality: Remux-2160p. New quality: Bluray-2160p."


def blocked_item(fake, folder, movie_id=7, **changes):
    item = {"id": 55, "movieId": movie_id, "downloadId": DOWNLOAD_ID, "title": NAME, "outputPath": str(folder),
            "status": "completed", "trackedDownloadState": "importBlocked", "trackedDownloadStatus": "warning",
            "statusMessages": [{"title": NAME, "messages": [REASON]}]}
    item.update(changes)
    fake.queue.append(item)
    return item


def scan(engine):
    engine.scan_queue().result()


def setup(tmp_path, new="lantern_uhd_crf11", **engine_options):
    engine, fake, analyser, cfg = make_engine(**engine_options)
    lantern(fake, analyser, new=new)
    folder = download_folder(tmp_path)
    blocked_item(fake, folder)
    return engine, fake, cfg, folder


def test_a_refused_download_is_listed_with_the_comparison_and_nothing_is_changed(tmp_path):
    engine, fake, _cfg, folder = setup(tmp_path)
    scan(engine)
    check = engine.store.get_check(1)
    assert check["state"] == "blocked" and check["stage"] == "in-queue" and check["verdict"] == "equal_smaller"
    assert check["download_path"] == str(folder) and check["media_id"] == 7
    assert check["detail"]["blocked_reasons"] == [REASON] and check["detail"]["recycle_bin"] is True
    labels = [row[0] for row in check["detail"]["rows"]]
    for wanted in ("Size", "Picture", "Video bitrate", "Frame rate", "Encoder", "HDR", "Main sound", "All sound tracks",
                   "Subtitle languages"):
        assert wanted in labels, wanted
    assert fake.writes == [], "looking at the queue must never change anything"
    scan(engine)
    scan(engine)
    assert len(engine.store.list_checks()) == 1, "the same download is not measured again on every look"


@pytest.mark.parametrize("changes", [
    {"status": "downloading", "trackedDownloadState": "downloading", "trackedDownloadStatus": "ok"},
    {"trackedDownloadState": "importing", "trackedDownloadStatus": "ok"},
    {"trackedDownloadState": "importPending", "trackedDownloadStatus": "ok"},     # about to import by itself
    {"downloadId": ""},
    {"outputPath": ""},
])
def test_downloads_that_are_not_stuck_are_left_alone(tmp_path, changes):
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    blocked_item(fake, download_folder(tmp_path), **changes)
    scan(engine)
    assert engine.store.list_checks() == [] and fake.writes == []


def test_buttons_are_off_by_default_and_say_how_to_switch_them_on(tmp_path):
    engine, fake, cfg, _folder = setup(tmp_path)
    scan(engine)
    assert cfg.can_write is False
    ok, message = engine.release(1)
    assert not ok and "manual_override: true" in message
    ok, message = engine.reject(1)
    assert not ok and "manual_override: true" in message
    assert fake.writes == [] and engine.store.get_check(1)["state"] == "blocked"
    cfg.auth_enabled = False
    page = create_app(engine, cfg).test_client().get("/").get_data(as_text=True)
    assert "Waiting for you" in page and "will not import this by itself" in page and "Not an upgrade" in page
    assert "The buttons are switched off" in page and "<button class=\"big" not in page


def test_import_anyway_asks_the_app_for_a_manual_import(tmp_path):
    engine, fake, cfg, folder = setup(tmp_path, manual_override=True)
    assert cfg.mode == "report" and cfg.acts is False and cfg.can_write is True
    scan(engine)
    assert fake.writes == [], "manual override alone sends nothing"
    fake.candidates = [{"path": str(folder / "download.mkv"), "folderName": folder.name, "movie": {"id": 7},
                        "quality": {"quality": {"id": 19, "name": "Bluray-2160p"}}, "languages": [{"id": 1}],
                        "releaseGroup": "GRP", "rejections": [{"reason": REASON}]}]
    ok, message = engine.release(1)
    assert ok and "asked to import" in message
    method, path, _params, body = fake.writes[0]
    assert (method, path) == ("POST", "command") and body["name"] == "ManualImport" and body["importMode"] == "auto"
    assert body["files"][0]["movieId"] == 7 and body["files"][0]["downloadId"] == DOWNLOAD_ID
    assert body["files"][0]["path"].endswith("download.mkv")
    assert len(fake.writes) == 1 and engine.store.get_check(1)["state"] == "released"
    scan(engine)
    assert len(engine.store.list_checks()) == 1, "a download you already decided on is not listed again"
    assert engine.release(1)[0] is False, "pressing twice does nothing"


def test_reject_asks_the_app_to_blocklist_and_search_again(tmp_path):
    engine, fake, _cfg, _folder = setup(tmp_path, new="lantern_uhd_crf22", manual_override=True)
    scan(engine)
    assert engine.store.get_check(1)["verdict"] == "downgrade"
    fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    ok, message = engine.reject(1)
    # Out of the queue and out of the download client at once, then a new search.
    assert ok and "searching for another" in message
    assert fake.writes == [("DELETE", "queue/bulk",
                            {"removeFromClient": "true", "blocklist": "true", "skipRedownload": "false"}, {"ids": [55]})]
    assert engine.store.get_check(1)["state"] == "rejected"


def test_reject_falls_back_to_the_history_when_the_download_left_the_queue(tmp_path):
    engine, fake, _cfg, _folder = setup(tmp_path, new="lantern_uhd_crf22", manual_override=True)
    scan(engine)
    fake.queue.clear()
    fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    ok, _message = engine.reject(1)
    assert ok and fake.writes == [("POST", "history/failed/900", {}, None)]


def test_a_failed_button_press_leaves_the_download_waiting(tmp_path):
    engine, fake, _cfg, _folder = setup(tmp_path, manual_override=True)
    scan(engine)
    ok, message = engine.release(1)          # the app offers no files to import
    assert not ok and "Activity" in message and engine.store.get_check(1)["state"] == "blocked"
    fake.fail_writes = True
    fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    ok, message = engine.reject(1)
    assert not ok and "500" in message and engine.store.get_check(1)["state"] == "blocked"


def test_the_listing_clears_when_the_app_stops_refusing(tmp_path):
    engine, fake, _cfg, _folder = setup(tmp_path)
    scan(engine)
    fake.queue.clear()
    scan(engine)
    check = engine.store.get_check(1)
    assert check["state"] == "done" and "no longer waiting" in check["action"]
    fake.down = True
    scan(engine)                             # an app that cannot be reached changes nothing and does not crash
    assert engine.store.get_check(1)["state"] == "done"


def test_the_page_shows_reasons_buttons_and_what_happens_to_the_old_file(tmp_path):
    engine, fake, cfg, _folder = setup(tmp_path, manual_override=True)
    scan(engine)
    cfg.auth_enabled = False
    web = create_app(engine, cfg).test_client()
    home = web.get("/").get_data(as_text=True)
    assert "Your Import anyway and Reject buttons are on" in home and "See both files side by side" in home
    assert "Check the Radarr and Sonarr queues now" in home
    # The verdict is "equal but smaller", so Import is the big button.
    assert re.search(r'<button class="big primary" type="submit">Import it \(replaces your file\)</button>', home)
    assert '<button class="big" type="submit">Reject and search again</button>' in home
    detail = web.get("/check/1").get_data(as_text=True)
    for words in ("Radarr will not import this by itself", "Not an upgrade", "Waiting download", "File you have",
                  "Video bitrate", "All sound tracks", "TrueHD Atmos 7.1", "moved to the app's recycle bin"):
        assert words in detail, words

    fake.recycle_bin = ""
    engine.store.update_check(1, state="done")
    scan(engine)
    assert "deleted for good" in web.get("/check/2").get_data(as_text=True)

    token = re.search(r'name="csrf" value="([0-9a-f]{64})"', home).group(1)
    assert web.post("/scan").status_code == 403, "the queue button needs the form token too"
    done = web.post("/scan", data={"csrf": token})
    assert done.status_code == 302 and "Checking" in done.headers["Location"].replace("+", " ")
    engine.wait_idle()


def test_a_downgrade_makes_reject_the_big_button(tmp_path):
    engine, _fake, cfg, _folder = setup(tmp_path, new="lantern_uhd_crf22", manual_override=True)
    scan(engine)
    cfg.auth_enabled = False
    home = create_app(engine, cfg).test_client().get("/").get_data(as_text=True)
    assert '<button class="big primary" type="submit">Reject and search again</button>' in home
    assert '<button class="big" type="submit">Import anyway (replaces your file)</button>' in home


def test_sonarr_episode_refused(tmp_path):
    engine, fake, analyser, _cfg = make_engine(kind="sonarr")
    fake.series[3] = {"id": 3, "title": "Tidewater Lane", "year": 2019, "runtime": 45, "originalLanguage": {"name": "English"}}
    fake.episodes[31] = {"id": 31, "seriesId": 3, "seasonNumber": 1, "episodeNumber": 2, "title": "Two", "episodeFileId": 310}
    fake.episode_files[310] = {"id": 310, "path": "/tv/Tidewater Lane/S01E02 old.mkv", "size": 1,
                               "quality": {"quality": {"name": "WEBDL-2160p"}}}
    analyser.files["S01E02 old.mkv"] = "series_webdl_2160"
    analyser.files["S01E02.mkv"] = "series_small_reencode_2160"
    folder = tmp_path / "Tidewater.Lane.S01E02"
    folder.mkdir()
    (folder / "Tidewater.Lane.S01E02.mkv").write_bytes(b"\0" * 5000)
    fake.queue.append({"id": 9, "seriesId": 3, "episodeId": 31, "downloadId": "nzo_ep", "title": "Tidewater.Lane.S01E02",
                       "outputPath": str(folder), "status": "completed", "trackedDownloadState": "importBlocked",
                       "trackedDownloadStatus": "warning", "episode": {"seasonNumber": 1, "episodeNumber": 2},
                       "statusMessages": [{"title": "x", "messages": ["Not a Custom Format upgrade"]}]})
    scan(engine)
    check = engine.store.get_check(1)
    assert check["state"] == "blocked" and check["detail"]["app"] == "Sonarr"
    assert check["detail"]["blocked_reasons"] == ["Not a Custom Format upgrade"] and check["old_path"].endswith("S01E02 old.mkv")


# ---- reading the API key from the app -------------------------------------------------------

def test_api_key_auto_is_read_from_the_app_once_and_never_stored(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("instances:\n  - name: radarr\n    url: http://radarr.test:1234\n    api_key: auto\n", encoding="utf-8")
    cfg = load_config(str(path), env={})
    assert cfg.instances[0].api_key == "" and "test-key" not in repr(cfg)
    _engine, fake, _analyser, _cfg = make_engine()
    client = ArrClient(cfg.instances[0], opener=fake.opener)
    assert client.status()["version"] and client.queue() == []
    assert fake.key_lookups == 1, "the key is looked up once, then remembered"
    assert "test-key" not in path.read_text(encoding="utf-8")

    fake.down = True
    fresh = ArrClient(InstanceConfig(name="radarr", type="radarr", url="http://radarr.test:1234"), opener=fake.opener)
    with pytest.raises(ArrError) as caught:
        fresh.status()
    assert "could not connect" in str(caught.value) and "same network" in str(caught.value)

    class NoKey:                                  # the app answers, but asks for a sign-in first
        def read(self): return b"<html>login</html>"
        def __enter__(self): return self
        def __exit__(self, *_): return False
    locked = ArrClient(InstanceConfig(name="radarr", type="radarr", url="http://radarr.test:1234"),
                       opener=lambda request, timeout=0: NoKey())
    with pytest.raises(ArrError) as caught:
        locked.status()
    assert "could not be read automatically" in str(caught.value) and "config.yml" in str(caught.value)
    with pytest.raises(ConfigError):
        load_config(str(tmp_path / "x.yml"), env={"UPGRADARR_INSTANCE_RADARR_URL": "http://radarr:7878"})


def test_new_settings_load_and_are_safe_by_default(tmp_path):
    cfg = load_config(None, env={})
    assert cfg.manual_override is False and cfg.can_write is False and cfg.queue_check_minutes == 5
    cfg = load_config(None, env={"UPGRADARR_MANUAL_OVERRIDE": "true", "UPGRADARR_QUEUE_CHECK_MINUTES": "0"})
    assert cfg.manual_override is True and cfg.can_write is True and cfg.acts is False and cfg.queue_check_minutes == 0
    with pytest.raises(ConfigError):
        load_config(None, env={"UPGRADARR_QUEUE_CHECK_MINUTES": "-3"})


# ---- no password on the home network (auth_skip_local) -------------------------------------

def locked_engine(**options):
    engine, _fake, _analyser, cfg = make_engine(**options)
    cfg.auth_enabled, cfg.password = True, "a-test-password"
    return engine, cfg


@pytest.mark.parametrize("addr, host, extra, expected", [
    ("192.168.1.20", "192.168.1.5:7373", {}, 200),
    ("10.0.3.8", "nas:7373", {}, 200),
    ("127.0.0.1", "localhost:7373", {}, 200),
    ("172.17.0.1", "nas.local:7373", {}, 200),
    ("8.8.4.4", "192.168.1.5:7373", {}, 401),                                   # a caller from the internet
    ("192.168.1.20", "films.example.com", {}, 401),                                 # opened through an internet name
    ("192.168.1.20", "192.168.1.5:7373", {"X-Forwarded-For": "8.8.4.4"}, 401),  # behind a reverse proxy
    ("192.168.1.20", "8.8.4.4:7373", {}, 401),
    ("not-an-address", "192.168.1.5:7373", {}, 401),
])
def test_no_password_on_the_home_network_only(addr, host, extra, expected):
    engine, cfg = locked_engine(auth_skip_local=True)
    web = create_app(engine, cfg).test_client()
    got = web.get("/", headers={"Host": host, **extra}, environ_base={"REMOTE_ADDR": addr})
    assert got.status_code == expected


def test_the_password_is_asked_everywhere_by_default():
    engine, cfg = locked_engine()
    assert cfg.auth_skip_local is False
    web = create_app(engine, cfg).test_client()
    assert web.get("/", headers={"Host": "192.168.1.5:7373"}, environ_base={"REMOTE_ADDR": "192.168.1.20"}).status_code == 401
    hook = web.post("/hook/arr/radarr", json={"eventType": "Test"}, environ_base={"REMOTE_ADDR": "192.168.1.20"})
    assert hook.status_code == 401


def test_the_webhook_needs_no_password_on_the_home_network():
    engine, cfg = locked_engine(auth_skip_local=True)
    web = create_app(engine, cfg).test_client()
    ok = web.post("/hook/arr/radarr", json={"eventType": "Test"}, headers={"Host": "192.168.1.5:7373"},
                  environ_base={"REMOTE_ADDR": "10.0.3.8"})
    assert ok.status_code == 200
    # The page buttons still need the form token, password or not.
    assert web.post("/scan", headers={"Host": "192.168.1.5:7373"}, environ_base={"REMOTE_ADDR": "192.168.1.20"}).status_code == 403


# ---- free space: an import that cannot fit is never sent ------------------------------------

GB = 1024 ** 3
NO_SPACE = "Not enough free space"


def space_setup(tmp_path, films_free, bin_free=500 * GB, recycle="/recycle/bin", reason=NO_SPACE, new="lantern_uhd_crf11"):
    """The existing film is on /media (about 77 GB); the waiting download is about 43 GB."""
    engine, fake, analyser, cfg = make_engine(manual_override=True)
    lantern(fake, analyser, new=new)
    folder = download_folder(tmp_path)
    blocked_item(fake, folder, statusMessages=[{"title": NAME, "messages": [reason]}])
    fake.recycle_bin = recycle
    fake.disks = [{"path": "/", "freeSpace": 9 * GB, "totalSpace": 100 * GB},
                  {"path": "/media", "freeSpace": films_free, "totalSpace": 8000 * GB},
                  {"path": "/recycle", "freeSpace": bin_free, "totalSpace": 2000 * GB}]
    fake.candidates = [{"path": str(folder / "download.mkv"), "movie": {"id": 7}, "quality": {"quality": {"id": 19}},
                        "languages": [{"id": 1}]}]
    scan(engine)
    cfg.auth_enabled = False
    return engine, fake, cfg


def test_a_smaller_replacement_fits_even_when_the_app_says_no_space(tmp_path):
    engine, fake, cfg = space_setup(tmp_path, films_free=5 * GB)       # 5 free + 77 moving out > 43 needed
    space = engine.store.get_check(1)["detail"]["space"]
    assert space["fits"] is True and "It fits" in space["text"]
    page = create_app(engine, cfg).test_client().get("/check/1").get_data(as_text=True)
    assert "It fits" in page and "Import it (replaces your file)" in page and "no room" not in page
    ok, _message = engine.release(1)
    assert ok and len(fake.writes) == 1


def test_no_room_switches_import_off_and_sends_nothing(tmp_path):
    # The recycle bin is on the same drive as the films, so the existing file frees no room.
    engine, fake, cfg = space_setup(tmp_path, films_free=5 * GB, recycle="/media/.recycle")
    space = engine.store.get_check(1)["detail"]["space"]
    assert space["fits"] is False and "Not enough room" in space["text"]
    web = create_app(engine, cfg).test_client()
    for url in ("/", "/check/1"):
        page = web.get(url).get_data(as_text=True)
        assert "no room" in page and "Import anyway is switched off" in page, url
        assert "Import anyway (replaces" not in page and "Reject and search again" in page, url
    ok, message = engine.release(1)
    assert not ok and "Not enough room" in message and "Nothing was sent" in message
    assert fake.writes == [] and engine.store.get_check(1)["state"] == "blocked"

    fake.disks[1]["freeSpace"] = 200 * GB                              # room was made: the button works again
    ok, _message = engine.release(1)
    assert ok and len(fake.writes) == 1


def test_a_full_recycle_bin_drive_also_stops_the_import(tmp_path):
    engine, fake, _cfg = space_setup(tmp_path, films_free=300 * GB, bin_free=10 * GB)
    space = engine.store.get_check(1)["detail"]["space"]
    assert space["fits"] is False and "recycle bin" in space["text"]
    assert engine.release(1)[0] is False and fake.writes == []


def test_when_room_cannot_be_worked_out_the_apps_word_is_taken(tmp_path):
    engine, fake, cfg = space_setup(tmp_path, films_free=5 * GB)
    fake.disks.clear()                                                 # the app no longer reports its drives
    engine.store.update_check(1, state="done")
    scan(engine)
    assert engine.store.get_check(2)["detail"]["space"]["fits"] is None
    page = create_app(engine, cfg).test_client().get("/check/2").get_data(as_text=True)
    assert "no room" in page and "Import anyway (replaces" not in page
    ok, message = engine.release(2)
    assert not ok and "could not confirm" in message and fake.writes == []


def test_without_a_space_complaint_an_unknown_drive_does_not_block(tmp_path):
    engine, fake, _cfg = space_setup(tmp_path, films_free=5 * GB, reason=REASON)
    fake.disks.clear()
    engine.store.update_check(1, state="done")
    scan(engine)
    ok, _message = engine.release(2)
    assert ok and len(fake.writes) == 1


# ---- reject without searching again ---------------------------------------------------------

def test_reject_without_search_removes_the_download_and_stops_there(tmp_path):
    engine, fake, cfg, _folder = setup(tmp_path, new="lantern_uhd_crf22", manual_override=True)
    scan(engine)
    cfg.auth_enabled = False
    web = create_app(engine, cfg).test_client()
    for url in ("/", "/check/1"):
        page = web.get(url).get_data(as_text=True)
        assert "Reject, don't search again" in page and "Reject and search again" in page, url
    token = re.search(r'name="csrf" value="([0-9a-f]{64})"', page).group(1)
    assert web.post("/check/1/reject", data={"search": "0"}).status_code == 403          # needs the form token
    done = web.post("/check/1/reject", data={"csrf": token, "search": "0"})
    assert done.status_code == 302
    assert fake.writes == [("DELETE", "queue/bulk",
                            {"removeFromClient": "true", "blocklist": "true", "skipRedownload": "true"}, {"ids": [55]})]
    check = engine.store.get_check(1)
    assert check["state"] == "rejected" and "no new search" in check["action"]
    assert "without searching for another" in web.get("/check/1").get_data(as_text=True)
    assert engine.reject(1, search=False)[0] is False, "pressing twice does nothing"


def test_reject_without_search_needs_the_buttons_on_and_the_download_in_the_queue(tmp_path):
    engine, fake, _cfg, _folder = setup(tmp_path)
    scan(engine)
    ok, message = engine.reject(1, search=False)
    assert not ok and "manual_override" in message and fake.writes == []

    engine, fake, _cfg, _folder = setup(tmp_path / "second", manual_override=True)
    scan(engine)
    fake.queue.clear()
    ok, message = engine.reject(1, search=False)
    assert not ok and "no longer in the app" in message and fake.writes == []
    assert engine.store.get_check(1)["state"] == "blocked"


# ---- Import anyway must hand over the download's own file, never a library file -------------

def import_setup(tmp_path, **options):
    engine, fake, cfg, folder = setup(tmp_path, manual_override=True, **options)
    scan(engine)
    fake.candidates = [{"path": str(folder / "download.mkv"), "movie": {"id": 7}, "size": 50_000,
                        "quality": {"quality": {"id": 19}}, "languages": [{"id": 1}]}]
    return engine, fake, cfg, folder


def test_import_asks_for_the_downloads_files_by_download_id_not_by_title(tmp_path):
    engine, fake, _cfg, folder = import_setup(tmp_path)
    ok, _message = engine.release(1)
    assert ok
    asked = fake.manualimport_params
    assert "movieId" not in asked and "seriesId" not in asked, "a title id makes the app list library files"
    assert asked["downloadId"] == DOWNLOAD_ID and asked["folder"] == str(folder)
    sent = fake.writes[0][3]["files"]
    assert len(sent) == 1 and sent[0]["path"] == str(folder / "download.mkv")


def test_a_file_outside_the_download_folder_is_never_imported(tmp_path):
    engine, fake, _cfg, _folder = import_setup(tmp_path)
    fake.candidates = [{"path": "/media/films/The Lantern Keeper (1974)/old.mkv", "movie": {"id": 7}, "size": 9}]
    ok, message = engine.release(1)
    assert not ok and "not inside the download folder" in message
    assert fake.writes == [] and engine.store.get_check(1)["state"] == "blocked"


def test_for_a_film_only_the_biggest_file_is_imported(tmp_path):
    engine, fake, _cfg, folder = import_setup(tmp_path)
    fake.candidates.append({"path": str(folder / "sample.mkv"), "movie": {"id": 7}, "size": 900})
    ok, _message = engine.release(1)
    sent = fake.writes[0][3]["files"]
    assert ok and [f["path"] for f in sent] == [str(folder / "download.mkv")]


def test_a_download_the_app_is_already_importing_is_not_sent_again(tmp_path):
    engine, fake, _cfg, folder = import_setup(tmp_path)
    fake.commands = [{"name": "ManualImport", "status": "started",
                      "body": {"files": [{"path": str(folder / "download.mkv"), "downloadId": DOWNLOAD_ID.upper()}]}},
                     {"name": "RefreshMovie", "status": "started", "body": {}}]
    ok, message = engine.release(1)
    assert not ok and "already importing" in message and fake.writes == []
    scan(engine)                                   # and the next look takes it off the waiting list
    check = engine.store.get_check(1)
    assert check["state"] == "released" and "importing this now" in check["action"]

    fake.commands[0]["status"] = "completed"       # a finished import no longer blocks anything
    engine.store.update_check(1, state="blocked")
    assert engine.release(1)[0] is True


def test_a_download_being_imported_is_not_listed_as_waiting(tmp_path):
    engine, fake, analyser, _cfg = make_engine(manual_override=True)
    lantern(fake, analyser)
    blocked_item(fake, download_folder(tmp_path))
    fake.commands = [{"name": "ManualImport", "status": "queued", "body": {"files": [{"downloadId": DOWNLOAD_ID}]}}]
    scan(engine)
    assert engine.store.list_checks() == []
