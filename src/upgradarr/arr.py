"""Everything Upgradarr knows about talking to Radarr and Sonarr (API v3) lives in this one module.

Reads are always allowed. Anything that changes the app goes through `_write`, which refuses
unless the client was created with allow_writes=True. In report mode and in dry run the client
is created without it, so a bug elsewhere cannot make Upgradarr change anything.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import InstanceConfig

# Major versions whose source code the API calls below were written against.
KNOWN_MAJOR_VERSIONS = {"radarr": (6, 7), "sonarr": (4,)}

_LANGUAGE_CODES = {
    "english": "eng", "french": "fra", "german": "deu", "spanish": "spa", "italian": "ita", "japanese": "jpn",
    "korean": "kor", "chinese": "zho", "dutch": "nld", "portuguese": "por", "russian": "rus", "swedish": "swe",
    "norwegian": "nor", "danish": "dan", "finnish": "fin", "polish": "pol", "czech": "ces", "greek": "ell",
    "turkish": "tur", "arabic": "ara", "hebrew": "heb", "hindi": "hin",
}


class ArrError(Exception):
    """A request to Radarr or Sonarr failed. The message never contains the API key."""


class WritesNotAllowed(ArrError):
    pass


def language_code(value: Any) -> str | None:
    name = value.get("name") if isinstance(value, dict) else value
    return _LANGUAGE_CODES.get(str(name or "").strip().lower())


class ArrClient:
    def __init__(self, instance: InstanceConfig, allow_writes: bool = False, opener: Any = None, tag: str = ""):
        self.instance = instance
        self.kind = instance.type
        self.allow_writes = allow_writes
        self.tag = tag if instance.type == "radarr" else ""      # a Sonarr tag would cover the whole series
        self._open = opener or urllib.request.urlopen
        self._key = instance.api_key

    def _api_key(self) -> str:
        """The API key. With “api_key: auto” it is read from the app once and kept in memory only.
        That works when the app does not ask local addresses to sign in."""
        if self._key:
            return self._key
        who = f"{self.instance.name} ({self.kind})"
        request = urllib.request.Request(f"{self.instance.url}/initialize.json", method="GET")
        request.add_header("Accept", "application/json")
        try:
            with self._open(request, timeout=self.instance.timeout) as response:
                key = json.loads(response.read().decode("utf-8", "replace")).get("apiKey")
        except (urllib.error.URLError, OSError) as exc:
            if not isinstance(exc, urllib.error.HTTPError):
                raise ArrError(f"{who}: could not connect to {self.instance.url} ({getattr(exc, 'reason', exc)}). "
                               "Check the address. In Docker, both containers must be on the same network.") from None
            key = None
        except Exception:
            key = None
        if not key or not isinstance(key, str):
            raise ArrError(f"{who}: the API key could not be read automatically from {self.instance.url}. "
                           "Paste it into config.yml instead (Settings → General in the app).")
        self._key = key
        return key

    # ---- plumbing ------------------------------------------------------------------------
    def _call(self, method: str, path: str, params: dict[str, Any] | None = None, body: Any = None) -> Any:
        url = f"{self.instance.url}/api/v3/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode({k: [_param(x) for x in v] if isinstance(v, list) else _param(v)
                                          for k, v in params.items() if v is not None}, doseq=True)
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("X-Api-Key", self._api_key())
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        who = f"{self.instance.name} ({self.kind})"
        try:
            with self._open(request, timeout=self.instance.timeout) as response:
                text = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            hint = " Check the API key." if exc.code in (401, 403) else ""
            raise ArrError(f"{who} answered {exc.code} to {method} {path}.{hint}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ArrError(f"{who} could not be reached at {self.instance.url} ({reason}).") from None
        if not text.strip():
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise ArrError(f"{who} gave an answer to {method} {path} that is not JSON.") from None

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._call("GET", path, params)

    def _write(self, method: str, path: str, params: dict[str, Any] | None = None, body: Any = None,
               allowed: bool = False) -> Any:
        if not (self.allow_writes or allowed):
            raise WritesNotAllowed(f"Refused to send {method} {path}: Upgradarr is in report mode or dry run, "
                                   "and manual override is off.")
        return self._call(method, path, params, body)

    # ---- reads ---------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return _dict(self._get("system/status"))

    def version_note(self) -> tuple[str, str | None]:
        """Return (version, warning). The warning is None when the version is a known one."""
        status = self.status()
        version = str(status.get("version") or "unknown")
        app = str(status.get("appName") or "").lower()
        if app and app != self.kind:
            return version, (f"{self.instance.name} is set up as {self.kind} but the address answers as "
                             f"{status.get('appName')}. Check the url and type.")
        try:
            major = int(version.split(".")[0])
        except ValueError:
            return version, f"{self.instance.name}: the version “{version}” could not be read."
        known = KNOWN_MAJOR_VERSIONS[self.kind]
        if major not in known:
            versions = ", ".join(str(v) for v in known)
            return version, (f"{self.instance.name} runs version {version}. Upgradarr was written against "
                             f"{self.kind.capitalize()} {versions}. It will try, but check the first few results.")
        return version, None

    def recycle_bin(self) -> str:
        return str(_dict(self._get("config/mediamanagement")).get("recycleBin") or "")

    def poster(self, media_id: int) -> bytes:
        """The small poster the app already keeps for a film or show. Nothing is saved here."""
        request = urllib.request.Request(f"{self.instance.url}/api/v3/mediacover/{int(media_id)}/poster-250.jpg", method="GET")
        request.add_header("X-Api-Key", self._api_key())
        try:
            with self._open(request, timeout=self.instance.timeout) as response:
                return response.read()
        except (urllib.error.URLError, OSError, TimeoutError):
            raise ArrError(f"{self.instance.name} has no poster for this one.") from None

    def disk_space(self) -> list[dict[str, Any]]:
        """Free and total space of each drive, as the app sees it."""
        return [d for d in _list(self._get("diskspace")) if isinstance(d, dict)]

    def queue(self) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"page": 1, "pageSize": 1000}
        if self.kind == "radarr":
            params.update(includeUnknownMovieItems=True, includeMovie=False)
        else:
            params.update(includeUnknownSeriesItems=True, includeEpisode=True, includeSeries=False)
        return [r for r in _list(_dict(self._get("queue", params)).get("records")) if isinstance(r, dict)]

    def queue_items(self, download_id: str) -> list[dict[str, Any]]:
        wanted = download_id.lower()
        return [r for r in self.queue() if str(r.get("downloadId") or "").lower() == wanted]

    def movie(self, movie_id: int) -> dict[str, Any]:
        return _dict(self._get(f"movie/{int(movie_id)}"))

    def series(self, series_id: int) -> dict[str, Any]:
        return _dict(self._get(f"series/{int(series_id)}"))

    def episode(self, episode_id: int) -> dict[str, Any]:
        return _dict(self._get(f"episode/{int(episode_id)}"))

    def episode_file(self, file_id: int) -> dict[str, Any]:
        return _dict(self._get(f"episodefile/{int(file_id)}"))

    def existing(self, media_id: int) -> dict[str, Any]:
        """What the app has for one movie (Radarr) or episode (Sonarr), in one common shape."""
        if self.kind == "radarr":
            movie = self.movie(media_id)
            file = _dict(movie.get("movieFile"))
            return {
                "media_key": f"movie:{int(media_id)}", "kind": "movie",
                "title": _title(movie.get("title"), movie.get("year")),
                "path": str(file.get("path") or ""), "size": file.get("size"),
                "listed_runtime": (movie.get("runtime") or 0) * 60 or None,
                "original_language": language_code(movie.get("originalLanguage")),
                "quality": _quality_name(file), "scene": _scene(file),
            }
        episode = self.episode(media_id)
        file: dict[str, Any] = {}
        if episode.get("episodeFileId"):
            file = self.episode_file(episode["episodeFileId"])
        series = _dict(episode.get("series"))
        if not series and episode.get("seriesId"):
            try:
                series = self.series(episode["seriesId"])
            except ArrError:
                series = {}
        number = f"S{int(episode.get('seasonNumber') or 0):02d}E{int(episode.get('episodeNumber') or 0):02d}"
        return {
            "media_key": f"episode:{int(media_id)}", "kind": "episode",
            "title": " ".join(part for part in (str(series.get("title") or ""), number) if part),
            "path": str(file.get("path") or ""), "size": file.get("size"),
            "listed_runtime": (episode.get("runtime") or 0) * 60 or None,
            "original_language": language_code(series.get("originalLanguage")),
            "quality": _quality_name(file), "scene": _scene(file),
            "season": episode.get("seasonNumber"), "episode": episode.get("episodeNumber"),
        }

    def all_movies(self) -> list[dict[str, Any]]:
        return [m for m in _list(self._get("movie")) if isinstance(m, dict)]

    def movie_files(self, movie_ids: list[int]) -> list[dict[str, Any]]:
        return [f for f in _list(self._get("moviefile", {"movieId": movie_ids})) if isinstance(f, dict)]

    def movie_file(self, file_id: int) -> dict[str, Any]:
        return _dict(self._get(f"moviefile/{int(file_id)}"))

    def lookup_movies(self, term: str) -> list[dict[str, Any]]:
        return [m for m in _list(self._get("movie/lookup", {"term": term})) if isinstance(m, dict)]

    def drop_movie_entry(self, movie_id: int) -> None:
        """Take a film off Radarr's list. Its files are always left where they are."""
        self._write("DELETE", f"movie/{int(movie_id)}", {"deleteFiles": False, "addImportExclusion": False})

    def add_movie(self, movie: dict[str, Any]) -> dict[str, Any]:
        return _dict(self._write("POST", "movie", body=movie))

    def rescan_movie(self, movie_id: int) -> None:
        self._write("POST", "command", body={"name": "RescanMovie", "movieId": int(movie_id)})

    def all_series(self) -> list[dict[str, Any]]:
        return [s for s in _list(self._get("series")) if isinstance(s, dict)]

    def series_files(self, series_id: int) -> list[dict[str, Any]]:
        return [f for f in _list(self._get("episodefile", {"seriesId": series_id})) if isinstance(f, dict)]

    def episodes(self, series_id: int) -> list[dict[str, Any]]:
        return [e for e in _list(self._get("episode", {"seriesId": series_id})) if isinstance(e, dict)]

    def title_history(self, title_id: int) -> list[dict[str, Any]]:
        """Everything the app's history says about one movie (Radarr) or one series (Sonarr)."""
        word = "movie" if self.kind == "radarr" else "series"
        return [r for r in _list(self._get(f"history/{word}", {f"{word}Id": title_id})) if isinstance(r, dict)]

    def mark_suspicious(self, movie_id: int, on: bool) -> bool:
        """Put the suspicious_tag on a movie or take it off. Returns True when something changed.
        Naming a tag in the settings is the permission for these two requests, also in report mode."""
        if not self.tag:
            return False
        tag_id = next((t["id"] for t in _list(self._get("tag")) if str(t.get("label") or "").lower() == self.tag), None)
        if on == (tag_id is not None and tag_id in _list(self.movie(movie_id).get("tags"))):
            return False
        if tag_id is None:
            tag_id = self._write("POST", "tag", body={"label": self.tag}, allowed=True)["id"]
        self._write("PUT", "movie/editor", allowed=True,
                    body={"movieIds": [int(movie_id)], "tags": [tag_id], "applyTags": "add" if on else "remove"})
        return True

    def grab_history_id(self, download_id: str) -> int | None:
        """The id of the history entry for the grab of this download, or None."""
        page = _dict(self._get("history", {"page": 1, "pageSize": 50, "sortKey": "date",
                                           "sortDirection": "descending", "downloadId": download_id}))
        for record in _list(page.get("records")):
            if (isinstance(record, dict) and str(record.get("eventType") or "").lower() == "grabbed"
                    and str(record.get("downloadId") or "").lower() == download_id.lower()):
                return int(record["id"])
        return None

    def release_score(self, download_id: str) -> dict[str, Any] | None:
        """The app's own custom format score for the release it grabbed."""
        page = _dict(self._get("history", {"page": 1, "pageSize": 50, "sortKey": "date",
                                           "sortDirection": "descending", "downloadId": download_id}))
        for record in _list(page.get("records")):
            if (isinstance(record, dict) and str(record.get("eventType") or "").lower() == "grabbed"
                    and str(record.get("downloadId") or "").lower() == download_id.lower()):
                return _score(record)
        return None

    def file_score(self, media_id: int) -> dict[str, Any] | None:
        """The same score for the file the app has now for a movie or episode."""
        if self.kind == "radarr":
            file_id = _dict(self.movie(media_id).get("movieFile")).get("id")
            return _score(_dict(self._get(f"moviefile/{int(file_id)}"))) if file_id else None
        file_id = self.episode(media_id).get("episodeFileId")
        return _score(self.episode_file(file_id)) if file_id else None

    def manual_import_candidates(self, folder: str, download_id: str = "") -> list[dict[str, Any]]:
        """The files the app finds in a download's folder.

        The movie or series id is deliberately NOT sent. With it, the app answers with the files
        already in the library for that title, not the files of the download, and importing those
        would leave the old file in place while the app counts the download as imported."""
        params: dict[str, Any] = {"folder": folder, "filterExistingFiles": False}
        if download_id:
            params["downloadId"] = download_id
        return [c for c in _list(self._get("manualimport", params)) if isinstance(c, dict)]

    def importing_downloads(self) -> set[str]:
        """Ids of downloads the app has been told to import by hand and has not finished with."""
        busy: set[str] = set()
        for command in _list(self._get("command")):
            command = _dict(command)
            if (str(command.get("name") or "").lower() == "manualimport"
                    and str(command.get("status") or "").lower() in ("queued", "started")):
                for file in _list(_dict(command.get("body")).get("files")):
                    download_id = str(_dict(file).get("downloadId") or "").lower()
                    if download_id:
                        busy.add(download_id)
        return busy

    # ---- writes (hold and reject modes only) ---------------------------------------------
    def ignore_download(self, queue_id: int) -> None:
        """The app's own “ignore this download”: nothing is imported, nothing is deleted."""
        self._write("DELETE", f"queue/{int(queue_id)}", {"removeFromClient": False, "blocklist": False})

    def blocklist_download(self, queue_id: int) -> None:
        """Blocklist the release and let the app search again. The downloaded files are left alone."""
        self._write("DELETE", f"queue/{int(queue_id)}",
                    {"removeFromClient": False, "blocklist": True, "skipRedownload": False})

    def remove_download(self, queue_ids: list[int], search: bool) -> None:
        """The app's own “remove from queue”, with “remove from download client” and “blocklist”
        ticked. It takes effect at once: the entry leaves the queue and the download client removes
        the download. With search, the app looks for another release; without, it stops there."""
        self._write("DELETE", "queue/bulk",
                    {"removeFromClient": True, "blocklist": True, "skipRedownload": not search},
                    {"ids": [int(i) for i in queue_ids]})

    def mark_grab_failed(self, history_id: int) -> None:
        self._write("POST", f"history/failed/{int(history_id)}")

    def blocklist_without_search(self, history_id: int) -> None:
        """Blocklist a grab and stop there.

        The apps have no call for this: marking a grab as failed blocklists it and, with "Redownload
        Failed" on, searches again. So that setting is switched off for this one call and put back."""
        config = _dict(self._get("config/downloadclient"))
        paused = bool(config.get("autoRedownloadFailed"))
        path = f"config/downloadclient/{int(config.get('id') or 1)}"
        if paused:
            self._write("PUT", path, body={**config, "autoRedownloadFailed": False})
        try:
            self.mark_grab_failed(history_id)
        finally:
            if paused:
                try:
                    self._write("PUT", path, body=config)
                except ArrError as exc:
                    raise ArrError("“Redownload Failed” was paused and could NOT be switched back on. Turn it on again "
                                   f"in the app under Settings → Download Clients. ({exc})") from exc

    def manual_import(self, files: list[dict[str, Any]]) -> None:
        self._write("POST", "command", body={"name": "ManualImport", "importMode": "auto", "files": files})

    def import_file_spec(self, candidate: dict[str, Any], download_id: str, fallback_media_id: int | None) -> dict[str, Any]:
        """Turn one manual-import candidate into the file entry the ManualImport command expects."""
        spec: dict[str, Any] = {
            "path": candidate.get("path"), "folderName": candidate.get("folderName"),
            "quality": candidate.get("quality"), "languages": candidate.get("languages") or [],
            "releaseGroup": candidate.get("releaseGroup"), "indexerFlags": candidate.get("indexerFlags") or 0,
            "downloadId": download_id,
        }
        if self.kind == "radarr":
            movie_id = _dict(candidate.get("movie")).get("id") or fallback_media_id
            if not movie_id:
                raise ArrError("Radarr could not match the file to a movie. Import it from Radarr's Activity page.")
            spec["movieId"] = int(movie_id)
        else:
            series_id = _dict(candidate.get("series")).get("id") or fallback_media_id
            episode_ids = [e["id"] for e in _list(candidate.get("episodes")) if isinstance(e, dict) and e.get("id")]
            if not series_id or not episode_ids:
                raise ArrError("Sonarr could not match the file to an episode. Import it from Sonarr's Activity page.")
            spec.update(seriesId=int(series_id), episodeIds=episode_ids,
                        releaseType=candidate.get("releaseType") or "singleEpisode")
        return spec


def _param(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _score(record: dict[str, Any]) -> dict[str, Any] | None:
    if record.get("customFormatScore") is None:
        return None
    return {"score": record["customFormatScore"],
            "formats": [str(f.get("name")) for f in _list(record.get("customFormats")) if isinstance(f, dict)]}


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _title(title: Any, year: Any) -> str:
    return f"{title} ({year})" if title and year else str(title or "")


def _scene(file: dict[str, Any]) -> str:
    """The release name and group the app remembers for a file, if any."""
    return " ".join(str(file.get(k) or "") for k in ("sceneName", "releaseGroup")).strip()


def _quality_name(file: dict[str, Any]) -> str:
    return str(_dict(_dict(file.get("quality")).get("quality")).get("name") or "")


class SabClient:
    """The two things Upgradarr asks of SABnzbd: is the key right, and take one finished download
    out of the history list. It never asks SABnzbd to delete files. Errors never quote the address
    called, because the API key is part of it."""

    def __init__(self, url: str, api_key: str, allow_writes: bool = False, opener: Any = None, timeout: int = 30):
        self.url, self._key, self.allow_writes, self.timeout = url, api_key, allow_writes, timeout
        self._open = opener or urllib.request.urlopen

    def _ask(self, params: dict[str, Any]) -> dict[str, Any]:
        query = urllib.parse.urlencode({**params, "output": "json", "apikey": self._key})
        try:
            with self._open(urllib.request.Request(f"{self.url}/api?{query}", method="GET"), timeout=self.timeout) as response:
                answer = _dict(json.loads(response.read().decode("utf-8", "replace")))
        except urllib.error.HTTPError as exc:
            hint = " Check the API key." if exc.code in (401, 403) else ""
            raise ArrError(f"SABnzbd answered {exc.code}.{hint}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ArrError(f"SABnzbd could not be reached at {self.url} ({getattr(exc, 'reason', exc)}).") from None
        except json.JSONDecodeError:
            raise ArrError("SABnzbd gave an answer that is not JSON. Check the address.") from None
        if answer.get("error") or answer.get("status") is False:
            raise ArrError(f"SABnzbd said: {str(answer.get('error') or 'no')[:120]}")
        return answer

    def check(self) -> None:
        self._ask({"mode": "history", "limit": 1})

    def remove_from_history(self, download_id: str) -> None:
        if not self.allow_writes:
            raise WritesNotAllowed("Refused to change SABnzbd: Upgradarr is in report mode or dry run.")
        self._ask({"mode": "history", "name": "delete", "value": download_id, "del_files": 0})
