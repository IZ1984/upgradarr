from upgradarr import preferences


def grade(new, old, groups=(), words=(), avoid=()):
    return preferences.compare(new, old, groups, words, avoid)[0]


def test_groups_are_ranked_and_a_listed_one_beats_an_unlisted_one():
    ranked = ("GOODGRP", "OKGRP")
    assert grade("Film.2160p-GOODGRP", "Film (2020) - OKGRP.mkv", ranked) == 1
    assert grade("Film.2160p-OKGRP", "Film (2020) - GOODGRP.mkv", ranked) == -1
    assert grade("Film.2160p-OKGRP", "Film-OTHER.mkv", ranked) == 1
    assert grade("Film-OKGRPX", "Film-OTHER.mkv", ranked) == 0


def test_unwanted_words_come_first_then_groups_then_words():
    assert grade("Film.HDTS-GOODGRP", "Film-OTHER", ("GOODGRP",), avoid=("HDTS",)) == -1
    assert grade("Film.BluRay-X", "Film.WEB-X", words=("BluRay",)) == 1
    assert grade("Film.DV.HDR10+-X", "Film.DV-X", words=("DV HDR10+",)) == 1
    assert grade("Film-A", None, ("A",)) == 0


def test_a_preference_settles_a_close_call_but_is_never_grounds_to_reject():
    from conftest import load_facts, make_engine
    from upgradarr.judge import Context, judge
    from upgradarr.service import decide_action

    film = load_facts("harbour_1080_remux")
    taste = {"prefer_groups": ("GOODGRP",), "old_name": "Film - GOODGRP.mkv"}
    worse = judge(film, film, Context(release_name="Film-OTHER", **taste))
    assert worse.verdict == "downgrade" and "preference_decided" in worse.flags
    assert any(f.key == "preference" for f in worse.findings)
    better = judge(film, film, Context(release_name="Film-GOODGRP", prefer_groups=("GOODGRP",), old_name="Film-OTHER"))
    assert better.verdict == "real_upgrade"

    cfg = make_engine()[3]
    cfg.mode, cfg.reject_on, cfg.hold_on = "reject", ["downgrade"], ["downgrade"]
    assert decide_action(worse, cfg) == "hold"


def test_a_preference_does_not_outweigh_a_clearly_worse_picture():
    from conftest import load_facts
    from upgradarr.judge import Context, judge

    r = judge(load_facts("lantern_uhd_crf22"), load_facts("lantern_uhd_remux"),
              Context(release_name="Film-GOODGRP", prefer_groups=("GOODGRP",), old_name="Film-OTHER"))
    assert r.verdict == "downgrade" and "preference_decided" not in r.flags


def test_the_boxes_are_saved_from_the_settings_page(tmp_path):
    from test_settings import app_for, form

    _engine, cfg, web, token = app_for(tmp_path)
    page = web.post("/settings", data=form(token, prefer_groups="GOODGRP, OKGRP", prefer_words="BluRay",
                                           avoid_words="HDTS")).get_data(as_text=True)
    assert cfg.prefer_groups == ["GOODGRP", "OKGRP"] and cfg.avoid_words == ["HDTS"]
    assert 'value="GOODGRP, OKGRP"' in page
