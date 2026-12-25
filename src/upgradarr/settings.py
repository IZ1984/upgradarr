"""What the Settings page can change.

Saved in settings.json in the config folder and laid over config.yml and the environment, so what
is chosen on screen is what runs. Not changeable on screen, on purpose: the password, who may
sign in, the port, and which folder a rejected download may be deleted from (only on or off).
Saved API keys and notification addresses are never sent back to the page.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
from typing import Any, Mapping

from .config import (KNOWN_FLAGS, MODES, Config, ConfigError, InstanceConfig, _bool, _int, _str_list, _words)
from .judge import VERDICTS

log = logging.getLogger("upgradarr")

FILE_NAME = "settings.json"
JUDGEABLE = [v for v in VERDICTS if v not in ("could_not_check", "new_file", "real_upgrade")]
_SWITCHES = ("dry_run", "hold_replacements", "manual_override")


def settings_path(data_dir: str) -> str:
    return os.path.join(data_dir, FILE_NAME)


def read(data_dir: str) -> dict[str, Any]:
    try:
        with open(settings_path(data_dir), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("settings.json could not be read (%s); using config.yml and the environment only", exc)
        return {}
    return data if isinstance(data, dict) else {}


def write(data_dir: str, data: Mapping[str, Any]) -> None:
    """Only ever writes Upgradarr's own settings file. It can hold API keys, so only its owner may read it."""
    os.makedirs(data_dir, exist_ok=True)
    descriptor = os.open(settings_path(data_dir), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(dict(data), handle, indent=2)


def current(cfg: Config) -> dict[str, Any]:
    """The running settings, in the shape the file uses."""
    return {
        "mode": cfg.mode, "dry_run": cfg.dry_run, "hold_replacements": cfg.hold_replacements,
        "manual_override": cfg.manual_override, "queue_check_minutes": cfg.queue_check_minutes,
        "hold_on": list(cfg.hold_on), "reject_on": list(cfg.reject_on), "hold_on_flags": list(cfg.hold_on_flags),
        "languages": list(cfg.languages), "prefer_groups": list(cfg.prefer_groups),
        "prefer_words": list(cfg.prefer_words), "avoid_words": list(cfg.avoid_words),
        "bitrate_percent": cfg.bitrate_percent, "notify_on": list(cfg.notify_on),
        "delete_rejected": bool(cfg.delete_rejected_from), "mediainfo": bool(cfg.probe.mediainfo),
        "sabnzbd_url": cfg.sabnzbd_url, "sabnzbd_api_key": cfg.sabnzbd_api_key,
        "notify_webhook_url": cfg.notify_webhook_url, "notify_discord_url": cfg.notify_discord_url,
        "notify_phone_url": cfg.notify_phone_url,
        "instances": [{"name": i.name, "type": i.type, "url": i.url, "api_key": i.api_key} for i in cfg.instances],
    }


def build(base: Config, data: Mapping[str, Any]) -> Config:
    """A new Config: `base` (file and environment) with the saved settings on top. Raises ConfigError."""
    cfg = copy.deepcopy(base)
    if "mode" in data:
        cfg.mode = str(data["mode"]).strip().lower()
        if cfg.mode not in MODES:
            raise ConfigError(f"Mode must be one of {', '.join(MODES)}.")
    for name in _SWITCHES:
        if name in data:
            setattr(cfg, name, _bool(data[name], name))
    if "queue_check_minutes" in data:
        cfg.queue_check_minutes = _int(data["queue_check_minutes"], "Minutes between queue checks", 0, 1440)
    if "bitrate_percent" in data:
        cfg.bitrate_percent = _int(data["bitrate_percent"], "Bitrate difference", 0, 50)
    for name, allowed in (("hold_on", set(JUDGEABLE)), ("reject_on", set(JUDGEABLE)),
                          ("hold_on_flags", KNOWN_FLAGS), ("notify_on", set(VERDICTS)), ("languages", None)):
        if name in data:
            setattr(cfg, name, _str_list(data[name], name, allowed))
    for name in ("prefer_groups", "prefer_words", "avoid_words"):
        if name in data:
            setattr(cfg, name, _words(data[name]))
    if "delete_rejected" in data and not _bool(data["delete_rejected"], "delete_rejected"):
        cfg.delete_rejected_from = []          # on screen it can only be switched off or back on
    if "mediainfo" in data:
        cfg.probe.mediainfo = (base.probe.mediainfo or "mediainfo") if _bool(data["mediainfo"], "mediainfo") else ""
    for name in ("notify_webhook_url", "notify_discord_url", "notify_phone_url"):
        if name in data:
            value = str(data[name] or "").strip()
            if value and not re.match(r"^https?://[^\s/]+", value):
                raise ConfigError("A notification address must start with http:// or https://")
            setattr(cfg, name, value)
    if "sabnzbd_url" in data:
        value = str(data["sabnzbd_url"] or "").strip().rstrip("/")
        if value and not re.match(r"^https?://[^\s/]+", value):
            raise ConfigError("SABnzbd: the address must start with http:// or https://")
        cfg.sabnzbd_url = value
    if "sabnzbd_api_key" in data:
        cfg.sabnzbd_api_key = str(data["sabnzbd_api_key"] or "").strip()
    if "instances" in data:
        cfg.instances = _instances(base, data["instances"])
    return cfg


def _instances(base: Config, items: Any) -> list[InstanceConfig]:
    if not isinstance(items, list):
        raise ConfigError("The list of apps is damaged.")
    out: list[InstanceConfig] = []
    for item in items:
        name = str(item.get("name") or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", name):
            raise ConfigError(f"App name “{name}” may only use letters, digits and dashes.")
        if any(i.name == name for i in out):
            raise ConfigError(f"There are two apps called “{name}”.")
        kind = str(item.get("type") or "").lower()
        if kind not in ("radarr", "sonarr"):
            raise ConfigError(f"{name}: choose radarr or sonarr.")
        url = str(item.get("url") or "").strip().rstrip("/")
        if not re.match(r"^https?://[^\s/]+", url):
            raise ConfigError(f"{name}: the address must start with http:// or https://")
        before = base.instance(name)
        out.append(InstanceConfig(name=name, type=kind, url=url, api_key=str(item.get("api_key") or "").strip(),
                                  path_maps=list(before.path_maps) if before else [],
                                  timeout=before.timeout if before else 30))
    return out


def from_form(cfg: Config, form: Any) -> dict[str, Any]:
    """Turn the posted page into the file's shape. `cfg` is what is running now."""
    data: dict[str, Any] = {name: form.get(name) == "on" for name in (*_SWITCHES, "delete_rejected", "mediainfo")}
    data["mode"] = form.get("mode", cfg.mode)
    data["queue_check_minutes"] = form.get("queue_check_minutes", cfg.queue_check_minutes)
    for name in ("hold_on", "reject_on", "hold_on_flags", "notify_on"):
        data[name] = form.getlist(name)
    data["languages"] = form.get("languages", "")
    for name in ("prefer_groups", "prefer_words", "avoid_words"):
        data[name] = form.get(name, ", ".join(getattr(cfg, name)))
    data["bitrate_percent"] = form.get("bitrate_percent", cfg.bitrate_percent)
    for name in ("notify_webhook_url", "notify_discord_url", "notify_phone_url"):     # blank keeps the saved one
        typed = form.get(name, "").strip()
        data[name] = "" if form.get(name + "_clear") == "on" else typed or getattr(cfg, name)
    sab_url = form.get("sabnzbd_url", cfg.sabnzbd_url).strip().rstrip("/")
    if sab_url and "://" not in sab_url:
        sab_url = "http://" + sab_url          # “192.168.1.10:8080” is what people type
    data["sabnzbd_url"] = sab_url
    data["sabnzbd_api_key"] = form.get("sabnzbd_api_key", "").strip() or (
        cfg.sabnzbd_api_key if sab_url == cfg.sabnzbd_url else "")
    apps = []
    for index in range(_int(form.get("app_count", 0), "app_count", 0, 50)):
        name = form.get(f"app{index}_name", "").strip().lower()
        url = form.get(f"app{index}_url", "").strip().rstrip("/")
        if form.get(f"app{index}_delete") == "on" or not (name or url):
            continue
        before = cfg.instance(name)
        typed = form.get(f"app{index}_key", "").strip()
        if typed:
            key = "" if typed.lower() == "auto" else typed
        elif before and before.url == url:
            key = before.api_key
        else:
            key = ""          # a saved key is never sent to a new address
        apps.append({"name": name, "type": form.get(f"app{index}_type", ""), "url": url, "api_key": key})
    data["instances"] = apps
    return data
