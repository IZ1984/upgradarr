"""Default thresholds for every check. All of them are rules of thumb and can be overridden in config.yml."""

from __future__ import annotations

import copy
from typing import Any

RES_CLASSES = ("2160", "1080", "720", "sd")

DEFAULT_RULES: dict[str, Any] = {
    # How much picture one bit buys, relative to HEVC. Used to compare bitrates across codecs.
    "codec_efficiency": {
        "hevc": 1.0, "av1": 1.15, "vvc": 1.3, "vp9": 0.9,
        "h264": 0.6, "vc1": 0.55, "mpeg4": 0.4, "mpeg2video": 0.35,
    },
    "codec_efficiency_unknown": 0.6,
    # Below this (HEVC-equivalent Mbit/s) a file gets no credit for its resolution.
    "starved_mbps": {"2160": 8.0, "1080": 1.8, "720": 0.9, "sd": 0.4},
    # Below this the file is not believable at all.
    "absurd_mbps": {"2160": 2.5, "1080": 0.6, "720": 0.3, "sd": 0.12},
    # Encoder CRF limits when the old file is the reference.
    "crf_same_max": {"2160": 14, "1080": 16, "720": 17, "sd": 18},
    "crf_slight_max": {"2160": 17, "1080": 19, "720": 20, "sd": 21},
    # A reference at or above this bitrate (Mbit/s) is treated as grainy or very detailed.
    "grain_reference_mbps": {"2160": 60.0, "1080": 28.0},
    "grain_crf_tighten": 2,
    # An encode below this share of the old file's data treats the old file as the reference.
    "encode_reference_ratio": 0.8,
    "encode_ratio_same_min": 0.6,
    "encode_ratio_slight_min": 0.4,
    # Bitrate ratio bands for every other pair.
    "ratio_clear_better": 1.5,
    "ratio_slight_better": 1.2,
    "ratio_slight_worse": 0.83,
    "ratio_clear_worse": 0.67,
    # "Smaller" means at most this share of the old size.
    "smaller_ratio": 0.9,
    "different_cut_seconds": 45,
    "different_cut_fraction": 0.005,
    "listed_runtime_min_ratio": 0.6,
    "listed_runtime_max_ratio": 1.7,
    "audio_lossy_bitrate_ratio": 1.5,
    "upscale_is_suspicious": True,
    # Sum of per-track byte counts must be within this share of the file size to be trusted.
    "stats_size_tolerance": [0.85, 1.02],
    "duration_mismatch_fraction": 0.05,
}


DEFAULT_BITRATE_PERCENT = 20


def with_bitrate_percent(rules: dict[str, Any], percent: int) -> dict[str, Any]:
    """The Settings slider: how much higher or lower the video bitrate must be to count. 0 means any
    difference counts (identical rates are still "the same"). The default leaves the rules as they are."""
    if percent == DEFAULT_BITRATE_PERCENT:
        return rules
    step = 1 + max(percent, 0.1) / 100
    return {**rules, "ratio_slight_better": step, "ratio_slight_worse": 1 / step,
            "ratio_clear_better": max(rules["ratio_clear_better"], step),
            "ratio_clear_worse": min(rules["ratio_clear_worse"], 1 / step)}


class RulesError(ValueError):
    pass


def merge_rules(overrides: dict[str, Any] | None) -> dict[str, Any]:
    """Return the defaults with the user's overrides applied. Unknown or wrongly typed keys are an error,
    so a typing mistake in the config cannot silently change nothing."""
    rules = copy.deepcopy(DEFAULT_RULES)
    if not overrides:
        return rules
    if not isinstance(overrides, dict):
        raise RulesError("rules must be a mapping")
    for key, value in overrides.items():
        if key not in rules:
            raise RulesError(f"unknown rule: {key}")
        default = rules[key]
        if isinstance(default, dict):
            if not isinstance(value, dict):
                raise RulesError(f"rule {key} must be a mapping")
            for sub, subval in value.items():
                if not isinstance(subval, (int, float)) or isinstance(subval, bool):
                    raise RulesError(f"rule {key}.{sub} must be a number")
                default[str(sub)] = float(subval)
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise RulesError(f"rule {key} must be true or false")
            rules[key] = value
        elif isinstance(default, list):
            if (not isinstance(value, list) or len(value) != len(default)
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
                raise RulesError(f"rule {key} must be a list of {len(default)} numbers")
            rules[key] = [float(v) for v in value]
        else:
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise RulesError(f"rule {key} must be a number")
            rules[key] = float(value)
    return rules
