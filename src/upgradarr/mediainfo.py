"""MediaInfo as a second reader, for people who are used to reading its report.

Optional. It never changes a verdict: the report is shown beside Upgradarr's own measurements,
and a short note says where the two readings differ. If MediaInfo is missing, slow or fails,
the check simply has no report.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from .facts import MediaFacts

MAX_TEXT = 60_000


class MediaInfoError(Exception):
    """No report. `kind` is "not_installed", "no_file" or "failed"."""

    def __init__(self, message: str, kind: str = "failed"):
        super().__init__(message)
        self.kind = kind


def _run(exe: str, args: list[str], timeout: int) -> str:
    try:
        done = subprocess.run([exe, *args], capture_output=True, timeout=timeout, check=False, shell=False)
    except FileNotFoundError as exc:
        raise MediaInfoError("MediaInfo is not installed.", "not_installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaInfoError(f"MediaInfo did not answer within {timeout} seconds.") from exc
    except OSError as exc:
        raise MediaInfoError(f"MediaInfo could not be started: {exc.strerror or exc}.", "not_installed") from exc
    if done.returncode != 0:
        raise MediaInfoError("MediaInfo could not read the file.")
    return done.stdout.decode("utf-8", "replace")


def version(exe: str = "mediainfo") -> str:
    """The version line, or raise MediaInfoError."""
    lines = [line.strip() for line in _run(exe, ["--Version"], 20).splitlines() if line.strip()]
    return (lines[-1] if lines else "version unknown")[:60]


def read_report(path: str, exe: str = "mediainfo", timeout: int = 120) -> dict[str, Any]:
    """Return {"text": the usual MediaInfo report, "summary": the few facts used for the cross-check}."""
    path = os.path.abspath(path)          # an absolute path can never be mistaken for an option
    if not os.path.isfile(path):
        raise MediaInfoError("The file was not there to read.", "no_file")
    text = tidy_text(_run(exe, [path], timeout), path)
    if not text.strip():
        raise MediaInfoError("MediaInfo gave an empty report.")
    summary: dict[str, Any] = {}
    try:
        summary = summarise(json.loads(_run(exe, ["--Output=JSON", path], timeout) or "{}"))
    except (MediaInfoError, ValueError):
        summary = {}                      # the report is still worth showing
    return {"text": text, "summary": summary}


def tidy_text(text: str, path: str) -> str:
    """Show the file name, not the whole folder path, and keep the report to a sensible length."""
    name = os.path.basename(path)
    lines = []
    for line in text.splitlines():
        if re.match(r"^Complete name\s*:", line):
            line = line.split(":", 1)[0] + ": " + name
        lines.append(line.rstrip())
    text = "\n".join(lines).strip("\n")
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n… (report shortened)"


def narrow(text: str) -> str:
    """MediaInfo pads every label to a wide column. Close that gap so more of each value fits on screen."""
    return re.sub(r"(?m)^([^:\n]+?) {2,}: ", lambda m: f"{m.group(1):<28} : ", text or "")


def _number(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def summarise(data: Any) -> dict[str, Any]:
    """Pull the comparable facts out of MediaInfo's JSON. Anything it does not state stays out."""
    media = data.get("media") if isinstance(data, dict) else None
    tracks = media.get("track") if isinstance(media, dict) else None
    if not isinstance(tracks, list):
        return {}
    tracks = [t for t in tracks if isinstance(t, dict)]
    summary: dict[str, Any] = {}
    general = next((t for t in tracks if t.get("@type") == "General"), {})
    video = next((t for t in tracks if t.get("@type") == "Video"), None)
    duration = _number(general.get("Duration"))
    if duration:
        summary["duration"] = duration
    if video is not None:
        width, height = _number(video.get("Width")), _number(video.get("Height"))
        if width and height:
            summary["width"], summary["height"] = int(width), int(height)
        hdr = " / ".join(str(video.get(k) or "") for k in ("HDR_Format", "HDR_Format_String", "HDR_Format_Compatibility"))
        summary["dv"] = "dolby vision" in hdr.lower()
        summary["hdr10plus"] = "2094" in hdr or "hdr10+" in hdr.lower()
        profile = re.search(r"dv(?:he|av|h1)\.(\d\d)", str(video.get("HDR_Format_Profile") or ""))
        if profile:
            summary["dv_profile"] = int(profile.group(1))
        crf = re.search(r"(?:^|[\s/])crf=(\d+(?:\.\d+)?)", str(video.get("Encoded_Library_Settings") or ""))
        if crf:
            summary["crf"] = float(crf.group(1))
    audio = [t for t in tracks if t.get("@type") == "Audio"]
    if audio:
        names = " / ".join(f"{t.get('Format_Commercial_IfAny') or ''} {t.get('Format_AdditionalFeatures') or ''}" for t in audio)
        summary["object_audio"] = "atmos" in names.lower() or "dts:x" in names.lower() or "XLL X" in names
    return summary


def differences(summary: dict[str, Any], facts: MediaFacts | None, who: str) -> list[str]:
    """Plain sentences for each fact the two readers state differently. Silence where either is unsure."""
    if not summary or facts is None:
        return []
    notes: list[str] = []
    video = facts.video

    def yes_no(value: bool) -> str:
        return "yes" if value else "no"

    if video is not None:
        if summary.get("width") and video.width and video.height and (summary["width"], summary["height"]) != (video.width, video.height):
            notes.append(f"{who}: picture size is {summary['width']}x{summary['height']} in MediaInfo, "
                         f"{video.width}x{video.height} in Upgradarr's reading.")
        if "dv" in summary and summary["dv"] != bool(video.dv):
            notes.append(f"{who}: Dolby Vision is “{yes_no(summary['dv'])}” in MediaInfo, “{yes_no(bool(video.dv))}” in Upgradarr's reading.")
        if summary.get("dv_profile") is not None and video.dv_profile is not None and summary["dv_profile"] != video.dv_profile:
            notes.append(f"{who}: Dolby Vision profile is {summary['dv_profile']} in MediaInfo, {video.dv_profile} in Upgradarr's reading.")
        if "hdr10plus" in summary and summary["hdr10plus"] != bool(video.hdr10plus):
            notes.append(f"{who}: HDR10+ is “{yes_no(summary['hdr10plus'])}” in MediaInfo, “{yes_no(bool(video.hdr10plus))}” in Upgradarr's reading.")
        crf = video.encoder.crf if video.encoder is not None else None
        if summary.get("crf") is not None and crf is not None and abs(summary["crf"] - crf) > 0.05:
            notes.append(f"{who}: the encoder's CRF is {summary['crf']:g} in MediaInfo, {crf:g} in Upgradarr's reading.")
    if summary.get("duration") and facts.duration and abs(summary["duration"] - facts.duration) > max(3.0, facts.duration * 0.01):
        notes.append(f"{who}: runtime is {summary['duration'] / 60:.1f} minutes in MediaInfo, "
                     f"{facts.duration / 60:.1f} minutes in Upgradarr's reading.")
    if "object_audio" in summary and facts.audio:
        ours = any(track.object_audio for track in facts.audio)
        if summary["object_audio"] != ours:
            notes.append(f"{who}: Atmos or DTS:X sound is “{yes_no(summary['object_audio'])}” in MediaInfo, “{yes_no(ours)}” in Upgradarr's reading.")
    return notes
