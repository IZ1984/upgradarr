"""The library check: files that are already imported, against the name they were downloaded under."""

from __future__ import annotations

import pytest

import builders
from conftest import make_engine
from scenarios import raw
from upgradarr.config import ConfigError, load_config
from upgradarr.judge import Context, judge
from upgradarr.origin import find_origin
from upgradarr.probe import facts_from_raw

FAKE = "Example.Film.2001.2160p.BluRay.REMUX.HEVC-GROUP"
SIZE = 50_000_000


def history(media: str = "movieId", size: int = SIZE, name: str = FAKE) -> list[dict]:
    return [{"eventType": "grabbed", media: 7, "downloadId": "ABC", "sourceTitle": name, "date": "2026-01-01T10:00:00Z",
             "data": {"size": "1"}},
            {"eventType": "downloadFolderImported", media: 7, "downloadId": "ABC", "sourceTitle": "renamed",
             "date": "2026-01-01T11:00:00Z", "data": {"size": str(size), "importedPath": "/media/film.mkv"}}]


def app_with(fixture: str, kind: str = "radarr", size: int = SIZE, **config):
    """An app with one file, imported as FAKE at SIZE bytes, whose content is the fixture."""
    engine, fake, analyser, _cfg = make_engine(kind=kind, **config)
    file = {"id": 31, "movieId": 7, "path": "/media/film.mkv", "size": size,
            "dateAdded": "2026-01-01T12:00:00Z"}
    if kind == "radarr":
        answers = {"movie": [{"id": 7, "title": "Example Film", "year": 2001, "movieFile": file}], "moviefile": [file],
                   "history/movie": history()}
        fake.movies[7] = {"id": 7, "title": "Example Film", "year": 2001, "movieFile": file}
    else:
        answers = {"series": [{"id": 3, "title": "Example Show"}], "episodefile": [file],
                   "episode": [{"id": 7, "episodeFileId": 31}], "history/series": history("episodeId")}
        fake.episodes[7] = {"id": 7, "episodeFileId": 31, "seasonNumber": 1, "episodeNumber": 1, "series": {"title": "Example Show"}}
        fake.episode_files[31] = file
    plain = fake._answer
    fake._answer = lambda method, path, params: answers[path] if path in answers else plain(method, path, params)
    analyser.files["film.mkv"] = fixture
    return engine, fake, analyser


FOLDER = "/media/Example Show/"


def event(kind: str, when: int, name: str, size: int = 0, job: str = "", episode: int = 7, **data) -> dict:
    """One history record. `when` is the minute it happened."""
    return {"eventType": kind, "episodeId": episode, "downloadId": job, "sourceTitle": name,
            "date": f"2026-01-01T10:{when:02}:00Z", "quality": {"quality": {"name": "Bluray-1080p"}},
            "data": {"size": str(size), **data}}


def grab(when: int, name: str, job: str, group: str = "GROUP", **more) -> dict:
    return event("grabbed", when, name, 1, job, releaseGroup=group, **more)


def imported(when: int, job: str, size: int = SIZE, file: str = "S01E01 x264-GROUP", group: str = "GROUP", **more) -> dict:
    return event("downloadFolderImported", when, "as imported", size, job, importedPath=f"{FOLDER}{file}.mkv", releaseGroup=group, **more)


def gone(when: int, size: int = SIZE, reason: str = "MissingFromDisk", file: str = "S01E01 x264-GROUP", group: str = "GROUP", **more) -> dict:
    return event("episodeFileDeleted", when, f"{FOLDER}{file}.mkv", size, reason=reason, releaseGroup=group, **more)


def library_file(size: int = SIZE, file: str = "S01E01 x264-GROUP", group: str = "GROUP", minute: int = 50) -> dict:
    return {"path": f"{FOLDER}{file}.mkv", "size": size, "added": f"2026-01-01T10:{minute:02}:00Z", "group": group,
            "quality": "Bluray-1080p"}


ONE, TWO = "Example.Show.S01E01.1080p.BluRay.x264-GROUP", "Example.Show.S01E01.REPACK.1080p.BluRay.x264-GROUP"
START = [grab(1, ONE, "AA"), imported(2, "AA")]
HALF = SIZE // 2


@pytest.mark.parametrize("name, history, file, release, changed", [
    ("untouched", START, library_file(), ONE, False),
    ("tags edited", START, library_file(SIZE + 400), ONE, False),
    ("renamed, same size", [*START, gone(3)], library_file(file="other name", group=""), ONE, False),
    ("converted in place", [*START, gone(3)], library_file(HALF, "S01E01 HEVC-GROUP"), ONE, True),
    ("converted, then renamed without its group", [*START, gone(3), gone(4, HALF)], library_file(HALF, "S01E01", ""), ONE, True),
    ("converted, and the release has no group", [START[0], imported(2, "AA", file="S01E01 x264 DTS", group="")],
     library_file(HALF, "S01E01 HEVC Opus 5.1", ""), ONE, True),
    ("upgrade after upgrade", [*START, gone(3, reason="Upgrade"), grab(3, TWO, "BB"), imported(4, "BB", SIZE * 2)],
     library_file(SIZE * 2), TWO, False),
    ("a newer import wins over an older one of the same size",
     [*START, gone(3, reason="Upgrade"), grab(3, TWO, "BB"), imported(4, "BB", SIZE + 900)], library_file(SIZE + 900), TWO, False),
    ("a pack after a single", [*START, gone(3, reason="Upgrade"), grab(3, "Example.Show.S01.BluRay-GROUP", "BB", episode=8),
                               imported(4, "BB", HALF)], library_file(HALF), "Example.Show.S01.BluRay-GROUP", False),
    ("grabbed twice, imported once", [grab(0, TWO, "AA"), *START], library_file(), ONE, False),
    ("grabbed but never imported", [*START, grab(3, TWO, "BB")], library_file(), ONE, False),
    ("a converted file with a failed grab", [*START, grab(3, TWO, "BB"), event("downloadFailed", 4, TWO, 1, "BB")],
     library_file(HALF), ONE, True),
    ("another release under the same name in other words", [*START, grab(3, ONE.replace(".", " "), "BB")], library_file(HALF), ONE, True),
    ("a manual import has no grab", [imported(2, "")], library_file(), "as imported", False),
    ("other letter case", [{**grab(1, ONE, "aa"), "eventType": "Grabbed"}, {**imported(2, "AA"), "eventType": "DownloadFolderImported"}],
     library_file(group="group"), ONE, False),
    ("out of order", START[::-1], library_file(), ONE, False),
])
def test_the_release_is_found(name, history, file, release, changed):
    origin = find_origin(history, [7], file)
    assert (origin.release, origin.changed) == (release, changed), (name, origin.why_not)


@pytest.mark.parametrize("name, history, file, why", [
    ("no history", [], library_file(), "no import"),
    ("another episode of the same series", [grab(1, ONE, "AA", episode=8), imported(2, "AA", episode=8)], library_file(), "no import"),
    ("grabbed, never imported", START[:1], library_file(), "no import"),
    ("a file from another group put in by hand", [*START, gone(3)], library_file(SIZE + 400, "S01E01 x264-OTHER", "OTHER"), "took the place"),
    ("another file without a group put in by hand", [*START, gone(3)], library_file(HALF, "my own rip", ""), "took the place"),
    ("a converted file that lost its group", [*START, gone(3)], library_file(HALF, group=""), "took the place"),
    ("put in by hand after a delete", [*START, gone(3, reason="Manual")], library_file(), "was deleted"),
    ("the import is newer than the file", START, library_file(minute=0), "newer"),
    ("converted, and two releases fit", [*START, grab(3, TWO, "BB")], library_file(HALF), "REPACK"),
    ("an old copy came back", [*START, gone(3, reason="Upgrade"), grab(3, TWO, "BB"), imported(4, "BB", SIZE + 9000), gone(5, SIZE + 9000)],
     library_file(SIZE), ONE),
])
def test_an_unproven_release_is_not_named(name, history, file, why):
    origin = find_origin(history, [7], file)
    assert origin.release is None and why in origin.why_not, (name, origin)


def test_a_double_episode_needs_one_release_for_both():
    both = [*START, imported(2, "AA", episode=8)]
    assert find_origin(both, [7, 8], library_file()).release == ONE
    assert "no import" in find_origin(START, [7, 8], library_file()).why_not
    split = [*START, grab(1, TWO, "BB", episode=8), imported(2, "BB", episode=8)]
    assert "or from" in find_origin(split, [7, 8], library_file()).why_not
    assert find_origin(both, [], library_file()).release is None, "a file that no episode uses"


@pytest.mark.parametrize("kind", ["radarr", "sonarr"])
def test_a_library_file_that_does_not_fit_its_name_is_reported_once(kind):
    engine, fake, _analyser = app_with("mislabelled_2160_is_1080", kind)
    engine.scan_library(wait=True, names=True)
    engine.scan_library(wait=True, names=True)
    checks = engine.store.list_checks()
    assert [(c["verdict"], c["release_name"], c["stage"], c["state"]) for c in checks] == [("suspicious", FAKE, "library check", "done")]
    assert len(engine.sent) == 1 and fake.writes == []
    assert "1 files checked against their release name: 1 suspicious" in engine.store.get_library()["names"]


def test_a_finding_clears_when_the_file_is_right_again():
    engine, _fake, analyser = app_with("mislabelled_2160_is_1080")
    engine.scan_library(wait=True, names=True)
    analyser.files["film.mkv"] = "harbour_2160_remux"
    engine.scan_library(wait=True, names=True)
    assert [c["verdict"] for c in engine.store.list_checks()] == ["new_file", "suspicious"]


def names_line(engine) -> str:
    return engine.store.get_library()["names"]


def test_unproven_and_missing_files_are_counted_but_not_judged():
    engine, fake, analyser = app_with("mislabelled_2160_is_1080")
    fake._answer = (lambda answer: lambda method, path, params: [] if path == "history/movie" else answer(method, path, params))(fake._answer)
    engine.scan_library(wait=True, names=True)
    assert engine.store.list_checks() == [] and analyser.seen == [] and "1 not checked" in names_line(engine)
    engine, _fake, analyser = app_with("mislabelled_2160_is_1080")
    analyser.files.clear()
    engine.scan_library(wait=True, names=True)
    assert engine.store.list_checks() == [] and "1 could not be read" in names_line(engine)


def test_a_converted_file_is_judged_on_what_a_conversion_keeps():
    engine, _fake, _analyser = app_with("mislabelled_2160_is_1080", size=SIZE // 2)
    engine.scan_library(wait=True, names=True)
    check, = engine.store.list_checks()
    assert check["verdict"] == "suspicious" and "the conversion may be the cause" in check["headline"]
    assert "1 of them changed after the import" in names_line(engine)


def test_what_a_conversion_changes_on_purpose_is_no_reason():
    name = "Example.Film.2001.2160p.BluRay.REMUX.DV.HDR.TrueHD.Atmos-GROUP"
    def facts(hdr):
        streams = [builders.video(hdr=hdr, bitrate=1_000_000), builders.audio("opus", bitrate=128_000)]
        return facts_from_raw(raw(builders.ffprobe(streams), encoder_text=builders.x265(crf=22)))

    keys = lambda **more: {p.key for p in judge(facts("hdr10"), None, Context(name, **more)).problems}
    assert {"fake_remux", "absurd_bitrate", "audio_mismatch"} <= keys()
    assert keys(converted=True) == {"dv_lost"}
    assert judge(facts("hdr10"), None, Context(name.replace("DV.", ""), converted=True)).verdict == "new_file"
    assert judge(facts(None), None, Context(name, converted=True)).verdict == "suspicious"


def test_an_import_is_remembered_for_when_the_history_is_gone():
    engine, fake, analyser = app_with("mislabelled_2160_is_1080")
    fake._answer = (lambda answer: lambda method, path, params: [] if path == "history/movie" else answer(method, path, params))(fake._answer)
    analyser.files["film.mkv"] = "harbour_2160_remux"
    engine.handle_arr_webhook("radarr", {"eventType": "Download", "movie": {"id": 7}, "downloadId": "ABC",
                                         "release": {"releaseTitle": FAKE},
                                         "movieFile": {"path": "/media/film.mkv", "size": SIZE, "quality": "Remux-2160p",
                                                       "dateAdded": "2026-01-01T12:00:00Z"}})
    engine._pool.submit(lambda: None).result()
    engine.store.clear_finished()
    record = engine.store.get_import("radarr:7")
    assert (record["sourceTitle"], record["data"]["size"], record["data"]["importedPath"]) == (FAKE, str(SIZE), "/media/film.mkv")
    later = {"path": "/media/film.mkv", "size": SIZE, "added": "2026-01-01T12:00:00Z"}
    assert find_origin(engine._with_own_imports("radarr", [], [7]), [7], later).release == FAKE
    assert engine._with_own_imports("radarr", history(), [7]) == history(), "the app's own record of it comes first"


def test_reading_the_library_alone_measures_nothing():
    engine, _fake, analyser = app_with("mislabelled_2160_is_1080")
    engine.scan_library(wait=True)
    assert analyser.seen == [] and engine.store.list_checks() == [] and engine.store.get_library()["names"] == ""


# ---- the optional tag in Radarr --------------------------------------------------------------

def tagged(fixture: str, kind: str = "radarr", tag: str = "upgradarr-suspicious"):
    """Like app_with, in report mode with a tag set, and an app that remembers its tags."""
    engine, fake, analyser = app_with(fixture, kind)
    engine.clients[kind].tag = tag if kind == "radarr" else ""
    labels: list[dict] = [{"id": 1, "label": "mine"}]
    (fake.movies.get(7) or {})["tags"] = [1]
    plain = fake._answer

    def answer(method, path, params):
        body = fake.calls[-1][3]
        if path == "tag":
            if method == "POST":
                labels.append({"id": 2, "label": body["label"]})
                return labels[-1]
            return labels
        if path == "movie/editor":
            now = set(fake.movies[7]["tags"])
            fake.movies[7]["tags"] = sorted(now | set(body["tags"]) if body["applyTags"] == "add" else now - set(body["tags"]))
            return []
        return plain(method, path, params)
    fake._answer = answer
    return engine, fake, analyser


def test_the_tag_is_put_on_once_and_taken_off_when_the_file_is_right():
    engine, fake, analyser = tagged("mislabelled_2160_is_1080")
    engine.scan_library(wait=True, names=True)
    assert fake.movies[7]["tags"] == [1, 2]
    engine.scan_library(wait=True, names=True)
    assert [c[:2] for c in fake.writes] == [("POST", "tag"), ("PUT", "movie/editor")], "no repeats"
    analyser.files.clear()
    engine.scan_library(wait=True, names=True)
    assert fake.movies[7]["tags"] == [1, 2], "a file that cannot be read keeps its tag"
    analyser.files["film.mkv"] = "harbour_2160_remux"
    engine.scan_library(wait=True, names=True)
    assert fake.movies[7]["tags"] == [1], "other tags stay"


@pytest.mark.parametrize("fixture, tags", [("mislabelled_2160_is_1080", [1, 2]), ("harbour_2160_remux", [1])])
def test_an_import_sets_the_tag_too(fixture, tags):
    engine, fake, _analyser = tagged(fixture)
    engine.handle_arr_webhook("radarr", {"eventType": "Download", "movie": {"id": 7}, "downloadId": "ABC",
                                     "movieFile": {"path": "/media/film.mkv"}, "release": {"releaseTitle": FAKE}})
    engine.wait_idle()
    assert fake.movies[7]["tags"] == tags


def test_no_tag_without_the_setting_and_never_in_sonarr():
    engine, fake, _analyser = tagged("mislabelled_2160_is_1080", tag="")
    engine.scan_library(wait=True, names=True)
    assert fake.writes == [] and len(engine.store.list_checks()) == 1
    engine, fake, _analyser = tagged("mislabelled_2160_is_1080", "sonarr")
    engine.scan_library(wait=True, names=True)
    assert fake.writes == [] and len(engine.store.list_checks()) == 1


def test_a_tag_that_radarr_refuses_does_not_stop_the_check():
    engine, fake, _analyser = tagged("mislabelled_2160_is_1080")
    fake.fail_writes = True
    engine.scan_library(wait=True, names=True)
    assert len(engine.store.list_checks()) == 1 and "1 suspicious" in engine.store.get_library()["names"]


def test_the_tag_setting():
    assert load_config(None, {}).suspicious_tag == ""
    cfg = load_config(None, {"UPGRADARR_SUSPICIOUS_TAG": "Check-Me"})
    assert cfg.suspicious_tag == "check-me" and not cfg.can_write
    with pytest.raises(ConfigError):
        load_config(None, {"UPGRADARR_SUSPICIOUS_TAG": "not a tag"})
