"""Looks at a few moments of a video and measures how soft and how blocky the picture is, using
ffmpeg's blurdetect and blockdetect filters. Read-only: ffmpeg writes to nowhere.

The numbers mean little on their own. They are for comparing two copies of the same film or episode
at the same moments, as a hint beside the verdict, which they never change."""

from __future__ import annotations

import re
import statistics
import subprocess
from typing import Any

MOMENTS = 8                 # spread from 12% to 82% of the running time
FRAMES = 12                 # measured at each moment
CLOSE = 0.08                # within 8% counts as about the same
# Blockiness is measured on the frames as they are (resizing would hide the block edges); softness
# after bringing both to one width, so a bigger picture is not called soft for being bigger.
FILTERS = "blockdetect,scale=1280:-2,blurdetect,metadata=mode=print"


class PictureError(Exception):
    pass


def _values(text: str, name: str) -> list[float]:
    return [float(v) for v in re.findall(rf"lavfi\.{name}=([0-9]+(?:\.[0-9]+)?)", text)]


def measure(path: str, duration: float, ffmpeg: str = "ffmpeg", timeout: int = 240) -> dict[str, float]:
    if not duration or duration <= 0:
        raise PictureError("the running time is not known.")
    blur: list[float] = []
    block: list[float] = []
    for index in range(MOMENTS):
        at = duration * (0.12 + 0.10 * index)
        args = [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-v", "info", "-ss", f"{at:.2f}", "-i", "file:" + path,
                "-map", "0:v:0", "-frames:v", str(FRAMES), "-vf", FILTERS, "-f", "null", "-"]
        try:
            done = subprocess.run(args, capture_output=True, timeout=timeout, check=False, shell=False)
        except FileNotFoundError:
            raise PictureError("ffmpeg is not installed.") from None
        except subprocess.TimeoutExpired:
            raise PictureError("reading the picture took too long.") from None
        except OSError as exc:
            raise PictureError(f"ffmpeg could not be run ({exc.strerror or exc}).") from None
        text = done.stderr.decode("utf-8", "replace")
        one_blur, one_block = _values(text, "blur"), _values(text, "block")
        if one_blur and one_block:
            blur.append(statistics.median(one_blur))
            block.append(statistics.median(one_block))
    if len(blur) < MOMENTS // 2:
        raise PictureError("ffmpeg could not read enough of the picture.")
    return {"blur": round(statistics.fmean(blur), 3), "block": round(statistics.fmean(block), 3)}


def compare(new: dict[str, float], old: dict[str, float]) -> list[list[str]]:
    """Plain words for each measure. Lower is better for both."""
    rows = []
    for key, label, better, worse in (("blur", "Softness", "sharper", "softer"),
                                      ("block", "Blockiness", "less blocky", "more blocky")):
        a, b = new[key], old[key]
        if abs(a - b) <= CLOSE * max(a, b, 0.001):
            words = "About the same."
        else:
            words = f"The new one looks {better if a < b else worse}."
        rows.append([label, f"{a:.2f}", f"{b:.2f}", words])
    return rows
