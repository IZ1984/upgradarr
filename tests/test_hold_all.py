"""hold_replacements: every download that would replace an existing file waits for the user."""
import io
import json
import pytest
from upgradarr import service
from conftest import make_engine
from test_service import DOWNLOAD_ID, download_folder, hook, lantern, queue_item
from upgradarr.web import create_app


def held_good(tmp_path, **options):
    engine, fake, analyser, cfg = make_engine("hold", dry_run=False, hold_replacements=True, **options)
    lantern(fake, analyser, new="lantern_uhd_crf11")          # a good replacement: equal quality, smaller
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    return engine, fake, cfg, folder, answer


def test_a_good_replacement_is_held_too(tmp_path):
    engine, fake, _cfg, _folder, answer = held_good(tmp_path)
    assert answer["verdict"] == "equal_smaller" and answer["upgradarr_action"] == "held"
    method, path, params, _body = fake.writes[0]
    assert (method, path) == ("DELETE", "queue/55")
    assert params == {"removeFromClient": "false", "blocklist": "false"}, "the app's own ignore: nothing removed"
    assert engine.store.get_check(answer["check_id"])["state"] == "held"


def test_without_the_setting_a_good_replacement_goes_through(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False)
    lantern(fake, analyser, new="lantern_uhd_crf11")
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    assert hook(engine, folder)["upgradarr_action"] == "none" and fake.writes == []


def test_a_brand_new_film_is_never_held(tmp_path):
    engine, fake, analyser, _cfg = make_engine("hold", dry_run=False, hold_replacements=True)
    lantern(fake, analyser, new="lantern_uhd_crf11")
    fake.movies[7].pop("movieFile")
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert answer["verdict"] == "new_file" and answer["upgradarr_action"] == "none" and fake.writes == []


def test_dry_run_and_report_mode_hold_nothing(tmp_path):
    for mode, dry in (("hold", True), ("report", False)):
        engine, fake, analyser, _cfg = make_engine(mode, dry_run=dry, hold_replacements=True)
        lantern(fake, analyser, new="lantern_uhd_crf11")
        folder = download_folder(tmp_path / mode)
        queue_item(fake, folder)
        hook(engine, folder)
        assert fake.writes == [], mode


def test_import_is_refused_when_a_held_download_does_not_fit(tmp_path):
    engine, fake, _cfg, _folder, answer = held_good(tmp_path)
    fake.disks = [{"path": "/media/films", "freeSpace": 10, "totalSpace": 10 ** 12}]
    engine.store.update_check(answer["check_id"], detail={
        **engine.store.get_check(answer["check_id"])["detail"],
        "space": {"path": "/media/films/x/old.mkv", "needed": 5 * 1024 ** 3, "old_size": 0}})
    fake.calls.clear()
    ok, message = engine.release(answer["check_id"])
    assert not ok and "Free up space" in message and fake.writes == []


def test_held_import_falls_back_to_the_folder_when_the_app_forgot_the_id(tmp_path):
    engine, fake, _cfg, folder, answer = held_good(tmp_path)
    wanted = [{"path": str(folder / "download.mkv"), "movie": {"id": 7}, "size": 50_000,
               "quality": {"quality": {"id": 19}}, "languages": [{"id": 1}]}]
    asked = []

    def by_folder_only(method, path, params):
        asked.append(dict(params))
        return [] if "downloadId" in params else wanted
    fake.manualimport_answer = by_folder_only
    fake.calls.clear()
    ok, message = engine.release(answer["check_id"])
    assert ok, message
    assert [("downloadId" in a) for a in asked] == [True, False]
    assert all("movieId" not in a for a in asked)
    assert fake.writes[0][3]["files"][0]["path"] == str(folder / "download.mkv")


def test_held_import_works_when_the_app_crashes_on_the_download_id(tmp_path):
    """Seen on Sonarr 4: asking for a held (ignored) download by its id answers 500."""
    import urllib.error
    engine, fake, _cfg, folder, answer = held_good(tmp_path)

    def crashes_on_the_id(method, path, params):
        if "downloadId" in params:
            raise urllib.error.HTTPError("x", 500, "Object reference not set", None, None)
        return [{"path": str(folder / "download.mkv"), "movie": {"id": 7}, "size": 50_000,
                 "quality": {"quality": {"id": 19}}, "languages": [{"id": 1}]}]
    fake.manualimport_answer = crashes_on_the_id
    fake.calls.clear()
    ok, message = engine.release(answer["check_id"])
    assert ok, message
    sent = fake.writes[0][3]["files"][0]
    assert sent["downloadId"] == "" and sent["path"] == str(folder / "download.mkv")


def test_reject_without_search_on_a_held_download_sends_nothing(tmp_path):
    engine, fake, _cfg, _folder, answer = held_good(tmp_path)
    fake.queue.clear()                               # the app no longer lists an ignored download
    fake.calls.clear()
    ok, message = engine.reject(answer["check_id"], search=False)
    assert ok and "still in your downloads folder" in message and fake.writes == []
    assert engine.store.get_check(answer["check_id"])["state"] == "rejected"


def test_a_held_download_that_is_gone_stops_waiting(tmp_path):
    engine, fake, _cfg, folder, answer = held_good(tmp_path)
    for file in folder.iterdir():
        file.unlink()
    folder.rmdir()
    fake.queue.clear()
    engine.scan_queue().result()
    check = engine.store.get_check(answer["check_id"])
    assert check["state"] == "done" and "no longer in the downloads folder" in check["action"]


def test_pages_show_a_held_good_replacement_and_the_clear_button(tmp_path):
    engine, _fake, cfg, _folder, answer = held_good(tmp_path, manual_override=True)
    client = create_app(engine, cfg).test_client()
    page = client.get("/").get_data(as_text=True)
    assert "Held before import" in page and "Import it (replaces your file)" in page
    assert "Clear finished checks" in page


def test_clear_finished_keeps_what_is_waiting(tmp_path):
    engine, _fake, cfg, _folder, answer = held_good(tmp_path)
    done = engine.store.add_check(instance="radarr", stage="after-import", state="done", verdict="real_upgrade",
                                  title="The Paper Orchard (1988)")
    engine.store.add_audit(done, "checked", "x")
    assert engine.store.clear_finished() == 1
    assert engine.store.get_check(done) is None and engine.store.get_check(answer["check_id"])["state"] == "held"
    assert engine.store.list_audit(done) == []


def test_blocklist_without_search_pauses_redownload_and_puts_it_back(tmp_path):
    engine, fake, _cfg, _folder, answer = held_good(tmp_path)
    fake.queue.clear()
    fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    fake.calls.clear()
    ok, message = engine.reject(answer["check_id"], search=False, blocklist=True)
    assert ok and "Blocklisted" in message, message
    sent = [(c[0], c[1], (c[3] or {}).get("autoRedownloadFailed")) for c in fake.writes]
    assert sent == [("PUT", "config/downloadclient/1", False), ("POST", "history/failed/900", None),
                    ("PUT", "config/downloadclient/1", True)]
    assert engine.store.get_check(answer["check_id"])["state"] == "rejected"


def test_blocklist_leaves_the_setting_alone_when_it_is_already_off(tmp_path):
    engine, fake, _cfg, _folder, answer = held_good(tmp_path)
    fake.queue.clear()
    fake.download_config = {"id": 1, "autoRedownloadFailed": False}
    fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": DOWNLOAD_ID}]
    fake.calls.clear()
    assert engine.reject(answer["check_id"], search=False, blocklist=True)[0]
    assert [c[1] for c in fake.writes] == ["history/failed/900"]


def _sab(answer, seen):
    def opener(request, timeout=None):
        seen.append(request.full_url)
        return io.BytesIO(json.dumps(answer).encode())
    return opener


@pytest.mark.parametrize("answer,words", [({"status": True}, "off SABnzbd's list"),
                                          ({"status": False, "error": "API Key Incorrect"}, "still listed in SABnzbd")])
def test_a_rejected_download_is_taken_off_sabnzbds_list(tmp_path, answer, words):
    engine, fake, cfg, _folder, made = held_good(tmp_path)
    fake.queue.clear()
    cfg.sabnzbd_url, cfg.sabnzbd_api_key = "http://sab.test:8080", "k3y"
    seen: list[str] = []
    engine.sab_opener = _sab(answer, seen)
    check = engine.store.get_check(made["check_id"])
    engine.store.update_check(made["check_id"], state="held")
    assert check["state"] == "held"
    text = engine._clear_from_sab({**check, "download_id": "SABnzbd_nzo_abc"})
    assert words in text and "k3y" not in text
    assert "mode=history&name=delete&value=SABnzbd_nzo_abc&del_files=0" in seen[0]
    ok, message = engine.reject(made["check_id"], search=False)
    assert ok, message


def _copy_of(engine, check_id, tmp_path, name):
    check = engine.store.get_check(check_id)
    folder = tmp_path / name
    folder.mkdir()
    (folder / "x.mkv").write_bytes(b"x")
    return engine.store.add_check(check["detail"], instance=check["instance"], stage=check["stage"],
                                  media_key=check["media_key"], media_id=check["media_id"], title=check["title"],
                                  release_name=name, download_id="SABnzbd_nzo_" + name, download_path=str(folder),
                                  verdict="sidegrade", confidence="high", headline="h", state="held")


def test_keeping_one_copy_rejects_only_the_others(tmp_path):
    engine, fake, _cfg, _folder, made = held_good(tmp_path)
    fake.queue.clear()
    keeper = made["check_id"]
    other = _copy_of(engine, keeper, tmp_path, "second")
    assert [c["id"] for c in engine.waiting_copies(engine.store.get_check(keeper))] == [other]
    ok, message = engine.keep_only(keeper)
    assert ok and "Rejected 1 other copy" in message, message
    assert engine.store.get_check(keeper)["state"] == "held"
    assert engine.store.get_check(other)["state"] == "rejected"


def test_reject_sidegrades_leaves_other_verdicts(tmp_path):
    engine, fake, _cfg, _folder, made = held_good(tmp_path)
    fake.queue.clear()
    a = _copy_of(engine, made["check_id"], tmp_path, "a")
    ok, message = engine.reject_sidegrades()
    assert ok and "Rejected 1 sidegrade" in message, message
    assert engine.store.get_check(a)["state"] == "rejected"
    assert engine.store.get_check(made["check_id"])["state"] == "held"


def test_an_import_is_confirmed_only_when_the_new_file_is_there(tmp_path):
    engine, fake, _cfg, _folder, made = held_good(tmp_path)
    check = engine.store.get_check(made["check_id"])
    client = engine.clients[check["instance"]]
    size = check["detail"]["new_size"]
    engine.store.update_check(check["id"], state="released")
    client.existing = lambda media_id: {"size": size + 1}
    engine.confirm_landed()
    assert engine.store.get_check(check["id"])["state"] == "released"
    client.existing = lambda media_id: {"size": size}
    engine.confirm_landed()
    assert engine.store.get_check(check["id"])["action"] == "imported: confirmed in your library"


def test_a_held_download_reaches_the_phone_as_plain_text(monkeypatch):
    sent = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(service.urllib.request, "urlopen", lambda request, timeout=None: sent.append(request) or Answer())
    cfg = service.Config(notify_phone_url="https://ntfy.example/t")
    service.send_notifications(cfg, {"verdict": "sidegrade", "title": "Lantern", "headline": "h", "state": "held"})
    assert sent[0].data.decode() == "Sidegrade: Lantern\nh Waiting for you."


def test_the_apps_own_tier_scores_are_shown_and_change_nothing(tmp_path):
    engine, fake, _cfg, _folder, made = held_good(tmp_path)
    check = engine.store.get_check(made["check_id"])
    client = engine.clients[check["instance"]]
    fake.history = [{"id": 1, "eventType": "grabbed", "downloadId": DOWNLOAD_ID, "customFormatScore": 36,
                     "customFormats": [{"name": "DoVi"}, {"name": "HDR"}]}]
    client.file_score = lambda media_id: {"score": 9, "formats": []}
    scores = engine.scores_for_page(check)
    assert scores["new"] == {"score": 36, "formats": ["DoVi", "HDR"]} and scores["old"]["score"] == 9
    assert engine.store.get_check(check["id"])["verdict"] == check["verdict"]


def test_only_the_ticked_downloads_are_rejected(tmp_path):
    engine, fake, _cfg, _folder, made = held_good(tmp_path)
    fake.queue.clear()
    a = _copy_of(engine, made["check_id"], tmp_path, "a")
    b = _copy_of(engine, made["check_id"], tmp_path, "b")
    ok, message = engine.reject_picked([a, 9999])
    assert ok and "Rejected 1 ticked download." in message, message
    assert [engine.store.get_check(i)["state"] for i in (made["check_id"], a, b)] == ["held", "rejected", "held"]


def test_the_breakdown_rates_a_file_and_reads_its_encoder_settings():
    from upgradarr.encoder import parse_encoder_text
    from upgradarr.facts import MediaFacts, VideoFacts
    from upgradarr.quality import breakdown
    from upgradarr.rules import DEFAULT_RULES
    text = "x265 (build 199) - 3.5:[x] - options: rc=crf crf=15.5 rdoq-level=2 rc-lookahead=60 bframes=8 no-sao subme=7 psy-rd=1.40 psy-rdoq=1.40 aq-mode=4 deblock=-1:-1"
    video = VideoFacts(codec="hevc", width=3840, height=1608, bit_depth=10, fps=23.976, bitrate=18_300_000,
                       bitrate_source="stream", encoder=parse_encoder_text(text))
    result = breakdown(MediaFacts(size=24_900_000_000, duration=10860, video=video), DEFAULT_RULES)
    assert result["stars"] == 4 and result["verdict"] == "Good: keep this", result
    assert any(row[0] == "sao off" for row in result["good"])
    assert ["Bits per pixel per frame", "0.124"] == [r for r in result["picture"] if r[0].startswith("Bits")][0][:2]
    video.encoder = None
    assert breakdown(MediaFacts(size=1, duration=10860, video=video), DEFAULT_RULES)["encoder"] == ""


def test_the_library_rates_orders_and_exports_what_the_apps_already_have():
    from upgradarr.library import as_csv, choose, read_library
    from upgradarr.rules import DEFAULT_RULES

    class Films:
        kind = "radarr"
        instance = type("I", (), {"name": "films"})
        def all_movies(self):
            return [{"id": i, "title": t, "year": 2000, "path": f"/a/Movies/{t}", "movieFile": {}} for i, t in ((1, "=Good"), (2, "Poor"))] and [
                {"id": i, "title": t, "year": 2000, "path": f"/a/Movies/{t}", "movieFile": {"id": i}} for i, t in ((1, "=Good"), (2, "Poor"))]
        def movie_files(self, ids):
            return [{"id": i, "movieId": i, "size": 10**9 * (20 if i == 1 else 1), "customFormatScore": i,
                     "mediaInfo": {"resolution": "1920x1080", "videoCodec": "x265" if i == 1 else "x264",
                                   "videoBitrate": 20_000_000 if i == 1 else 1_000_000, "runTime": "1:40:00"}} for i in ids]

    rows, problems = read_library({"films": Films()}, DEFAULT_RULES)
    assert not problems and len(rows) == 2
    worst = choose(rows, "", "", "", "worst")
    assert worst[0]["title"].startswith("Poor") and worst[0]["stars"] < worst[1]["stars"]
    assert worst[0]["drive"] == "/a/Movies"
    assert choose(rows, "sonarr", "", "", "name") == []
    assert "'=Good (2000)" in as_csv(rows)


def test_the_picture_check_reads_ffmpeg_and_says_which_is_softer(monkeypatch):
    from upgradarr import picture

    def run(args, **kwargs):
        assert args[-3:] == ["-f", "null", "-"]                  # nothing is ever written
        soft = "soft" in args[args.index("-i") + 1]
        return type("Done", (), {"stderr": f"lavfi.blur={9 if soft else 4}.0\nlavfi.block=1.00\n".encode()})()

    monkeypatch.setattr(picture.subprocess, "run", run)
    soft, sharp = picture.measure("/m/soft.mkv", 6000), picture.measure("/m/sharp.mkv", 6000)
    rows = picture.compare(soft, sharp)
    assert rows[0][3] == "The new one looks softer." and rows[1][3] == "About the same."


def test_a_waiting_download_says_which_folder_it_will_go_to():
    engine, *_ = make_engine()
    assert engine.destination({"old_path": "/tv6/Lantern/Season 5/a.mkv"}) == "/tv6/Lantern/Season 5"
    assert engine.destination({"old_path": "", "instance": "nobody", "media_id": 1}) == ""


def test_fix_match_swaps_the_entry_and_puts_it_back_if_radarr_refuses():
    from upgradarr import match
    from upgradarr.arr import ArrError

    class Radarr:
        def __init__(self, refuse=False):
            self.calls, self.refuse = [], refuse
        def movie_file(self, file_id):
            return {"movieId": 7}
        def movie(self, movie_id):
            return {"id": 7, "title": "Wrong", "path": "/m/Lantern (2022)", "tmdbId": 1, "qualityProfileId": 4, "movieFileId": 3}
        def lookup_movies(self, term):
            return [{"tmdbId": 2, "title": "Lantern", "year": 2022}]
        def all_movies(self):
            return [self.movie(7)]
        def drop_movie_entry(self, movie_id):
            self.calls.append(("drop", movie_id))
        def add_movie(self, movie):
            assert "id" not in movie and movie["path"] == "/m/Lantern (2022)" and movie["qualityProfileId"] == 4
            assert movie["addOptions"] == {"searchForMovie": False}
            self.calls.append(("add", movie["tmdbId"]))
            if self.refuse and movie["tmdbId"] == 2:
                raise ArrError("no")
            return {"id": 9}
        def rescan_movie(self, movie_id):
            self.calls.append(("rescan", movie_id))

    good = Radarr()
    assert match.fix(good, 3, 2, "Lantern") == "Lantern (2022)"
    assert good.calls == [("drop", 7), ("add", 2), ("rescan", 9)]
    bad = Radarr(refuse=True)
    with pytest.raises(match.MatchError, match="put back"):
        match.fix(bad, 3, 2, "Lantern")
    assert bad.calls == [("drop", 7), ("add", 2), ("add", 1), ("rescan", 9)]


def test_import_ticked_counts_the_room_for_all_of_them_together(tmp_path):
    engine, fake, _cfg, _folder, answer = held_good(tmp_path)
    gb = 1024 ** 3
    first = engine.store.get_check(answer["check_id"])
    space = {"path": "/media/films/x/old.mkv", "needed": 5 * gb, "old_size": 0}
    engine.store.update_check(first["id"], detail={**first["detail"], "space": space})
    fake.disks = [{"path": "/media/films", "freeSpace": 4 * gb, "totalSpace": 10 ** 13}]
    fake.calls.clear()
    ok, message = engine.import_picked([first["id"]])
    assert not ok and "1 left waiting" in message and fake.writes == []
    fake.disks = [{"path": "/media/films", "freeSpace": 100 * gb, "totalSpace": 10 ** 13}]
    fake.manualimport_answer = lambda method, path, params: [
        {"path": str(_folder / "download.mkv"), "movie": {"id": 7}, "size": 50_000,
         "quality": {"quality": {"id": 19}}, "languages": [{"id": 1}]}]
    ok, message = engine.import_picked([first["id"], first["id"]])
    assert "Asked for 1 to be imported" in message and len(fake.writes) == 1


def test_import_ticked_takes_every_episode_of_one_series(tmp_path):
    engine, _fake, _cfg, _folder, _answer = held_good(tmp_path)
    rows = {n: {"id": n, "instance": "films", "state": "held", "title": f"Lantern S01E0{n}", "media_id": 5,
                "media_key": f"episode:{n}", "detail": {}} for n in (1, 2, 3)}
    engine.store.get_check = rows.get
    pressed = []
    engine.release = lambda n: (True, pressed.append(n) or "")
    ok, message = engine.import_picked([1, 2, 3])
    assert ok and pressed == [1, 2, 3], message
