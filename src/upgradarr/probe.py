"""Runs ffprobe on a file and reads its encoder settings. Read-only: nothing here writes to a media file."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from typing import Any

from .encoder import scan_file_for_settings
from .facts import MediaFacts, facts_from_ffprobe

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".webm", ".mpg", ".mpeg"}


class ProbeError(Exception):
    """A file could not be measured. `unreadable` means ffprobe ran and found no playable video."""

    def __init__(self, message: str, unreadable: bool = False):
        super().__init__(message)
        self.unreadable = unreadable


@dataclass
class ProbeSettings:
    ffprobe: str = "ffprobe"
    timeout: int = 120
    scan_bytes: int = 32 * 1024 * 1024
    mediainfo: str = "mediainfo"      # "" switches the MediaInfo report off


@dataclass
class Analysis:
    facts: MediaFacts
    raw: dict[str, Any]


def _run(args: list[str], timeout: int) -> dict[str, Any]:
    try:
        done = subprocess.run(args, capture_output=True, timeout=timeout, check=False, shell=False)
    except FileNotFoundError as exc:
        raise ProbeError("ffprobe is not installed or not on the path.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"ffprobe did not answer within {timeout} seconds.") from exc
    except OSError as exc:
        raise ProbeError(f"ffprobe could not be started: {exc.strerror or exc}.") from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        reason = detail[-1][:200] if detail else f"exit code {done.returncode}"
        raise ProbeError(f"ffprobe could not read the file ({reason}).", unreadable=True)
    try:
        data = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError("ffprobe returned an answer that could not be understood.") from exc
    if not isinstance(data, dict):
        raise ProbeError("ffprobe returned an answer that could not be understood.")
    return data


def analyse_file(path: str, settings: ProbeSettings | None = None, rules: dict[str, Any] | None = None) -> Analysis:
    """Measure one file. Raises ProbeError with a plain reason when that is not possible."""
    settings = settings or ProbeSettings()
    # An absolute path can never be mistaken for an ffprobe option, whatever the file is called.
    path = os.path.abspath(path)
    try:
        if not os.path.isfile(path):
            raise ProbeError("the file is not where it was expected. Check the folder mappings.")
        size = os.path.getsize(path)
    except OSError as exc:
        raise ProbeError(f"the file could not be opened ({exc.strerror or exc}).") from exc

    base = [settings.ffprobe, "-v", "error", "-hide_banner", "-print_format", "json"]
    probe = _run(base + ["-show_format", "-show_streams", "-show_chapters", "-i", path], settings.timeout)
    if not probe.get("streams"):
        raise ProbeError("The file contains no playable tracks.", unreadable=True)

    frames: dict[str, Any] = {}
    try:
        frames = _run(base + ["-select_streams", "v:0", "-read_intervals", "%+#1", "-show_frames",
                              "-show_entries", "frame=side_data_list", "-i", path], settings.timeout)
    except ProbeError:
        frames = {}       # optional detail only; the main probe already succeeded

    encoder_text = None
    try:
        encoder_text = scan_file_for_settings(path, settings.scan_bytes)
    except OSError:
        encoder_text = None

    facts = facts_from_ffprobe(probe, frames, encoder_text, path=path, size=size, rules=rules)
    return Analysis(facts, {"probe": probe, "frames": frames, "encoder_text": encoder_text, "size": size})


def facts_from_raw(raw: dict[str, Any], path: str = "", rules: dict[str, Any] | None = None) -> MediaFacts:
    """Rebuild the facts from a stored raw analysis, for re-judging after a rule change."""
    return facts_from_ffprobe(raw.get("probe"), raw.get("frames"), raw.get("encoder_text"),
                              path=path, size=raw.get("size"), rules=rules)


def find_video_files(folder: str, min_share: float = 0.1) -> list[str]:
    """The real video files in a download folder, biggest first. Samples and tiny extras are left out:
    a file must be at least min_share of the biggest one. A single file path is returned as is."""
    if os.path.isfile(folder):
        return [folder]
    found: list[tuple[int, str]] = []
    for root, _dirs, files in os.walk(folder):
        for name in files:
            if os.path.splitext(name)[1].lower() not in VIDEO_EXTENSIONS:
                continue
            full = os.path.join(root, name)
            try:
                found.append((os.path.getsize(full), full))
            except OSError:
                continue
    if not found:
        return []
    found.sort(reverse=True)
    biggest = found[0][0]
    return [path for size, path in found if size >= biggest * min_share]
