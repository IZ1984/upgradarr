"""Reading ffprobe output into facts."""

from __future__ import annotations

import json

import pytest

from builders import audio, ffprobe, frames, subtitle, video, x265
from conftest import all_fixture_names, load_facts, load_raw
from scenarios import build_all
from upgradarr.encoder import parse_encoder_text, scan_file_for_settings
from upgradarr.facts import MediaFacts, classify_audio, facts_from_ffprobe, norm_lang, res_class


def test_fixture_files_match_scenarios():
    built = build_all()
    assert sorted(built) == all_fixture_names()
    for name, raw in built.items():
        assert load_raw(name) == json.loads(json.dumps(raw)), f"{name}: run tests/make_fixtures.py"


def test_fixtures_use_only_made_up_titles():
    allowed = ("The Lantern Keeper", "film.mkv")
    for name in all_fixture_names():
        filename = load_raw(name)["probe"]["format"]["filename"]
        assert any(word in filename for word in allowed), filename


def test_uhd_remux_is_read_fully():
    f = load_facts("lantern_uhd_remux")
    v = f.video
    assert (v.width, v.height, v.codec, v.bit_depth) == (3840, 2160, "hevc", 10)
    assert v.res_class == "2160"
    assert v.bitrate == 78_000_000 and v.bitrate_source == "statistics" and v.bitrate_confidence == "high"
    assert v.hdr10 and v.dv and v.dv_profile == 7 and v.dv_el_present is True and v.dv_has_fallback
    assert v.hdr_label == "Dolby Vision (profile 7, dual layer) + HDR10"
    assert v.encoder is None
    assert f.stats_trusted is True
    assert f.duration == pytest.approx(7384.5)
    assert [a.label for a in f.audio] == ["TrueHD Atmos", "Dolby Digital", "Dolby Digital"]
    assert f.audio[0].lossless and f.audio[0].object_audio and f.audio[0].tier == 5
    assert f.audio[2].commentary and not f.audio[0].commentary
    assert len(f.subtitles) == 12 and f.chapters == 28
    assert sum(1 for s in f.subtitles if s.forced) == 1 and sum(1 for s in f.subtitles if s.sdh) == 1


def test_encoder_settings_are_read():
    v = load_facts("lantern_uhd_crf22").video
    assert v.encoder.library == "x265" and v.encoder.mode == "crf" and v.encoder.crf == 22.0
    assert v.encoder.sao is True and v.encoder.deblock == "0:0" and v.encoder.aq_mode == "1"
    assert v.res_class == "2160", "a cropped 3840x1600 encode is still 4K"
    good = load_facts("lantern_uhd_crf11").video.encoder
    assert good.crf == 11.0 and good.sao is False and good.deblock == "-3:-3"
    assert load_facts("harbour_1080_x264_crf17").video.encoder.short() == "x264 CRF 17"
    abr = load_facts("series_small_reencode_2160").video.encoder
    assert abr.mode == "bitrate" and abr.bitrate_kbps == 4400 and abr.crf is None


def test_stale_statistics_are_ignored_and_bitrate_estimated():
    f = load_facts("stale_statistics")
    assert f.stats_trusted is False
    assert f.video.bitrate_source == "estimate" and f.video.bitrate_confidence == "medium"
    assert 10_000_000 < f.video.bitrate < 12_000_000, "9 GB over 102 minutes is about 11 Mbit/s, not the 80 the tags claim"
    assert any("do not add up" in note for note in f.notes)


def test_bitrate_is_estimated_when_nothing_is_recorded():
    f = load_facts("no_bitrate_anywhere")
    assert f.stats_trusted is None
    assert f.video.bitrate_source == "estimate"
    assert 14_000_000 < f.video.bitrate < 15_700_000


def test_mp4_uses_stream_bitrate_fields():
    f = load_facts("meridian_1080_webdl")
    assert f.video.bitrate == 8_000_000 and f.video.bitrate_source == "stream"
    assert f.audio[0].bitrate == 640_000 and f.audio[0].label == "DD+"


def test_cover_art_is_not_the_film():
    f = load_facts("with_cover_art")
    assert f.video_count == 1 and (f.video.width, f.video.height) == (1920, 1080)
    assert load_facts("audio_only").video is None


def test_hdr_kinds():
    assert load_facts("meridian_uhd_hdr10_webdl").video.hdr_label == "HDR10"
    both = load_facts("meridian_uhd_dv_hdr10plus").video
    assert both.hdr10plus and both.dv and both.hdr_tier == 4
    assert both.hdr_label == "Dolby Vision (profile 8) + HDR10+"
    p5 = load_facts("meridian_uhd_dv_profile5").video
    assert p5.dv and not p5.dv_has_fallback and p5.hdr_tier == 2 and "no HDR10 fallback" in p5.hdr_label
    assert load_facts("harbour_1080_remux").video.hdr_label == "SDR"
    hlg = facts_from_ffprobe(ffprobe([video(hdr="hlg"), audio()])).video
    assert hlg.hlg and hlg.hdr_tier == 1 and hlg.hdr_label == "HLG"
    plus = facts_from_ffprobe(ffprobe([video(hdr="hdr10"), audio()]), frames("hdr10plus")).video
    assert plus.hdr10plus and plus.hdr_tier == 3 and plus.hdr_label == "HDR10+"


@pytest.mark.parametrize("codec, profile, title, expected", [
    ("truehd", "Dolby TrueHD + Dolby Atmos", "", ("TrueHD Atmos", True, True)),
    ("truehd", "Dolby TrueHD", "Atmos in the title only", ("TrueHD", True, False)),
    ("truehd", "", "TrueHD Atmos 7.1", ("TrueHD Atmos", True, True)),
    ("dts", "DTS-HD MA", "", ("DTS-HD MA", True, False)),
    ("dts", "DTS-HD MA + DTS:X", "", ("DTS:X", True, True)),
    ("dts", "DTS-HD HRA", "", ("DTS-HD HRA", False, False)),
    ("dts", "DTS", "", ("DTS", False, False)),
    ("eac3", "Dolby Digital Plus + Dolby Atmos", "", ("DD+ Atmos", False, True)),
    ("eac3", "", "", ("DD+", False, False)),
    ("ac3", "", "", ("Dolby Digital", False, False)),
    ("flac", "", "", ("FLAC", True, False)),
    ("pcm_s24le", "", "", ("PCM", True, False)),
    ("aac", "LC", "", ("AAC", False, False)),
])
def test_audio_classification(codec, profile, title, expected):
    assert classify_audio(codec, profile, title) == expected


@pytest.mark.parametrize("width, height, expected", [
    (3840, 2160, "2160"), (3840, 1600, "2160"), (2880, 2160, "2160"), (1920, 1080, "1080"), (1920, 800, "1080"),
    (1440, 1080, "1080"), (1280, 720, "720"), (1280, 534, "720"), (960, 720, "720"), (720, 576, "sd"),
    (720, 480, "sd"), (None, None, None), (0, 0, None),
])
def test_resolution_class(width, height, expected):
    assert res_class(width, height) == expected


def test_language_codes_are_normalised():
    assert [norm_lang(x) for x in ("en", "ENG", "fre", "ger", None, "", "jpn")] == ["eng", "eng", "fra", "deu", "und", "und", "jpn"]


def test_language_suffixed_statistics_tags_are_read():
    probe = ffprobe([video(bitrate=40_000_000), audio(bitrate=640_000, codec="ac3", channels=6)])
    stream = probe["streams"][0]
    stream["tags"] = {f"{key}-eng": value for key, value in stream["tags"].items()}
    f = facts_from_ffprobe(probe)
    assert f.video.bitrate == 40_000_000


def test_facts_survive_storage_round_trip():
    for name in all_fixture_names():
        original = load_facts(name)
        assert MediaFacts.from_dict(json.loads(json.dumps(original.to_dict()))).to_dict() == original.to_dict()


@pytest.mark.parametrize("junk", [None, {}, [], "text", 42, {"streams": "nope"}, {"streams": [None, 3, "x"]},
                                  {"format": {"duration": "N/A", "size": "abc"}, "streams": [{"codec_type": "video"}]},
                                  {"streams": [{"codec_type": "video", "width": "wide", "avg_frame_rate": "0/0",
                                                "tags": None, "disposition": None, "side_data_list": [None, 5]}]},
                                  {"streams": [{"codec_type": "audio", "channels": None, "tags": {"language": None}}]},
                                  {"streams": [{"codec_type": "subtitle"}], "chapters": "x"}])
def test_junk_input_never_crashes(junk):
    facts = facts_from_ffprobe(junk, junk)
    assert isinstance(facts, MediaFacts)


# ---- encoder settings --------------------------------------------------------------------

def test_encoder_text_parsing_edge_cases():
    assert parse_encoder_text(None) is None
    assert parse_encoder_text("Lavf60.3.100") is None
    bare = parse_encoder_text("x265 (build 199) - 3.5")
    assert bare.library == "x265" and bare.mode == "unknown" and bare.crf is None
    assert parse_encoder_text(x265(crf=16)).short() == "x265 CRF 16"
    assert parse_encoder_text(x265(bitrate_kbps=12000)).short() == "x265 target 12.0 Mbit/s"


def test_settings_text_is_found_inside_a_file(tmp_path):
    text = x265(crf=11).encode("ascii")
    near = tmp_path / "near.mkv"
    near.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 5000 + text + b"\x00\x80\xff" + b"\x01" * 2000)
    assert parse_encoder_text(scan_file_for_settings(str(near))).crf == 11.0

    # Straddling a read boundary: the marker starts 5 bytes before the 4 MiB chunk edge.
    edge = tmp_path / "edge.mkv"
    edge.write_bytes(b"\x00" * (4 * 1024 * 1024 - 5) + text + b"\x00")
    assert parse_encoder_text(scan_file_for_settings(str(edge))).crf == 11.0

    far = tmp_path / "far.mkv"
    far.write_bytes(b"\x00" * 3000 + text)
    assert scan_file_for_settings(str(far), max_bytes=1000) is None

    plain = tmp_path / "plain.mkv"
    plain.write_bytes(b"\x00" * 10000)
    assert scan_file_for_settings(str(plain)) is None


def test_subtitle_flags():
    f = facts_from_ffprobe(ffprobe([video(), audio(), subtitle("en", forced=True), subtitle("fre", title="French SDH")]))
    assert [(s.language, s.forced, s.sdh) for s in f.subtitles] == [("eng", True, False), ("fra", False, True)]
