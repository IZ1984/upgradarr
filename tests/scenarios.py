"""The made-up files the test suite is built on. Every film and episode title here is invented.

Each entry is a raw analysis exactly as Upgradarr stores it: the ffprobe answer, the first-frame
probe, the encoder settings text found in the file, and the file size. `make_fixtures.py` writes
them to tests/fixtures/ffprobe/ as JSON, and the tests read those files.
"""

from __future__ import annotations

from typing import Any

from builders import GB, audio, cover_art, ffprobe, frames, subtitle, video, x264, x265

ATMOS = dict(codec="truehd", profile="Dolby TrueHD + Dolby Atmos", channels=8, bitrate=4_500_000,
             title="TrueHD Atmos 7.1", default=True)
MANY_SUBS = ["eng", "fra", "deu", "spa", "ita", "jpn", "nld", "swe", "dan", "nor"]


def raw(probe: dict[str, Any], frame_kinds: tuple[str, ...] = (), encoder_text: str | None = None) -> dict[str, Any]:
    return {"probe": probe, "frames": frames(*frame_kinds) if frame_kinds else {"frames": []},
            "encoder_text": encoder_text, "size": int(probe["format"]["size"])}


def build_all() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}

    # ---- "The Lantern Keeper" (1974): a very grainy film -------------------------------------
    d = 7384.5
    lantern_subs = [subtitle("eng"), subtitle("eng", sdh=True, title="English SDH"),
                    subtitle("eng", forced=True, title="Forced")] + [subtitle(lang) for lang in MANY_SUBS[1:]]
    out["lantern_uhd_remux"] = raw(ffprobe([
        video(bitrate=78_000_000, duration=d, hdr="hdr10", dv=dict(profile=7, el=1, compat=6)),
        audio(**ATMOS, duration=d),
        audio("ac3", channels=6, bitrate=640_000, title="Dolby Digital 5.1", duration=d),
        audio("ac3", channels=2, bitrate=192_000, title="Director's Commentary", commentary=True, duration=d),
        *lantern_subs,
    ], duration=d, chapters=28, filename="/media/films/The Lantern Keeper (1974)/The Lantern Keeper (1974) Remux-2160p.mkv"),
        ("dv",))

    out["lantern_uhd_crf22"] = raw(ffprobe([
        video(width=3840, height=1600, bitrate=14_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio(**ATMOS, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=28), ("dv",), x265(crf=22, sao=True, deblock="0:0", aq=1))

    out["lantern_uhd_crf11"] = raw(ffprobe([
        video(width=3840, height=1600, bitrate=41_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio(**ATMOS, duration=d),
        audio("ac3", channels=6, bitrate=640_000, title="Dolby Digital 5.1", duration=d),
        audio("ac3", channels=2, bitrate=192_000, title="Director's Commentary", commentary=True, duration=d),
        *lantern_subs,
    ], duration=d, chapters=28), ("dv",), x265(crf=11))

    out["lantern_uhd_crf11_stripped"] = raw(ffprobe([
        video(width=3840, height=1600, bitrate=41_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio(**ATMOS, duration=d),
        subtitle("eng"), subtitle("eng", forced=True, title="Forced"),
    ], duration=d, chapters=0), ("dv",), x265(crf=11))

    # ---- "Harbour of Glass" (2011) -------------------------------------------------------------
    d = 6120.0
    out["harbour_1080_remux"] = raw(ffprobe([
        video("h264", 1920, 1080, 30_000_000, d),
        audio("dts", profile="DTS-HD MA", channels=6, bitrate=3_800_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16))

    out["harbour_2160_ai_upscale"] = raw(ffprobe([
        video(bitrate=18_000_000, duration=d, title="AI Upscale 2160p"),
        audio("aac", channels=6, bitrate=384_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16), (), x265(crf=18))

    out["harbour_2160_remux"] = raw(ffprobe([
        video(bitrate=62_000_000, duration=d, hdr="hdr10", dv=dict(profile=7, el=1, compat=6)),
        audio(**ATMOS, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16), ("dv",))

    out["harbour_2160_starved"] = raw(ffprobe([
        video(bitrate=5_000_000, duration=d),
        audio("eac3", channels=6, bitrate=640_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0))

    out["harbour_1080_x264_crf17"] = raw(ffprobe([
        video("h264", 1920, 800, 14_000_000, d),
        audio("dts", profile="DTS-HD MA", channels=6, bitrate=3_800_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16), (), x264(crf=17))

    # ---- "Quiet Meridian" (1999) -----------------------------------------------------------------
    d = 6855.0
    out["meridian_uhd_remux"] = raw(ffprobe([
        video(bitrate=55_000_000, duration=d, hdr="hdr10"),
        audio("dts", profile="DTS-HD MA", channels=8, bitrate=5_100_000, default=True, duration=d),
        subtitle("eng"), subtitle("fra"),
    ], duration=d, chapters=20))

    # A streaming copy in MP4: no Matroska statistics, bitrates only in the stream fields.
    out["meridian_1080_webdl"] = raw(ffprobe([
        video("h264", 1920, 1080, 8_000_000, d, stats=False, bit_rate_field=True),
        audio("eac3", channels=6, bitrate=640_000, default=True, duration=d, stats=False, bit_rate_field=True),
        subtitle("eng", codec="mov_text"),
    ], duration=d, chapters=0, container="mov,mp4,m4a,3gp,3g2,mj2"))

    out["meridian_uhd_hdr10_webdl"] = raw(ffprobe([
        video(bitrate=16_000_000, duration=d, hdr="hdr10"),
        audio("eac3", profile="Dolby Digital Plus + Dolby Atmos", channels=6, bitrate=768_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0))

    out["meridian_uhd_dv_webdl"] = raw(ffprobe([
        video(bitrate=16_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio("eac3", profile="Dolby Digital Plus + Dolby Atmos", channels=6, bitrate=768_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0), ("dv",))

    out["meridian_uhd_dv_hdr10plus"] = raw(ffprobe([
        video(bitrate=16_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio("eac3", profile="Dolby Digital Plus + Dolby Atmos", channels=6, bitrate=768_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0), ("dv", "hdr10plus"))

    out["meridian_uhd_dv_profile5"] = raw(ffprobe([
        video(bitrate=16_000_000, duration=d, dv=dict(profile=5, compat=0)),
        audio("eac3", profile="Dolby Digital Plus + Dolby Atmos", channels=6, bitrate=768_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0), ("dv",))

    # Gains Dolby Vision, loses lossless sound: a genuine trade-off against the remux.
    out["meridian_uhd_dv_lossy_encode"] = raw(ffprobe([
        video(bitrate=48_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio("eac3", profile="Dolby Digital Plus + Dolby Atmos", channels=6, bitrate=768_000, default=True, duration=d),
        subtitle("eng"), subtitle("fra"),
    ], duration=d, chapters=20), ("dv",), x265(crf=13))

    # ---- "Saltwater Parade" (1986): two cuts -----------------------------------------------------
    for name, seconds in (("parade_theatrical", 6732.0), ("parade_extended", 6856.0)):
        out[name] = raw(ffprobe([
            video("h264", 1920, 1080, 28_000_000, seconds),
            audio("dts", profile="DTS-HD MA", channels=6, bitrate=3_600_000, default=True, duration=seconds),
            subtitle("eng"),
        ], duration=seconds, chapters=18))

    out["parade_pal_dvd"] = raw(ffprobe([
        video("mpeg2video", 720, 576, 6_000_000, 6732.0 * 0.959, fps="25/1"),
        audio("ac3", channels=6, bitrate=448_000, default=True, duration=6732.0 * 0.959),
        subtitle("eng", codec="dvd_subtitle"),
    ], duration=6732.0 * 0.959, chapters=18))

    out["parade_ntsc_dvd"] = raw(ffprobe([
        video("mpeg2video", 720, 480, 6_000_000, 6732.0),
        audio("ac3", channels=6, bitrate=448_000, default=True, duration=6732.0),
        subtitle("eng", codec="dvd_subtitle"),
    ], duration=6732.0, chapters=18))

    # ---- The forum case: a streaming copy replaced by a much smaller re-encode ---------------------
    d = 2280.0
    out["series_webdl_2160"] = raw(ffprobe([
        video(bitrate=16_000_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio("eac3", channels=6, bitrate=640_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0), ("dv",))
    out["series_small_reencode_2160"] = raw(ffprobe([
        video(bitrate=4_400_000, duration=d, hdr="hdr10", dv=dict(profile=8, compat=1)),
        audio("eac3", profile="Dolby Digital Plus + Dolby Atmos", channels=6, bitrate=640_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0), ("dv",), x265(bitrate_kbps=4400))
    out["series_stereo_1080"] = raw(ffprobe([
        video("h264", 1920, 1080, 6_000_000, d),
        audio("aac", channels=2, bitrate=192_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0))
    out["series_surround_1080"] = raw(ffprobe([
        video("h264", 1920, 1080, 6_000_000, d),
        audio("eac3", channels=6, bitrate=640_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=0))

    # ---- Fakes and mislabelled files ---------------------------------------------------------------
    d = 6120.0
    out["fake_remux_is_encode"] = raw(ffprobe([
        video(bitrate=22_000_000, duration=d, hdr="hdr10"),
        audio(**ATMOS, duration=d), subtitle("eng"),
    ], duration=d), (), x265(crf=20))
    out["mislabelled_2160_is_1080"] = raw(ffprobe([
        video("h264", 1920, 1080, 9_000_000, d),
        audio("ac3", channels=6, bitrate=640_000, default=True, duration=d), subtitle("eng"),
    ], duration=d))
    out["sample_90_seconds"] = raw(ffprobe([
        video("h264", 1920, 1080, 9_000_000, 90.0),
        audio("ac3", channels=6, bitrate=640_000, default=True, duration=90.0),
    ], duration=90.0, chapters=0))
    out["tiny_fake_2160"] = raw(ffprobe([
        video(bitrate=900_000, duration=d),
        audio("aac", channels=2, bitrate=128_000, default=True, duration=d),
    ], duration=d, chapters=0))
    out["old_windows_media"] = raw(ffprobe([
        video("wmv3", 1280, 720, 3_000_000, d, stats=False, bit_rate_field=True),
        audio("wmav2", channels=2, bitrate=128_000, default=True, duration=d, stats=False, bit_rate_field=True),
    ], duration=d, chapters=0, container="asf"))
    out["audio_only"] = raw(ffprobe([
        audio("mp3", channels=2, bitrate=320_000, default=True, duration=d), cover_art(),
    ], duration=d, chapters=0))
    out["smoothed_60fps"] = raw(ffprobe([
        video("h264", 1920, 1080, 12_000_000, d, fps="60000/1001"),
        audio("dts", profile="DTS-HD MA", channels=6, bitrate=3_800_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16))

    # ---- Awkward metadata --------------------------------------------------------------------------
    # Statistics tags left over from the disc copy this was made from: they claim 80 Mbit/s,
    # but the file is 9 GB. They must be ignored and the bitrate estimated from the size.
    stale = ffprobe([
        video(bitrate=80_000_000, duration=d, hdr="hdr10"),
        audio("eac3", channels=6, bitrate=640_000, default=True, duration=d), subtitle("eng"),
    ], duration=d, size=9 * GB)
    out["stale_statistics"] = raw(stale)

    # No statistics and no bitrate fields anywhere: everything has to come from the file size.
    bare = ffprobe([
        video(bitrate=0, duration=d, stats=False),
        audio("ac3", channels=6, bitrate=0, default=True, duration=d, stats=False), subtitle("eng"),
    ], duration=d, size=12 * GB)
    out["no_bitrate_anywhere"] = raw(bare)

    # A cover picture stored as a second "video" track must not be mistaken for the film.
    out["with_cover_art"] = raw(ffprobe([
        cover_art(),
        video("h264", 1920, 1080, 30_000_000, d),
        audio("dts", profile="DTS-HD MA", channels=6, bitrate=3_800_000, default=True, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16))

    # A foreign-language film: original French track plus an English dub.
    out["foreign_remux_fra_eng"] = raw(ffprobe([
        video("h264", 1920, 1080, 30_000_000, d),
        audio("dts", profile="DTS-HD MA", channels=6, bitrate=3_800_000, lang="fre", default=True, duration=d),
        audio("ac3", channels=6, bitrate=640_000, lang="eng", duration=d),
        subtitle("eng"), subtitle("eng", forced=True),
    ], duration=d, chapters=16))
    out["foreign_dub_only_2160"] = raw(ffprobe([
        video(bitrate=50_000_000, duration=d, hdr="hdr10"),
        audio(**ATMOS, duration=d),
        subtitle("eng"),
    ], duration=d, chapters=16))
    return out


# Release names used with the fixtures above. Invented, in the usual scene style.
RELEASE_NAMES = {
    "harbour_2160_ai_upscale": "Harbour.of.Glass.2011.2160p.AI.Upscale.BluRay.x265.AAC.5.1-NOGRP",
    "fake_remux_is_encode": "Harbour.of.Glass.2011.2160p.UHD.BluRay.REMUX.HDR.HEVC.TrueHD.Atmos.7.1-NOGRP",
    "mislabelled_2160_is_1080": "Harbour.of.Glass.2011.2160p.WEB-DL.DDP5.1.HDR.H.265-NOGRP",
    "lantern_uhd_crf22": "The.Lantern.Keeper.1974.2160p.UHD.BluRay.x265.DV.HDR.TrueHD.Atmos.7.1-NOGRP",
    "lantern_uhd_crf11": "The.Lantern.Keeper.1974.2160p.UHD.BluRay.x265.DV.HDR.TrueHD.Atmos.7.1-OTHER",
}
