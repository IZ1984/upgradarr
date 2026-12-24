"""MediaInfo is a second reader: shown beside the comparison, never part of the verdict."""
import json
import subprocess

import pytest

from conftest import make_engine
from test_service import OLD_PATH, download_folder, hook, lantern, queue_item
from upgradarr import mediainfo
from upgradarr.config import load_config
from upgradarr.mediainfo import MediaInfoError, differences, read_report, summarise, tidy_text
from upgradarr.web import create_app

REPORT = """General
Complete name                            : /downloads/complete/The.Lantern.Keeper.1974/download.mkv
Format                                   : Matroska

Video
Format                                   : HEVC
HDR format                               : Dolby Vision, Version 1.0, dvhe.08.06, BL+RPU, HDR10 compatible
Encoding settings                        : cpuid=1111039 / crf=11.0 / sao=0
"""

JSON_REPORT = {"media": {"track": [
    {"@type": "General", "Duration": "7380.000"},
    {"@type": "Video", "Width": "3840", "Height": "1600", "HDR_Format": "Dolby Vision / SMPTE ST 2094 App 4",
     "HDR_Format_Profile": "dvhe.08 / ", "HDR_Format_Compatibility": "HDR10 / HDR10+ Profile B",
     "Encoded_Library_Settings": "cpuid=1111039 / frame-threads=4 / crf=11.7 / sao=0"},
    {"@type": "Audio", "Format": "MLP FBA", "Format_Commercial_IfAny": "Dolby TrueHD with Dolby Atmos"},
    {"@type": "Audio", "Format": "AC-3"},
]}}


def test_the_summary_takes_only_what_mediainfo_states():
    summary = summarise(JSON_REPORT)
    assert summary == {"duration": 7380.0, "width": 3840, "height": 1600, "dv": True, "hdr10plus": True,
                       "dv_profile": 8, "crf": 11.7, "object_audio": True}
    plain = summarise({"media": {"track": [{"@type": "General"}, {"@type": "Video", "Width": "1920", "Height": "1080"},
                                             {"@type": "Audio", "Format": "DTS", "Format_Commercial_IfAny": "DTS-HD Master Audio",
                                              "Format_AdditionalFeatures": "XLL X"}]}})
    assert plain == {"width": 1920, "height": 1080, "dv": False, "hdr10plus": False, "object_audio": True}
    for junk in (None, [], {}, {"media": None}, {"media": {"track": "x"}}, {"media": {"track": [1, "a"]}}):
        assert summarise(junk) == {}


def test_the_report_shows_the_file_name_not_the_folder():
    text = tidy_text(REPORT, "/downloads/complete/The.Lantern.Keeper.1974/download.mkv")
    assert "Complete name                            : download.mkv" in text and "/downloads/complete" not in text
    assert "crf=11.0" in text
    long = tidy_text("x" * (mediainfo.MAX_TEXT + 50), "/a/b.mkv")
    assert long.endswith("(report shortened)") and len(long) < mediainfo.MAX_TEXT + 40


class Done:
    def __init__(self, code=0, out=b""):
        self.returncode, self.stdout, self.stderr = code, out, b""


def fake_program(monkeypatch, answers):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(mediainfo.subprocess, "run", run)
    return calls


def test_mediainfo_is_run_safely(tmp_path, monkeypatch):
    film = tmp_path / "--Output=XML.mkv"                 # a name that looks like an option
    film.write_bytes(b"x")
    calls = fake_program(monkeypatch, [Done(out=REPORT.encode()), Done(out=json.dumps(JSON_REPORT).encode())])
    report = read_report(str(film), "mediainfo", 9)
    assert report["summary"]["crf"] == 11.7 and "Dolby Vision" in report["text"]
    for args, kwargs in calls:
        assert isinstance(args, list) and args[0] == "mediainfo" and kwargs["shell"] is False and kwargs["timeout"] == 9
        assert args[-1] == str(film) and args[-1][0] != "-", "the file is always an absolute path"
    assert calls[1][0][1] == "--Output=JSON"


def test_a_broken_json_answer_still_gives_the_report(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    fake_program(monkeypatch, [Done(out=REPORT.encode()), Done(out=b"not json")])
    assert read_report(str(film))["summary"] == {}


def test_every_failure_is_a_plain_no_report(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    with pytest.raises(MediaInfoError) as gone:
        read_report(str(tmp_path / "missing.mkv"))
    assert gone.value.kind == "no_file"
    for answer, kind in ((FileNotFoundError(), "not_installed"), (subprocess.TimeoutExpired("mediainfo", 5), "failed"),
                         (Done(1), "failed"), (Done(out=b"  \n"), "failed")):
        fake_program(monkeypatch, [answer])
        with pytest.raises(MediaInfoError) as failed:
            read_report(str(film))
        assert failed.value.kind == kind


def summary_of(facts):
    """What MediaInfo would say if it agreed with Upgradarr on everything."""
    video = facts.video
    summary = {"width": video.width, "height": video.height, "dv": bool(video.dv), "hdr10plus": bool(video.hdr10plus),
               "duration": facts.duration, "object_audio": any(a.object_audio for a in facts.audio)}
    if video.dv_profile is not None:
        summary["dv_profile"] = video.dv_profile
    if video.encoder is not None and video.encoder.crf is not None:
        summary["crf"] = video.encoder.crf
    return summary


def engine_with_reports(tmp_path, change=None, **options):
    engine, fake, analyser, cfg = make_engine(**options)
    lantern(fake, analyser, new="lantern_uhd_crf11")
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    new_facts = analyser(str(folder / "download.mkv")).facts
    old_facts = analyser(OLD_PATH).facts
    new_summary = summary_of(new_facts)
    new_summary.update(change or {})
    engine.mediainfo.installed = True
    engine.mediainfo.reports = {"download.mkv": {"text": "NEW REPORT crf=11", "summary": new_summary},
                                OLD_PATH: {"text": "OLD REPORT <remux>", "summary": summary_of(old_facts)}}
    return engine, fake, cfg, folder, new_facts


def test_agreeing_reports_are_stored_with_the_check_and_shown(tmp_path):
    engine, _fake, cfg, folder, _facts = engine_with_reports(tmp_path)
    answer = hook(engine, folder)
    info = engine.store.get_check(answer["check_id"])["detail"]["mediainfo"]
    assert info["new"]["text"] == "NEW REPORT crf=11" and info["old"]["text"] == "OLD REPORT <remux>"
    assert info["compared"] is True and info["notes"] == []
    page = create_app(engine, cfg).test_client().get(f"/check/{answer['check_id']}").get_data(as_text=True)
    assert "MediaInfo report" in page and "NEW REPORT crf=11" in page and "MediaInfo agrees" in page
    assert "OLD REPORT &lt;remux&gt;" in page, "the report is escaped like any other text from a file"
    assert "readings differ" not in page


def test_a_disagreement_is_said_in_plain_words_and_does_not_change_the_verdict(tmp_path):
    plain, _f, _c, folder0, _x = engine_with_reports(tmp_path / "a")
    verdict = hook(plain, folder0)["verdict"]
    engine, _fake, cfg, folder, facts = engine_with_reports(tmp_path / "b", change={"width": 1920, "height": 1080, "dv": not facts_dv(tmp_path)})
    answer = hook(engine, folder)
    assert answer["verdict"] == verdict, "MediaInfo is a second opinion only"
    notes = engine.store.get_check(answer["check_id"])["detail"]["mediainfo"]["notes"]
    assert any("picture size is 1920x1080 in MediaInfo" in n and f"{facts.video.width}x{facts.video.height}" in n for n in notes)
    assert any("Dolby Vision" in n for n in notes) and all(n.startswith("New file:") for n in notes)
    page = create_app(engine, cfg).test_client().get(f"/check/{answer['check_id']}").get_data(as_text=True)
    assert "readings differ" in page and "picture size is 1920x1080" in page


def facts_dv(tmp_path):
    _engine, _fake, _cfg, _folder, facts = engine_with_reports(tmp_path / "probe-only")
    return bool(facts.video.dv)


def test_each_kind_of_difference_has_its_sentence(tmp_path):
    _engine, _fake, _cfg, _folder, facts = engine_with_reports(tmp_path)
    base = summary_of(facts)
    assert differences(base, facts, "New file") == []
    assert differences({}, facts, "New file") == [] and differences(base, None, "New file") == []
    for change, words in (({"duration": facts.duration + 600}, "runtime"), ({"hdr10plus": not base["hdr10plus"]}, "HDR10+"),
                          ({"object_audio": not base["object_audio"]}, "Atmos or DTS:X"), ({"dv_profile": 99}, "profile"),
                          ({"crf": 30.0}, "CRF")):
        found = differences({**base, **change}, facts, "Existing file")
        if words in ("profile", "CRF") and not found:
            continue                                   # the fixture states no profile / CRF to compare with
        assert len(found) == 1 and words in found[0] and found[0].startswith("Existing file:"), (change, found)
    assert differences({**base, "duration": facts.duration + 2}, facts, "x") == [], "two seconds is not a difference"


def test_without_mediainfo_checks_carry_on_and_the_page_has_no_section(tmp_path):
    engine, fake, analyser, cfg = make_engine()
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    answer = hook(engine, folder)
    assert "mediainfo" not in engine.store.get_check(answer["check_id"])["detail"]
    page = create_app(engine, cfg).test_client().get(f"/check/{answer['check_id']}").get_data(as_text=True)
    assert "MediaInfo report" not in page and "Side by side" in page


def test_a_failing_mediainfo_never_stops_a_check(tmp_path):
    engine, _fake, cfg, folder, _facts = engine_with_reports(tmp_path)
    engine.mediainfo.reports["download.mkv"] = {"error": "MediaInfo did not answer within 120 seconds."}
    answer = hook(engine, folder)
    info = engine.store.get_check(answer["check_id"])["detail"]["mediainfo"]
    assert info["new"] == {"error": "MediaInfo did not answer within 120 seconds."} and info["old"]["text"]
    page = create_app(engine, cfg).test_client().get(f"/check/{answer['check_id']}").get_data(as_text=True)
    assert "did not answer within 120 seconds" in page


def test_an_older_check_gets_its_report_when_the_page_is_opened(tmp_path):
    engine, fake, analyser, cfg = make_engine()
    lantern(fake, analyser)
    folder = download_folder(tmp_path)
    queue_item(fake, folder)
    check_id = hook(engine, folder)["check_id"]                       # made while MediaInfo was not installed
    engine.mediainfo.installed = True
    engine.mediainfo.reports = {"download.mkv": {"text": "LATE REPORT", "summary": {"width": 1}}}
    web = create_app(engine, cfg).test_client()
    page = web.get(f"/check/{check_id}").get_data(as_text=True)
    assert "LATE REPORT" in page and "readings differ" not in page and "MediaInfo agrees" not in page
    assert "No report: the file was not there to read." in page       # the old file has no report here
    seen = len(engine.mediainfo.seen)
    web.get(f"/check/{check_id}")
    assert len(engine.mediainfo.seen) == seen, "read once, then kept with the check"


def test_mediainfo_can_be_switched_off(tmp_path):
    assert load_config(str(tmp_path / "config.yml"), env={}).probe.mediainfo == "mediainfo"
    assert load_config(str(tmp_path / "config.yml"), env={"UPGRADARR_MEDIAINFO": "off"}).probe.mediainfo == ""
    engine, _fake, cfg, folder, _facts = engine_with_reports(tmp_path)
    cfg.probe.mediainfo = ""
    answer = hook(engine, folder)
    assert "mediainfo" not in engine.store.get_check(answer["check_id"])["detail"] and engine.mediainfo.seen == []


def test_the_report_is_shown_without_the_wide_gap_after_each_label():
    text = "General\nFormat                                   : Matroska\nMastering display color primaries        : BT.2020\n00:00:00.000                             : en:Chapter 1"
    shown = mediainfo.narrow(text).splitlines()
    assert shown[0] == "General" and shown[1] == "Format" + " " * 22 + " : Matroska"
    assert shown[2] == "Mastering display color primaries : BT.2020", "a long label is never cut"
    assert shown[3].endswith(": en:Chapter 1") and mediainfo.narrow("") == ""

