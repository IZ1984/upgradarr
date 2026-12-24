"""Shared test helpers: fixture loading, a fake Radarr/Sonarr, and an engine wired to both."""

from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.parse
from typing import Any

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)

from upgradarr.arr import ArrClient  # noqa: E402
from upgradarr.config import Config, InstanceConfig  # noqa: E402
from upgradarr.facts import MediaFacts  # noqa: E402
from upgradarr.probe import Analysis, ProbeError, facts_from_raw  # noqa: E402
from upgradarr.service import Engine  # noqa: E402
from upgradarr.store import Store  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "ffprobe")


def load_raw(name: str) -> dict[str, Any]:
    with open(os.path.join(FIXTURES, f"{name}.json"), encoding="utf-8") as handle:
        return json.load(handle)


def load_facts(name: str) -> MediaFacts:
    return facts_from_raw(load_raw(name), path=f"/fixtures/{name}.mkv")


def all_fixture_names() -> list[str]:
    return sorted(f[:-5] for f in os.listdir(FIXTURES) if f.endswith(".json"))


class FakeResponse(io.BytesIO):
    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class FakeArr:
    """Stands in for Radarr or Sonarr. Records every request so tests can check what was sent."""

    def __init__(self, kind: str = "radarr", version: str = "7.0.3.10918"):
        self.kind = kind
        self.version = version
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.queue: list[dict[str, Any]] = []
        self.movies: dict[int, dict[str, Any]] = {}
        self.episodes: dict[int, dict[str, Any]] = {}
        self.episode_files: dict[int, dict[str, Any]] = {}
        self.series: dict[int, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.recycle_bin = "/media/.recycle"
        self.disks: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.download_config: dict[str, Any] = {"id": 1, "autoRedownloadFailed": True}
        self.manualimport_params: dict[str, str] = {}
        self.manualimport_answer: Any = None
        self.down = False
        self.fail_writes = False

    @property
    def writes(self) -> list[tuple[str, str, dict[str, str], Any]]:
        return [c for c in self.calls if c[0] != "GET"]

    def opener(self, request: Any, timeout: float = 0) -> FakeResponse:
        split = urllib.parse.urlsplit(request.full_url)
        path = split.path.replace("/api/v3/", "", 1)
        params = dict(urllib.parse.parse_qsl(split.query))
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        method = request.get_method()
        if split.path == "/initialize.json":
            self.key_lookups = getattr(self, "key_lookups", 0) + 1
            if self.down:
                raise urllib.error.URLError("connection refused")
            return FakeResponse(json.dumps({"apiKey": "test-key", "urlBase": ""}).encode("utf-8"))
        assert request.get_header("X-api-key") == "test-key", "the API key header must be sent"
        self.calls.append((method, path, params, body))
        if self.down:
            raise urllib.error.URLError("connection refused")
        if method != "GET" and self.fail_writes:
            raise urllib.error.HTTPError(request.full_url, 500, "boom", None, None)  # type: ignore[arg-type]
        return FakeResponse(json.dumps(self._answer(method, path, params)).encode("utf-8"))

    def _answer(self, method: str, path: str, params: dict[str, str]) -> Any:
        if path == "system/status":
            return {"appName": self.kind.capitalize(), "version": self.version}
        if path == "diskspace":
            return self.disks
        if path == "config/mediamanagement":
            return {"recycleBin": self.recycle_bin, "recycleBinCleanupDays": 7}
        if path == "queue":
            return {"page": 1, "records": self.queue}
        if path == "history":
            return {"records": [h for h in self.history if h.get("downloadId") == params.get("downloadId")]}
        if path == "manualimport":
            self.manualimport_params = dict(params)
            if self.manualimport_answer is not None:
                return self.manualimport_answer(method, path, params)
            if "movieId" in params or "seriesId" in params:
                # What the real apps do: with a title id they list the LIBRARY's files, not the download's.
                return [{"path": "/media/films/library-file.mkv", "movie": {"id": 7}, "size": 1,
                         "quality": {"quality": {"id": 31}}, "languages": [{"id": 1}]}]
            return self.candidates
        if path == "config/downloadclient":
            return self.download_config
        if path == "command":
            return self.commands
        for prefix, table in (("movie/", self.movies), ("episodefile/", self.episode_files),
                              ("episode/", self.episodes), ("series/", self.series)):
            if path.startswith(prefix):
                key = int(path[len(prefix):])
                if key not in table:
                    raise urllib.error.HTTPError("x", 404, "not found", None, None)  # type: ignore[arg-type]
                return table[key]
        return {}


class FakeMediaInfo:
    """Stands in for the MediaInfo program. Not installed, until a test gives it reports."""

    def __init__(self) -> None:
        self.reports: dict[str, dict[str, Any]] = {}      # end of path -> {"text": ..., "summary": {...}}
        self.installed = False
        self.seen: list[str] = []

    def __call__(self, path: str) -> dict[str, Any]:
        from upgradarr.mediainfo import MediaInfoError
        if not self.installed:
            raise MediaInfoError("MediaInfo is not installed.", "not_installed")
        self.seen.append(path)
        normal = path.replace("\\", "/")
        for known, report in self.reports.items():
            if normal.endswith(known):
                if "error" in report:
                    raise MediaInfoError(report["error"])
                return report
        raise MediaInfoError("The file was not there to read.", "no_file")


class FakeAnalyser:
    """Stands in for ffprobe: maps a path to one of the fixtures."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.errors: dict[str, ProbeError] = {}
        self.seen: list[str] = []

    def __call__(self, path: str) -> Analysis:
        self.seen.append(path)
        normal = path.replace("\\", "/")
        for known, error in self.errors.items():
            if normal.endswith(known):
                raise error
        for known, name in self.files.items():
            if normal.endswith(known):
                raw = load_raw(name)
                return Analysis(facts_from_raw(raw, path=path), raw)
        raise ProbeError("the file is not where it was expected. Check the folder mappings.")


def make_engine(mode: str = "report", dry_run: bool = True, kind: str = "radarr", **overrides: Any):
    """Return (engine, fake app, fake analyser, config)."""
    cfg = Config(mode=mode, dry_run=dry_run, auth_enabled=False, hook_timeout=30, **overrides)
    instance = InstanceConfig(name=kind, type=kind, url=f"http://{kind}.test:1234", api_key="test-key")
    cfg.instances.append(instance)
    fake = FakeArr(kind, "7.0.3.10918" if kind == "radarr" else "4.0.20.3204")
    analyser = FakeAnalyser()
    sent: list[dict[str, Any]] = []
    engine = Engine(cfg, Store(":memory:"), analyse=analyser,
                    clients={kind: ArrClient(instance, allow_writes=cfg.can_write, opener=fake.opener)},
                    notifier=lambda _cfg, check: sent.append(check), mediainfo=FakeMediaInfo())
    engine.mediainfo = engine._mediainfo  # type: ignore[attr-defined]
    engine.sent = sent  # type: ignore[attr-defined]
    return engine, fake, analyser, cfg


@pytest.fixture
def facts():
    return load_facts
