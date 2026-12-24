"""Turns raw ffprobe output into a small set of plain facts about one media file.

Nothing in here touches the disk. Every field may be missing in real ffprobe output, so every
read is defensive: a missing or odd value becomes None, never an exception.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .encoder import EncoderSettings, parse_encoder_text
from .rules import DEFAULT_RULES

_STILL_IMAGE_CODECS = {"mjpeg", "png", "bmp", "gif", "tiff", "webp"}

_LANG_ALIASES = {
    "en": "eng", "fr": "fra", "fre": "fra", "de": "deu", "ger": "deu", "es": "spa", "it": "ita",
    "ja": "jpn", "ko": "kor", "zh": "zho", "chi": "zho", "nl": "nld", "dut": "nld", "pt": "por",
    "ru": "rus", "sv": "swe", "no": "nor", "da": "dan", "fi": "fin", "pl": "pol", "cs": "ces",
    "cze": "ces", "el": "ell", "gre": "ell", "tr": "tur", "ar": "ara", "he": "heb", "hi": "hin",
    "": "und", "unk": "und", "mis": "und", "zxx": "und",
}

# Typical bitrates (bit/s) used only when a track's real bitrate is unknown and the video
# bitrate has to be estimated from the file size.
_TYPICAL_AUDIO_BPS = {
    "truehd": 3_500_000, "mlp": 3_000_000, "flac": 1_500_000, "alac": 1_500_000,
    "dts": 1_509_000, "eac3": 768_000, "ac3": 640_000, "aac": 256_000, "opus": 256_000,
    "mp3": 192_000, "vorbis": 192_000, "mp2": 192_000,
}


def norm_lang(value: Any) -> str:
    text = str(value or "").strip().lower()
    return _LANG_ALIASES.get(text, text or "und")


def _int(value: Any) -> int | None:
    try:
        if isinstance(value, bool):
            return None
        number = int(float(str(value).strip()))
        return number
    except (TypeError, ValueError, OverflowError):
        return None


def _float(value: Any) -> float | None:
    try:
        if isinstance(value, bool):
            return None
        number = float(str(value).strip())
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number
    except (TypeError, ValueError):
        return None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _tag(tags: Any, name: str) -> str | None:
    """Read a tag whatever its letter case, and with or without a language suffix (BPS-eng)."""
    wanted = name.lower()
    for key, value in _dict(tags).items():
        lowered = str(key).lower()
        if lowered == wanted or lowered.startswith(wanted + "-"):
            return None if value is None else str(value)
    return None


def _ratio(value: Any) -> float | None:
    text = str(value or "")
    if "/" in text:
        top, _, bottom = text.partition("/")
        num, den = _float(top), _float(bottom)
        if num is None or not den:
            return None
        return num / den
    return _float(text)


def _clock_to_seconds(value: Any) -> float | None:
    match = re.match(r"^\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)", str(value or ""))
    if not match:
        return None
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))


def res_class(width: int | None, height: int | None) -> str | None:
    """2160, 1080, 720 or sd. Goes by width or height so a cropped 3840x1600 encode is still 2160."""
    if not width or not height:
        return None
    if width >= 3000 or height >= 1800:
        return "2160"
    if width >= 1700 or height >= 900:
        return "1080"
    if width >= 1200 or height >= 650:
        return "720"
    return "sd"


RES_LABEL = {"2160": "4K (2160p)", "1080": "1080p", "720": "720p", "sd": "SD", None: "unknown size"}


@dataclass
class VideoFacts:
    codec: str = ""
    profile: str = ""
    width: int | None = None
    height: int | None = None
    bit_depth: int = 8
    fps: float | None = None
    interlaced: bool = False
    transfer: str = ""
    hdr10: bool = False               # PQ transfer
    hlg: bool = False
    hdr10plus: bool = False
    dv: bool = False
    dv_profile: int | None = None
    dv_level: int | None = None
    dv_el_present: bool | None = None
    dv_compat: int | None = None      # dv_bl_signal_compatibility_id
    bitrate: int | None = None        # bit/s
    bitrate_source: str = "unknown"   # statistics | stream | estimate | unknown
    duration: float | None = None
    title: str = ""
    encoder: EncoderSettings | None = None

    @property
    def res_class(self) -> str | None:
        return res_class(self.width, self.height)

    @property
    def dv_has_fallback(self) -> bool:
        if not self.dv:
            return False
        if self.dv_profile == 5:
            return False
        if self.dv_compat is not None:
            return self.dv_compat != 0
        return self.hdr10 or self.hlg

    @property
    def hdr_tier(self) -> int:
        if self.dv and self.hdr10plus:
            return 4
        if self.dv and self.dv_has_fallback:
            return 3
        if self.hdr10plus:
            return 3
        if self.dv or self.hdr10:
            return 2
        if self.hlg:
            return 1
        return 0

    @property
    def is_hdr(self) -> bool:
        return self.hdr_tier > 0

    @property
    def hdr_label(self) -> str:
        parts = []
        if self.dv:
            detail = []
            if self.dv_profile is not None:
                detail.append(f"profile {self.dv_profile}")
            if self.dv_el_present:
                detail.append("dual layer")
            if not self.dv_has_fallback:
                detail.append("no HDR10 fallback")
            parts.append("Dolby Vision" + (f" ({', '.join(detail)})" if detail else ""))
        if self.hdr10plus:
            parts.append("HDR10+")
        elif self.hdr10 and (not self.dv or self.dv_has_fallback):
            parts.append("HDR10")
        if self.hlg and not self.dv:
            parts.append("HLG")
        return " + ".join(parts) if parts else "SDR"

    @property
    def bitrate_confidence(self) -> str:
        return {"statistics": "high", "stream": "high", "estimate": "medium"}.get(self.bitrate_source, "low")


@dataclass
class AudioFacts:
    codec: str = ""
    profile: str = ""
    label: str = ""
    channels: int | None = None
    bitrate: int | None = None
    language: str = "und"
    title: str = ""
    default: bool = False
    commentary: bool = False
    lossless: bool = False
    object_audio: bool = False

    @property
    def tier(self) -> int:
        if self.lossless:
            return 5 if self.object_audio else 4
        if self.object_audio:
            return 3
        return 2 if (self.channels or 0) >= 5 else 1

    @property
    def channel_label(self) -> str:
        return {1: "mono", 2: "stereo", 6: "5.1", 7: "6.1", 8: "7.1"}.get(self.channels or 0, f"{self.channels or '?'} ch")

    def describe(self) -> str:
        return f"{self.label} {self.channel_label}".strip()


@dataclass
class SubtitleFacts:
    codec: str = ""
    language: str = "und"
    title: str = ""
    forced: bool = False
    sdh: bool = False
    default: bool = False


@dataclass
class MediaFacts:
    path: str = ""
    size: int | None = None
    duration: float | None = None
    container: str = ""
    title: str = ""
    video: VideoFacts | None = None
    video_count: int = 0
    audio: list[AudioFacts] = field(default_factory=list)
    subtitles: list[SubtitleFacts] = field(default_factory=list)
    chapters: int = 0
    stats_trusted: bool | None = None     # None = no statistics tags to judge
    notes: list[str] = field(default_factory=list)

    @property
    def overall_bitrate(self) -> int | None:
        if self.size and self.duration and self.duration > 0:
            return int(self.size * 8 / self.duration)
        return None

    # ---- storage -------------------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        video = None
        if self.video:
            video = dict(self.video.__dict__)
            video["encoder"] = self.video.encoder.to_dict() if self.video.encoder else None
        return {
            "path": self.path, "size": self.size, "duration": self.duration, "container": self.container,
            "title": self.title, "video": video, "video_count": self.video_count,
            "audio": [dict(a.__dict__) for a in self.audio],
            "subtitles": [dict(s.__dict__) for s in self.subtitles],
            "chapters": self.chapters, "stats_trusted": self.stats_trusted, "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MediaFacts":
        def pick(klass: type, raw: dict[str, Any]) -> dict[str, Any]:
            return {k: raw[k] for k in klass.__dataclass_fields__ if k in raw}

        video = None
        raw_video = data.get("video")
        if isinstance(raw_video, dict):
            fields = pick(VideoFacts, raw_video)
            fields["encoder"] = EncoderSettings.from_dict(raw_video.get("encoder"))
            video = VideoFacts(**fields)
        top = pick(cls, data)
        top["video"] = video
        top["audio"] = [AudioFacts(**pick(AudioFacts, a)) for a in _list(data.get("audio"))]
        top["subtitles"] = [SubtitleFacts(**pick(SubtitleFacts, s)) for s in _list(data.get("subtitles"))]
        top["notes"] = list(_list(data.get("notes")))
        return cls(**top)


def classify_audio(codec: str, profile: str, title: str = "") -> tuple[str, bool, bool]:
    """Return (label, lossless, object_audio) for an audio track."""
    codec = (codec or "").lower()
    prof = (profile or "").lower()
    # Older ffprobe builds do not report Atmos or DTS:X in the profile. Only then is the
    # track title used as a hint, because titles are written by whoever made the release.
    hint = (title or "").lower() if not prof else ""
    atmos = "atmos" in prof or "atmos" in hint
    dtsx = "dts:x" in prof or "dts-x" in prof or "dts:x" in hint
    if codec == "truehd":
        return ("TrueHD Atmos" if atmos else "TrueHD", True, atmos)
    if codec == "mlp":
        return ("MLP", True, False)
    if codec == "dts":
        if "dts-hd ma" in prof or "ma" == prof.strip():
            return ("DTS:X" if dtsx else "DTS-HD MA", True, dtsx)
        if "hra" in prof:
            return ("DTS-HD HRA", False, False)
        if "express" in prof:
            return ("DTS Express", False, False)
        return ("DTS", False, False)
    if codec == "eac3":
        return ("DD+ Atmos" if atmos else "DD+", False, atmos)
    if codec == "ac3":
        return ("Dolby Digital", False, False)
    if codec in ("flac", "alac"):
        return (codec.upper(), True, False)
    if codec.startswith("pcm_"):
        return ("PCM", True, False)
    simple = {"aac": "AAC", "opus": "Opus", "mp3": "MP3", "vorbis": "Vorbis", "mp2": "MP2", "wmav2": "WMA"}
    return (simple.get(codec, codec.upper() or "unknown"), False, False)


def _bit_depth(stream: dict[str, Any]) -> int:
    match = re.search(r"p(\d\d)(?:le|be)", str(stream.get("pix_fmt") or ""))
    if match:
        return int(match.group(1))
    return _int(stream.get("bits_per_raw_sample")) or 8


def _side_data(stream_or_frame: dict[str, Any]) -> list[dict[str, Any]]:
    return [d for d in _list(stream_or_frame.get("side_data_list")) if isinstance(d, dict)]


def _stream_bitrate(stream: dict[str, Any], stats_trusted: bool | None) -> tuple[int | None, str]:
    tags = stream.get("tags")
    bps = _int(_tag(tags, "BPS"))
    if bps and bps > 0 and stats_trusted is not False:
        return bps, "statistics"
    rate = _int(stream.get("bit_rate"))
    if rate and rate > 0:
        return rate, "stream"
    return None, "unknown"


def _judge_statistics(streams: list[dict[str, Any]], size: int | None, duration: float | None,
                      tolerance: list[float]) -> bool | None:
    """Do the per-track statistics tags add up to the file size? None means there are none to judge."""
    total = 0
    seen = False
    for stream in streams:
        tags = stream.get("tags")
        nbytes = _int(_tag(tags, "NUMBER_OF_BYTES"))
        if nbytes and nbytes > 0:
            total += nbytes
            seen = True
            continue
        bps = _int(_tag(tags, "BPS"))
        if bps and bps > 0 and duration:
            total += int(bps * duration / 8)
            seen = True
    if not seen:
        return None
    if not size:
        return True
    low, high = tolerance
    return low <= total / size <= high


def facts_from_ffprobe(probe: Any, frames: Any = None, encoder_text: str | None = None,
                       path: str = "", size: int | None = None,
                       rules: dict[str, Any] | None = None) -> MediaFacts:
    """Build MediaFacts from `ffprobe -show_format -show_streams -show_chapters` JSON.

    `frames` is the optional first-frame probe, `encoder_text` the settings text found in the file.
    """
    rules = rules or DEFAULT_RULES
    probe = _dict(probe)
    fmt = _dict(probe.get("format"))
    streams = [s for s in _list(probe.get("streams")) if isinstance(s, dict)]
    facts = MediaFacts(path=path or str(fmt.get("filename") or ""))
    measured = _int(size)
    stored = _int(fmt.get("size"))
    facts.size = measured if measured and measured > 0 else stored if stored and stored > 0 else None
    facts.container = str(fmt.get("format_name") or "")
    facts.title = str(_tag(fmt.get("tags"), "title") or "")
    facts.chapters = len(_list(probe.get("chapters")))

    duration = _float(fmt.get("duration"))
    if not duration or duration <= 0:
        candidates = []
        for stream in streams:
            candidates.append(_float(stream.get("duration")))
            candidates.append(_clock_to_seconds(_tag(stream.get("tags"), "DURATION")))
        candidates = [c for c in candidates if c and c > 0]
        duration = max(candidates) if candidates else None
    facts.duration = duration

    facts.stats_trusted = _judge_statistics(streams, facts.size, duration, rules["stats_size_tolerance"])
    if facts.stats_trusted is False:
        facts.notes.append("The bitrate figures stored in the file do not add up to its size, so they were ignored.")

    video_streams = []
    for stream in streams:
        kind = stream.get("codec_type")
        disposition = _dict(stream.get("disposition"))
        tags = stream.get("tags")
        title = str(_tag(tags, "title") or "")
        if kind == "video":
            codec = str(stream.get("codec_name") or "").lower()
            if disposition.get("attached_pic") or codec in _STILL_IMAGE_CODECS:
                continue
            video_streams.append(stream)
        elif kind == "audio":
            codec = str(stream.get("codec_name") or "").lower()
            profile = str(stream.get("profile") or "")
            label, lossless, obj = classify_audio(codec, profile, title)
            bitrate, _ = _stream_bitrate(stream, facts.stats_trusted)
            facts.audio.append(AudioFacts(
                codec=codec, profile=profile, label=label, channels=_int(stream.get("channels")),
                bitrate=bitrate, language=norm_lang(_tag(tags, "language")), title=title,
                default=bool(disposition.get("default")),
                commentary=bool(disposition.get("comment")) or bool(re.search(r"comment", title, re.I)),
                lossless=lossless, object_audio=obj,
            ))
        elif kind == "subtitle":
            facts.subtitles.append(SubtitleFacts(
                codec=str(stream.get("codec_name") or "").lower(),
                language=norm_lang(_tag(tags, "language")), title=title,
                forced=bool(disposition.get("forced")) or bool(re.search(r"\bforced\b", title, re.I)),
                sdh=bool(disposition.get("hearing_impaired")) or bool(re.search(r"\b(sdh|cc|hearing)\b", title, re.I)),
                default=bool(disposition.get("default")),
            ))

    facts.video_count = len(video_streams)
    if video_streams:
        stream = video_streams[0]
        video = VideoFacts(
            codec=str(stream.get("codec_name") or "").lower(),
            profile=str(stream.get("profile") or ""),
            width=_int(stream.get("width")), height=_int(stream.get("height")),
            bit_depth=_bit_depth(stream),
            fps=_ratio(stream.get("avg_frame_rate")) or _ratio(stream.get("r_frame_rate")),
            interlaced=str(stream.get("field_order") or "progressive").lower() not in ("progressive", "unknown", ""),
            transfer=str(stream.get("color_transfer") or "").lower(),
            title=str(_tag(stream.get("tags"), "title") or ""),
        )
        video.hdr10 = video.transfer == "smpte2084"
        video.hlg = video.transfer == "arib-std-b67"
        video.duration = _float(stream.get("duration")) or _clock_to_seconds(_tag(stream.get("tags"), "DURATION"))

        side = _side_data(stream)
        for frame in _list(_dict(frames).get("frames")):
            if isinstance(frame, dict):
                side.extend(_side_data(frame))
        for item in side:
            kind = str(item.get("side_data_type") or "").lower()
            if "dovi configuration" in kind:
                video.dv = True
                video.dv_profile = _int(item.get("dv_profile"))
                video.dv_level = _int(item.get("dv_level"))
                el_flag = _int(item.get("el_present_flag"))
                video.dv_el_present = None if el_flag is None else bool(el_flag)
                video.dv_compat = _int(item.get("dv_bl_signal_compatibility_id"))
            elif "dolby vision" in kind:
                video.dv = True
            elif "hdr10+" in kind or "2094-40" in kind:
                video.hdr10plus = True

        video.bitrate, video.bitrate_source = _stream_bitrate(stream, facts.stats_trusted)
        if video.bitrate is None:
            overall = facts.overall_bitrate or _int(fmt.get("bit_rate"))
            if overall:
                audio_total = 0
                for track in facts.audio:
                    if track.bitrate:
                        audio_total += track.bitrate
                    elif track.codec.startswith("pcm_"):
                        audio_total += (track.channels or 2) * 48_000 * 24
                    else:
                        audio_total += _TYPICAL_AUDIO_BPS.get(track.codec, 256_000)
                estimate = int(overall * 0.995) - audio_total
                if estimate > 0:
                    video.bitrate, video.bitrate_source = estimate, "estimate"

        text = encoder_text
        if not text:
            text = _tag(stream.get("tags"), "ENCODER_SETTINGS") or _tag(stream.get("tags"), "ENCODER_OPTIONS")
        video.encoder = parse_encoder_text(text)
        facts.video = video
    return facts
