"""A plain-language picture breakdown of one file: stars, the key numbers and what they mean, and
the encoder settings when the file carries them. Rules of thumb only. It never changes the verdict,
and it says nothing that is not measured from the file (no camera or film-grain claims)."""

from __future__ import annotations

from typing import Any

from .facts import MediaFacts, VideoFacts
from .judge import efficient_bitrate, fmt_rate, fmt_size, fmt_span

# HEVC-equivalent Mbit/s needed for 2, 3, 4 and 5 stars.
_BANDS = {"2160": (8, 12, 20, 45), "1080": (1.8, 4, 8, 18), "720": (0.9, 2, 4, 8), "sd": (0.4, 1, 2, 3.5)}
_WORDS = {5: ("Excellent", "Excellent: keep this"), 4: ("Good", "Good: keep this"),
          3: ("Fair", "Fine: replace only if something clearly better turns up"),
          2: ("Weak", "Weak: worth upgrading"), 1: ("Poor", "Poor: look for a better one")}


def _options(raw: str) -> dict[str, str]:
    """The “name=value” list x264 and x265 write into the file."""
    out: dict[str, str] = {}
    for token in (raw.split("options:", 1)[1] if "options:" in raw else "").split():
        if "=" in token:
            key, value = token.split("=", 1)
            out[key.lower()] = value
        elif token.startswith("no-"):
            out[token[3:].lower()] = "off"
        elif token != "/":
            out[token.lower()] = "on"
    return out


def _stars(video: VideoFacts, rules: dict[str, Any]) -> int:
    cls = video.res_class or "1080"
    enc = video.encoder
    if enc and enc.mode == "crf" and enc.crf is not None:      # the encoder's own quality target
        same, slight = rules["crf_same_max"][cls], rules["crf_slight_max"][cls]
        return 5 if enc.crf <= same else 4 if enc.crf <= slight else 3 if enc.crf <= slight + 4 else 2
    rate = (efficient_bitrate(video, rules) or 0) / 1e6
    return 1 + sum(1 for need in _BANDS[cls] if rate >= need)


def _number(options: dict[str, str], name: str) -> float | None:
    try:
        return float(options[name].split(":")[0])
    except (KeyError, ValueError):
        return None


def _settings(options: dict[str, str], crf: float | None) -> tuple[list[list[str]], list[str]]:
    good: list[list[str]] = []
    less: list[str] = []
    if crf is not None:
        (good if crf <= 18 else less).append(
            ["crf " + f"{crf:g}", "A demanding quality target. Lower is better."] if crf <= 18
            else f"crf {crf:g}: a relaxed quality target, so more detail is thrown away.")
    checks = (
        ("rdoq-level", 2, "Spends bits where the eye notices them; helps keep fine texture."),
        ("rc-lookahead", 60, "Plans well ahead, so hard scenes get the data they need."),
        ("bframes", 8, "Plenty of in-between frames: better use of the data."),
        ("subme", 4, "Careful motion matching."),
        ("psy-rd", 1.0, "Favours keeping detail that looks right over smoothing."),
        ("psy-rdoq", 1.0, "Helps keep grain and fine texture."),
    )
    for name, enough, why in checks:
        value = _number(options, name)
        if value is None:
            continue
        if value >= enough:
            good.append([f"{name} {options[name]}", why])
        else:
            less.append(f"{name} {options[name]}: lower than careful encodes usually use ({enough:g} or more).")
    if options.get("sao") in ("off", "0"):
        good.append(["sao off", "The smoothing filter is off, which protects grain and fine detail."])
    elif "sao" in options:
        less.append("sao on: this filter tends to smooth away grain and fine detail.")
    if options.get("aq-mode") not in (None, "off", "0"):
        good.append([f"aq-mode {options['aq-mode']}", "Shares data sensibly between flat, dark and busy areas."])
    if "deblock" in options and options["deblock"].startswith("-"):
        good.append([f"deblock {options['deblock']}", "Softens block edges less, so the picture stays sharper."])
    return good, less


def breakdown(facts: MediaFacts | None, rules: dict[str, Any]) -> dict[str, Any] | None:
    if facts is None or facts.video is None:
        return None
    video = facts.video
    cls = video.res_class or "1080"
    stars = _stars(video, rules)
    enc = video.encoder
    picture: list[list[str]] = []
    note = ""
    if video.width and video.height:
        if video.width / video.height >= 2.0:
            note = f"Cinema shape ({video.width / video.height:.2f}:1): the black bars are cut off, so no data is wasted on them."
        picture.append(["Resolution", f"{video.width}×{video.height}", note or "Full frame."])
    hours = (facts.duration or 0) / 3600
    if facts.size:
        per = f"{fmt_size(facts.size / hours)} for each hour" if hours else ""
        picture.append(["Size", fmt_size(facts.size), per])
    if facts.duration:
        picture.append(["Runtime", fmt_span(facts.duration), ""])
    efficient = efficient_bitrate(video, rules)
    if video.bitrate and efficient:
        rank = sum(1 for need in _BANDS[cls] if efficient / 1e6 >= need)
        word = ("very low", "low", "moderate", "good", "high")[rank]
        estimated = " (estimated)" if video.bitrate_source == "estimate" else ""
        picture.append(["Video bitrate", fmt_rate(video.bitrate) + estimated,
                        f"{word.capitalize()} for {({'2160': '4K', 'sd': 'standard definition'}).get(cls, cls + 'p')}"
                        + (f" in {video.codec.upper()}" if video.codec else "")
                        + (", especially for a long film" if hours >= 2.5 and rank <= 2 else "") + "."])
        if video.fps and video.width and video.height:
            bpp = video.bitrate / (video.width * video.height * video.fps)
            picture.append(["Bits per pixel per frame", f"{bpp:.3f}",
                            "Low: little data for each dot." if bpp < 0.08 else
                            "Middling." if bpp < 0.18 else "Generous."])
    picture.append(["Picture format", f"{video.codec.upper()} {video.bit_depth}-bit, {video.hdr_label}",
                    "10-bit avoids banding in skies and shadows." if (video.bit_depth or 8) >= 10 else "8-bit."])
    good: list[list[str]] = []
    less: list[str] = []
    if enc:
        if enc.mode == "crf" and enc.crf is not None:
            picture.append(["Quality setting (CRF)", f"{enc.crf:g}", "What the encoder aimed for. Lower is better."])
        good, less = _settings(_options(enc.raw), enc.crf if enc.mode == "crf" else None)
    lossless = [a for a in facts.audio if a.lossless]
    if lossless:
        good.append([lossless[0].describe(), "Lossless sound: exactly as mastered."])
    if video.bitrate and efficient and stars <= 2:
        less.append("Little data for this resolution: busy or dark scenes are likely to suffer.")
    return {"stars": stars, "word": _WORDS[stars][0], "verdict": _WORDS[stars][1], "picture": picture,
            "good": good, "less": less, "encoder": enc.short() if enc else ""}
