"""The hooks, the three modes, and what Upgradarr may and may not send to Radarr and Sonarr."""

from __future__ import annotations

import pytest

from conftest import load_raw, make_engine
from scenarios import RELEASE_NAMES
from upgradarr.arr import ArrClient, ArrError, WritesNotAllowed
from upgradarr.config import InstanceConfig
from upgradarr.probe import ProbeError

DOWNLOAD_ID = "SABnzbd_nzo_k3x9abcd"
OLD_PATH = "/media/films/The Lantern Keeper (1974)/The Lantern Keeper (1974) Remux-2160p.mkv"
NEW_PATH = "/media/films/The Lantern Keeper (1974)/The Lantern Keeper (1974) Bluray-2160p.mkv"
RECYCLED = "/media/.recycle/films/The Lantern Keeper (1974)/The Lantern Keeper (1974) Remux-2160p.mkv"
NAME = RELEASE_NAMES["lantern_uhd_crf22"]


def lantern(fake, analyser, new="lantern_uhd_crf22", old="lantern_uhd_remux"):
    """A Radarr that has the disc copy of a made-up film, and a new download of it."""
    fake.movies[7] = {
        "id": 7, "title": "The Lantern Keeper", "year": 1974, "runtime": 123,
        "originalLanguage": {"id": 1, "name": "English"},
        "movieFile": {"id": 70, "path": OLD_PATH, "size": load_raw(old)["size"],
                      "quality": {"quality": {"id": 31, "name": "Remux-2160p"}}},
    }
    analyser.files["Remux-2160p.mkv"] = old
    analyser.files["Bluray-2160p.mkv"] = new
    analyser.files["download.mkv"] = new


def grab_message():
    return {"eventType": "Grab", "movie": {"id": 7, "title": "The Lantern Keeper", "year": 1974},
            "release": {"releaseTitle": NAME}, "downloadId": DOWNLOAD_ID}


def import_message(recycled=True, deleted=True):
    message = {"eventType": "Download", "movie": {"id": 7, "title": "The Lantern Keeper", "year": 1974},
               "movieFile": {"id": 71, "path": NEW_PATH}, "isUpgrade": deleted, "downloadId": DOWNLOAD_ID,
               "release": {"releaseTitle": NAME}}
    if deleted:
        message["deletedFiles"] = [{"path": OLD_PATH, "quality": "Remux-2160p",
                                    "recycleBinPath": RECYCLED if recycled else None}]
    return message


def download_folder(tmp_path, files=None):
    folder = tmp_path / "complete" / "The.Lantern.Keeper.1974"
    folder.mkdir(parents=True)
    for name, size in (files or {"download.mkv": 50_000, "sample.mkv": 900, "info.nfo": 100}).items():
        (folder / name).write_bytes(b"\0" * size)
    return folder


def queue_item(fake, folder, movie_id=7):
    fake.queue.append({"id": 55, "movieId": movie_id, "downloadId": DOWNLOAD_ID, "title": NAME,
                       "outputPath": str(folder)})


def hook(engine, folder):
    return engine.handle_download_hook({"client": "sabnzbd", "download_id": DOWNLOAD_ID, "path": str(folder), "name": NAME})


# ---- Hook A: webhook, report only ----------------------------------------------------------

def test_webhook_grab_then_import_reports_a_downgrade():
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    assert engine.handle_arr_webhook("radarr", grab_message()) == {"ok": True, "queued": "grab"}
    engine.wait_idle()
    assert analyser.seen == [OLD_PATH], "the existing file is measured at grab time, while it is still there"
    del analyser.files["Remux-2160p.mkv"]          # the old file is gone after the upgrade
    engine.handle_arr_webhook("radarr", import_message(recycled=False))
    engine.wait_idle()
    check = engine.store.list_checks()[0]
    assert check["verdict"] == "downgrade" and check["stage"] == "after-import" and check["state"] == "done"
    assert check["title"] == "The Lantern Keeper (1974)" and check["old_path"] == OLD_PATH
    assert "deleted permanently" in check["detail"]["replaced"]["note"]
    assert check["detail"]["app_quality"] == "Remux-2160p"
    assert fake.writes == [], "report mode must never send a changing request"
    assert engine.sent and engine.sent[0]["verdict"] == "downgrade"


def test_webhook_import_falls_back_to_the_recycle_bin():
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    del analyser.files["Remux-2160p.mkv"]
    analyser.files[RECYCLED] = "lantern_uhd_remux"
    engine.handle_arr_webhook("radarr", import_message())
    engine.wait_idle()
    check = engine.store.list_checks()[0]
    assert check["verdict"] == "downgrade" and check["old_path"] == RECYCLED
    assert RECYCLED in check["detail"]["replaced"]["note"]


def test_webhook_import_without_grab_or_recycle_bin_says_it_could_not_compare():
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    del analyser.files["Remux-2160p.mkv"]
    engine.handle_arr_webhook("radarr", import_message(recycled=False))
    engine.wait_idle()
    check = engine.store.list_checks()[0]
    assert check["verdict"] == "could_not_check" and "On Grab" in check["headline"]
    assert not engine.sent, "nothing alarming to notify about"


def test_webhook_first_download_of_a_film_is_a_new_file():
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    engine.handle_arr_webhook("radarr", import_message(deleted=False))
    engine.wait_idle()
    assert engine.store.list_checks()[0]["verdict"] == "new_file"


def test_webhook_test_and_unknown_events_and_unknown_app():
    engine, fake, _analyser, _cfg = make_engine()
    assert engine.handle_arr_webhook("radarr", {"eventType": "Test"})["ok"] is True
    assert engine.handle_arr_webhook("radarr", {"eventType": "Rename"}) == {"ok": True, "ignored": "rename"}
    with pytest.raises(KeyError):
        engine.handle_arr_webhook("nope", {"eventType": "Test"})
    assert fake.calls == []


def test_webhook_still_reports_when_the_app_cannot_be_asked():
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    fake.down = True
    engine.handle_arr_webhook("radarr", import_message())
    engine.wait_idle()
    check = engine.store.list_checks()[0]
    assert check["title"] == "The Lantern Keeper (1974)", "the title falls back to the webhook message"
    assert check["verdict"] in ("could_not_check", "downgrade")


def test_a_crash_inside_a_check_is_recorded_not_raised():
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)

    def explode(_path):
        raise RuntimeError("boom")
    engine._analyse = explode
    engine.handle_arr_webhook("radarr", import_message())
    engine.wait_idle()
    assert engine.store.list_checks()[0]["verdict"] == "could_not_check"


# ---- Hook B: before import -----------------------------------------------------------------

def test_report_mode_checks_before_import_and_changes_nothing(tmp_path):
    engine, fake, analyser, _cfg = make_engine("report")
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["action"] == "continue" and answer["verdict"] == "downgrade" and answer["upgradarr_action"] == "none"
    check = engine.store.get_check(answer["check_id"])
    assert check["stage"] == "before-import" and check["state"] == "done" and check["queue_id"] == 55
    assert check["new_path"].endswith("download.mkv"), "the sample and the .nfo are ignored"
    assert fake.writes == []
    assert {c[0] for c in fake.calls} == {"GET"}


def test_hold_mode_with_dry_run_only_records_what_it_would_do(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=True)
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["upgradarr_action"] == "dry-run:hold"
    check = engine.store.get_check(answer["check_id"])
    assert check["state"] == "done" and "dry run" in check["action"]
    assert fake.writes == []


def test_hold_mode_tells_the_app_to_ignore_the_download_and_deletes_nothing(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False)
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["action"] == "continue" and answer["upgradarr_action"] == "held"
    assert fake.writes == [("DELETE", "queue/55", {"removeFromClient": "false", "blocklist": "false"}, None)]
    assert engine.store.get_check(answer["check_id"])["state"] == "held"
    assert sorted(p.name for p in folder.iterdir()) == ["download.mkv", "info.nfo", "sample.mkv"]


def test_hold_mode_lets_a_good_download_through(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False)
    lantern(fake, analyser, new="lantern_uhd_crf11")
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["verdict"] == "equal_smaller" and answer["upgradarr_action"] == "none"
    assert fake.writes == []


def test_hold_on_flags_can_hold_an_otherwise_fine_download(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False, hold_on_flags=["loses_commentary"])
    lantern(fake, analyser, new="lantern_uhd_crf11_stripped")
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["verdict"] == "equal_smaller" and answer["upgradarr_action"] == "held"


def test_reject_mode_blocklists_a_suspicious_download_but_only_holds_a_downgrade(tmp_path):
    engine, fake, analyser, _cfg = make_engine("reject", dry_run=False)
    lantern(fake, analyser, new="fake_remux_is_encode")
    folder = download_folder(tmp_path)
    fake.queue.append({"id": 55, "movieId": 7, "downloadId": DOWNLOAD_ID,
                       "title": RELEASE_NAMES["fake_remux_is_encode"], "outputPath": str(folder)})
    answer = hook(engine, folder)
    assert answer["verdict"] == "suspicious" and answer["upgradarr_action"] == "rejected"
    assert fake.writes == [("DELETE", "queue/55", {"removeFromClient": "false", "blocklist": "true",
                                                   "skipRedownload": "false"}, None)]
    assert (folder / "download.mkv").exists(), "the downloaded file is left alone"

    engine, fake, analyser, _cfg = make_engine("reject", dry_run=False)
    lantern(fake, analyser)
    queue_item(fake, folder)
    assert hook(engine, folder)["upgradarr_action"] == "held"


def test_reject_needs_high_confidence(tmp_path):
    engine, fake, analyser, _cfg = make_engine("reject", dry_run=False, reject_on=["downgrade"])
    lantern(fake, analyser, new="stale_statistics", old="harbour_2160_remux")
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    check = engine.store.get_check(answer["check_id"])
    assert check["verdict"] == "downgrade" and check["confidence"] == "medium"
    assert answer["upgradarr_action"] == "held", "an estimated bitrate is never enough to reject without asking"


@pytest.mark.parametrize("mode", ["hold", "reject"])
def test_problems_always_let_the_import_go_ahead(tmp_path, mode):
    folder = download_folder(tmp_path)

    # The app cannot be reached.
    engine, fake, analyser, _cfg = make_engine(mode, dry_run=False)
    lantern(fake, analyser)
    fake.down = True
    answer = hook(engine, folder)
    assert answer["action"] == "continue" and "Not checked" in answer["message"] and fake.writes == []

    # The download is not in the queue.
    engine, fake, analyser, _cfg = make_engine(mode, dry_run=False)
    assert hook(engine, folder)["action"] == "continue" and fake.writes == []

    # The new file cannot be measured (timeout).
    engine, fake, analyser, _cfg = make_engine(mode, dry_run=False)
    lantern(fake, analyser)
    queue_item(fake, folder)
    analyser.errors["download.mkv"] = ProbeError("ffprobe did not answer within 120 seconds.")
    answer = hook(engine, folder)
    assert answer["verdict"] == "could_not_check" and answer["upgradarr_action"] == "none" and fake.writes == []

    # The existing file cannot be measured.
    engine, fake, analyser, _cfg = make_engine(mode, dry_run=False)
    lantern(fake, analyser)
    queue_item(fake, folder)
    del analyser.files["Remux-2160p.mkv"]
    answer = hook(engine, folder)
    assert answer["verdict"] == "could_not_check" and answer["upgradarr_action"] == "none" and fake.writes == []

    # The download folder is not where it should be (a path mapping mistake).
    engine, fake, analyser, _cfg = make_engine(mode, dry_run=False)
    lantern(fake, analyser)
    queue_item(fake, folder)
    answer = engine.handle_download_hook({"download_id": DOWNLOAD_ID, "path": str(tmp_path / "missing")})
    assert answer["verdict"] == "could_not_check" and "download_path_maps" in answer["headline"] and fake.writes == []

    # The app refuses the hold request.
    engine, fake, analyser, _cfg = make_engine(mode, dry_run=False)
    lantern(fake, analyser)
    queue_item(fake, folder)
    fake.fail_writes = True
    answer = hook(engine, folder)
    assert answer["action"] == "continue" and answer["upgradarr_action"] == "failed"
    assert engine.store.get_check(answer["check_id"])["state"] == "done"

    # The hook is called with nothing useful.
    assert engine.handle_download_hook({})["action"] == "continue"


def test_a_slow_check_times_out_and_the_import_goes_ahead(tmp_path):
    import threading
    engine, fake, analyser, cfg = make_engine("hold", dry_run=False)
    cfg.hook_timeout = 0.2
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    gate = threading.Event()
    slow = engine._analyse

    def wait_then_measure(path):
        gate.wait(5)
        return slow(path)
    engine._analyse = wait_then_measure
    answer = hook(engine, folder)
    assert answer["action"] == "continue" and "too long" in answer["message"]
    gate.set()
    engine.wait_idle()


def test_a_download_with_no_video_file_is_suspicious(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False)
    lantern(fake, analyser)
    folder = download_folder(tmp_path, {"readme.txt": 10, "setup.exe": 5000})
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["verdict"] == "suspicious" and answer["upgradarr_action"] == "held"


def test_download_path_maps_are_applied(tmp_path):
    engine, fake, analyser, cfg = make_engine()
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    cfg.download_path_maps = [("/downloads", str(tmp_path).replace("\\", "/"))]
    queue_item(fake, folder)
    answer = engine.handle_download_hook({"download_id": DOWNLOAD_ID,
                                          "path": "/downloads/complete/The.Lantern.Keeper.1974"})
    assert answer["verdict"] == "downgrade"


def test_import_message_after_a_pre_import_check_is_not_checked_twice(tmp_path):
    engine, fake, analyser, _cfg = make_engine()
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    engine.handle_arr_webhook("radarr", import_message())
    engine.wait_idle()
    assert len(engine.store.list_checks()) == 1
    assert [a["action"] for a in engine.store.list_audit(answer["check_id"])] == ["checked", "imported"]


# ---- the buttons on a held check -----------------------------------------------------------

def held(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False)
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    check_id = hook(engine, folder)["check_id"]
    fake.calls.clear()
    return engine, fake, folder, check_id


def test_import_anyway_asks_the_app_to_import(tmp_path):
    engine, fake, folder, check_id = held(tmp_path)
    fake.candidates = [{"path": str(folder / "download.mkv"), "folderName": folder.name, "movie": {"id": 7},
                        "quality": {"quality": {"id": 19, "name": "Bluray-2160p"}, "revision": {"version": 1}},
                        "languages": [{"id": 1, "name": "English"}], "releaseGroup": "NOGRP", "indexerFlags": 0}]
    ok, message = engine.release(check_id)
    assert ok, message
    method, path, _params, body = fake.writes[0]
    assert (method, path) == ("POST", "command") and body["name"] == "ManualImport" and body["importMode"] == "auto"
    assert body["files"][0]["movieId"] == 7 and body["files"][0]["downloadId"] == DOWNLOAD_ID
    assert body["files"][0]["quality"]["quality"]["name"] == "Bluray-2160p"
    asked = fake.manualimport_params
    assert asked["folder"] == str(folder) and asked["downloadId"] == DOWNLOAD_ID and "movieId" not in asked
    assert engine.store.get_check(check_id)["state"] == "released"
    assert engine.release(check_id)[0] is False, "it cannot be released twice"


def test_import_anyway_explains_when_the_app_finds_nothing(tmp_path):
    engine, fake, _folder, check_id = held(tmp_path)
    ok, message = engine.release(check_id)
    assert not ok and "Activity page" in message and fake.writes == []
    assert engine.store.get_check(check_id)["state"] == "held"


def test_reject_and_search_again_marks_the_grab_as_failed(tmp_path):
    engine, fake, folder, check_id = held(tmp_path)
    fake.history = [{"id": 899, "eventType": "downloadIgnored", "downloadId": DOWNLOAD_ID},
                    {"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    ok, message = engine.reject(check_id)
    assert ok, message
    assert fake.writes == [("POST", "history/failed/900", {}, None)]
    assert engine.store.get_check(check_id)["state"] == "rejected"
    assert (folder / "download.mkv").exists()


def test_reject_explains_when_the_grab_is_not_in_history(tmp_path):
    engine, fake, _folder, check_id = held(tmp_path)
    ok, message = engine.reject(check_id)
    assert not ok and "History page" in message and fake.writes == []
    assert engine.release(999)[0] is False and engine.reject(999)[0] is False


# ---- Sonarr --------------------------------------------------------------------------------

def tidewater(fake, analyser):
    fake.series[9] = {"id": 9, "title": "Tidewater Lane", "originalLanguage": {"id": 1, "name": "English"}}
    fake.episodes[101] = {"id": 101, "seriesId": 9, "seasonNumber": 1, "episodeNumber": 1, "episodeFileId": 501, "runtime": 38}
    fake.episodes[102] = {"id": 102, "seriesId": 9, "seasonNumber": 1, "episodeNumber": 2, "episodeFileId": 0, "runtime": 38}
    fake.episode_files[501] = {"id": 501, "path": "/media/tv/Tidewater Lane/Season 01/Tidewater Lane S01E01 old.mkv",
                               "size": load_raw("series_webdl_2160")["size"],
                               "quality": {"quality": {"name": "WEBDL-2160p"}}}
    analyser.files["S01E01 old.mkv"] = "series_webdl_2160"
    analyser.files["S01E01.2160p.mkv"] = "series_small_reencode_2160"
    analyser.files["S01E02.2160p.mkv"] = "series_webdl_2160"


def test_sonarr_season_pack_is_judged_by_its_worst_file(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False, kind="sonarr")
    tidewater(fake, analyser)
    folder = tmp_path / "Tidewater.Lane.S01.2160p"
    folder.mkdir()
    for name in ("Tidewater.Lane.S01E01.2160p.mkv", "Tidewater.Lane.S01E02.2160p.mkv"):
        (folder / name).write_bytes(b"\0" * 4000)
    for queue_id, episode_id, number in ((61, 101, 1), (62, 102, 2)):
        fake.queue.append({"id": queue_id, "seriesId": 9, "episodeId": episode_id, "downloadId": DOWNLOAD_ID,
                           "title": "Tidewater.Lane.S01.2160p.WEB.x265-NOGRP",
                           "episode": {"id": episode_id, "seasonNumber": 1, "episodeNumber": number}})
    answer = engine.handle_download_hook({"download_id": DOWNLOAD_ID, "path": str(folder)})
    check = engine.store.get_check(answer["check_id"])
    assert check["verdict"] == "downgrade" and check["state"] == "held" and check["media_id"] == 9
    assert sorted(p["verdict"] for p in check["detail"]["parts"]) == ["downgrade", "new_file"]
    assert [w[1] for w in fake.writes] == ["queue/61"], "one request holds the whole download"
    assert fake.calls[0][2]["includeEpisode"] == "true"


def test_sonarr_webhook_import(tmp_path):
    engine, fake, analyser, _cfg = make_engine(kind="sonarr")
    tidewater(fake, analyser)
    engine.handle_arr_webhook("sonarr", {
        "eventType": "Grab", "series": {"id": 9, "title": "Tidewater Lane"},
        "episodes": [{"id": 101, "seasonNumber": 1, "episodeNumber": 1}],
        "release": {"releaseTitle": "Tidewater.Lane.S01E01.2160p.WEB.x265-NOGRP"}, "downloadId": DOWNLOAD_ID})
    engine.wait_idle()
    engine.handle_arr_webhook("sonarr", {
        "eventType": "Download", "series": {"id": 9, "title": "Tidewater Lane"},
        "episodes": [{"id": 101, "seasonNumber": 1, "episodeNumber": 1}],
        "episodeFile": {"id": 502, "path": "/media/tv/Tidewater Lane/Season 01/Tidewater.Lane.S01E01.2160p.mkv"},
        "isUpgrade": True, "downloadId": DOWNLOAD_ID,
        "deletedFiles": [{"path": "/media/tv/Tidewater Lane/Season 01/Tidewater Lane S01E01 old.mkv"}]})
    engine.wait_idle()
    check = engine.store.list_checks()[0]
    assert check["verdict"] == "downgrade" and check["title"] == "Tidewater Lane S01E01"
    assert fake.writes == []


# ---- the API client ------------------------------------------------------------------------

def test_client_refuses_to_change_anything_unless_allowed():
    engine, fake, _analyser, cfg = make_engine("report")
    client = engine.clients["radarr"]
    for call in (lambda: client.ignore_download(1), lambda: client.blocklist_download(1),
                 lambda: client.mark_grab_failed(1), lambda: client.manual_import([])):
        with pytest.raises(WritesNotAllowed):
            call()
    assert fake.calls == [], "a refused request never leaves Upgradarr"
    assert cfg.acts is False


def test_client_errors_are_plain_and_never_leak_the_key():
    instance = InstanceConfig(name="radarr", type="radarr", url="http://radarr.test:1234", api_key="test-key")
    engine, fake, _analyser, _cfg = make_engine()
    client = ArrClient(instance, opener=fake.opener)
    fake.down = True
    with pytest.raises(ArrError) as caught:
        client.status()
    assert "could not be reached" in str(caught.value) and "test-key" not in str(caught.value)
    assert "test-key" not in repr(instance)
    fake.down = False
    with pytest.raises(ArrError) as caught:
        client.movie(404)
    assert "404" in str(caught.value)


def test_version_warning_for_an_unknown_major_version():
    engine, fake, _analyser, _cfg = make_engine()
    client = engine.clients["radarr"]
    assert client.version_note() == ("7.0.3.10918", None)
    fake.version = "9.1.0.1"
    version, warning = client.version_note()
    assert version == "9.1.0.1" and "written against" in warning
    fake.kind = "sonarr"
    assert "answers as Sonarr" in client.version_note()[1]


@pytest.mark.parametrize("version", ["4.0.20.3204", "5.0.0.3250"])
def test_sonarr_4_and_5_are_known_versions(version):
    engine, fake, _analyser, _cfg = make_engine(kind="sonarr")
    fake.version = version
    assert engine.clients["sonarr"].version_note() == (version, None)
    fake.version = "6.0.0.1"
    assert "written against Sonarr 4, 5" in engine.clients["sonarr"].version_note()[1]


def test_startup_checks_warn_about_a_missing_recycle_bin():
    engine, fake, _analyser, cfg = make_engine()
    cfg.probe.ffprobe = "ffprobe-that-does-not-exist"
    fake.recycle_bin = ""
    notes = engine.run_startup_checks()
    texts = " ".join(n["text"] for n in notes)
    assert "Recycling Bin" in texts and "ffprobe was not found" in texts and "Mode: report" in texts
    fake.down = True
    assert any(n["level"] == "error" and "could not be reached" in n["text"] for n in engine.run_startup_checks())
