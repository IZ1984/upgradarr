import os
"""The Settings page: what is chosen on screen is what runs, and it survives a restart."""
import json
import re

import pytest

from conftest import make_engine
from upgradarr import settings
from upgradarr.config import ConfigError
from upgradarr.web import create_app


def app_for(tmp_path, **options):
    engine, _fake, _analyser, cfg = make_engine(**options)
    cfg.data_dir = str(tmp_path)
    web = create_app(engine, cfg).test_client()
    page = web.get("/settings").get_data(as_text=True)
    token = re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)
    return engine, cfg, web, token


def form(token, **changes):
    data = {"csrf": token, "mode": "hold", "queue_check_minutes": "7", "languages": "en, fr", "hold_on": ["downgrade", "sidegrade"],
            "hold_replacements": "on", "manual_override": "on", "app_count": "2", "app0_name": "radarr", "app0_type": "radarr",
            "app0_url": "http://radarr.test:1234", "app0_key": "", "app1_name": "", "app1_url": ""}
    data.update(changes)
    return data


def test_saving_takes_effect_at_once_and_is_kept(tmp_path):
    engine, cfg, web, token = app_for(tmp_path)
    page = web.post("/settings", data=form(token)).get_data(as_text=True)
    assert "Saved. It is in use now." in page
    assert (cfg.mode, cfg.dry_run, cfg.hold_replacements, cfg.queue_check_minutes) == ("hold", False, True, 7)
    assert cfg.languages == ["en", "fr"] and cfg.hold_on == ["downgrade", "sidegrade"] and engine.cfg is cfg
    saved = settings.read(str(tmp_path))
    again = settings.build(make_engine()[3], saved)                  # what a restart would do
    assert again.mode == "hold" and again.instances[0].api_key == "test-key"


def test_a_saved_key_is_never_sent_to_the_page_or_to_a_new_address(tmp_path):
    _engine, cfg, web, token = app_for(tmp_path)
    assert "test-key" not in web.get("/settings").get_data(as_text=True)
    assert "test-key" not in web.post("/settings", data=form(token)).get_data(as_text=True)
    assert cfg.instances[0].api_key == "test-key", "empty box keeps it"
    web.post("/settings", data=form(token, app0_url="http://elsewhere.test:9"))
    assert cfg.instances[0].api_key == "" and "test-key" not in (tmp_path / "settings.json").read_text()


def test_apps_can_be_added_and_disconnected(tmp_path):
    _engine, cfg, web, token = app_for(tmp_path)
    web.post("/settings", data=form(token, app1_name="sonarr", app1_type="sonarr", app1_url="http://sonarr.test:8989", app1_key="abc"))
    assert [i.name for i in cfg.instances] == ["radarr", "sonarr"] and cfg.instances[1].api_key == "abc"
    web.post("/settings", data=form(token, app0_delete="on"))
    assert cfg.instances == []


def test_a_wrong_value_saves_nothing(tmp_path):
    _engine, cfg, web, token = app_for(tmp_path)
    page = web.post("/settings", data=form(token, app0_url="ftp://nope")).get_data(as_text=True)
    assert "Nothing was saved." in page and cfg.mode == "report" and not (tmp_path / "settings.json").exists()


def test_the_delete_folder_can_be_switched_off_and_on_but_never_chosen_on_screen(tmp_path):
    _engine, cfg, web, token = app_for(tmp_path, delete_rejected_from=["/downloads/complete"])
    web.post("/settings", data=form(token, delete_rejected_from="/movies"))
    assert cfg.delete_rejected_from == []
    web.post("/settings", data=form(token, delete_rejected="on", delete_rejected_from="/movies"))
    assert cfg.delete_rejected_from == ["/downloads/complete"]
    _e, plain, web2, token2 = app_for(tmp_path / "none")
    web2.post("/settings", data=form(token2, delete_rejected="on"))
    assert plain.delete_rejected_from == []


def test_saving_needs_the_page_token_and_a_damaged_file_is_ignored(tmp_path):
    _engine, cfg, web, _token = app_for(tmp_path)
    assert web.post("/settings", data=form("wrong")).status_code == 403 and cfg.mode == "report"
    (tmp_path / "settings.json").write_text("{not json")
    assert settings.read(str(tmp_path)) == {}
    with pytest.raises(ConfigError):
        settings.build(cfg, {"mode": "delete-everything"})


def test_the_bitrate_slider_decides_what_counts_as_more_picture():
    from upgradarr.judge import _ratio_grade
    from upgradarr.rules import DEFAULT_RULES, with_bitrate_percent
    assert with_bitrate_percent(DEFAULT_RULES, 20) is DEFAULT_RULES
    any_change = with_bitrate_percent(DEFAULT_RULES, 0)
    assert [_ratio_grade(r, any_change) for r in (0.5, 0.876, 1.0, 1.05, 1.6)] == [-2, -1, 0, 1, 2]
    assert _ratio_grade(0.876, DEFAULT_RULES) == 0


def test_no_password_boxes_and_a_sabnzbd_address_without_http_is_accepted():
    from werkzeug.datastructures import MultiDict
    from upgradarr import settings
    from upgradarr.config import Config
    page = open(os.path.join(os.path.dirname(settings.__file__), "templates", "settings.html"), encoding="utf-8").read()
    assert 'type="password"' not in page
    assert settings.from_form(Config(), MultiDict({"sabnzbd_url": "10.0.0.2:8080"}))["sabnzbd_url"] == "http://10.0.0.2:8080"
