"""A list of every file Radarr and Sonarr already have, with a star rating for each.

It is built only from what the two apps have already stored about their files, so it is quick,
reads no media and changes nothing. One file can still be measured properly from its own page."""

from __future__ import annotations

import csv
import io
import posixpath
import re
from typing import Any

from .arr import ArrClient
from .facts import VideoFacts, res_class
from .judge import fmt_rate, fmt_size
from .quality import _stars

_BATCH = 100
_CODECS = (("265", "hevc"), ("hevc", "hevc"), ("264", "h264"), ("avc", "h264"), ("av1", "av1"),
           ("vp9", "vp9"), ("vc", "vc1"), ("mpeg2", "mpeg2video"), ("xvid", "mpeg4"), ("divx", "mpeg4"))


def _seconds(text: Any) -> float | None:
    try:
        total = 0.0
        for part in str(text).split(":"):
            total = total * 60 + float(part)
        return total or None
    except ValueError:
        return None


def _row(kind: str, app: str, title: str, folder: str, file: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    info = file.get("mediaInfo") or {}
    size = file.get("size") or 0
    width = height = None
    found = re.match(r"(\d+)x(\d+)", str(info.get("resolution") or ""))
    if found:
        width, height = int(found.group(1)), int(found.group(2))
    name = str(info.get("videoCodec") or "")
    codec = next((ours for hint, ours in _CODECS if hint in name.lower()), name.lower())
    bitrate, estimated = info.get("videoBitrate") or 0, False
    runtime = _seconds(info.get("runTime"))
    if not bitrate and runtime and size:
        bitrate, estimated = int(size * 8 / runtime * 0.9), True
    stars = None
    if width and height and bitrate:
        video = VideoFacts(codec=codec, width=width, height=height, bitrate=int(bitrate),
                           bit_depth=info.get("videoBitDepth") or 8)
        stars = _stars(video, rules)
    score = file.get("customFormatScore")
    quality = ((file.get("quality") or {}).get("quality") or {}).get("name") or ""
    channels = info.get("audioChannels") or ""
    return {
        "key": f"{app}:{file.get('id')}", "app": app, "kind": kind, "title": title, "drive": folder,
        "path": str(file.get("path") or ""), "stars": stars, "score": score,
        "quality": str(quality), "resolution": f"{width}×{height}" if width else "",
        "hdr": str(info.get("videoDynamicRangeType") or "") or "SDR", "video": name,
        "audio": f"{info.get('audioCodec') or ''} {channels}".strip(),
        "audio_languages": str(info.get("audioLanguages") or ""), "subtitles": str(info.get("subtitles") or ""),
        "added": str(file.get("dateAdded") or ""), "group": str(file.get("releaseGroup") or ""),
        "size": size, "size_text": fmt_size(size) if size else "",
        "bitrate": int(bitrate), "bitrate_text": (fmt_rate(bitrate) + (" (est.)" if estimated else "")) if bitrate else "",
    }


def _films(client: ArrClient, rules: dict[str, Any]) -> list[dict[str, Any]]:
    movies = {m["id"]: m for m in client.all_movies() if m.get("movieFile")}
    ids, rows = list(movies), []
    for start in range(0, len(ids), _BATCH):
        for file in client.movie_files(ids[start:start + _BATCH]):
            movie = movies.get(file.get("movieId"))
            if not movie:
                continue
            title = f"{movie.get('title')} ({movie.get('year')})" if movie.get("year") else str(movie.get("title"))
            folder = posixpath.dirname(str(movie.get("path") or "").rstrip("/"))
            rows.append({**_row("radarr", client.instance.name, title, folder, file, rules), "media": movie["id"]})
    return rows


def _episodes(client: ArrClient, rules: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for series in client.all_series():
        if not (series.get("statistics") or {}).get("episodeFileCount", 1):
            continue
        folder = posixpath.dirname(str(series.get("path") or "").rstrip("/"))
        for file in client.series_files(series["id"]):
            number = re.search(r"[Ss]\d{1,3}[Ee]\d{1,4}(?:-?[Ee]\d{1,4})*", posixpath.basename(str(file.get("path") or "")))
            part = number.group(0).upper() if number else f"season {file.get('seasonNumber')}"
            rows.append({**_row("sonarr", client.instance.name, f"{series.get('title')} {part}", folder, file, rules),
                         "media": series["id"]})
    return rows


def read_library(clients: dict[str, ArrClient], rules: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    for client in clients.values():
        try:
            rows.extend((_films if client.kind == "radarr" else _episodes)(client, rules))
        except Exception as exc:                      # one app failing still lists the other
            problems.append(str(exc))
    return rows, problems


# Each column heading sorts by itself; a leading "-" turns it round. “worst” is the order first shown.
COLUMNS = (("stars", "Stars"), ("title", "Title"), ("score", "Score"), ("type", "Type"), ("picture", "Picture"),
           ("sound", "Sound"), ("size", "Size"))
SORTS = ("worst",) + tuple(sign + key for key, _ in COLUMNS for sign in ("", "-"))


def _pixels(row: dict[str, Any]) -> tuple[int, int]:
    found = re.match(r"(\d+)×(\d+)", row["resolution"])
    return (int(found.group(1)) * int(found.group(2)) if found else 0, row["bitrate"])


def _sound(row: dict[str, Any]) -> tuple[bool, bool, float]:
    """Lossless first, then object sound (Atmos, DTS:X), then the number of channels."""
    text = row["audio"].lower()
    channels = re.search(r"\d+(\.\d+)?$", text)
    return (any(n in text for n in ("truehd", "dts-hd ma", "flac", "pcm")), "atmos" in text or "dts:x" in text,
            float(channels.group(0)) if channels else 0.0)


_KEYS = {"stars": lambda r: (r["stars"] or 0, r["score"] or 0, r["bitrate"]),
         "title": lambda r: r["title"].lower(), "score": lambda r: r["score"] or 0,
         "type": lambda r: r["quality"].lower(), "picture": _pixels, "sound": _sound, "size": lambda r: r["size"]}


def next_sort(column: str, current: str) -> str:
    """What a click on a heading asks for: names start A to Z, everything else biggest or best first."""
    az = column in ("title", "type")
    first = column if az else "-" + column
    if current != first:
        return first
    return "-" + column if az else column


_SOURCES = ((r"remux", "Remux"), (r"web[-. ]?dl", "WEB-DL"), (r"web[-. ]?rip", "WEBRip"),
            (r"blu-?ray|bdrip|brrip", "Blu-ray"), (r"hdtv", "HDTV"), (r"dvd", "DVD"), (r"\bweb\b", "WEB"))


def file_type(release_name: str) -> str:
    """What sort of release a name says it is, for a download the app has not imported yet."""
    name = (release_name or "").lower()
    source = next((label for pattern, label in _SOURCES if re.search(pattern, name)), "")
    if source == "Remux" and re.search(r"blu-?ray", name):
        source = "Blu-ray Remux"
    size = re.search(r"\b(2160p|1080p|1080i|720p|576p|480p)\b", name)
    return " ".join(part for part in (source, size.group(1) if size else "") if part)


def languages(text: str, shown: int = 4) -> str:
    """“eng/eng/fre/ger” as a short list: each once, English first, the rest counted."""
    names = sorted(dict.fromkeys(n for n in text.split("/") if n), key=lambda n: n != "eng")
    return ", ".join(names[:shown]) + (f" +{len(names) - shown} more" if len(names) > shown else "")


def show_of(row: dict[str, Any]) -> tuple[str, int | None]:
    """The series and season of an episode, taken from its title. Films have neither."""
    if row["kind"] != "sonarr":
        return "", None
    found = re.match(r"(.*) (?:S(\d+)E\d.*|season (\d+))$", row["title"])
    return (found.group(1), int(found.group(2) or found.group(3))) if found else (row["title"], None)


def _type(row: dict[str, Any]) -> str:
    name = row["quality"].lower()
    for hint, value in (("remux", "remux"), ("webdl", "webdl"), ("web-dl", "webdl"), ("webrip", "webrip"),
                        ("bluray", "bluray"), ("blu-ray", "bluray"), ("hdtv", "hdtv"), ("dvd", "dvd")):
        if hint in name:
            return value
    return "other"


def _resolution(row: dict[str, Any]) -> str:
    found = re.match(r"(\d+)×(\d+)", row["resolution"])
    return (res_class(int(found.group(1)), int(found.group(2))) or "") if found else ""


def _score_band(row: dict[str, Any]) -> str:
    score = row["score"] or 0
    return "below" if score < 0 else "zero" if score == 0 else "low" if score <= 25 else "mid" if score <= 50 else "high"


def _title_words(text: str) -> set[str]:
    return set(re.findall(r"\w+", re.sub(r"\(\d{4}\)", "", text.lower()))) - {"the", "a", "an", "of", "and"}


def odd_match(row: dict[str, Any]) -> bool:
    """A film whose folder names a different year (more than one out) or a mostly different title.
    Only a hint: a foreign or renamed title can look like this and still be right."""
    if row["kind"] != "radarr":
        return False
    folder = posixpath.basename(posixpath.dirname(row["path"]))
    title_year = re.search(r"\((\d{4})\)\s*$", row["title"])
    folder_year = re.search(r"\((\d{4})\)", folder)
    apart = abs(int(title_year.group(1)) - int(folder_year.group(1))) if title_year and folder_year else 0
    if apart > 1:
        return True
    a, b = _title_words(row["title"]), _title_words(folder)
    if not (a and b):
        return False
    shared = len(a & b)
    # mostly different names; or a different year as well as under half of the longer name in common
    return shared / min(len(a), len(b)) < 0.34 or (apart > 0 and shared / max(len(a), len(b)) < 0.5)


# name: (label, choices, does this row match the choice)
FILTERS: dict[str, tuple[str, tuple[tuple[str, str], ...], Any]] = {
    "type": ("Any type", (("remux", "Remux"), ("bluray", "Blu-ray"), ("webdl", "WEB-DL"), ("webrip", "WEBRip"),
                          ("hdtv", "HDTV"), ("dvd", "DVD"), ("other", "Other")), lambda r, v: _type(r) == v),
    "stars": ("Any stars", tuple((str(n), "★" * n) for n in (5, 4, 3, 2, 1)), lambda r, v: str(r["stars"]) == v),
    "score": ("Any score", (("high", "Score over 50"), ("mid", "Score 26 to 50"), ("low", "Score 1 to 25"),
                            ("zero", "Score 0"), ("below", "Score below 0")), lambda r, v: _score_band(r) == v),
    "res": ("Any resolution", (("2160", "4K"), ("1080", "1080p"), ("720", "720p"), ("sd", "Standard definition")),
            lambda r, v: _resolution(r) == v),
    "hdr": ("Any colour (HDR)", (("dv", "Dolby Vision"), ("plus", "HDR10+"), ("hdr", "Any HDR"), ("sdr", "SDR only")),
            lambda r, v: {"dv": "DV" in r["hdr"], "plus": "Plus" in r["hdr"], "hdr": r["hdr"] != "SDR",
                          "sdr": r["hdr"] == "SDR"}[v]),
    "match": ("Any match", (("odd", "Possible wrong match"),), lambda r, v: odd_match(r)),
    "sound": ("Any sound", (("lossless", "Lossless"), ("atmos", "Atmos / DTS:X"), ("surround", "5.1 or more"),
                            ("stereo", "Stereo or mono")),
              lambda r, v: {"lossless": _sound(r)[0], "atmos": _sound(r)[1], "surround": _sound(r)[2] >= 5,
                            "stereo": 0 < _sound(r)[2] <= 2}[v]),
}


def narrow(rows: list[dict[str, Any]], picked: dict[str, str]) -> list[dict[str, Any]]:
    """Keep the rows that match every filter chosen. A value that is not a choice is ignored."""
    for name, (_, choices, matches) in FILTERS.items():
        value = picked.get(name, "")
        if value in dict(choices):
            rows = [r for r in rows if matches(r, value)]
    return rows


def choose(rows: list[dict[str, Any]], kind: str, drive: str, words: str, sort: str,
           series: str = "", season: str = "") -> list[dict[str, Any]]:
    wanted = words.lower().split()
    fields = ("title", "drive", "quality", "resolution", "hdr", "video", "audio", "audio_languages", "path")
    out = [r for r in rows
           if (not kind or r["kind"] == kind) and (not drive or r["drive"] == drive)
           and all(w in " ".join(str(r[f]) for f in fields).lower() for w in wanted)]
    if series:
        out = [r for r in out if show_of(r)[0] == series and (not season or str(show_of(r)[1]) == season)]
    if sort == "worst":
        sort = "stars"
    column = sort.lstrip("-")
    out.sort(key=_KEYS.get(column, _KEYS["stars"]), reverse=sort.startswith("-"))
    if column == "stars":
        out.sort(key=lambda r: r["stars"] is None)          # nothing to rate: always at the end
    return out


def as_csv(rows: list[dict[str, Any]]) -> str:
    columns = (("title", "Title"), ("stars", "Stars"), ("score", "Custom format score"), ("quality", "Quality"),
               ("resolution", "Resolution"), ("hdr", "HDR"), ("video", "Video"), ("bitrate_text", "Video bitrate"),
               ("audio", "Audio"), ("audio_languages", "Audio languages"), ("subtitles", "Subtitles"),
               ("size_text", "Size"), ("path", "File"))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([head for _, head in columns])
    for row in rows:
        cells = ["" if row[key] is None else str(row[key]) for key, _ in columns]
        # a cell starting like a formula must stay text in a spreadsheet
        writer.writerow(["'" + c if c[:1] in ("=", "+", "-", "@") else c for c in cells])
    return out.getvalue()
