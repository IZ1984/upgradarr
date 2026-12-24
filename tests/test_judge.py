"""Verdicts. The first block reproduces, with made-up films, the real cases that started this project."""

from __future__ import annotations

import copy
import itertools
import random

import pytest

from conftest import all_fixture_names, load_facts, load_raw
from scenarios import RELEASE_NAMES
from upgradarr.claims import find_upscale_marker, parse_claims
from upgradarr.judge import VERDICTS, Context, fact_rows, judge
from upgradarr.probe import facts_from_raw
from upgradarr.rules import DEFAULT_RULES, RulesError, merge_rules


def run(new: str, old: str | None, **ctx):
    ctx.setdefault("release_name", RELEASE_NAMES.get(new))
    return judge(load_facts(new), load_facts(old) if old else None, Context(**ctx))


def grade(result, key):
    return next(f.grade for f in result.findings if f.key == key)


# ---- the cases from the night this was asked for -------------------------------------------

def test_ai_upscale_grabbed_as_real_4k_is_suspicious():
    r = run("harbour_2160_ai_upscale", "harbour_1080_remux")
    assert r.verdict == "suspicious" and r.confidence == "high"
    assert "upscale" in r.flags and "upscale" in r.headline.lower()
    # Even ignoring the label, the comparison itself gives it no credit for "4K".
    assert grade(r, "resolution") == 0


def test_upscale_found_from_the_file_title_alone():
    r = judge(load_facts("harbour_2160_ai_upscale"), load_facts("harbour_1080_remux"),
              Context(release_name="Harbour.of.Glass.2011.2160p.BluRay.x265-NOGRP"))
    assert r.verdict == "suspicious", "the video track's own title says AI Upscale"


def test_crf22_encode_of_a_grainy_film_is_a_downgrade_from_the_disc_copy():
    r = run("lantern_uhd_crf22", "lantern_uhd_remux")
    assert r.verdict == "downgrade" and r.confidence == "high"
    assert grade(r, "fidelity") == -2 and grade(r, "audio") == 0 and grade(r, "resolution") == 0
    assert "CRF 22" in r.headline
    fidelity = next(f for f in r.findings if f.key == "fidelity")
    assert "grain" in fidelity.text and "SAO" in fidelity.text
    assert {"loses_commentary", "loses_subtitles", "loses_forced_subtitles"} <= set(r.flags)


def test_crf11_encode_with_the_same_atmos_track_is_equal_but_smaller():
    r = run("lantern_uhd_crf11", "lantern_uhd_remux")
    assert r.verdict == "equal_smaller" and r.confidence == "high"
    assert grade(r, "fidelity") == 0 and grade(r, "audio") == 0 and grade(r, "hdr") == 0
    assert "saves 34" in r.headline
    assert r.size_delta < -30e9
    assert "dv_layer_dropped" in r.flags, "dual layer became single layer: noted, not graded"
    assert not any(f.startswith("loses_") for f in r.flags)


def test_equal_encode_that_drops_commentary_and_subtitles_says_so():
    r = run("lantern_uhd_crf11_stripped", "lantern_uhd_remux")
    assert r.verdict == "equal_smaller"
    assert {"loses_commentary", "loses_subtitles", "loses_chapters"} <= set(r.flags)
    assert "commentary" in r.headline and "subtitles in 9 languages" in r.headline


def test_1080p_with_lossy_sound_against_a_4k_disc_copy_is_a_downgrade():
    r = run("meridian_1080_webdl", "meridian_uhd_remux")
    assert r.verdict == "downgrade" and r.confidence == "high"
    assert grade(r, "resolution") == -2 and grade(r, "hdr") == -2 and grade(r, "audio") == -2
    assert not any(f.key == "fidelity" for f in r.findings), "different resolution: bitrates are not compared"


def test_a_cut_two_minutes_longer_is_a_different_cut():
    r = run("parade_extended", "parade_theatrical")
    assert r.verdict == "different_cut" and "different_cut" in r.flags
    assert "2 min 04 s longer" in r.headline
    assert r.quality_verdict == "sidegrade"
    back = run("parade_theatrical", "parade_extended")
    assert back.verdict == "different_cut" and "shorter" in back.headline


# ---- more verdicts -----------------------------------------------------------------------

def test_real_4k_disc_copy_over_1080p_is_a_real_upgrade():
    r = run("harbour_2160_remux", "harbour_1080_remux")
    assert r.verdict == "real_upgrade" and r.confidence == "high"
    assert grade(r, "resolution") == 2 and grade(r, "hdr") == 2 and grade(r, "audio") == 1
    assert "bigger" in r.headline


def test_4k_in_name_only_gets_no_credit_for_resolution():
    r = run("harbour_2160_starved", "harbour_1080_remux")
    assert r.verdict == "downgrade"
    assert grade(r, "resolution") == 0 and grade(r, "fidelity") == -2
    assert "too little data" in next(f.text for f in r.findings if f.key == "resolution")


def test_forum_case_small_reencode_replacing_a_streaming_copy():
    r = run("series_small_reencode_2160", "series_webdl_2160", kind="episode")
    assert r.verdict == "downgrade"
    assert "in name only" in r.headline


def test_stereo_replacing_surround_is_a_downgrade_and_the_reverse_an_upgrade():
    assert run("series_stereo_1080", "series_surround_1080", kind="episode").verdict == "downgrade"
    assert run("series_surround_1080", "series_stereo_1080", kind="episode").verdict == "real_upgrade"


def test_adding_dolby_vision_alone_is_a_small_upgrade():
    r = run("meridian_uhd_dv_webdl", "meridian_uhd_hdr10_webdl")
    assert r.verdict == "real_upgrade" and "small" in r.headline and grade(r, "hdr") == 1
    back = run("meridian_uhd_hdr10_webdl", "meridian_uhd_dv_webdl")
    assert back.verdict == "downgrade" and "slight" in back.headline


def test_dolby_vision_without_fallback_is_flagged_not_rewarded():
    r = run("meridian_uhd_dv_profile5", "meridian_uhd_hdr10_webdl")
    assert grade(r, "hdr") == 0 and "dv_no_fallback" in r.flags and r.verdict == "sidegrade"


def test_gaining_4k_but_losing_lossless_sound_is_a_trade_off():
    r = run("no_bitrate_anywhere", "harbour_1080_remux")
    assert r.verdict == "sidegrade" and "trade-off" in r.headline
    assert r.confidence == "medium", "the bitrate had to be estimated, so never high"
    assert "bitrate_estimated" in r.flags


def test_losing_lossless_sound_outweighs_gaining_dolby_vision():
    r = run("meridian_uhd_dv_lossy_encode", "meridian_uhd_remux")
    assert r.verdict == "downgrade" and "It does gain" in r.headline


def test_good_but_not_transparent_encode_is_a_sidegrade_when_smaller():
    r = run("harbour_1080_x264_crf17", "harbour_1080_remux")
    assert r.verdict == "sidegrade" and grade(r, "fidelity") == -1 and "CRF 17" in r.headline


def test_disc_copy_replacing_a_near_transparent_encode_is_only_a_small_gain():
    r = run("lantern_uhd_remux", "lantern_uhd_crf11")
    assert r.verdict == "real_upgrade" and grade(r, "fidelity") == 1
    assert "near-transparent" in next(f.text for f in r.findings if f.key == "fidelity")


def test_missing_original_language_is_caught():
    r = run("foreign_dub_only_2160", "foreign_remux_fra_eng", original_language="fra")
    assert grade(r, "audio") == -2 and "original-language" in r.headline
    assert {"loses_audio_language", "loses_forced_subtitles"} <= set(r.flags)
    # Without knowing the original language the dub looks like a plain audio upgrade.
    assert grade(run("foreign_dub_only_2160", "foreign_remux_fra_eng"), "audio") == 1


def test_languages_setting_limits_which_lost_tracks_count():
    everything = run("lantern_uhd_crf22", "lantern_uhd_remux")
    english = run("lantern_uhd_crf22", "lantern_uhd_remux", languages=("eng",))
    assert "loses_subtitles" in everything.flags and "loses_subtitles" not in english.flags
    assert "loses_forced_subtitles" in english.flags and "loses_commentary" in english.flags


def test_pal_speed_up_is_flagged_both_ways():
    r = run("parade_pal_dvd", "parade_ntsc_dvd")
    assert "pal_speedup" in r.flags and r.verdict != "different_cut" and "PAL" in r.headline
    back = run("parade_ntsc_dvd", "parade_pal_dvd")
    assert "different_cut" not in back.flags and grade(back, "runtime") == 1


def test_same_file_again_is_nothing_gained():
    r = run("harbour_1080_remux", "harbour_1080_remux")
    assert r.verdict == "sidegrade" and "same file" in r.headline


def test_new_file_with_nothing_to_compare():
    r = run("harbour_1080_remux", None)
    assert r.verdict == "new_file" and not r.findings


# ---- fakes and mislabelled files ---------------------------------------------------------

@pytest.mark.parametrize("name, ctx, words", [
    ("fake_remux_is_encode", {}, "REMUX"),
    ("mislabelled_2160_is_1080", {}, "1920×1080"),
    ("sample_90_seconds", {"listed_runtime": 6120.0}, "sample"),
    ("tiny_fake_2160", {}, "too little data"),
    ("old_windows_media", {}, "old container"),
    ("audio_only", {}, "no video track"),
])
def test_suspicious_files(name, ctx, words):
    r = run(name, None, **ctx)
    assert r.verdict == "suspicious" and r.confidence == "high"
    assert words in r.headline


def test_mislabelled_file_reports_every_problem():
    r = run("mislabelled_2160_is_1080", None)
    assert {p.key for p in r.problems} == {"resolution_mismatch", "hdr_mismatch"}
    assert "1 more problem" in r.headline


def test_listed_runtime_is_not_trusted_for_episodes_or_short_listings():
    assert run("sample_90_seconds", None, listed_runtime=6120.0, kind="episode").verdict == "new_file"
    assert run("sample_90_seconds", None, listed_runtime=300.0).verdict == "new_file"


def test_soft_problems_are_notes_not_verdicts():
    r = run("smoothed_60fps", "harbour_1080_remux")
    assert r.verdict == "downgrade" and "frame-interpolated" in r.headline
    assert [p.hard for p in r.problems] == [False]
    promised = judge(load_facts("meridian_uhd_hdr10_webdl"), None,
                     Context(release_name="Quiet.Meridian.1999.2160p.WEB-DL.HDR.TrueHD.7.1-NOGRP"))
    assert promised.verdict == "new_file" and "TrueHD" in promised.headline


def test_upscale_can_be_made_a_note_by_config():
    rules = merge_rules({"upscale_is_suspicious": False})
    r = judge(load_facts("harbour_2160_ai_upscale"), load_facts("harbour_1080_remux"),
              Context(release_name=RELEASE_NAMES["harbour_2160_ai_upscale"]), rules)
    assert r.verdict == "downgrade" and "upscale" in r.flags


def test_unreadable_new_file_and_unmeasurable_files():
    assert judge(None, None, new_error="The file contains no playable tracks.", new_unreadable=True).verdict == "suspicious"
    assert judge(None, load_facts("harbour_1080_remux"), new_error="ffprobe did not answer.").verdict == "could_not_check"
    r = judge(load_facts("harbour_2160_remux"), None, old_error="the old file was gone.")
    assert r.verdict == "could_not_check" and "looks genuine" in r.headline
    bad = judge(load_facts("tiny_fake_2160"), None, old_error="the old file was gone.")
    assert bad.verdict == "suspicious", "a fake is still a fake when the old file cannot be measured"


# ---- claims ------------------------------------------------------------------------------

def test_release_name_claims():
    c = parse_claims("The.Lantern.Keeper.1974.2160p.UHD.BluRay.REMUX.DV.HDR10+.TrueHD.Atmos.7.1-GRP")
    assert c.resolution == "2160" and c.hdr and c.dv and c.hdr10plus and c.remux
    assert c.audio == {"truehd", "atmos"} and c.upscale is None
    c = parse_claims("Harbour of Glass (2011) [1080p] [BluRay] [DTS-HD MA 5.1]")
    assert c.resolution == "1080" and not c.hdr and not c.remux and c.audio == {"dts-hd ma"}
    assert parse_claims(None).resolution is None and parse_claims("").audio == set()


@pytest.mark.parametrize("text, found", [
    ("Film.2011.2160p.AI.Upscale.x265", True), ("Film 2011 4K AI-Upscaled", True), ("Film.2011.UPSCALED.2160p", True),
    ("Film.2011.2160p.AI.Enhanced", True), ("Film.2011.Upconvert.1080p", True),
    ("Film.2011.2160p.UHD.BluRay.x265", False), ("Rain.Upstairs.2011.1080p", False), ("Paid.in.Full.2002.1080p", False),
])
def test_upscale_markers(text, found):
    assert bool(find_upscale_marker(text)) is found


# ---- properties that must hold for every pair --------------------------------------------

NAMES = [n for n in all_fixture_names() if n != "audio_only"]
OPPOSITE = {"real_upgrade": "downgrade", "downgrade": "real_upgrade"}


@pytest.mark.parametrize("name", all_fixture_names())
def test_a_file_against_itself_is_never_better_or_worse(name):
    f = load_facts(name)
    r = judge(f, f, Context())
    assert r.verdict in ("sidegrade", "suspicious"), r.headline
    assert all(fi.grade in (0, None) for fi in r.findings)


def test_swapping_the_files_flips_upgrade_and_downgrade():
    checked = 0
    for a, b in itertools.combinations(NAMES, 2):
        forward = judge(load_facts(a), load_facts(b), Context())
        backward = judge(load_facts(b), load_facts(a), Context())
        if "suspicious" in (forward.verdict, backward.verdict):
            continue        # judged on the new file alone, so not symmetric by design
        for fwd in forward.findings:
            if fwd.key not in ("resolution", "hdr", "audio"):
                continue
            rev = next(f for f in backward.findings if f.key == fwd.key)
            assert (fwd.grade or 0) == -(rev.grade or 0), (a, b, fwd.key)
        if forward.quality_verdict in OPPOSITE:
            # A good encode replacing a bigger source may fairly be called a sidegrade (smaller,
            # slightly lower quality), so the reverse of an upgrade is a downgrade or a sidegrade.
            # A transparent encode replacing a bigger source is "equal, and smaller".
            allowed = {"real_upgrade": ("downgrade", "sidegrade", "equal_smaller"), "downgrade": ("real_upgrade", "sidegrade")}
            assert backward.quality_verdict in allowed[forward.quality_verdict], (a, b)
            assert backward.quality_verdict != forward.quality_verdict, (a, b)
            checked += 1
    assert checked > 100


def test_every_pair_gives_a_known_verdict_and_a_headline():
    for a, b in itertools.permutations(all_fixture_names(), 2):
        r = judge(load_facts(a), load_facts(b), Context(release_name=RELEASE_NAMES.get(a)))
        assert r.verdict in VERDICTS and r.headline and r.confidence in ("high", "medium", "low")
        assert r.headline.startswith(VERDICTS[r.verdict])
        assert fact_rows(load_facts(a), load_facts(b))


def _damage(node, rng):
    """Randomly remove or corrupt parts of an ffprobe answer."""
    if isinstance(node, dict):
        for key in list(node):
            roll = rng.random()
            if roll < 0.12:
                del node[key]
            elif roll < 0.20:
                node[key] = rng.choice([None, "", "N/A", -1, [], {}, "0/0", "x" * 40])
            else:
                _damage(node[key], rng)
    elif isinstance(node, list):
        for item in node:
            _damage(item, rng)


def test_damaged_input_never_crashes_the_engine():
    rng = random.Random(20261222)
    names = all_fixture_names()
    for _ in range(3000):
        a, b = copy.deepcopy(load_raw(rng.choice(names))), copy.deepcopy(load_raw(rng.choice(names)))
        _damage(a, rng)
        _damage(b, rng)
        result = judge(facts_from_raw(a), facts_from_raw(b), Context(release_name=rng.choice(list(RELEASE_NAMES.values()))))
        assert result.verdict in VERDICTS and result.headline


# ---- rules -------------------------------------------------------------------------------

def test_rules_can_be_overridden_and_mistakes_are_refused():
    rules = merge_rules({"different_cut_seconds": 200, "crf_same_max": {"2160": 20}})
    assert rules["different_cut_seconds"] == 200 and rules["crf_same_max"]["2160"] == 20
    assert rules["crf_same_max"]["1080"] == DEFAULT_RULES["crf_same_max"]["1080"]
    assert DEFAULT_RULES["different_cut_seconds"] == 45, "the defaults themselves must not change"
    longer = judge(load_facts("parade_extended"), load_facts("parade_theatrical"), Context(), rules)
    assert longer.verdict != "different_cut"
    for bad in ({"no_such_rule": 1}, {"different_cut_seconds": "long"}, {"crf_same_max": 3},
                {"upscale_is_suspicious": "yes"}, {"stats_size_tolerance": [1]}, ["a"]):
        with pytest.raises(RulesError):
            merge_rules(bad)
