"""Finds and reads the settings text that x264 and x265 write into the video stream."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MARKERS = (b"x265 (build", b"x264 - core")
_CHUNK = 4 * 1024 * 1024
_MAX_TEXT = 8192


@dataclass
class EncoderSettings:
    library: str                      # "x265" or "x264"
    version: str = ""
    mode: str = "unknown"             # "crf", "bitrate", "cqp" or "unknown"
    crf: float | None = None
    bitrate_kbps: int | None = None
    sao: bool | None = None
    deblock: str | None = None
    aq_mode: str | None = None
    psy_rd: str | None = None
    raw: str = ""

    def short(self) -> str:
        if self.mode == "crf" and self.crf is not None:
            return f"{self.library} CRF {self.crf:g}"
        if self.mode == "bitrate" and self.bitrate_kbps:
            return f"{self.library} target {self.bitrate_kbps / 1000:.1f} Mbit/s"
        return self.library

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "EncoderSettings | None":
        if not data:
            return None
        known = {k: data.get(k) for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_encoder_text(text: str | None) -> EncoderSettings | None:
    """Turn the settings text into a few useful fields. Returns None when the text is not x264/x265."""
    if not text or not isinstance(text, str):
        return None
    m265 = re.search(r"x265 \(build (\d+)\)(?: - (\S+))?", text)
    m264 = re.search(r"x264 - core (\d+)(?: (r\d+))?", text)
    if m265 and (not m264 or m265.start() <= m264.start()):
        start = m265.start()
        settings = EncoderSettings("x265", (m265.group(2) or f"build {m265.group(1)}").split(":")[0])
    elif m264:
        start = m264.start()
        settings = EncoderSettings("x264", f"core {m264.group(1)}")
    else:
        return None

    text = text[start:start + _MAX_TEXT]
    opts: dict[str, Any] = {}
    if "options:" in text:
        for token in text.split("options:", 1)[1].split():
            if token == "/":
                continue
            if "=" in token:
                key, value = token.split("=", 1)
                opts[key.strip().lower()] = value.strip()
            elif token.startswith("no-"):
                opts[token[3:].lower()] = False
            else:
                opts[token.lower()] = True

    rc = opts.get("rc") if isinstance(opts.get("rc"), str) else None
    crf = _to_float(opts.get("crf"))
    bitrate = _to_float(opts.get("bitrate"))
    if crf is not None and rc in (None, "crf"):
        settings.mode, settings.crf = "crf", crf
    elif bitrate and (rc in (None, "abr", "2pass", "cbr") or crf is None):
        settings.mode, settings.bitrate_kbps = "bitrate", int(bitrate)
    elif rc == "cqp" or "qp" in opts:
        settings.mode = "cqp"

    sao = opts.get("sao")
    if isinstance(sao, bool):
        settings.sao = sao
    elif isinstance(sao, str):
        settings.sao = sao not in ("0", "false")
    for name, attr in (("deblock", "deblock"), ("aq-mode", "aq_mode"), ("psy-rd", "psy_rd")):
        value = opts.get(name)
        if value is not None:
            setattr(settings, attr, str(value).lower() if isinstance(value, bool) else str(value))
    settings.raw = text[:4000]
    return settings


def _printable_run(data: bytes, start: int) -> str:
    end = start
    limit = min(len(data), start + _MAX_TEXT)
    while end < limit and 0x20 <= data[end] <= 0x7E:
        end += 1
    return data[start:end].decode("ascii", "replace")


def scan_file_for_settings(path: str, max_bytes: int = 32 * 1024 * 1024) -> str | None:
    """Search the first max_bytes of a file for the encoder's settings text. Read-only."""
    overlap = max(len(m) for m in MARKERS)
    read = 0
    tail = b""
    with open(path, "rb") as handle:
        while read < max_bytes:
            chunk = handle.read(min(_CHUNK, max_bytes - read))
            if not chunk:
                break
            read += len(chunk)
            window = tail + chunk
            hits = [pos for pos in (window.find(m) for m in MARKERS) if pos >= 0]
            if hits:
                pos = min(hits)
                if len(window) - pos < _MAX_TEXT:
                    window += handle.read(_MAX_TEXT)
                return _printable_run(window, pos)
            tail = window[-overlap:]
    return None
