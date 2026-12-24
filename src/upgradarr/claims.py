"""Reads what a release name promises, so it can be checked against what the file contains."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_UPSCALE = re.compile(
    r"(?<![a-z0-9])(ai[ ._-]?upscal\w*|upscal\w*|up[ ._-]?convert\w*|ai[ ._-]?enhanced?|ai[ ._-]?remaster\w*)(?![a-z])",
    re.IGNORECASE,
)


@dataclass
class Claims:
    resolution: str | None = None      # "2160", "1080", "720", "sd"
    hdr: bool = False                   # any HDR promise
    dv: bool = False
    hdr10plus: bool = False
    remux: bool = False
    audio: set[str] = field(default_factory=set)   # "truehd", "atmos", "dts-hd ma", "dts:x", "flac"
    upscale: str | None = None          # the words that gave it away


def find_upscale_marker(*texts: str | None) -> str | None:
    """Return the tell-tale words if any of the texts says the picture was upscaled."""
    for text in texts:
        if not text:
            continue
        match = _UPSCALE.search(text)
        if match:
            return match.group(1)
    return None


def parse_claims(name: str | None) -> Claims:
    claims = Claims()
    if not name:
        return claims
    claims.upscale = find_upscale_marker(name)
    flat = " " + re.sub(r"[._\-\[\]\(\)\{\}+]+", " ", name.lower()) + " "

    def has(*words: str) -> bool:
        return any(f" {w} " in flat for w in words)

    if has("2160p", "4k", "uhd"):
        claims.resolution = "2160"
    elif has("1080p", "1080i"):
        claims.resolution = "1080"
    elif has("720p"):
        claims.resolution = "720"
    elif has("576p", "480p", "dvdrip"):
        claims.resolution = "sd"

    claims.hdr10plus = has("hdr10plus") or bool(re.search(r"hdr10\+", name, re.I))
    claims.dv = has("dv", "dovi", "dolby vision")
    claims.hdr = claims.dv or claims.hdr10plus or has("hdr", "hdr10", "hlg")
    claims.remux = has("remux", "bdremux")

    if has("truehd"):
        claims.audio.add("truehd")
    if has("atmos"):
        claims.audio.add("atmos")
    if has("dts hd ma", "dts ma", "dtshd ma"):
        claims.audio.add("dts-hd ma")
    if has("dts x", "dtsx"):
        claims.audio.add("dts:x")
    if has("flac"):
        claims.audio.add("flac")
    return claims
