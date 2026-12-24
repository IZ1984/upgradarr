"""Builds ffprobe-shaped JSON for made-up films. Every title here is invented.

The shapes follow real `ffprobe -show_format -show_streams -show_chapters -print_format json`
output: numbers arrive as strings, statistics live in Matroska tags, HDR details in side data.
"""

from __future__ import annotations

from typing import Any

GB = 1_000_000_000


def clock(seconds: float) -> str:
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{int(hours):02d}:{int(minutes):02d}:{secs:012.9f}"


def video(codec="hevc", width=3840, height=2160, bitrate=60_000_000, duration=7200.0, hdr=None, dv=None,
          fps="24000/1001", stats=True, title=None, bit_rate_field=False, pix_fmt=None) -> dict[str, Any]:
    """hdr: None | "hdr10" | "hlg". dv: None or dict(profile=7, el=1, compat=6)."""
    stream: dict[str, Any] = {
        "codec_name": codec, "codec_type": "video",
        "profile": "Main 10" if codec == "hevc" else "High",
        "width": width, "height": height,
        "pix_fmt": pix_fmt or ("yuv420p10le" if (hdr or dv or codec == "hevc") else "yuv420p"),
        "color_transfer": {"hdr10": "smpte2084", "hlg": "arib-std-b67"}.get(hdr or "", "bt709"),
        "r_frame_rate": fps, "avg_frame_rate": fps, "field_order": "progressive",
        "disposition": {"default": 1, "attached_pic": 0},
        "tags": {},
    }
    if title:
        stream["tags"]["title"] = title
    if stats and bitrate:
        stream["tags"].update({
            "BPS": str(bitrate), "DURATION": clock(duration),
            "NUMBER_OF_BYTES": str(int(bitrate * duration / 8)),
            "_STATISTICS_WRITING_APP": "mkvmerge v80.0", "_STATISTICS_TAGS": "BPS DURATION NUMBER_OF_BYTES",
        })
    if bit_rate_field and bitrate:
        stream["bit_rate"] = str(bitrate)
        stream["duration"] = f"{duration:.6f}"
    side = []
    if dv:
        side.append({"side_data_type": "DOVI configuration record", "dv_version_major": 1, "dv_version_minor": 0,
                     "dv_profile": dv.get("profile", 8), "dv_level": dv.get("level", 6), "rpu_present_flag": 1,
                     "el_present_flag": dv.get("el", 0), "bl_present_flag": 1,
                     "dv_bl_signal_compatibility_id": dv.get("compat", 1)})
    if hdr == "hdr10":
        side.append({"side_data_type": "Mastering display metadata"})
        side.append({"side_data_type": "Content light level metadata", "max_content": 1000, "max_average": 400})
    if side:
        stream["side_data_list"] = side
    return stream


def audio(codec="truehd", profile="", channels=8, bitrate=None, lang="eng", title="", default=False,
          commentary=False, duration=7200.0, stats=True, bit_rate_field=False) -> dict[str, Any]:
    stream: dict[str, Any] = {
        "codec_name": codec, "codec_type": "audio", "channels": channels,
        "channel_layout": {8: "7.1", 6: "5.1(side)", 2: "stereo", 1: "mono"}.get(channels, ""),
        "sample_rate": "48000",
        "disposition": {"default": int(default), "comment": int(commentary)},
        "tags": {"language": lang},
    }
    if profile:
        stream["profile"] = profile
    if title:
        stream["tags"]["title"] = title
    if bitrate and stats:
        stream["tags"].update({"BPS": str(bitrate), "DURATION": clock(duration),
                               "NUMBER_OF_BYTES": str(int(bitrate * duration / 8))})
    if bitrate and bit_rate_field:
        stream["bit_rate"] = str(bitrate)
    return stream


def subtitle(lang="eng", codec="hdmv_pgs_subtitle", forced=False, sdh=False, title="") -> dict[str, Any]:
    stream = {"codec_name": codec, "codec_type": "subtitle",
              "disposition": {"default": 0, "forced": int(forced), "hearing_impaired": int(sdh)},
              "tags": {"language": lang}}
    if title:
        stream["tags"]["title"] = title
    return stream


def cover_art() -> dict[str, Any]:
    return {"codec_name": "mjpeg", "codec_type": "video", "width": 600, "height": 900,
            "disposition": {"default": 0, "attached_pic": 1}, "tags": {"filename": "cover.jpg"}}


def ffprobe(streams: list[dict[str, Any]], duration=7200.0, size=None, chapters=24, title="",
            container="matroska,webm", filename="/media/film.mkv") -> dict[str, Any]:
    """Assemble a whole ffprobe answer. Size defaults to what the tracks' bitrates add up to."""
    for index, stream in enumerate(streams):
        stream["index"] = index
    if size is None:
        total = 0
        for stream in streams:
            rate = stream.get("tags", {}).get("BPS") or stream.get("bit_rate") or 0
            total += int(int(rate) * duration / 8)
        size = int(total * 1.002) or 1_000_000
    fmt: dict[str, Any] = {
        "filename": filename, "nb_streams": len(streams), "format_name": container,
        "duration": f"{duration:.6f}", "size": str(size),
        "bit_rate": str(int(size * 8 / duration)) if duration else "0", "tags": {},
    }
    if title:
        fmt["tags"]["title"] = title
    return {
        "streams": streams,
        "chapters": [{"id": i, "start_time": f"{i * duration / max(chapters, 1):.6f}"} for i in range(chapters)],
        "format": fmt,
    }


def frames(*kinds: str) -> dict[str, Any]:
    """First-frame probe. kinds: "hdr10plus", "dv"."""
    names = {"hdr10plus": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)", "dv": "Dolby Vision RPU Data"}
    return {"frames": [{"side_data_list": [{"side_data_type": names[k]} for k in kinds]}]}


X265 = ("x265 (build 199) - 3.5+1-f0c1022b6:[Linux][GCC 11.2.0][64 bit] 10bit - H.265/HEVC codec - "
        "Copyright 2013-2018 (c) Multicoreware, Inc - http://x265.org - options: cpuid=1111039 frame-threads=4 "
        "wpp no-pmode no-pme no-psnr no-ssim log-level=2 bitdepth=10 fps=24000/1001 input-res=3840x2160 "
        "level-idc=51 high-tier=1 ref=4 no-allow-non-conformance repeat-headers bframes=8 rc-lookahead=60 "
        "{rate} qcomp=0.60 aq-mode={aq} aq-strength=1.00 psy-rd=2.00 psy-rdoq=1.00 deblock={deblock} {sao} "
        "selective-sao=0 hdr10 hdr10-opt")

X264 = ("x264 - core 164 r3107 a8b68eb - H.264/MPEG-4 AVC codec - Copyleft 2003-2023 - "
        "http://www.videolan.org/x264.html - options: cabac=1 ref=4 deblock=1:-3:-3 analyse=0x3:0x133 me=umh "
        "subme=10 psy=1 psy_rd=1.00:0.00 rc_lookahead=60 {rate} qcomp=0.60 qpmin=0 qpmax=69 aq=3:0.80")


def x265(crf=None, bitrate_kbps=None, sao=False, deblock="-3:-3", aq=3) -> str:
    rate = f"crf={crf:.1f}" if crf is not None else f"bitrate={bitrate_kbps} rc=abr"
    return X265.format(rate=rate, aq=aq, deblock=deblock, sao="sao" if sao else "no-sao")


def x264(crf=None, bitrate_kbps=None) -> str:
    rate = f"rc=crf mbtree=1 crf={crf:.1f}" if crf is not None else f"rc=2pass mbtree=1 bitrate={bitrate_kbps}"
    return X264.format(rate=rate)
