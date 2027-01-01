"""Reads config.yml and environment variables into one checked Config object."""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Mapping

import yaml

from . import APP_SLUG
from .judge import VERDICTS
from .probe import ProbeSettings
from .rules import RulesError, merge_rules

MODES = ("report", "hold", "reject")
ENV_PREFIX = APP_SLUG.upper() + "_"
KNOWN_FLAGS = {
    "loses_commentary", "loses_audio_language", "loses_subtitles", "loses_forced_subtitles", "loses_chapters",
    "pal_speedup", "dv_no_fallback", "dv_layer_dropped", "upscale", "bitrate_estimated", "stats_untrusted",
}


class ConfigError(ValueError):
    """The configuration is wrong. The message is written for the person who has to fix it."""


@dataclass
class InstanceConfig:
    name: str
    type: str                       # "radarr" or "sonarr"
    url: str
    api_key: str = field(repr=False, default="")      # empty means: read it from the app itself
    path_maps: list[tuple[str, str]] = field(default_factory=list)
    timeout: int = 30


@dataclass
class Config:
    mode: str = "report"
    dry_run: bool = True
    manual_override: bool = False
    queue_check_minutes: int = 5
    hold_on: list[str] = field(default_factory=lambda: ["downgrade", "suspicious", "different_cut"])
    hold_on_flags: list[str] = field(default_factory=list)
    hold_replacements: bool = False
    delete_rejected_from: list[str] = field(default_factory=list)
    empty_bins_in: list[str] = field(default_factory=list)    # recycle bins that may be emptied from the screen
    reject_on: list[str] = field(default_factory=lambda: ["suspicious"])
    suspicious_tag: str = ""        # optional: the Radarr tag for films whose file is suspicious
    sabnzbd_url: str = ""           # optional: lets a decision clear the download from SABnzbd's history
    sabnzbd_api_key: str = ""
    languages: list[str] = field(default_factory=list)
    bitrate_percent: int = 20       # how much more or less video bitrate counts as better or worse
    prefer_groups: list[str] = field(default_factory=list)    # release groups, best first
    prefer_words: list[str] = field(default_factory=list)     # words in the name, most important first
    avoid_words: list[str] = field(default_factory=list)
    instances: list[InstanceConfig] = field(default_factory=list)
    download_path_maps: list[tuple[str, str]] = field(default_factory=list)
    rules: dict[str, Any] = field(default_factory=lambda: merge_rules(None))
    probe: ProbeSettings = field(default_factory=ProbeSettings)
    host: str = "0.0.0.0"
    port: int = 7373
    auth_enabled: bool = True
    auth_skip_local: bool = False
    username: str = APP_SLUG
    password: str = field(repr=False, default="")
    data_dir: str = "/config"
    hook_timeout: int = 600
    keep_checks: int = 5000
    notify_webhook_url: str = field(repr=False, default="")
    notify_discord_url: str = field(repr=False, default="")
    notify_phone_url: str = field(repr=False, default="")
    notify_on: list[str] = field(default_factory=lambda: ["downgrade", "suspicious", "different_cut"])

    def instance(self, name: str) -> InstanceConfig | None:
        return next((i for i in self.instances if i.name == name), None)

    @property
    def acts(self) -> bool:
        """True only when Upgradarr is allowed to change anything in Radarr or Sonarr."""
        return self.mode in ("hold", "reject") and not self.dry_run

    @property
    def can_write(self) -> bool:
        """True when a request that changes something may be sent to Radarr or Sonarr at all:
        either Upgradarr acts by itself (hold/reject, live) or the user may press a button."""
        return self.acts or self.manual_override


def map_path(path: str, maps: list[tuple[str, str]]) -> str:
    """Translate a path from another container's view into this one's. Longest matching prefix wins."""
    if not path:
        return path
    normal = path.replace("\\", "/")
    best: tuple[str, str] | None = None
    for source, target in maps:
        src = source.replace("\\", "/").rstrip("/")
        if normal == src or normal.startswith(src + "/"):
            if best is None or len(src) > len(best[0]):
                best = (src, target.replace("\\", "/").rstrip("/"))
    if best is None:
        return path
    return best[1] + normal[len(best[0]):]


def _bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true or false, not “{value}”.")


def _int(value: Any, name: str, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must be a whole number, not “{value}”.") from None
    if not low <= number <= high:
        raise ConfigError(f"{name} must be between {low} and {high}.")
    return number


def _folder_list(value: Any, name: str) -> list[str]:
    """Folders, as a list or as one comma-separated line. Each must be a full path and not a whole drive."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{name} must be a list of folders.")
    folders = []
    for item in value:
        folder = item.strip().replace("\\", "/").rstrip("/")
        parts = [p for p in folder.split("/") if p and not p.endswith(":")]
        if not (folder.startswith("/") or re.match(r"^[A-Za-z]:/", folder)) or not parts or ".." in parts:
            raise ConfigError(f"{name}: “{item}” must be the full path of a folder, and not a whole drive.")
        folders.append(folder)
    return folders


def _words(value: Any) -> list[str]:
    """A list of names as typed: capitals are kept, because they are shown back."""
    items = value.split(",") if isinstance(value, str) else value or []
    return [word for word in (str(item).strip() for item in items) if word][:100]


def _str_list(value: Any, name: str, allowed: set[str] | None = None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [part for part in re.split(r"[,\s]+", value) if part]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{name} must be a list of words.")
    items = [v.strip().lower() for v in value]
    if allowed is not None:
        bad = [v for v in items if v not in allowed]
        if bad:
            raise ConfigError(f"{name}: “{bad[0]}” is not known. Allowed: {', '.join(sorted(allowed))}.")
    return items


def _maps(value: Any, name: str) -> list[tuple[str, str]]:
    if not value:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{name} must be a list of from/to pairs.")
    out = []
    for item in value:
        if not isinstance(item, dict) or not item.get("from") or not item.get("to"):
            raise ConfigError(f"{name}: each entry needs a “from” and a “to” folder.")
        out.append((str(item["from"]), str(item["to"])))
    return out


def load_config(path: str | None = None, env: Mapping[str, str] | None = None) -> Config:
    """Build the configuration from a YAML file (optional) and environment variables (which win)."""
    env = os.environ if env is None else env
    data: dict[str, Any] = {}
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as handle:
                loaded = yaml.safe_load(handle)
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path} is not valid YAML: {exc}") from None
        if loaded is not None and not isinstance(loaded, dict):
            raise ConfigError(f"{path} must contain settings as “name: value” lines.")
        data = loaded or {}

    def setting(key: str, default: Any = None) -> Any:
        return env.get(ENV_PREFIX + key.upper(), data.get(key, default))

    cfg = Config()
    cfg.mode = str(setting("mode", "report")).strip().lower()
    if cfg.mode not in MODES:
        raise ConfigError(f"mode must be one of {', '.join(MODES)}, not “{cfg.mode}”.")
    cfg.dry_run = _bool(setting("dry_run", True), "dry_run")
    cfg.manual_override = _bool(setting("manual_override", False), "manual_override")
    cfg.queue_check_minutes = _int(setting("queue_check_minutes", 5), "queue_check_minutes", 0, 1440)
    verdicts = set(VERDICTS) - {"could_not_check", "new_file", "real_upgrade"}
    cfg.hold_on = _str_list(setting("hold_on", cfg.hold_on), "hold_on", verdicts)
    cfg.reject_on = _str_list(setting("reject_on", cfg.reject_on), "reject_on", verdicts)
    cfg.hold_on_flags = _str_list(setting("hold_on_flags", []), "hold_on_flags", KNOWN_FLAGS)
    cfg.hold_replacements = _bool(setting("hold_replacements", False), "hold_replacements")
    cfg.delete_rejected_from = _folder_list(setting("delete_rejected_from", []), "delete_rejected_from")
    cfg.empty_bins_in = _folder_list(setting("empty_bins_in", []), "empty_bins_in")
    cfg.notify_on = _str_list(setting("notify_on", cfg.notify_on), "notify_on", set(VERDICTS))
    cfg.languages = _str_list(setting("languages", []), "languages")
    for name in ("prefer_groups", "prefer_words", "avoid_words"):
        setattr(cfg, name, _words(setting(name, [])))
    cfg.bitrate_percent = _int(setting("bitrate_percent", 20), "bitrate_percent", 0, 50)
    cfg.suspicious_tag = str(setting("suspicious_tag", "") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9-]*", cfg.suspicious_tag):
        raise ConfigError("suspicious_tag may only contain the letters a-z, digits and -.")
    cfg.sabnzbd_url = str(setting("sabnzbd_url", "") or "").strip().rstrip("/")
    cfg.sabnzbd_api_key = str(setting("sabnzbd_api_key", "") or "").strip()
    cfg.download_path_maps = _maps(data.get("download_path_maps"), "download_path_maps")
    try:
        cfg.rules = merge_rules(data.get("rules"))
    except RulesError as exc:
        raise ConfigError(f"rules: {exc}") from None

    cfg.host = str(setting("host", cfg.host))
    cfg.port = _int(setting("port", cfg.port), "port", 1, 65535)
    cfg.data_dir = str(setting("data_dir", cfg.data_dir))
    cfg.hook_timeout = _int(setting("hook_timeout", cfg.hook_timeout), "hook_timeout", 10, 3600)
    cfg.keep_checks = _int(setting("keep_checks", cfg.keep_checks), "keep_checks", 100, 1_000_000)
    cfg.auth_enabled = _bool(setting("auth_enabled", True), "auth_enabled")
    cfg.auth_skip_local = _bool(setting("auth_skip_local", False), "auth_skip_local")
    cfg.username = str(setting("username", cfg.username))
    cfg.password = str(setting("password", "") or "")
    cfg.notify_webhook_url = str(setting("notify_webhook_url", "") or "")
    cfg.notify_discord_url = str(setting("notify_discord_url", "") or "")
    cfg.notify_phone_url = str(setting("notify_phone_url", "") or "")
    cfg.probe = ProbeSettings(
        ffprobe=str(setting("ffprobe", "ffprobe")),
        timeout=_int(setting("ffprobe_timeout", 120), "ffprobe_timeout", 5, 3600),
        scan_bytes=_int(setting("scan_megabytes", 32), "scan_megabytes", 0, 1024) * 1024 * 1024,
        mediainfo="" if str(setting("mediainfo", "mediainfo")).strip().lower() in ("", "off", "false", "no", "none")
        else str(setting("mediainfo", "mediainfo")).strip(),
    )

    raw_instances = data.get("instances") or []
    if not isinstance(raw_instances, list):
        raise ConfigError("instances must be a list.")
    by_name: dict[str, dict[str, Any]] = {}
    for item in raw_instances:
        if not isinstance(item, dict) or not item.get("name"):
            raise ConfigError("each entry under instances needs a name.")
        by_name[str(item["name"]).lower()] = dict(item)
    # Instances may also be set, or completed, entirely from the environment:
    # UPGRADARR_INSTANCE_<NAME>_URL, _API_KEY and _TYPE.
    for key, value in env.items():
        match = re.match(rf"^{ENV_PREFIX}INSTANCE_([A-Z0-9]+)_(URL|API_KEY|TYPE)$", key)
        if match:
            by_name.setdefault(match.group(1).lower(), {"name": match.group(1).lower()})[match.group(2).lower()] = value

    for name, item in by_name.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", name):
            raise ConfigError(f"instance name “{name}” may only use letters, digits and dashes.")
        kind = str(item.get("type") or ("sonarr" if "sonarr" in name else "radarr")).lower()
        if kind not in ("radarr", "sonarr"):
            raise ConfigError(f"instance {name}: type must be radarr or sonarr.")
        url = str(item.get("url") or "").rstrip("/")
        if not re.match(r"^https?://[^\s/]+", url):
            raise ConfigError(f"instance {name}: url must start with http:// or https://")
        api_key = str(item.get("api_key") or "").strip()
        if not api_key:
            raise ConfigError(f"instance {name}: the API key is missing. Copy it from Settings → General in the app, "
                              "or write “auto” to let Upgradarr read it from the app.")
        if api_key.lower() == "auto":
            api_key = ""
        cfg.instances.append(InstanceConfig(
            name=name, type=kind, url=url, api_key=api_key,
            path_maps=_maps(item.get("path_maps"), f"instance {name} path_maps"),
            timeout=_int(item.get("timeout", 30), f"instance {name} timeout", 1, 600),
        ))
    return cfg


def ensure_password(cfg: Config) -> bool:
    """Make sure there is a password. Returns True when a new one was generated and saved."""
    if cfg.password or not cfg.auth_enabled:
        return False
    secret_file = os.path.join(cfg.data_dir, "password.txt")
    if os.path.exists(secret_file):
        with open(secret_file, encoding="utf-8") as handle:
            cfg.password = handle.read().strip()
        if cfg.password:
            return False
    cfg.password = secrets.token_urlsafe(18)
    os.makedirs(cfg.data_dir, exist_ok=True)
    descriptor = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(cfg.password + "\n")
    return True
