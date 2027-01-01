"""The checking service: receives hooks, measures files, records verdicts and, only in the opt-in
modes, asks Radarr or Sonarr to hold or reject a download.

Rule that everything here follows: if anything goes wrong, the import goes ahead and the reason
is recorded. Upgradarr never blocks the library because of its own problem.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import posixpath
import re
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable

from .library import read_library
from .match import MatchError
from .match import candidates as match_candidates
from .match import fix as match_fix
from .picture import PictureError
from .picture import compare as compare_picture
from .picture import measure as measure_picture
from .quality import breakdown
from .rules import with_bitrate_percent
from .arr import ArrClient, ArrError, SabClient
from .cleanup import CleanupRefused, delete_rejected_download
from .config import Config, map_path
from .facts import MediaFacts
from .mediainfo import MediaInfoError, differences, read_report
from .mediainfo import version as mediainfo_version
from .judge import VERDICTS, Context, Result, fact_rows, fmt_size, judge
from .origin import Origin, find_origin
from .probe import Analysis, ProbeError, analyse_file, find_video_files
from .store import Store

log = logging.getLogger("upgradarr")

_CONF = {"low": 0, "medium": 1, "high": 2}
# Worst first: used to pick the verdict that speaks for a whole season pack.
_WORST_FIRST = ["suspicious", "downgrade", "different_cut", "could_not_check", "sidegrade",
                "equal_smaller", "new_file", "real_upgrade"]
_EPISODE = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})")
# A finished download that the app itself will not import (for example “Not an upgrade”).
_BLOCKED_STATES = {"importblocked", "importpending", "importfailed"}
_OPEN_STATES = ("held", "blocked")


def decide_action(result: Result, cfg: Config, replaces: bool = False) -> str:
    """What the configured mode asks for: "none", "hold" or "reject". Uncertain verdicts never act,
    unless the user asked to decide every replacement (hold_replacements) and this is one."""
    if cfg.mode == "report":
        return "none"
    hold_all = cfg.hold_replacements and replaces
    if result.verdict == "could_not_check" and not hold_all:
        return "none"
    level = _CONF.get(result.confidence, 0)
    if (cfg.mode == "reject" and result.verdict in cfg.reject_on and level >= _CONF["high"]
            and "preference_decided" not in result.flags):
        return "reject"
    if hold_all:
        return "hold"
    wanted = result.verdict in cfg.hold_on or result.verdict in cfg.reject_on
    flagged = bool(set(result.flags) & set(cfg.hold_on_flags))
    if (wanted or flagged) and level >= _CONF["medium"]:
        return "hold"
    return "none"


class Engine:
    def __init__(self, cfg: Config, store: Store,
                 analyse: Callable[[str], Analysis] | None = None,
                 clients: dict[str, ArrClient] | None = None,
                 notifier: Callable[[Config, dict[str, Any]], None] | None = None,
                 mediainfo: Callable[[str], dict[str, Any]] | None = None):
        self.cfg = cfg
        self.store = store
        self._analyse = analyse or (lambda path: analyse_file(path, cfg.probe, cfg.rules))
        self._own_clients = clients is None
        self.clients = clients if clients is not None else self._make_clients()
        self._notifier = notifier or send_notifications
        self._mediainfo = mediainfo or (lambda path: read_report(path, cfg.probe.mediainfo, cfg.probe.timeout))
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="check")
        self.startup: list[dict[str, str]] = []
        self.sab_opener: Any = None          # tests replace how SABnzbd is reached
        self._library_lock = threading.Lock()
        self._picture_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="picture")
        self._picture_busy: set[int] = set()
        self.picture_measure = measure_picture     # tests replace this

    def _make_clients(self) -> dict[str, ArrClient]:
        return {i.name: ArrClient(i, allow_writes=self.cfg.can_write, tag=self.cfg.suspicious_tag) for i in self.cfg.instances}

    # ---- library -------------------------------------------------------------------------
    @property
    def reading_library(self) -> bool:
        return self._library_lock.locked()

    def scan_library(self, wait: bool = False, names: bool = False) -> None:
        """Ask the apps for every file they have. Runs in the background; one at a time.
        With names=True every file is then measured and checked against its release name."""
        if not self._library_lock.acquire(blocking=False):
            return

        def work() -> None:
            try:
                rows, problems = read_library(self.clients, self.cfg.rules)
                self.store.save_library(rows, problems)
                if names:
                    self.store.save_library(rows, problems, self._check_names(rows))
            except Exception:
                log.exception("reading the library failed")
            finally:
                self._library_lock.release()

        if wait:
            work()
        else:
            threading.Thread(target=work, name="library", daemon=True).start()

    def _check_names(self, rows: list[dict[str, Any]]) -> str:
        """Check files that are already imported against the name they were downloaded under. Only a name
        that does not fit is recorded, and a file that is fine now but was suspicious before."""
        titles: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for row in rows:
            titles.setdefault((row["app"], row["media"]), []).append(row)
        checked = converted = suspicious = unknown = failed = 0
        for (app, title_id), files in titles.items():
            client = self.clients[app]
            try:
                history = client.title_history(title_id)
                episodes = [] if client.kind == "radarr" else client.episodes(title_id)
            except ArrError as exc:
                log.warning("name check: %s", exc)
                failed += len(files)
                continue
            for row in files:
                file_id = int(row["key"].rpartition(":")[2])
                ids = [title_id] if client.kind == "radarr" else [e["id"] for e in episodes if e.get("episodeFileId") == file_id]
                origin = find_origin(self._with_own_imports(app, history, ids), ids, row)
                if not origin.release:
                    unknown += 1
                    log.info("name check: %s was not checked, %s", row["title"], origin.why_not)
                    continue
                verdict = self._check_name(client, ids[0], origin, row)
                checked += verdict is not None
                converted += verdict is not None and origin.changed
                failed += verdict is None
                suspicious += verdict == "suspicious"
        return (f"{checked} files checked against their release name: {suspicious} suspicious. {converted} of them changed "
                f"after the import, so they were only checked on what a conversion should keep. {unknown} not checked, "
                f"because it cannot be proven which release they came from. {failed} could not be read.")

    def _with_own_imports(self, app: str, history: list[dict[str, Any]], ids: list[int]) -> list[dict[str, Any]]:
        """The app's history, with the imports that Upgradarr saw itself and the app no longer lists."""
        known = {(str(r.get("downloadId") or "").lower(), r.get("movieId") or r.get("episodeId")) for r in history
                 if str(r.get("eventType") or "").lower() == "downloadfolderimported"}
        own = [self.store.get_import(f"{app}:{media_id}") for media_id in ids]
        return history + [r for r in own if r and (r["downloadId"], r.get("movieId") or r.get("episodeId")) not in known]

    def _check_name(self, client: ArrClient, media_id: int, origin: Origin, row: dict[str, Any]) -> str | None:
        """Measure one library file and judge it on its own. Returns the verdict, or None when it could not be read."""
        app, name = client.instance.name, origin.release
        path = map_path(row["path"], client.instance.path_maps)
        analysis, error, unreadable = self._measure(path)
        if analysis is None and not unreadable:
            return None
        try:
            existing = client.existing(media_id)
        except ArrError as exc:
            log.warning("name check: %s", exc)
            return None
        facts = analysis.facts if analysis else None
        ctx = self._context(existing, name)
        ctx.converted = origin.changed
        result = judge(facts, None, ctx, self.cfg.rules, new_error=error, new_unreadable=unreadable)
        if origin.changed:
            result.headline += " The file changed after the import, so the conversion may be the cause and not the release."
        self._tag(client, media_id, result.verdict)
        last = self.store.last_check(app, existing["media_key"])
        known = last is not None and last["verdict"] == "suspicious"
        if (result.verdict == "suspicious") != known or (known and last["release_name"] != name):
            self._record(instance=app, stage="library check", existing=existing, title=existing["title"], release_name=name,
                         download_id="", result=result, new=facts, old=None, ctx=ctx, new_path=path, media_id=media_id)
        return result.verdict

    def library_breakdown(self, row: dict[str, Any]) -> dict[str, Any] | None:
        """Measure one file from the library properly, the same way as a new download."""
        inst = self.cfg.instance(row["app"])
        analysis = self._measure(map_path(row["path"], inst.path_maps if inst else []))[0] if row["path"] else None
        return breakdown(analysis.facts, self.cfg.rules) if analysis else None

    # ---- picture check -------------------------------------------------------------------
    def picture_for_page(self, check: dict[str, Any], again: bool = False) -> dict[str, Any] | None:
        """Softness and blockiness of both files. It takes a while, so it runs in the background the
        first time a comparison is opened. None when there are not two files to compare."""
        detail = check.get("detail") or {}
        saved = detail.get("picture")
        if saved and not again:
            return saved
        paths = (check.get("new_path") or "", check.get("old_path") or "")
        if not all(paths) or not all(os.path.isfile(p) for p in paths):
            return saved
        check_id = check["id"]
        if check_id not in self._picture_busy:
            self._picture_busy.add(check_id)
            self._picture_pool.submit(self._picture_job, check_id, *paths)
        return {"working": True}

    def _picture_job(self, check_id: int, new_path: str, old_path: str) -> None:
        try:
            values = []
            for path in (new_path, old_path):
                analysis = self._measure(path)[0]
                values.append(self.picture_measure(path, analysis.facts.duration if analysis else 0))
            result: dict[str, Any] = {"rows": compare_picture(*values)}
        except PictureError as exc:
            result = {"error": str(exc)}
        except Exception:
            log.exception("the picture check failed")
            result = {"error": "an unexpected error."}
        try:
            current = self.store.get_check(check_id)
            if current:
                self.store.update_check(check_id, detail={**current["detail"], "picture": result})
        finally:
            self._picture_busy.discard(check_id)

    # ---- fix match -----------------------------------------------------------------------
    def _film_row(self, key: str) -> tuple[dict[str, Any], ArrClient, int]:
        data = self.store.get_library()
        row = next((r for r in (data["rows"] if data else []) if r["key"] == key), None)
        client = self.clients.get(row["app"]) if row else None
        number = key.rpartition(":")[2]
        if row is None or client is None or client.kind != "radarr" or not number.isdigit():
            raise MatchError("Only a film in the library can be matched again.")
        return row, client, int(number)

    def match_search(self, key: str, term: str) -> tuple[dict[str, Any], str, list[dict[str, Any]], str]:
        """(the row, the words searched, the films found, a problem to show)."""
        row, client, _ = self._film_row(key)
        if not term:
            term = posixpath.basename(posixpath.dirname(row["path"]))
        try:
            return row, term, match_candidates(client, term), ""
        except ArrError as exc:
            return row, term, [], str(exc)

    def fix_match(self, key: str, tmdb_id: int, term: str) -> str:
        row, client, file_id = self._film_row(key)
        if not self.cfg.can_write:
            raise MatchError("Upgradarr is not allowed to change anything in Radarr in its present mode.")
        try:
            title = match_fix(client, file_id, tmdb_id, term)
        except ArrError as exc:
            raise MatchError(str(exc)) from None
        data = self.store.get_library() or {"rows": [], "problems": []}
        for item in data["rows"]:
            if item["key"] == key:
                item["title"] = title
        self.store.save_library(data["rows"], data["problems"])
        self.store.add_audit(None, "match", f"{row['title']} is now {title} in Radarr; no file was changed")
        return title

    def _sab(self) -> SabClient | None:
        if not (self.cfg.sabnzbd_url and self.cfg.sabnzbd_api_key):
            return None
        return SabClient(self.cfg.sabnzbd_url, self.cfg.sabnzbd_api_key, allow_writes=self.cfg.can_write,
                         opener=self.sab_opener)

    def _clear_from_sab(self, check: dict[str, Any]) -> str:
        """After your decision, take the download off SABnzbd's history list. Returns what to add to
        the message. The decision has already been carried out, so a problem here is only reported."""
        sab = self._sab()
        download_id = str(check.get("download_id") or "")
        if sab is None or not download_id.startswith("SABnzbd_nzo_"):
            return ""
        try:
            sab.remove_from_history(download_id)
        except ArrError as exc:
            self.store.add_audit(check["id"], "error", f"SABnzbd's history was not changed: {exc}")
            return f" It is still listed in SABnzbd: {exc}"
        self.store.add_audit(check["id"], "cleared", "Taken off SABnzbd's history list.")
        return " It is off SABnzbd's list too."

    def apply(self, new: Config) -> None:
        """Take on changed settings while running."""
        for item in dataclasses.fields(Config):
            setattr(self.cfg, item.name, getattr(new, item.name))
        if self._own_clients:
            self.clients = self._make_clients()
        self.startup = []

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)

    def wait_idle(self) -> None:
        """Block until queued work is done. Used by tests."""
        self._pool.submit(lambda: None).result()

    # ---- measuring -----------------------------------------------------------------------
    def _measure(self, path: str) -> tuple[Analysis | None, str | None, bool]:
        """Return (analysis, error text, unreadable). Never raises."""
        try:
            return self._analyse(path), None, False
        except ProbeError as exc:
            return None, str(exc), exc.unreadable
        except Exception as exc:                      # a bug in measuring must not stop an import
            log.exception("measuring failed")
            return None, f"an unexpected error while measuring ({type(exc).__name__}).", False

    def _mediainfo_pair(self, new_path: str, old_path: str, new: MediaFacts | None,
                        old: MediaFacts | None, compare: bool = True) -> dict[str, Any] | None:
        """MediaInfo's own report for both files, and where it differs from Upgradarr's reading.
        A second opinion only: it never touches the verdict, and any failure just means no report."""
        if not self.cfg.probe.mediainfo:
            return None
        out: dict[str, Any] = {"new": None, "old": None, "notes": [], "compared": False}
        for side, path, facts, who in (("new", new_path, new, "New file"), ("old", old_path, old, "Existing file")):
            if not path:
                continue
            try:
                report = self._mediainfo(path)
            except MediaInfoError as exc:
                if exc.kind == "not_installed":
                    return None
                if exc.kind != "no_file":
                    out[side] = {"error": str(exc)}
                continue
            except Exception:                         # a second opinion must never stop a check
                log.exception("MediaInfo failed")
                continue
            out[side] = {"text": str(report.get("text") or "")}
            summary = report.get("summary") or {}
            if compare and summary and facts is not None:
                out["compared"] = True
                out["notes"] += differences(summary, facts, who)
        return out if (out["new"] or out["old"]) else None

    def mediainfo_for_page(self, check: dict[str, Any]) -> dict[str, Any]:
        """A check made before MediaInfo was added has no report: read one now, once, if the files are still there."""
        detail = check.get("detail") or {}
        if "mediainfo" in detail or not self.cfg.probe.mediainfo:
            return check
        info = self._mediainfo_pair(check.get("new_path") or "", check.get("old_path") or "", None, None, compare=False)
        if info:
            self.store.update_check(check["id"], detail={**detail, "mediainfo": info})
            return self.store.get_check(check["id"]) or check
        return check

    def _old_facts(self, instance: str, existing: dict[str, Any]) -> tuple[MediaFacts | None, str | None]:
        """Measure the file the app has now, reusing the measurement taken at grab time when it still fits."""
        path = existing.get("path") or ""
        if not path:
            return None, None
        inst = self.cfg.instance(instance)
        local = map_path(path, inst.path_maps if inst else [])
        baseline = self.store.get_baseline(f"{instance}:{existing['media_key']}")
        if baseline and baseline["path"] == local and (not existing.get("size") or baseline["size"] == existing["size"]):
            return MediaFacts.from_dict(baseline["facts"]), None
        analysis, error, _ = self._measure(local)
        if analysis is None:
            return None, f"the existing file could not be measured: {error}"
        self.store.save_baseline(f"{instance}:{existing['media_key']}", local, analysis.facts.size,
                                 analysis.facts.to_dict(), analysis.raw)
        return analysis.facts, None

    def _context(self, existing: dict[str, Any] | None, release_name: str | None,
                 old_path: str = "", scene: str = "") -> Context:
        existing = existing or {}
        old_name = " ".join(part for part in (os.path.basename(old_path or ""), scene) if part)
        return Context(release_name=release_name or None, listed_runtime=existing.get("listed_runtime"),
                       kind=existing.get("kind") or "movie", original_language=existing.get("original_language"),
                       languages=tuple(self.cfg.languages), old_name=old_name or None, **self._taste())

    def _taste(self) -> dict[str, tuple[str, ...]]:
        return {"prefer_groups": tuple(self.cfg.prefer_groups), "prefer_words": tuple(self.cfg.prefer_words),
                "avoid_words": tuple(self.cfg.avoid_words)}

    def compare_paths(self, new_path: str, old_path: str | None, release_name: str | None = None) -> tuple[Result, list[tuple[str, str, str]]]:
        """Compare two files given by path. Used by the command line."""
        new, new_error, unreadable = self._measure(new_path)
        old_facts, old_error = None, None
        if old_path:
            old, error, _ = self._measure(old_path)
            old_facts = old.facts if old else None
            old_error = None if old else f"the existing file could not be measured: {error}"
        ctx = Context(release_name=release_name or os.path.basename(new_path), languages=tuple(self.cfg.languages),
                      old_name=os.path.basename(old_path or "") or None, **self._taste())
        result = judge(new.facts if new else None, old_facts, ctx, with_bitrate_percent(self.cfg.rules, self.cfg.bitrate_percent),
                       new_error=new_error, new_unreadable=unreadable, old_error=old_error)
        return result, fact_rows(new.facts if new else None, old_facts, ctx)

    # ---- recording -----------------------------------------------------------------------
    def _record(self, *, instance: str, stage: str, existing: dict[str, Any] | None, title: str,
                release_name: str, download_id: str, result: Result, new: MediaFacts | None,
                old: MediaFacts | None, ctx: Context, new_path: str = "", old_path: str = "",
                queue_id: int | None = None, media_id: int | None = None, download_path: str = "",
                extra: dict[str, Any] | None = None) -> int:
        detail = {
            "result": result.to_dict(),
            "rows": fact_rows(new, old, ctx),
            "app_quality": (existing or {}).get("quality") or "",
            **(extra or {}),
        }
        check_id = self.store.add_check(
            detail, instance=instance, stage=stage, media_key=(existing or {}).get("media_key") or "",
            media_id=media_id, title=title or release_name or os.path.basename(new_path),
            release_name=release_name or "", download_id=download_id or "", queue_id=queue_id,
            download_path=download_path, new_path=new_path, old_path=old_path, verdict=result.verdict,
            confidence=result.confidence, headline=result.headline)
        self.store.add_audit(check_id, "checked", f"{VERDICTS[result.verdict]} ({result.confidence} confidence)")
        log.info("%s | %s | %s", title or release_name, VERDICTS[result.verdict], result.headline)
        if result.verdict in self.cfg.notify_on:
            try:
                self._notifier(self.cfg, self.store.get_check(check_id) or {})
            except Exception:
                log.exception("notification failed")
        self.store.prune(self.cfg.keep_checks)
        return check_id

    def _safe(self, func: Callable[..., Any], *args: Any) -> Any:
        try:
            return func(*args)
        except Exception as exc:
            log.exception("check failed")
            self.store.add_audit(None, "error", f"{func.__name__}: {type(exc).__name__}: {exc}")
            return None

    # ---- Hook A: webhook from Radarr or Sonarr -------------------------------------------
    def handle_arr_webhook(self, instance: str, payload: dict[str, Any]) -> dict[str, Any]:
        if instance not in self.clients:
            raise KeyError(instance)
        event = str(payload.get("eventType") or "").lower()
        if event == "test":
            return {"ok": True, "message": "Upgradarr received the test."}
        if event == "grab":
            self._pool.submit(self._safe, self._on_grab, instance, payload)
            return {"ok": True, "queued": "grab"}
        if event == "download":
            self._pool.submit(self._safe, self._on_import, instance, payload)
            return {"ok": True, "queued": "import"}
        return {"ok": True, "ignored": event or "unknown"}

    def _media_ids(self, instance: str, payload: dict[str, Any]) -> list[int]:
        if self.clients[instance].kind == "radarr":
            movie_id = _dict(payload.get("movie")).get("id")
            return [int(movie_id)] if movie_id else []
        return [int(e["id"]) for e in _list(payload.get("episodes")) if isinstance(e, dict) and e.get("id")]

    def _on_grab(self, instance: str, payload: dict[str, Any]) -> None:
        """A release was grabbed: measure the file it may replace while that file is still there."""
        client = self.clients[instance]
        download_id = str(payload.get("downloadId") or "")
        release_name = str(_dict(payload.get("release")).get("releaseTitle") or "")
        ids = self._media_ids(instance, payload)
        if download_id:
            self.store.save_grab(f"{instance}:{download_id.lower()}", {"release_name": release_name, "media_ids": ids})
        seen: set[str] = set()
        for media_id in ids[:200]:
            try:
                existing = client.existing(media_id)
            except ArrError as exc:
                self.store.add_audit(None, "grab", f"could not look up the existing file: {exc}")
                continue
            if not existing["path"] or existing["path"] in seen:
                continue
            seen.add(existing["path"])
            self.store.drop_baseline(f"{instance}:{existing['media_key']}")
            self._old_facts(instance, existing)

    def _on_import(self, instance: str, payload: dict[str, Any]) -> None:
        """The app imported a file. Compare it with what was there before. Report only."""
        client = self.clients[instance]
        inst = self.cfg.instance(instance)
        maps = inst.path_maps if inst else []
        file = _dict(payload.get("movieFile") or payload.get("episodeFile"))
        download_id = str(payload.get("downloadId") or "")
        ids = self._media_ids(instance, payload)
        self._remember_import(instance, payload, file, download_id, ids)

        earlier = self.store.find_check(instance, download_id)
        if earlier and earlier["stage"] == "before-import":
            self.store.add_audit(earlier["id"], "imported", f"The app imported {os.path.basename(str(file.get('path') or ''))}.")
            if ids:
                self._tag(client, ids[0], earlier["verdict"])
            return

        grab = self.store.get_grab(f"{instance}:{download_id.lower()}") or {}
        release_name = str(_dict(payload.get("release")).get("releaseTitle") or grab.get("release_name")
                           or file.get("sceneName") or "")
        existing: dict[str, Any] | None = None
        if ids:
            try:
                existing = client.existing(ids[0])
            except ArrError as exc:
                self.store.add_audit(None, "import", f"could not read details from the app: {exc}")
        title = (existing or {}).get("title") or _payload_title(payload)
        kind = "movie" if client.kind == "radarr" else "episode"
        if existing is None:
            existing = {"media_key": f"{kind}:{ids[0]}" if ids else "", "kind": kind}

        new_path = map_path(str(file.get("path") or ""), maps)
        new, new_error, unreadable = self._measure(new_path)

        old_facts: MediaFacts | None = None
        old_error: str | None = None
        old_path = ""
        deleted = [d for d in _list(payload.get("deletedFiles")) if isinstance(d, dict)]
        # By now the app describes the NEW file, so its quality label for the old one comes from the message.
        existing = {**existing, "quality": str(deleted[0].get("quality") or "") if deleted else ""}
        for media_id in ids:
            key = f"{instance}:{kind}:{media_id}"
            baseline = self.store.get_baseline(key)
            # A baseline of the file that was just imported is not the old file.
            if baseline and old_facts is None and baseline["path"] != new_path:
                old_facts, old_path = MediaFacts.from_dict(baseline["facts"]), baseline["path"]
            self.store.drop_baseline(key)
        recycle_path = next((str(d.get("recycleBinPath")) for d in deleted if d.get("recycleBinPath")), "")
        if old_facts is None and recycle_path:
            local = map_path(recycle_path, maps)
            analysis, error, _ = self._measure(local)
            if analysis:
                old_facts, old_path = analysis.facts, local
            else:
                old_error = f"the replaced file in the recycle bin could not be measured: {error}"
        if old_facts is None and old_error is None and (deleted or payload.get("isUpgrade")):
            old_error = ("the file it replaced was gone before Upgradarr could measure it. Turn on the On Grab "
                         "event in the webhook, or set a Recycling Bin folder in the app.")

        ctx = self._context(existing, release_name, old_path)
        result = judge(new.facts if new else None, old_facts, ctx, with_bitrate_percent(self.cfg.rules, self.cfg.bitrate_percent),
                       new_error=new_error, new_unreadable=unreadable, old_error=old_error)
        extra: dict[str, Any] = {}
        if deleted:
            extra["replaced"] = {
                "path": str(deleted[0].get("path") or ""),
                "recycle_bin_path": recycle_path,
                "note": (f"The replaced file is in the app's recycle bin: {recycle_path}" if recycle_path else
                         "The replaced file was deleted permanently, because no Recycling Bin folder is set in the app."),
            }
        info = self._mediainfo_pair(new_path, old_path if os.path.isfile(old_path or "") else "",
                                    new.facts if new else None, old_facts)
        if info:
            extra["mediainfo"] = info
        self._record(instance=instance, stage="after-import", existing=existing, title=title,
                     release_name=release_name, download_id=download_id, result=result,
                     new=new.facts if new else None, old=old_facts, ctx=ctx, new_path=new_path,
                     old_path=old_path, media_id=ids[0] if ids else None, extra=extra)
        if ids:
            self._tag(client, ids[0], result.verdict)

    def _tag(self, client: ArrClient, media_id: int, verdict: str) -> None:
        """Keep the optional tag in Radarr in step with the verdict on the film's file."""
        if verdict == "could_not_check":
            return
        try:
            if client.mark_suspicious(media_id, verdict == "suspicious"):
                log.info("tag %s: %s movie %s", client.tag, "put on" if verdict == "suspicious" else "taken off", media_id)
        except ArrError as exc:
            self.store.add_audit(None, "error", f"the tag could not be changed: {exc}")

    def _remember_import(self, instance: str, payload: dict[str, Any], file: dict[str, Any], download_id: str, ids: list[int]) -> None:
        """Keep the release name, path and size of this import, in the shape of a history record, so the library
        check still knows them when the app's history is gone."""
        grab = self.store.get_grab(f"{instance}:{download_id.lower()}") or {}
        name = str(_dict(payload.get("release")).get("releaseTitle") or grab.get("release_name") or file.get("sceneName") or "")
        media = "movieId" if self.clients[instance].kind == "radarr" else "episodeId"
        for media_id in ids if name else []:
            self.store.save_import(f"{instance}:{media_id}", {
                "eventType": "downloadFolderImported", media: media_id, "downloadId": download_id.lower(), "sourceTitle": name,
                # Not the time now: in a season pack the last file waits minutes for its turn.
                "date": str(file.get("dateAdded") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
                "quality": {"quality": {"name": str(file.get("quality") or "")}},
                "data": {"size": str(file.get("size") or ""), "importedPath": str(file.get("path") or ""),
                         "releaseGroup": str(file.get("releaseGroup") or "")}})

    # ---- Hook B: the download client asks before it reports "completed" --------------------
    def handle_download_hook(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Check a finished download before the app imports it. Always answers "continue":
        a hold works by telling the app to ignore the download, never by blocking the client."""
        future = self._pool.submit(self._pre_import, payload)
        try:
            return future.result(timeout=self.cfg.hook_timeout)
        except FutureTimeout:
            self.store.add_audit(None, "error", "A check took too long; the import was allowed to go ahead.")
            return {"action": "continue", "message": "Upgradarr took too long; import goes ahead."}
        except Exception as exc:
            log.exception("pre-import check failed")
            self.store.add_audit(None, "error", f"pre-import check failed: {type(exc).__name__}: {exc}")
            return {"action": "continue", "message": "Upgradarr hit an error; import goes ahead."}

    def _find_in_queue(self, download_id: str) -> tuple[str | None, list[dict[str, Any]], list[str]]:
        problems = []
        for name, client in self.clients.items():
            try:
                items = client.queue_items(download_id)
            except ArrError as exc:
                problems.append(str(exc))
                continue
            if items:
                return name, items, problems
        return None, [], problems

    def _pre_import(self, payload: dict[str, Any]) -> dict[str, Any]:
        download_id = str(payload.get("download_id") or "")
        path = str(payload.get("path") or "")
        if not download_id or not path:
            return {"action": "continue", "message": "Upgradarr was not given a download id and a folder."}
        instance, items, problems = self._find_in_queue(download_id)
        if instance is None:
            reason = problems[0] if problems else "this download is not in the queue of Radarr or Sonarr."
            self.store.add_audit(None, "skipped", f"{payload.get('name') or download_id}: {reason}")
            return {"action": "continue", "message": f"Not checked: {reason}"}
        check_id, result = self._check_download(instance, items, path, download_id,
                                                str(payload.get("name") or ""), "before-import")
        check = self.store.get_check(check_id) or {}
        action = decide_action(result, self.cfg, bool((check.get("detail") or {}).get("replaces")))
        done = self._apply(check_id, self.clients[instance], action, items[0].get("id"))
        return {"action": "continue", "verdict": result.verdict, "label": result.label,
                "headline": result.headline, "upgradarr_action": done, "check_id": check_id}

    def _check_download(self, instance: str, items: list[dict[str, Any]], path: str, download_id: str,
                        fallback_name: str, stage: str, extra: dict[str, Any] | None = None) -> tuple[int, Result]:
        """Measure a finished download and the file it would replace, and record the verdict."""
        client = self.clients[instance]
        release_name = str(items[0].get("title") or fallback_name or "")
        local = map_path(path, self.cfg.download_path_maps)
        files = find_video_files(local) if os.path.exists(local) else []

        parts: list[dict[str, Any]] = []
        if not files:
            if os.path.exists(local):
                result = judge(None, None, new_error="The download contains no video file.", new_unreadable=True)
            else:
                result = judge(None, None, new_error=f"the download folder is not where it was expected ({local}). "
                                                      "Check download_path_maps.")
            parts.append({"file": "", "result": result, "new": None, "old": None, "existing": None,
                          "ctx": Context(), "new_path": "", "old_path": ""})
        else:
            targets = self._match_files(client, items, files)
            for file_path, media_id in targets:
                existing: dict[str, Any] | None = None
                lookup_error = None
                if media_id is not None:
                    try:
                        existing = client.existing(media_id)
                    except ArrError as exc:
                        lookup_error = f"the app could not be asked about the existing file: {exc}"
                new, new_error, unreadable = self._measure(file_path)
                old_facts, old_error = (None, lookup_error)
                if existing and existing.get("path"):
                    old_facts, old_error = self._old_facts(instance, existing)
                ctx = self._context(existing, release_name, (existing or {}).get("path") or "",
                                    (existing or {}).get("scene") or "")
                result = judge(new.facts if new else None, old_facts, ctx, with_bitrate_percent(self.cfg.rules, self.cfg.bitrate_percent),
                               new_error=new_error, new_unreadable=unreadable, old_error=old_error)
                inst = self.cfg.instance(instance)
                parts.append({"file": os.path.basename(file_path), "result": result,
                              "new": new.facts if new else None, "old": old_facts, "existing": existing,
                              "ctx": ctx, "new_path": file_path,
                              "old_path": map_path((existing or {}).get("path") or "", inst.path_maps if inst else [])})

        worst = min(parts, key=lambda p: _WORST_FIRST.index(p["result"].verdict))
        result: Result = worst["result"]
        extra = dict(extra or {})
        extra["replaces"] = any((p["existing"] or {}).get("path") for p in parts)
        info = self._mediainfo_pair(worst["new_path"], worst["old_path"], worst["new"], worst["old"])
        if info:
            extra["mediainfo"] = info
        if stage == "in-queue" or (extra["replaces"] and self.cfg.mode != "report"):
            old_paths = [str((p["existing"] or {}).get("path") or "") for p in parts]
            extra["space"] = self._space(client, {
                "path": next((p for p in old_paths if p), ""),
                "needed": sum(_file_size(p["new_path"], p["new"]) for p in parts),
                "old_size": sum(_int_or_zero((p["existing"] or {}).get("size")) for p in parts if (p["existing"] or {}).get("path")),
            })
        title = (worst["existing"] or {}).get("title") or release_name
        if len(parts) == 1:
            extra["new_size"] = _file_size(worst["new_path"], worst["new"])   # to confirm it landed
        if len(parts) > 1:
            extra["parts"] = [{"file": p["file"], "verdict": p["result"].verdict, "headline": p["result"].headline}
                              for p in parts]
            title = release_name
        media_id = items[0].get("movieId") if client.kind == "radarr" else items[0].get("seriesId")
        check_id = self._record(
            instance=instance, stage=stage, existing=worst["existing"], title=title,
            release_name=release_name, download_id=download_id, result=result, new=worst["new"],
            old=worst["old"], ctx=worst["ctx"], new_path=worst["new_path"], old_path=worst["old_path"],
            queue_id=items[0].get("id"), media_id=media_id,
            download_path=str(items[0].get("outputPath") or path), extra=extra)
        return check_id, result

    # ---- downloads the app itself is refusing to import ----------------------------------
    def scan_queue(self) -> Any:
        """Look in each app's queue for finished downloads it will not import, and compare each with
        the existing file. Only reads. Runs in the background; returns the pending job."""
        return self._pool.submit(self._safe, self._scan_queue)

    def start_queue_checks(self) -> None:
        """Check the queues every queue_check_minutes, in the background, for as long as the app runs."""
        stop = threading.Event()

        def loop() -> None:
            stop.wait(20)
            while not stop.is_set():
                minutes = self.cfg.queue_check_minutes      # read each time: it can be changed on screen
                if minutes > 0 and self.clients:
                    try:
                        self.scan_queue().result()
                    except Exception:
                        log.exception("queue check failed")
                stop.wait(max(minutes, 1) * 60)
        threading.Thread(target=loop, name="queue-check", daemon=True).start()

    def _space(self, client: ArrClient, want: dict[str, Any]) -> dict[str, Any]:
        """Would the new file(s) fit on the drive of the existing file, once that file is out of the way?
        Asked of the app, read-only. "fits" is True, False, or None when it cannot be worked out."""
        out = dict(want, fits=None, text="")
        path, needed, old_size = str(want.get("path") or ""), int(want.get("needed") or 0), int(want.get("old_size") or 0)
        if not path or needed <= 0:
            return out
        try:
            disks, bin_path = client.disk_space(), client.recycle_bin()
        except ArrError:
            return out

        def drive_of(target: str) -> dict[str, Any] | None:
            best: dict[str, Any] | None = None
            for disk in disks:
                root = str(disk.get("path") or "").rstrip("/")
                if target == root or target.startswith(root + "/"):
                    if best is None or len(root) > len(str(best.get("path") or "").rstrip("/")):
                        best = disk
            return best

        def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
            return a.get("path") == b.get("path") or (
                a.get("totalSpace") == b.get("totalSpace") and a.get("freeSpace") == b.get("freeSpace"))

        drive = drive_of(path)
        if drive is None or drive.get("freeSpace") is None:
            return out
        free = int(drive["freeSpace"])
        out["total"] = drive.get("totalSpace")
        bin_drive = drive_of(bin_path) if bin_path else None
        old_leaves = not bin_path or (bin_drive is not None and not same(bin_drive, drive))
        after = free + (old_size if old_leaves else 0)
        fits = after >= needed + _SPACE_MARGIN
        bin_full = bool(bin_path and bin_drive is not None and old_leaves and old_size
                        and int(bin_drive.get("freeSpace") or 0) < old_size + _SPACE_MARGIN)
        if bin_full:
            fits = False
            text = (f"The recycle bin's drive has only {fmt_size(int(bin_drive.get('freeSpace') or 0))} free, "
                    f"not enough to take your existing file ({fmt_size(old_size)}).")
        elif fits:
            text = (f"It fits: the drive has {fmt_size(free)} free"
                    + (f", plus {fmt_size(old_size)} once your existing file moves out" if old_leaves and old_size else "")
                    + f", and this needs {fmt_size(needed)}.")
        else:
            text = (f"Not enough room: this needs {fmt_size(needed)}, and the drive would have only {fmt_size(after)} free"
                    + (" even after your existing file moves out." if old_leaves and old_size else "."))
        out.update(fits=fits, text=text, free=free, after=after)
        return out

    # ---- what the waiting list shows --------------------------------------------------------
    def refresh_space(self, check: dict[str, Any]) -> dict[str, Any]:
        """The room on the drive as it is now, not as it was when the download arrived."""
        detail = check.get("detail") or {}
        client = self.clients.get(check.get("instance") or "")
        if check.get("state") not in _OPEN_STATES or client is None or not isinstance(detail.get("space"), dict):
            return check
        fresh = self._space(client, detail["space"])
        return dict(check, detail=dict(detail, space=fresh)) if fresh.get("text") else check

    def destination(self, check: dict[str, Any]) -> str:
        """The folder an import would put this download in, or "" when that cannot be told.
        A replacement goes where the file you have is; a new one goes to the title's own folder."""
        if check.get("old_path"):
            return posixpath.dirname(check["old_path"])
        client = self.clients.get(check.get("instance") or "")
        media_id = check.get("media_id")
        if client is None or not media_id:
            return ""
        try:
            if client.kind == "radarr":
                return str(client.movie(media_id).get("path") or "")
            episode = client.episode(media_id)
            series = episode.get("series") or client.series(episode.get("seriesId"))
            folder = str(series.get("path") or "")
            season = episode.get("seasonNumber")
            return f"{folder} (season {season})" if folder and season is not None else folder
        except (ArrError, TypeError, ValueError):
            return ""

    def quality_for_page(self, check: dict[str, Any]) -> dict[str, Any] | None:
        """The plain-language breakdown of both files, worked out the first time the page is opened."""
        detail = check.get("detail") or {}
        if "quality" in detail:
            return detail["quality"]
        out: dict[str, Any] = {}
        for side, path in (("new", check.get("new_path")), ("old", check.get("old_path"))):
            analysis = self._measure(path)[0] if path else None
            out[side] = breakdown(analysis.facts, self.cfg.rules) if analysis else None
        if not (out["new"] or out["old"]):
            return None                  # the files are gone: try again another time
        self.store.update_check(check["id"], detail={**detail, "quality": out})
        return out

    def scores_for_page(self, check: dict[str, Any]) -> dict[str, Any] | None:
        """What Sonarr or Radarr itself scores the waiting release and the file you have. Shown only;
        it never changes the verdict."""
        client = self.clients.get(check.get("instance") or "")
        kind, _, number = str(check.get("media_key") or "").partition(":")
        if check.get("state") not in _OPEN_STATES or client is None or (check.get("detail") or {}).get("parts"):
            return None
        out: dict[str, Any] = {"app": client.kind.capitalize(), "new": None, "old": None}
        try:
            out["new"] = client.release_score(str(check.get("download_id") or ""))
            if number.isdigit() and kind in ("movie", "episode"):
                out["old"] = client.file_score(int(number))
        except ArrError:
            pass
        return out if out["new"] or out["old"] else None

    def confirm_landed(self) -> None:
        """After “Import”: once the app's file for this title is the new one, say so."""
        for check in self.store.list_checks(100, state="released"):
            detail = check.get("detail") or {}
            client = self.clients.get(check["instance"])
            kind, _, number = str(check.get("media_key") or "").partition(":")
            size = _int_or_zero(detail.get("new_size"))
            if client is None or not size or not number.isdigit() or kind not in ("movie", "episode"):
                continue
            try:
                existing = client.existing(int(number))
            except ArrError:
                continue
            if _int_or_zero(existing.get("size")) == size:
                self.store.update_check(check["id"], state="done", action="imported: confirmed in your library")
                self.store.add_audit(check["id"], "imported", "Confirmed: the new file is the one in your library.")

    def waiting_copies(self, check: dict[str, Any]) -> list[dict[str, Any]]:
        """The other waiting downloads for the same film or episode."""
        key = check.get("media_key")
        if not key or (check.get("detail") or {}).get("parts"):
            return []
        return [c for state in _OPEN_STATES for c in self.store.list_checks(100, state=state)
                if c["id"] != check["id"] and c["instance"] == check["instance"] and c.get("media_key") == key
                and not (c.get("detail") or {}).get("parts") and c.get("download_path") != check.get("download_path")]

    def keep_only(self, check_id: int) -> tuple[bool, str]:
        """Keep this copy waiting and reject every other copy of the same film or episode."""
        check = self.store.get_check(check_id)
        if not check or check["state"] not in _OPEN_STATES:
            return False, "This download is not waiting for a decision."
        return self._reject_many(self.waiting_copies(check), "other copy", "other copies")

    def reject_sidegrades(self) -> tuple[bool, str]:
        return self._reject_many(self.store.list_checks(100, state="held", verdict="sidegrade"),
                                 "sidegrade", "sidegrades")

    def reject_picked(self, check_ids: list[int], search: bool = False, blocklist: bool = False) -> tuple[bool, str]:
        picked = [c for c in (self.store.get_check(i) for i in check_ids) if c and c["state"] in _OPEN_STATES]
        return self._reject_many(picked, "ticked download", "ticked downloads", search, blocklist)

    def import_picked(self, check_ids: list[int]) -> tuple[bool, str]:
        """“Import the ticked ones”. Room is counted for all of them together, not one by one:
        an import that runs out of space can fail after the existing file has gone."""
        picked = [c for c in (self.store.get_check(i) for i in check_ids) if c and c["state"] in _OPEN_STATES]
        if not picked:
            return False, "There are no ticked downloads waiting."
        done, left = 0, []
        seen: set[tuple[str, str]] = set()
        planned: dict[tuple[str, Any], tuple[int, int]] = {}      # drive -> (bytes coming in, bytes moving out)
        for item in picked:
            name = str(item.get("title") or item["id"])
            # media_key names the film or the single episode; media_id is the whole series for TV.
            media = (item["instance"], str(item.get("media_key") or f"check {item['id']}"))
            if media in seen:
                left.append(f"{name}: another ticked download is for the same title.")
                continue
            client = self.clients.get(item["instance"])
            want = (item.get("detail") or {}).get("space")
            if isinstance(want, dict) and client is not None:
                alone = self._space(client, want)
                drive = (item["instance"], alone.get("total"))
                coming, leaving = planned.get(drive, (0, 0))
                coming += int(want.get("needed") or 0)
                leaving += int(want.get("old_size") or 0)
                together = self._space(client, {**want, "needed": coming, "old_size": leaving})
                if together.get("fits") is not True:
                    left.append(f"{name}: " + ("not enough room for it on top of the others."
                                               if alone.get("fits") is True else
                                               "the room for it could not be confirmed. Try it on its own."))
                    continue
            ok, message = self.release(item["id"])
            if not ok:
                left.append(f"{name}: {message}")
                continue
            done += 1
            seen.add(media)
            if isinstance(want, dict) and client is not None:
                planned[drive] = (coming, leaving)
        text = f"Asked for {done} to be imported."
        if left:
            text += f" {len(left)} left waiting. " + " ".join(left[:3]) + (" …" if len(left) > 3 else "")
        return not left, text

    def _reject_many(self, checks: list[dict[str, Any]], one: str, many: str, search: bool = False,
                     blocklist: bool = False) -> tuple[bool, str]:
        if not checks:
            return False, f"There are no {many} waiting."
        done, problem = 0, ""
        for item in checks:
            ok, message = self.reject(item["id"], search=search, blocklist=blocklist)
            if ok:
                done += 1
            else:
                problem = message
        text = f"Rejected {done} {one if done == 1 else many}."
        return not problem, text + (f" {len(checks) - done} could not be: {problem}" if problem else "")

    def _scan_queue(self) -> int:
        found = 0
        self.confirm_landed()
        for check in self.store.list_checks(500, state="held"):
            # A held download that was removed or imported by hand has nothing left to decide.
            local = map_path(str(check.get("download_path") or ""), self.cfg.download_path_maps)
            if local and not os.path.exists(local) and os.path.isdir(os.path.dirname(local.rstrip("/\\"))):
                self.store.update_check(check["id"], state="done", action="the download is no longer in the downloads folder")
                self.store.add_audit(check["id"], "cleared", "The held download is gone from the downloads folder.")
        for name, client in self.clients.items():
            try:
                records = client.queue()
            except ArrError as exc:
                self.store.add_audit(None, "error", f"queue check: {exc}")
                continue
            blocked: dict[str, list[dict[str, Any]]] = {}
            for record in records:
                if _is_blocked(record):
                    blocked.setdefault(str(record["downloadId"]).lower(), []).append(record)
            for check in self.store.list_checks(500, state="blocked"):
                if check["instance"] == name and str(check["download_id"]).lower() not in blocked:
                    self.store.update_check(check["id"], state="done", action="no longer waiting in the app's queue")
                    self.store.add_audit(check["id"], "cleared", "The app no longer lists this download as waiting.")
            try:
                importing = client.importing_downloads()
            except ArrError:
                importing = set()
            for check in self.store.list_checks(500, state="blocked"):
                if check["instance"] == name and str(check["download_id"]).lower() in importing:
                    self.store.update_check(check["id"], state="released", action="the app is importing this now")
                    self.store.add_audit(check["id"], "cleared", "The app was told to import this download.")
            for download_id, items in blocked.items():
                if download_id in importing:
                    continue                       # already being imported: nothing to decide
                previous = self.store.find_check(name, download_id)
                if previous and previous["state"] in ("held", "blocked", "released", "rejected"):
                    continue                       # already listed, or already decided by the user
                path = str(items[0].get("outputPath") or "")
                if not path:
                    continue
                reasons = _block_reasons(items)
                try:
                    recycle: bool | None = bool(client.recycle_bin())
                except ArrError:
                    recycle = None
                check_id, _result = self._check_download(
                    name, items, path, str(items[0]["downloadId"]), "", "in-queue",
                    extra={"blocked_reasons": reasons, "recycle_bin": recycle, "app": client.kind.capitalize()})
                self.store.update_check(check_id, state="blocked",
                                        action=f"{client.kind.capitalize()} is refusing to import this")
                self.store.add_audit(check_id, "blocked", ("; ".join(reasons) or "The app gave no reason.")[:600])
                found += 1
        return found

    def _match_files(self, client: ArrClient, items: list[dict[str, Any]], files: list[str]) -> list[tuple[str, int | None]]:
        """Pair each video file with the movie or episode it is for."""
        if client.kind == "radarr":
            movie_id = items[0].get("movieId")
            return [(files[0], int(movie_id) if movie_id else None)]
        episodes: dict[tuple[int, int], int] = {}
        for item in items:
            episode = _dict(item.get("episode"))
            if item.get("episodeId") and episode.get("seasonNumber") is not None:
                episodes[(int(episode["seasonNumber"]), int(episode.get("episodeNumber") or 0))] = int(item["episodeId"])
        first = next((int(i["episodeId"]) for i in items if i.get("episodeId")), None)
        if len(files) == 1:
            match = _EPISODE.search(os.path.basename(files[0]))
            key = (int(match.group(1)), int(match.group(2))) if match else None
            return [(files[0], episodes.get(key, first) if key else first)]
        pairs: list[tuple[str, int | None]] = []
        for file_path in files:
            match = _EPISODE.search(os.path.basename(file_path))
            key = (int(match.group(1)), int(match.group(2))) if match else None
            pairs.append((file_path, episodes.get(key) if key else None))
        return pairs

    def _apply(self, check_id: int, client: ArrClient, action: str, queue_id: Any) -> str:
        if action == "none":
            return "none"
        word = {"hold": "held", "reject": "rejected"}[action]
        if not self.cfg.acts:
            note = f"would have {word} this (dry run is on)"
            self.store.update_check(check_id, action=note)
            self.store.add_audit(check_id, "dry-run", f"Would have {word} the download. Nothing was changed.")
            return f"dry-run:{action}"
        try:
            if queue_id is None:
                raise ArrError("the app gave no queue id for this download.")
            if action == "hold":
                client.ignore_download(int(queue_id))
            else:
                client.blocklist_download(int(queue_id))
        except ArrError as exc:
            self.store.update_check(check_id, action=f"could not be {word}; the import went ahead")
            self.store.add_audit(check_id, "error", f"{action} failed: {exc}")
            return "failed"
        self.store.update_check(check_id, state=word, action=word)
        detail = ("Told the app to ignore this download. Nothing was imported or deleted." if action == "hold" else
                  "Told the app to blocklist this release and search again. The downloaded files were left in place.")
        self.store.add_audit(check_id, action, detail)
        check = self.store.get_check(check_id) or {}
        if word == "held" and check.get("verdict") not in self.cfg.notify_on:
            try:                                     # anything waiting for you is worth a message
                self._notifier(self.cfg, check)
            except Exception:
                log.exception("notification failed")
        return word

    # ---- buttons on a held check ---------------------------------------------------------
    def release(self, check_id: int) -> tuple[bool, str]:
        """“Import anyway”: ask the app to import a download that Upgradarr held or the app is refusing."""
        check = self.store.get_check(check_id)
        if not check or check["state"] not in _OPEN_STATES:
            return False, "This download is not waiting for a decision."
        if not self.cfg.can_write:
            return False, _BUTTONS_OFF
        client = self.clients.get(check["instance"])
        if client is None:
            return False, "The app this check belongs to is no longer configured."
        detail = check.get("detail") or {}
        if check["state"] == "blocked" or isinstance(detail.get("space"), dict):
            # Importing with too little room can fail after the existing file has already been removed.
            space = self._space(client, detail["space"]) if isinstance(detail.get("space"), dict) else {"fits": None}
            says_full = any("free space" in str(r).lower() for r in detail.get("blocked_reasons") or [])
            if space.get("fits") is False or (says_full and space.get("fits") is None):
                message = (space.get("text") or "The app says there is not enough free space, and Upgradarr could not "
                           "confirm that this would fit.") + " Nothing was sent. Free up space first."
                self.store.add_audit(check_id, "refused", message[:600])
                return False, message
        try:
            if str(check["download_id"] or "").lower() in client.importing_downloads():
                raise ArrError("the app is already importing this download, or has it queued. Nothing more was "
                               "sent. A big film can take a long time to move; wait for it to finish.")
            sent_id = check["download_id"]
            try:
                found = client.manual_import_candidates(check["download_path"], sent_id)
            except ArrError:
                if check["state"] != "held":
                    raise
                found = []
            if not found and check["state"] == "held":
                # The app was told to ignore a held download. Asked for it by its id it may answer with
                # nothing, or crash (Sonarr 4 does, with a 500), so ask by folder and leave the id out.
                sent_id = ""
                found = client.manual_import_candidates(check["download_path"])
            candidates = _download_files_only(found, check["download_path"], client.kind)
            if not candidates:
                raise ArrError("the app found no files to import in the download folder. Import it from the "
                               "app's Activity page instead.")
            files = [client.import_file_spec(c, sent_id, check["media_id"]) for c in candidates]
            client.manual_import(files)
        except ArrError as exc:
            self.store.add_audit(check_id, "error", f"import anyway failed: {exc}")
            return False, str(exc)
        self.store.update_check(check_id, state="released", action="imported on your say-so")
        self.store.add_audit(check_id, "release", f"Asked the app to import {len(files)} file(s).")
        return True, "The app has been asked to import it." + self._clear_from_sab(check)

    def reject(self, check_id: int, search: bool = True, blocklist: bool = False) -> tuple[bool, str]:
        """“Reject and search again”: blocklist the waiting release through the app.
        With search=False: “Reject, don't search again”: blocklist it, have the download client
        remove the download, and stop there."""
        check = self.store.get_check(check_id)
        if not check or check["state"] not in _OPEN_STATES:
            return False, "This download is not waiting for a decision."
        if not self.cfg.can_write:
            return False, _BUTTONS_OFF
        client = self.clients.get(check["instance"])
        if client is None:
            return False, "The app this check belongs to is no longer configured."
        # A download the app is refusing sits in its queue. Removing it there works at once, even while
        # the app is busy importing something else, and the download client removes the download.
        ids: list[int] = []
        if check["state"] == "blocked" or not search:
            try:
                ids = [int(i["id"]) for i in client.queue_items(check["download_id"]) if i.get("id") is not None]
                if ids:
                    client.remove_download(ids, search)
                elif not search and check["state"] != "held":
                    raise ArrError("the download is no longer in the app's queue, so there is nothing to remove.")
            except ArrError as exc:
                self.store.add_audit(check_id, "error", f"reject failed: {exc}")
                return False, str(exc)
        if ids:
            tail = "and search for another" if search else "without searching for another"
            self.store.update_check(check_id, state="rejected", action=(
                "rejected and removed on your say-so" + ("" if search else ", no new search")))
            self.store.add_audit(check_id, "reject", f"Asked the app to blocklist the release, remove the download, {tail}.")
            return True, ("The app has been asked to blocklist it and remove the download. "
                          + ("It is searching for another." if search else "It will not search again."))
        if not search and blocklist:
            try:
                history_id = client.grab_history_id(check["download_id"])
                if history_id is None:
                    raise ArrError("the grab was not found in the app's history. Blocklist it from the app's "
                                   "History page instead.")
                client.blocklist_without_search(history_id)
            except ArrError as exc:
                self.store.add_audit(check_id, "error", f"blocklist failed: {exc}")
                return False, str(exc)
            self.store.add_audit(check_id, "reject", "Asked the app to blocklist the release without searching again.")
            deleted, note = self._delete_rejected(check)
            self.store.update_check(check_id, state="rejected", action=(
                "blocklisted and deleted on your say-so, no new search" if deleted
                else "blocklisted on your say-so, no new search"))
            return True, ("Blocklisted. The app will not grab that release again and is not searching. " + note
                          + self._clear_from_sab(check))
        if not search:
            # A held download: the app is already ignoring it, so there is nothing more to send.
            self.store.add_audit(check_id, "reject", "Nothing more was sent to the app: it is already ignoring this "
                                 "download and will not import it.")
            deleted, note = self._delete_rejected(check)
            self.store.update_check(check_id, state="rejected", action=(
                "rejected and deleted on your say-so, no new search" if deleted else "rejected on your say-so, no new search"))
            return True, "Rejected. The app will not import it and your existing file stays. " + note + self._clear_from_sab(check)
        try:
            history_id = client.grab_history_id(check["download_id"])
            if history_id is None:
                raise ArrError("the grab was not found in the app's history. Blocklist it from the app's "
                               "History page instead.")
            client.mark_grab_failed(history_id)
        except ArrError as exc:
            self.store.add_audit(check_id, "error", f"reject failed: {exc}")
            return False, str(exc)
        self.store.add_audit(check_id, "reject", "Asked the app to blocklist the release and search again.")
        deleted, note = self._delete_rejected(check)
        self.store.update_check(check_id, state="rejected", action=(
            "rejected and deleted on your say-so" if deleted else "rejected on your say-so"))
        return True, "The app has been asked to blocklist it and search again. " + note + self._clear_from_sab(check)

    def _delete_rejected(self, check: dict[str, Any]) -> tuple[bool, str]:
        """After the user rejected a download the app no longer tracks: delete it from the downloads
        folder, but only if they switched that on (delete_rejected_from). Returns (deleted, what to say)."""
        if not self.cfg.delete_rejected_from:
            self.store.add_audit(check["id"], "kept", "The downloaded files were left in the downloads folder.")
            return False, "The download is still in your downloads folder; remove it in your download client."
        local = map_path(str(check.get("download_path") or ""), self.cfg.download_path_maps)
        try:
            outcome = delete_rejected_download(local, self.cfg.delete_rejected_from)
        except CleanupRefused as exc:
            self.store.add_audit(check["id"], "error", f"The download was not deleted: {exc}")
            return False, f"The download was NOT deleted: {exc}"
        self.store.add_audit(check["id"], "deleted", f"Deleted the rejected download: {local}" if outcome == "deleted"
                             else "The download was already gone from the downloads folder.")
        return True, "The download was deleted from your downloads folder."

    # ---- start-up self-check -------------------------------------------------------------
    def run_startup_checks(self) -> list[dict[str, str]]:
        notes: list[dict[str, str]] = []

        def add(level: str, text: str) -> None:
            notes.append({"level": level, "text": text})

        try:
            done = subprocess.run([self.cfg.probe.ffprobe, "-version"], capture_output=True, timeout=20, check=False)
            first = done.stdout.decode("utf-8", "replace").splitlines()[:1]
            if done.returncode == 0 and first:
                add("ok", f"ffprobe works ({first[0][:60]}).")
            else:
                add("error", "ffprobe is installed but did not run properly.")
        except (OSError, subprocess.TimeoutExpired):
            add("error", "ffprobe was not found. No file can be measured until it is installed.")

        if self.cfg.probe.mediainfo:
            try:
                add("ok", f"MediaInfo works ({mediainfo_version(self.cfg.probe.mediainfo)}). Its report is shown beside each comparison.")
            except MediaInfoError:
                add("warn", "MediaInfo was not found, so comparisons have no MediaInfo report. Verdicts are not affected.")
        sab = self._sab()
        if sab is not None:
            try:
                sab.check()
                add("ok", "SABnzbd is connected. What you import or reject is taken off its history list.")
            except ArrError as exc:
                add("warn", str(exc))
        if self.cfg.mode == "report":
            add("ok", "Mode: report. Upgradarr only reports and changes nothing.")
        elif self.cfg.dry_run:
            add("warn", f"Mode: {self.cfg.mode}, with dry run on. Upgradarr records what it would do and changes nothing.")
        else:
            add("warn", f"Mode: {self.cfg.mode}. Upgradarr may tell the apps to hold or reject downloads.")
        if self.cfg.hold_replacements and self.cfg.mode != "report":
            add("ok" if self.cfg.dry_run else "warn",
                "Every download that would replace a file you already have is held for your decision"
                + (" (dry run: only noted, nothing is held)." if self.cfg.dry_run else
                   ". This needs the SABnzbd script; without it the apps import as usual."))
        for folder in self.cfg.delete_rejected_from:
            if os.path.isdir(folder) and os.access(folder, os.W_OK):
                add("warn", f"Reject on a held download also deletes it from {folder}, for good. Only when you press Reject.")
            else:
                add("error", f"delete_rejected_from lists {folder}, but that folder is missing or read-only here, so a "
                             "rejected download cannot be deleted. Mount it read-write.")
        if self.cfg.auth_enabled and self.cfg.auth_skip_local:
            add("ok", "No password is asked on your home network (auth_skip_local). It is still asked from anywhere else.")
        if self.cfg.manual_override:
            add("ok", "Manual override is on: the Import anyway and Reject buttons work. Nothing is sent to "
                      "Radarr or Sonarr unless you press one.")
        if not self.clients:
            add("warn", "No Radarr or Sonarr is set up yet. Add one under instances in config.yml.")
        for name, client in self.clients.items():
            try:
                version, warning = client.version_note()
                add("warn" if warning else "ok", warning or f"{name}: connected ({client.kind} {version}).")
                if not client.recycle_bin():
                    add("warn", f"{name}: no Recycling Bin folder is set, so a file replaced by an upgrade is deleted "
                                "for good. Set one under Settings → Media Management to make bad upgrades undoable.")
            except ArrError as exc:
                add("error", str(exc))
        self.startup = notes
        return notes


def _download_files_only(candidates: list[dict[str, Any]], folder: str, kind: str) -> list[dict[str, Any]]:
    """Keep only files that really are inside the download's folder; refuse anything else.
    A film is one file, so for Radarr only the biggest one is imported (never a sample over the film)."""
    root = str(folder or "").replace("\\", "/").rstrip("/")
    if not root:
        raise ArrError("the download folder of this check is not known. Import it from the app's Activity page.")
    for candidate in candidates:
        path = str(candidate.get("path") or "").replace("\\", "/")
        if not (path == root or path.startswith(root + "/")):
            raise ArrError("the app offered a file that is not inside the download folder, so nothing was sent. "
                           "Import it from the app's Activity page instead.")
    if kind == "radarr" and len(candidates) > 1:
        candidates = [max(candidates, key=lambda c: _int_or_zero(c.get("size")))]
    return candidates


_SPACE_MARGIN = 1024 ** 3      # keep at least this much free after an import


def _int_or_zero(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _file_size(path: str, facts: MediaFacts | None) -> int:
    if facts and facts.size:
        return int(facts.size)
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0


_BUTTONS_OFF = ("The buttons are switched off. Set manual_override: true in config.yml and restart Upgradarr, "
                "or do it by hand in the app (Activity → Queue).")


def _is_blocked(record: dict[str, Any]) -> bool:
    """A queue entry that has finished downloading but that the app will not import by itself."""
    if not record.get("downloadId"):
        return False
    state = str(record.get("trackedDownloadState") or "").lower()
    status = str(record.get("trackedDownloadStatus") or "").lower()
    return (str(record.get("status") or "").lower() == "completed"
            and state in _BLOCKED_STATES and status in ("warning", "error"))


def _block_reasons(items: list[dict[str, Any]]) -> list[str]:
    """The app's own words for why it will not import, without repeats."""
    reasons: list[str] = []
    for item in items:
        for entry in _list(item.get("statusMessages")):
            for message in _list(_dict(entry).get("messages")):
                text = str(message).strip()
                if text and text not in reasons:
                    reasons.append(text)
        text = str(item.get("errorMessage") or "").strip()
        if text and text not in reasons:
            reasons.append(text)
    return reasons[:12]


def send_notifications(cfg: Config, check: dict[str, Any]) -> None:
    """Tell the outside world about a verdict. Failures are logged and otherwise ignored."""
    label = VERDICTS.get(check.get("verdict", ""), "")
    title = check.get("title") or ""
    headline = check.get("headline") or ""
    targets = []
    if cfg.notify_webhook_url:
        targets.append((cfg.notify_webhook_url, {"app": "upgradarr", "verdict": check.get("verdict"), "label": label,
                                                 "title": title, "headline": headline, "state": check.get("state")}))
    if cfg.notify_phone_url:
        waiting = " Waiting for you." if check.get("state") in _OPEN_STATES else ""
        targets.append((cfg.notify_phone_url, f"{label}: {title}\n{headline}{waiting}"[:1900]))
    if cfg.notify_discord_url:
        targets.append((cfg.notify_discord_url, {"content": f"**{label}**: {title}\n{headline}"[:1900]}))
    for url, body in targets:
        try:
            plain = isinstance(body, str)          # a phone service such as ntfy shows the text as it is
            data = (body if plain else json.dumps(body)).encode("utf-8")
            request = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "text/plain; charset=utf-8" if plain else "application/json"})
            with urllib.request.urlopen(request, timeout=15):
                pass
        except Exception as exc:
            log.warning("notification could not be sent (%s)", type(exc).__name__)


def _payload_title(payload: dict[str, Any]) -> str:
    movie = _dict(payload.get("movie"))
    if movie.get("title"):
        return f"{movie['title']} ({movie['year']})" if movie.get("year") else str(movie["title"])
    series = _dict(payload.get("series"))
    episodes = [e for e in _list(payload.get("episodes")) if isinstance(e, dict)]
    if series.get("title") and episodes:
        e = episodes[0]
        return f"{series['title']} S{int(e.get('seasonNumber') or 0):02d}E{int(e.get('episodeNumber') or 0):02d}"
    return str(series.get("title") or "")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
