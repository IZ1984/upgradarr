"""Compares two measured files and reaches a verdict in plain words.

Pure logic: no disk, no network. Every check returns a grade from -2 (clearly worse) to +2
(clearly better) for the NEW file against the OLD one, or None when it could not tell.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import preferences
from .claims import Claims, find_upscale_marker, parse_claims
from .facts import RES_LABEL, AudioFacts, MediaFacts, VideoFacts
from .rules import DEFAULT_RULES

VERDICTS = {
    "real_upgrade": "Real upgrade",
    "equal_smaller": "Equal but smaller",
    "sidegrade": "Sidegrade",
    "downgrade": "Downgrade",
    "different_cut": "Different cut",
    "suspicious": "Suspicious",
    "new_file": "New file",
    "could_not_check": "Could not check",
}

_CONF_ORDER = {"low": 0, "medium": 1, "high": 2}
_RES_ORDER = {"sd": 0, "720": 1, "1080": 2, "2160": 3}
_RES_DOWN = {"2160": "1080", "1080": "720", "720": "sd", "sd": "sd"}
_BAD_CONTAINERS = ("asf", "rm", "rmvb")


@dataclass
class Finding:
    key: str
    grade: int | None
    text: str
    short: str = ""
    confidence: str = "high"
    core: bool = True


@dataclass
class Problem:
    key: str
    text: str
    hard: bool = True


@dataclass
class Context:
    release_name: str | None = None
    listed_runtime: float | None = None      # seconds, as the app lists it
    kind: str = "movie"                      # "movie" or "episode"
    original_language: str | None = None     # three-letter code
    languages: tuple[str, ...] = ()          # languages the user cares about; empty = all
    old_name: str | None = None              # file or release name of the existing file
    prefer_groups: tuple[str, ...] = ()      # best first
    prefer_words: tuple[str, ...] = ()       # most important first
    avoid_words: tuple[str, ...] = ()
    converted: bool = False                  # the file changed after the import


@dataclass
class Result:
    verdict: str
    headline: str
    confidence: str = "high"
    findings: list[Finding] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    quality_verdict: str | None = None       # what it would be if the cut were the same
    size_delta: int | None = None

    @property
    def label(self) -> str:
        return VERDICTS[self.verdict]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict, "label": self.label, "headline": self.headline,
            "confidence": self.confidence, "flags": list(self.flags),
            "quality_verdict": self.quality_verdict, "size_delta": self.size_delta,
            "findings": [dict(f.__dict__) for f in self.findings],
            "problems": [dict(p.__dict__) for p in self.problems],
        }


# ---- small formatters ----------------------------------------------------------------------

def fmt_size(nbytes: int | float | None) -> str:
    if nbytes is None:
        return "?"
    value = abs(nbytes)
    if value >= 1e9:
        return f"{value / 1e9:.1f} GB"
    return f"{value / 1e6:.0f} MB"


def fmt_rate(bps: int | float | None) -> str:
    if not bps:
        return "?"
    if bps >= 1e6:
        return f"{bps / 1e6:.1f} Mbit/s"
    return f"{bps / 1e3:.0f} kbit/s"


def fmt_span(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = int(round(abs(seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {secs:02d} s"
    return f"{secs} s"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _min_conf(*levels: str) -> str:
    return min(levels, key=lambda level: _CONF_ORDER.get(level, 0))


# ---- helpers on facts ----------------------------------------------------------------------

def efficient_bitrate(video: VideoFacts | None, rules: dict[str, Any]) -> float | None:
    """Video bitrate made comparable across codecs (HEVC-equivalent bit/s)."""
    if not video or not video.bitrate:
        return None
    factor = rules["codec_efficiency"].get(video.codec, rules["codec_efficiency_unknown"])
    return video.bitrate * factor


def upscale_marker(facts: MediaFacts | None, release_name: str | None = None) -> str | None:
    if not facts:
        return find_upscale_marker(release_name)
    return find_upscale_marker(release_name, facts.title, facts.video.title if facts.video else None)


def effective_class(facts: MediaFacts, rules: dict[str, Any], upscaled: bool) -> tuple[str | None, str]:
    """The resolution class a file deserves, and why it was lowered (empty when it was not)."""
    video = facts.video
    if not video or not video.res_class:
        return None, ""
    stored = video.res_class
    if upscaled:
        return _RES_DOWN[stored], "upscale"
    eff = efficient_bitrate(video, rules)
    if eff is not None and eff / 1e6 < rules["starved_mbps"][stored]:
        return _RES_DOWN[stored], "starved"
    return stored, ""


def best_audio(facts: MediaFacts, original_language: str | None) -> tuple[AudioFacts | None, bool]:
    """The main audio track, and whether it is in the original language (when that is known)."""
    tracks = [a for a in facts.audio if not a.commentary] or list(facts.audio)
    if not tracks:
        return None, False
    in_original = False
    if original_language:
        same = [a for a in tracks if a.language == original_language]
        if same:
            tracks, in_original = same, True
    return max(tracks, key=lambda a: (a.tier, a.channels or 0, a.bitrate or 0)), in_original


# ---- the checks ----------------------------------------------------------------------------

def check_resolution(new: MediaFacts, old: MediaFacts, rules: dict[str, Any],
                     new_upscaled: bool, old_upscaled: bool) -> tuple[Finding, str | None, str | None]:
    new_cls, new_why = effective_class(new, rules, new_upscaled)
    old_cls, old_why = effective_class(old, rules, old_upscaled)
    if new_cls is None or old_cls is None:
        return Finding("resolution", None, "Picture size could not be read for one of the files.",
                       confidence="low"), new_cls, old_cls
    new_v, old_v = new.video, old.video
    assert new_v and old_v
    stored = f"{new_v.width}×{new_v.height} against {old_v.width}×{old_v.height}"
    notes = []
    confidence = "high"
    names = {}
    for side, who, video, why in (("new", "The new file", new_v, new_why), ("old", "The existing file", old_v, old_why)):
        names[side] = RES_LABEL[video.res_class]
        if why == "upscale":
            names[side] = f"an upscale (not real {RES_LABEL[video.res_class]})"
            notes.append(f"{who} is marked as an upscale, so its stored {RES_LABEL[video.res_class]} size is not counted.")
        elif why == "starved":
            names[side] = f"{RES_LABEL[video.res_class]} in name only ({fmt_rate(video.bitrate)} is too little data for it)"
            notes.append(f"{who} is stored as {RES_LABEL[video.res_class]} but at {fmt_rate(video.bitrate)} "
                         "it carries too little data to show that much detail.")
            confidence = _min_conf(confidence, video.bitrate_confidence)
    diff = _RES_ORDER[new_cls] - _RES_ORDER[old_cls]
    if diff > 0:
        finding = Finding("resolution", 2, f"Resolution: higher ({stored}).",
                          f"{names['new']} replaces {names['old']}", confidence)
    elif diff < 0:
        finding = Finding("resolution", -2, f"Resolution: lower ({stored}).",
                          f"{names['new']} replacing {names['old']}", confidence)
    else:
        finding = Finding("resolution", 0, f"Resolution: same class ({stored}).", "", confidence)
    if notes:
        finding.text += " " + " ".join(notes)
    return finding, new_cls, old_cls


def _ratio_grade(ratio: float, rules: dict[str, Any]) -> int:
    if ratio >= rules["ratio_clear_better"]:
        return 2
    if ratio >= rules["ratio_slight_better"]:
        return 1
    if ratio > rules["ratio_slight_worse"]:
        return 0
    if ratio > rules["ratio_clear_worse"]:
        return -1
    return -2


def check_fidelity(new: MediaFacts, old: MediaFacts, rules: dict[str, Any]) -> Finding:
    """How much picture information each file keeps. Only meaningful at the same resolution class."""
    new_v, old_v = new.video, old.video
    assert new_v and old_v
    new_eff, old_eff = efficient_bitrate(new_v, rules), efficient_bitrate(old_v, rules)
    if not new_eff or not old_eff:
        return Finding("fidelity", None, "Picture data rate is unknown for one of the files, so it was not compared.",
                       confidence="low")
    ratio = new_eff / old_eff
    confidence = _min_conf(new_v.bitrate_confidence, old_v.bitrate_confidence)
    rates = f"{fmt_rate(new_v.bitrate)} {new_v.codec.upper()} against {fmt_rate(old_v.bitrate)} {old_v.codec.upper()}"
    new_enc, old_enc = new_v.encoder, old_v.encoder
    cls = new_v.res_class or "1080"

    if new_enc and not old_enc and ratio < rules["encode_reference_ratio"]:
        # The existing file is the reference; an encode of it can be equal at best.
        old_cls = old_v.res_class or cls
        grainy = (old_v.bitrate or 0) / 1e6 >= rules["grain_reference_mbps"].get(old_cls, float("inf"))
        grain_note = " The existing file's very high data rate suggests heavy grain or fine detail, so the bar was raised." if grainy else ""
        if new_enc.mode == "crf" and new_enc.crf is not None:
            tighten = rules["grain_crf_tighten"] if grainy else 0
            same_max = rules["crf_same_max"][cls] - tighten
            slight_max = rules["crf_slight_max"][cls] - tighten
            if new_enc.crf <= same_max:
                grade, word, short = 0, "a near-transparent encode", ""
            elif new_enc.crf <= slight_max:
                grade, word, short = -1, "a good but not transparent encode", f"slightly more compressed picture (CRF {new_enc.crf:g})"
            else:
                grade, word, short = -2, "a heavily compressed encode", f"heavily compressed picture (CRF {new_enc.crf:g})"
            text = (f"Picture: {word} ({new_enc.short()}) keeping {ratio:.0%} of the existing file's data "
                    f"({rates}).{grain_note}")
            confidence = _min_conf(confidence, "high")
        else:
            if ratio >= rules["encode_ratio_same_min"]:
                grade, short = 0, ""
            elif ratio >= rules["encode_ratio_slight_min"]:
                grade, short = -1, f"picture re-encoded to {ratio:.0%} of the data"
            else:
                grade, short = -2, f"picture re-encoded to only {ratio:.0%} of the data"
            text = (f"Picture: a re-encode ({new_enc.short()}, no quality setting recorded) keeping {ratio:.0%} "
                    f"of the existing file's data ({rates}).{grain_note}")
            confidence = _min_conf(confidence, "medium")
        finding = Finding("fidelity", grade, text, short, confidence)
    else:
        grade = _ratio_grade(ratio, rules)
        if (grade != 0 and new_enc and old_enc and new_enc.library == old_enc.library
                and new_enc.crf is not None and old_enc.crf is not None):
            crf_delta = new_enc.crf - old_enc.crf       # lower CRF = better
            if (grade > 0 and crf_delta >= 3) or (grade < 0 and crf_delta <= -3):
                finding = Finding(
                    "fidelity", 0,
                    f"Picture: the data rates ({rates}) and the encoder settings (CRF {new_enc.crf:g} against "
                    f"{old_enc.crf:g}) point in opposite directions, so no difference is claimed.",
                    "", "low")
                return _with_encoder_notes(finding, new_v, old_v, rules)
        words = {2: "clearly more", 1: "somewhat more", 0: "about the same", -1: "somewhat less", -2: "much less"}
        short = {2: f"{ratio:.1f}× the picture data", 1: "more picture data", 0: "",
                 -1: "less picture data", -2: f"only {ratio:.0%} of the picture data"}[grade]
        text = f"Picture: {words[grade]} data than the existing file ({rates}; {ratio:.0%} after allowing for the codec)."
        if not new_enc and old_enc and grade > 0 and old_enc.crf is not None:
            if old_enc.crf <= rules["crf_same_max"].get(old_v.res_class or cls, 16):
                grade = 1
                short = "an untouched copy replaces a near-transparent encode"
                text += f" The existing encode was already near-transparent (CRF {old_enc.crf:g}), so the visible gain is small."
        finding = Finding("fidelity", grade, text, short, _min_conf(confidence, "high"))
    return _with_encoder_notes(finding, new_v, old_v, rules)


def _with_encoder_notes(finding: Finding, new_v: VideoFacts, old_v: VideoFacts, rules: dict[str, Any]) -> Finding:
    enc = new_v.encoder
    if enc and enc.sao is True:
        old_cls = old_v.res_class or ""
        if (old_v.bitrate or 0) / 1e6 >= rules["grain_reference_mbps"].get(old_cls, float("inf")):
            finding.text += " The encoder's SAO filter was left on, which tends to smooth away grain."
    return finding


def check_hdr(new: MediaFacts, old: MediaFacts) -> tuple[Finding, list[str]]:
    new_v, old_v = new.video, old.video
    assert new_v and old_v
    flags = []
    labels = f"{old_v.hdr_label} → {new_v.hdr_label}"
    if new_v.is_hdr != old_v.is_hdr:
        if new_v.is_hdr:
            finding = Finding("hdr", 2, f"HDR: gained ({labels}).", f"adds {new_v.hdr_label}")
        else:
            finding = Finding("hdr", -2, f"HDR: lost ({labels}).", f"loses HDR ({old_v.hdr_label})")
    else:
        diff = new_v.hdr_tier - old_v.hdr_tier
        if diff > 0:
            finding = Finding("hdr", 1, f"HDR: a richer format ({labels}).", f"adds {new_v.hdr_label}")
        elif diff < 0:
            finding = Finding("hdr", -1, f"HDR: a plainer format ({labels}).", f"drops to {new_v.hdr_label}")
        else:
            finding = Finding("hdr", 0, f"HDR: same ({new_v.hdr_label}).")
    if new_v.dv and not new_v.dv_has_fallback:
        flags.append("dv_no_fallback")
        finding.text += " This Dolby Vision has no HDR10 fallback and shows wrong colours on screens without Dolby Vision."
    if old_v.dv and old_v.dv_el_present and new_v.dv and not new_v.dv_el_present:
        flags.append("dv_layer_dropped")
        finding.text += (" The existing file's Dolby Vision is dual layer and the new one is single layer. "
                         "Most players show no difference; whether detail was lost cannot be measured.")
    return finding, flags


def check_audio(new: MediaFacts, old: MediaFacts, ctx: Context, rules: dict[str, Any]) -> Finding:
    new_a, new_orig = best_audio(new, ctx.original_language)
    old_a, old_orig = best_audio(old, ctx.original_language)
    if not new_a and not old_a:
        return Finding("audio", None, "Sound: neither file has an audio track.", confidence="low")
    if not new_a:
        return Finding("audio", -2, "Sound: the new file has no audio track.", "no sound")
    if not old_a:
        return Finding("audio", 2, "Sound: the existing file has no audio track.", "adds sound")
    labels = f"{old_a.describe()} → {new_a.describe()}"
    if old_orig and not new_orig:
        return Finding("audio", -2, f"Sound: the original-language track is missing from the new file ({labels}).",
                       "loses the original-language sound")
    if (new_a.tier >= 4) != (old_a.tier >= 4):
        if new_a.tier >= 4:
            return Finding("audio", 2, f"Sound: lossless replaces lossy ({labels}).", "lossless sound replaces lossy")
        return Finding("audio", -2, f"Sound: lossy replaces lossless ({labels}).", "loses lossless sound")
    if (new_a.tier == 1) != (old_a.tier == 1):
        if old_a.tier == 1:
            return Finding("audio", 2, f"Sound: surround replaces stereo ({labels}).", "surround sound replaces stereo")
        return Finding("audio", -2, f"Sound: stereo replaces surround ({labels}).", "loses surround sound")
    if new_a.tier != old_a.tier:
        if new_a.tier > old_a.tier:
            return Finding("audio", 1, f"Sound: gains object audio ({labels}).", f"adds {new_a.label}")
        return Finding("audio", -1, f"Sound: loses object audio ({labels}).", f"loses {old_a.label}")
    if (new_a.channels or 0) != (old_a.channels or 0):
        if (new_a.channels or 0) > (old_a.channels or 0):
            return Finding("audio", 1, f"Sound: more channels ({labels}).", f"{new_a.channel_label} sound")
        return Finding("audio", -1, f"Sound: fewer channels ({labels}).", f"drops to {new_a.channel_label} sound")
    if not new_a.lossless and new_a.bitrate and old_a.bitrate:
        ratio = new_a.bitrate / old_a.bitrate
        limit = rules["audio_lossy_bitrate_ratio"]
        rates = f"{fmt_rate(old_a.bitrate)} → {fmt_rate(new_a.bitrate)}"
        if ratio >= limit:
            return Finding("audio", 1, f"Sound: same kind, higher bitrate ({labels}, {rates}).", "higher-bitrate sound")
        if ratio <= 1 / limit:
            return Finding("audio", -1, f"Sound: same kind, lower bitrate ({labels}, {rates}).", "lower-bitrate sound")
    kind = "lossless" if new_a.lossless else "lossy"
    return Finding("audio", 0, f"Sound: same ({new_a.describe()}, {kind}).")


def check_tracks(new: MediaFacts, old: MediaFacts, ctx: Context) -> tuple[Finding, list[str]]:
    def wanted(lang: str) -> bool:
        return not ctx.languages or lang in ctx.languages

    flags, lost, gained = [], [], []
    old_langs = {a.language for a in old.audio if not a.commentary and wanted(a.language)}
    new_langs = {a.language for a in new.audio if not a.commentary}
    missing = sorted(old_langs - new_langs)
    if missing and new.audio:
        lost.append(f"audio in {', '.join(missing)}")
        flags.append("loses_audio_language")

    old_comm = sum(1 for a in old.audio if a.commentary)
    new_comm = sum(1 for a in new.audio if a.commentary)
    if old_comm > new_comm:
        lost.append(_plural(old_comm - new_comm, "commentary track"))
        flags.append("loses_commentary")
    elif new_comm > old_comm:
        gained.append(_plural(new_comm - old_comm, "commentary track"))

    old_subs = {s.language for s in old.subtitles if wanted(s.language)}
    new_subs = {s.language for s in new.subtitles}
    sub_missing = sorted(old_subs - new_subs)
    if sub_missing:
        if len(sub_missing) <= 3:
            lost.append(f"subtitles in {', '.join(sub_missing)}")
        else:
            lost.append(f"subtitles in {len(sub_missing)} languages")
        flags.append("loses_subtitles")
    extra = sorted({s.language for s in new.subtitles if wanted(s.language)} - {s.language for s in old.subtitles})
    if extra:
        gained.append(f"subtitles in {_plural(len(extra), 'more language')}")

    old_forced = {s.language for s in old.subtitles if s.forced and wanted(s.language)}
    new_forced = {s.language for s in new.subtitles if s.forced}
    forced_missing = sorted(old_forced - new_forced)
    if forced_missing:
        lost.append(f"forced subtitles ({', '.join(forced_missing)})")
        flags.append("loses_forced_subtitles")

    if old.chapters and not new.chapters:
        lost.append("chapter markers")
        flags.append("loses_chapters")

    counts = (f"{len(new.audio)} audio and {len(new.subtitles)} subtitle tracks, "
              f"against {len(old.audio)} and {len(old.subtitles)}")
    if lost:
        return Finding("tracks", -1, f"Extras: loses {'; '.join(lost)} ({counts}).",
                       "loses " + ", ".join(lost), core=False), flags
    if gained:
        return Finding("tracks", 1, f"Extras: gains {'; '.join(gained)} ({counts}).",
                       "gains " + ", ".join(gained), core=False), flags
    return Finding("tracks", 0, f"Extras: nothing lost ({counts}).", core=False), flags


def check_runtime(new: MediaFacts, old: MediaFacts, rules: dict[str, Any]) -> tuple[Finding | None, list[str]]:
    if not new.duration or not old.duration:
        return None, []
    delta = new.duration - old.duration
    longer = max(new.duration, old.duration)
    ratio = new.duration / old.duration
    new_fps = new.video.fps if new.video else None
    old_fps = old.video.fps if old.video else None

    def is_pal(fps: float | None) -> bool:
        return fps is not None and 24.9 <= fps <= 25.1

    def is_film(fps: float | None) -> bool:
        return fps is not None and 23.5 <= fps <= 24.1

    if 0.955 <= ratio <= 0.963 and is_pal(new_fps) and is_film(old_fps):
        return Finding("runtime", -1, "Runtime: the new file is a PAL transfer, sped up by 4% "
                       f"({fmt_span(new.duration)} against {fmt_span(old.duration)}). Voices and music sound higher.",
                       "PAL speed-up (plays 4% fast)", core=False), ["pal_speedup"]
    if 1.038 <= ratio <= 1.047 and is_film(new_fps) and is_pal(old_fps):
        return Finding("runtime", 1, "Runtime: the existing file is a sped-up PAL transfer; the new one plays at the "
                       "correct film speed.", "plays at the correct speed", core=False), []
    limit = max(rules["different_cut_seconds"], rules["different_cut_fraction"] * longer)
    if abs(delta) > limit:
        word = "longer" if delta > 0 else "shorter"
        return Finding("runtime", None, f"Runtime: {fmt_span(delta)} {word} than the existing file "
                       f"({fmt_span(new.duration)} against {fmt_span(old.duration)}). This is a different cut or version.",
                       f"{fmt_span(delta)} {word} than the file you have", core=False), ["different_cut"]
    return Finding("runtime", 0, f"Runtime: same ({fmt_span(new.duration)}).", core=False), []


def standalone_problems(new: MediaFacts, claims: Claims, ctx: Context, old: MediaFacts | None,
                        rules: dict[str, Any]) -> list[Problem]:
    """Checks on the new file alone: is it what it says it is?"""
    problems: list[Problem] = []
    video = new.video
    if not video:
        return [Problem("no_video", "The file has no video track.")]
    if not new.duration or new.duration <= 0:
        problems.append(Problem("no_duration", "The file reports no playing time."))
    if any(part.strip() in _BAD_CONTAINERS for part in new.container.lower().split(",")):
        problems.append(Problem("bad_container", f"The file is in an old container format ({new.container}) that real "
                                "releases no longer use."))

    marker = upscale_marker(new, ctx.release_name)
    if marker:
        problems.append(Problem("upscale", f"It is marked as an upscale (“{marker}”): the picture was enlarged, "
                                f"not sourced at {RES_LABEL[video.res_class]}.", hard=bool(rules["upscale_is_suspicious"])))

    cls = video.res_class
    if cls and claims.resolution and _RES_ORDER[cls] < _RES_ORDER[claims.resolution]:
        problems.append(Problem("resolution_mismatch", f"The name says {RES_LABEL[claims.resolution]} but the picture "
                                f"is {video.width}×{video.height} ({RES_LABEL[cls]})."))
    if claims.hdr and not video.is_hdr:
        promised = "Dolby Vision" if claims.dv else "HDR"
        problems.append(Problem("hdr_mismatch", f"The name promises {promised} but the picture is plain SDR."))
    if claims.remux and video.encoder:
        problems.append(Problem("fake_remux", "The name says REMUX (an untouched disc copy) but the video was "
                                f"re-encoded ({video.encoder.short()})."))

    eff = efficient_bitrate(video, rules)
    if cls and eff is not None and eff / 1e6 < rules["absurd_mbps"][cls]:
        problems.append(Problem("absurd_bitrate", f"At {fmt_rate(video.bitrate)} the picture carries far too little "
                                f"data to be a real {RES_LABEL[cls]} file.",
                                hard=video.bitrate_confidence != "low"))

    if ctx.kind == "movie" and ctx.listed_runtime and ctx.listed_runtime >= 20 * 60 and new.duration:
        ratio = new.duration / ctx.listed_runtime
        if ratio < rules["listed_runtime_min_ratio"] or ratio > rules["listed_runtime_max_ratio"]:
            problems.append(Problem("runtime_mismatch", f"It runs {fmt_span(new.duration)} but the film is listed at "
                                    f"{fmt_span(ctx.listed_runtime)}. It may be a sample or the wrong film."))

    # Softer findings: reported, never enough on their own.
    main, _ = best_audio(new, ctx.original_language)
    if main and claims.audio:
        have = {a.label.lower() for a in new.audio} | {a.codec for a in new.audio}
        promised_missing = []
        if "truehd" in claims.audio and "truehd" not in have:
            promised_missing.append("TrueHD")
        if "atmos" in claims.audio and not any(a.object_audio for a in new.audio):
            promised_missing.append("Atmos")
        if "dts-hd ma" in claims.audio and not any(a.codec == "dts" and a.lossless for a in new.audio):
            promised_missing.append("DTS-HD MA")
        if promised_missing:
            problems.append(Problem("audio_mismatch", f"The name promises {', '.join(promised_missing)} sound, "
                                    "which the file does not have.", hard=False))
    if video.duration and new.duration:
        gap = abs(video.duration - new.duration) / max(video.duration, new.duration)
        if gap > rules["duration_mismatch_fraction"]:
            problems.append(Problem("duration_gap", f"The video track runs {fmt_span(video.duration)} but the file "
                                    f"runs {fmt_span(new.duration)}. It may be cut short or padded.", hard=False))
    if old and old.video and video.fps and old.video.fps and video.fps >= 47 and old.video.fps <= 31:
        problems.append(Problem("frame_rate", f"It plays at {video.fps:.0f} frames per second where the existing file "
                                f"plays at {old.video.fps:.2f}. It may be frame-interpolated (“motion smoothing”).",
                                hard=False))
    return problems


# What a conversion should never lose. Codec, sound, encoder traces and a low data rate change on purpose.
_OUTLIVES_CONVERSION = {"no_video", "no_duration", "upscale", "resolution_mismatch", "hdr_mismatch", "runtime_mismatch",
                        "duration_gap"}


def converted_problems(new: MediaFacts, claims: Claims, problems: list[Problem]) -> list[Problem]:
    """The checks that still say something about a file that was converted after the import."""
    kept = [p for p in problems if p.key in _OUTLIVES_CONVERSION]
    if claims.dv and new.video and new.video.is_hdr and not new.video.dv:
        kept.append(Problem("dv_lost", f"The name promises Dolby Vision but the picture is {new.video.hdr_label}."))
    return kept


# ---- verdict -------------------------------------------------------------------------------

def _quality_verdict(findings: list[Finding], new: MediaFacts, old: MediaFacts,
                     rules: dict[str, Any]) -> tuple[str, str, str]:
    """Return (verdict, headline body, confidence) from the core findings."""
    core = [f for f in findings if f.core]
    graded = [f for f in core if f.grade is not None]
    unknown = [f for f in core if f.grade is None]
    better = [f for f in graded if f.grade > 0]
    worse = [f for f in graded if f.grade < 0]
    clear_better = [f for f in better if f.grade >= 2]
    clear_worse = [f for f in worse if f.grade <= -2]
    minor_lost = [f for f in findings if not f.core and f.grade is not None and f.grade < 0 and f.short]

    def shorts(items: list[Finding]) -> str:
        return ", ".join(f.short for f in items if f.short) or "see the details"

    size_ratio = (new.size / old.size) if new.size and old.size else None
    delta = (new.size - old.size) if new.size is not None and old.size is not None else None
    smaller = size_ratio is not None and size_ratio <= rules["smaller_ratio"]
    if delta is None:
        size_note = ""
    elif abs(delta) < 0.02 * (old.size or 1):
        size_note = " About the same size."
    else:
        size_note = f" {fmt_size(delta)} {'bigger' if delta > 0 else 'smaller'}."
    tail = "".join(f" {_cap(f.short)}." for f in minor_lost)
    decisive = (clear_better + clear_worse) or (better + worse) or graded
    confidence = _min_conf(*[f.confidence for f in decisive]) if decisive else "low"

    if clear_better and not clear_worse:
        also = f" But: {shorts(worse)}." if worse else ""
        return "real_upgrade", f"{shorts(clear_better + [f for f in better if f.grade == 1])}.{also}{size_note}{tail}", confidence
    if clear_worse and not clear_better:
        also = f" It does gain: {shorts(better)}." if better else ""
        return "downgrade", f"{shorts(clear_worse + [f for f in worse if f.grade == -1])}.{also}{size_note}{tail}", confidence
    if clear_better and clear_worse:
        return "sidegrade", f"a trade-off. Gains: {shorts(better)}. Loses: {shorts(worse)}.{size_note}{tail}", confidence
    if better and not worse:
        return "real_upgrade", f"a small one. {_cap(shorts(better))}.{size_note}{tail}", confidence
    if worse and not better:
        if smaller:
            return "sidegrade", (f"smaller, but slightly lower quality. {_cap(shorts(worse))}."
                                 f"{size_note}{tail}"), confidence
        return "downgrade", f"a slight one. {_cap(shorts(worse))}.{size_note}{tail}", confidence
    if better and worse:
        return "sidegrade", f"a trade-off. Gains: {shorts(better)}. Loses: {shorts(worse)}.{size_note}{tail}", confidence
    # No graded core difference at all.
    if unknown:
        return "sidegrade", (f"no difference could be shown, but part of the comparison was not possible "
                             f"({unknown[0].text}){size_note}{tail}"), "low"
    if smaller and delta is not None:
        return "equal_smaller", f"picture and sound measure the same, saves {fmt_size(delta)}.{tail}", confidence
    if new.size and old.size and new.size == old.size:
        return "sidegrade", f"this looks like the same file you already have. Nothing gained.{tail}", confidence
    return "sidegrade", f"no real difference in picture or sound.{size_note}{tail}", confidence


def judge(new: MediaFacts | None, old: MediaFacts | None, ctx: Context | None = None,
          rules: dict[str, Any] | None = None, *, new_error: str | None = None,
          new_unreadable: bool = False, old_error: str | None = None) -> Result:
    """Reach a verdict for the new file against the old one.

    new_error / old_error: why a file could not be measured. new_unreadable: ffprobe ran but
    the file is not a playable video (that makes it suspicious rather than merely unchecked).
    """
    rules = rules or DEFAULT_RULES
    ctx = ctx or Context()
    claims = parse_claims(ctx.release_name)

    if new is None:
        if new_unreadable:
            problem = Problem("unreadable", new_error or "The file is not a playable video.")
            return Result("suspicious", f"Suspicious: {problem.text}", "high", problems=[problem])
        return Result("could_not_check", f"Could not check: {new_error or 'the new file could not be measured.'}", "low")

    problems = standalone_problems(new, claims, ctx, old, rules)
    if ctx.converted:
        problems = converted_problems(new, claims, problems)
    hard = [p for p in problems if p.hard]
    flags: list[str] = []
    findings: list[Finding] = []
    quality: tuple[str, str, str] | None = None

    if new.video and new.video.bitrate_source == "estimate":
        flags.append("bitrate_estimated")
    if new.stats_trusted is False:
        flags.append("stats_untrusted")
    if any(p.key == "upscale" for p in problems):
        flags.append("upscale")

    comparable = old is not None and old.video is not None and new.video is not None
    if comparable:
        assert old is not None
        new_up = "upscale" in flags
        old_up = bool(upscale_marker(old))
        res_finding, new_cls, old_cls = check_resolution(new, old, rules, new_up, old_up)
        findings.append(res_finding)
        if new_cls is not None and new_cls == old_cls:
            findings.append(check_fidelity(new, old, rules))
        hdr_finding, hdr_flags = check_hdr(new, old)
        findings.append(hdr_finding)
        flags.extend(hdr_flags)
        findings.append(check_audio(new, old, ctx, rules))
        track_finding, track_flags = check_tracks(new, old, ctx)
        findings.append(track_finding)
        flags.extend(track_flags)
        runtime_finding, runtime_flags = check_runtime(new, old, rules)
        if runtime_finding:
            findings.append(runtime_finding)
        flags.extend(runtime_flags)
        grade, text, short = preferences.compare(ctx.release_name, ctx.old_name, ctx.prefer_groups,
                                                 ctx.prefer_words, ctx.avoid_words)
        quality = _quality_verdict(findings, new, old, rules)
        if grade:
            measured_only = quality[0]
            findings.append(Finding("preference", grade, text, short))
            quality = _quality_verdict(findings, new, old, rules)
            if quality[0] == "downgrade" and measured_only != "downgrade":
                flags.append("preference_decided")       # never turned away by itself for this

    size_delta = None
    if old is not None and new.size is not None and old.size is not None:
        size_delta = new.size - old.size
    result = Result("could_not_check", "", findings=findings, problems=problems, flags=flags, size_delta=size_delta)
    if quality:
        result.quality_verdict = quality[0]

    if hard:
        more = f" (and {_plural(len(hard) - 1, 'more problem')})" if len(hard) > 1 else ""
        only_bitrate = all(p.key == "absurd_bitrate" for p in hard)
        estimated = bool(new.video and new.video.bitrate_confidence != "high")
        result.verdict = "suspicious"
        result.confidence = "medium" if (only_bitrate and estimated) else "high"
        result.headline = f"Suspicious: {hard[0].text}{more}"
        return result
    soft = " Note: " + " ".join(p.text for p in problems) if problems else ""
    if old is None or old.video is None:
        if old_error:
            result.verdict, result.confidence = "could_not_check", "low"
            result.headline = f"Could not check: {old_error} On its own, the new file looks genuine.{soft}"
        else:
            result.verdict, result.confidence = "new_file", "high"
            result.headline = f"New file: nothing to compare it with. It looks genuine.{soft}"
        return result
    assert quality is not None
    verdict, body, confidence = quality
    measured = all(f.video and f.video.bitrate_confidence == "high" for f in (new, old))
    if not measured:
        confidence = _min_conf(confidence, "medium")
    if "different_cut" in flags:
        runtime = next(f for f in findings if f.key == "runtime")
        result.verdict, result.confidence = "different_cut", "high"
        result.headline = (f"Different cut: {runtime.short}. If it were the same cut it would rate as "
                           f"“{VERDICTS[verdict]}”.{soft}")
        return result
    result.verdict, result.confidence = verdict, confidence
    result.headline = f"{VERDICTS[verdict]}: {body}{soft}"
    return result


def fact_rows(new: MediaFacts | None, old: MediaFacts | None, ctx: Context | None = None) -> list[tuple[str, str, str]]:
    """Side-by-side table rows: (label, new value, old value)."""
    ctx = ctx or Context()

    def col(facts: MediaFacts | None) -> dict[str, str]:
        if not facts:
            return {}
        video = facts.video
        main, _ = best_audio(facts, ctx.original_language)
        source = {"statistics": "", "stream": "", "estimate": " (estimated)", "unknown": ""}
        out = {
            "Size": fmt_size(facts.size),
            "Runtime": fmt_span(facts.duration),
            "Main sound": main.describe() + (f", {fmt_rate(main.bitrate)}" if main and main.bitrate else "") if main else "none",
            "All sound tracks": "; ".join(
                f"{a.describe()} [{a.language}]" + (f" {fmt_rate(a.bitrate)}" if a.bitrate else "")
                + (" (commentary)" if a.commentary else "") for a in facts.audio) or "none",
            "Audio tracks": str(len(facts.audio)),
            "Commentary tracks": str(sum(1 for a in facts.audio if a.commentary)),
            "Subtitle tracks": str(len(facts.subtitles)),
            "Subtitle languages": ", ".join(sorted({s.language + (" (forced)" if s.forced else "") for s in facts.subtitles})) or "none",
            "Chapters": str(facts.chapters),
        }
        if video:
            out.update({
                "Picture": f"{video.width}×{video.height}, {video.codec.upper()} {video.bit_depth}-bit",
                "Video bitrate": fmt_rate(video.bitrate) + source.get(video.bitrate_source, ""),
                "Frame rate": f"{video.fps:.3f} fps".replace(".000", "") if video.fps else "unknown",
                "HDR": video.hdr_label,
                "Encoder": video.encoder.short() if video.encoder else "no encoder settings found",
            })
        return out

    left, right = col(new), col(old)
    order = ["Size", "Runtime", "Picture", "Video bitrate", "Frame rate", "Encoder", "HDR", "Main sound",
             "All sound tracks", "Audio tracks", "Commentary tracks", "Subtitle tracks", "Subtitle languages",
             "Chapters"]
    return [(label, left.get(label, "–"), right.get(label, "–")) for label in order if label in left or label in right]
