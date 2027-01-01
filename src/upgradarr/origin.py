"""Works out which release a library file came from, by replaying what the app's history says about it.

Every import starts a new trail. From there each later record, and at last the file itself, must fit
the file that was there before it. One step that does not fit, and the trail is lost: a wrong release
name is worse than none."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

_TAG_EDIT = 1_000_000            # editing titles and tags moves the size by far less than this
_NO_GROUP = {"", "unknowngroup", "unknown", "nogroup", "nogrp"}


@dataclass
class Origin:
    release: str | None = None     # the name it was grabbed under, when that is proven
    changed: bool = False          # the file is no longer the one that was imported
    why_not: str = ""              # in plain words, when release is None


@dataclass
class _Trail:
    release: str
    download_id: str
    imported_size: int
    size: int
    path: str
    group: str
    quality: str
    weak: bool = False             # the size changed along the way


def _when(value: Any) -> datetime:
    """Both apps write UTC, to the second."""
    try:
        return datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return datetime.min


def _event(record: dict[str, Any]) -> str:
    return str(record.get("eventType") or "").lower()


def _data(record: dict[str, Any], key: str) -> str:
    return str((record.get("data") or {}).get(key) or "")


def _size(value: Any) -> int:
    return int(value) if str(value or "").isdigit() else 0


def _group(value: Any) -> str:
    group = re.sub(r"\W", "", str(value or "").lower())
    return "" if group in _NO_GROUP else group


def _quality(record: dict[str, Any]) -> str:
    return str(((record.get("quality") or {}).get("quality") or {}).get("name") or "").lower()


def _stem(path: str) -> str:
    return posixpath.splitext(path)[0].lower()


_CODEC_WORDS = re.compile(
    r"(?<![a-z0-9])(?:[xh][ .]?26[45]|hevc|avc|av1|vc-?1|mpeg-?2|xvid|10-?bit|dd[pa+]*[ .]?\d\.\d|dd[pa+]+|e?-?ac-?3|eac3|aac|"
    r"opus|flac|truehd|atmos|dts(?:-hd)?(?:[ .-]?ma|[ .-]?x)?|l?pcm|mp3|vorbis|\d\.\d|unknowngroup)(?![a-z0-9])")


def _plain(path: str) -> str:
    """The file name without what a conversion changes in it: codecs, channels and the group placeholder."""
    return re.sub(r"[\W_]+", " ", _CODEC_WORDS.sub(" ", posixpath.basename(_stem(path)))).strip()


def _words(name: str) -> str:
    """One release is often listed with dots in one place and spaces in another, with or without the extension."""
    return re.sub(r"[\W_]+", " ", re.sub(r"\.(?:mkv|mp4)$", "", name.lower())).strip()


def _same_size(a: int, b: int) -> bool:
    return a > 0 and b > 0 and abs(a - b) <= a * 0.01


def _follow(trail: _Trail, size: int, path: str, group: str, quality: str) -> bool:
    """Is this the file the trail was at, or the one that took its place without being a new release?"""
    if size != trail.size or not size:
        if group and trail.group and group != trail.group:
            return False
        if not size or abs(size - trail.size) > _TAG_EDIT:
            # A conversion. The group has to match, and where neither file has one, the rest of the name has to.
            if group != trail.group or not (quality and quality == trail.quality if group else _plain(path) == _plain(trail.path)):
                return False
            trail.weak = True
    trail.size, trail.path, trail.quality = size, path, quality or trail.quality
    return True


def _release(record: dict[str, Any], grabs: list[dict[str, Any]]) -> str:
    """The name a record's download was grabbed under. The same torrent can be grabbed twice under two names:
    the last grab before the record counts. A manual import has no grab, so there the record's own name does."""
    download_id, when = str(record.get("downloadId") or "").lower(), _when(record.get("date"))
    found = max((g for g in grabs if download_id and str(g.get("downloadId") or "").lower() == download_id
                 and _when(g.get("date")) <= when), key=lambda g: _when(g.get("date")), default=record)
    return str(found.get("sourceTitle") or "")


def _rival(trail: _Trail, mine: list[dict[str, Any]], grabs: list[dict[str, Any]], file: dict[str, Any]) -> str | None:
    """Another release of the same movie or episode that the file could be from just as well. When the size
    was followed all the way, only an import that fits it better can be one: an old copy left in the folder."""
    group, size, added = _group(file.get("group")), _size(file.get("size")), _when(file.get("added"))
    failed = {str(r.get("downloadId") or "").lower() for r in mine if _event(r) == "downloadfailed"}
    for record in mine:
        event, download_id = _event(record), str(record.get("downloadId") or "").lower()
        name, other = _release(record, grabs), _group(_data(record, "releaseGroup"))
        if event == "downloadfolderimported":
            possible = trail.weak or abs(_size(_data(record, "size")) - size) < abs(trail.imported_size - size)
        else:
            possible = trail.weak and event == "grabbed" and download_id not in failed
        if (possible and download_id != trail.download_id and _words(name) != _words(trail.release)
                and _when(record.get("date")) <= added and (not group or other in ("", group))):
            return name
    return None


def _trace(history: list[dict[str, Any]], media_id: int, file: dict[str, Any]) -> Origin:
    grabs = [r for r in history if _event(r) == "grabbed"]
    mine = sorted((r for r in history if media_id in (r.get("movieId"), r.get("episodeId"))),
                  key=lambda r: (_when(r.get("date")), r.get("id") or 0))
    added = _when(file.get("added"))
    trail: _Trail | None = None
    why = "the app's history has no import of it"
    for record in mine:
        event, download_id = _event(record), str(record.get("downloadId") or "").lower()
        if event == "downloadfolderimported":
            size = _size(_data(record, "size"))
            trail = _Trail(_release(record, grabs), download_id, size, size, _data(record, "importedPath"),
                           _group(_data(record, "releaseGroup")), _quality(record))
            start = _when(record.get("date"))
        elif event in ("moviefiledeleted", "episodefiledeleted") and trail:
            if _data(record, "reason").lower() != "missingfromdisk":
                trail, why = None, "the imported file was deleted, and this one was not imported"
            elif not _follow(trail, _size(_data(record, "size")), str(record.get("sourceTitle") or ""),
                             _group(_data(record, "releaseGroup")), _quality(record)):
                trail, why = None, f"another file took the place of “{trail.release}”"
        elif event in ("moviefilerenamed", "episodefilerenamed") and trail:
            if _stem(_data(record, "sourcePath")) == _stem(trail.path):
                trail.path = _data(record, "path")
    if trail is None or not trail.release:
        return Origin(why_not=why)
    if (start - added).total_seconds() > 60:
        return Origin(why_not="the last import is newer than this file")
    size = _size(file.get("size"))
    if not _follow(trail, size, str(file.get("path") or ""), _group(file.get("group")),
                   str(file.get("quality") or "").lower()):
        return Origin(why_not=f"another file took the place of “{trail.release}”")
    other = _rival(trail, mine, grabs, file)
    if other:
        return Origin(why_not=f"it can be from “{trail.release}” or from “{other}”")
    return Origin(trail.release, changed=not _same_size(trail.imported_size, size))


def find_origin(history: list[dict[str, Any]], media_ids: list[int], file: dict[str, Any]) -> Origin:
    """The release this library row came from. A file with several episodes must lead to one release for all of them."""
    found = [_trace(history, media_id, file) for media_id in media_ids]
    if not found:
        return Origin(why_not="no movie or episode uses it")
    lost = next((o for o in found if o.release is None), None)
    if lost:
        return lost
    names = sorted({str(o.release) for o in found})
    if len(names) > 1:
        return Origin(why_not="it can be from " + " or from ".join(f"“{n}”" for n in names))
    return found[0]
