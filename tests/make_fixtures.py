"""Writes the made-up files from scenarios.py to tests/fixtures/ffprobe/ as JSON.

Run it after changing scenarios.py:   python tests/make_fixtures.py
A test fails if the JSON files and scenarios.py have drifted apart.
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from scenarios import build_all  # noqa: E402

TARGET = os.path.join(HERE, "fixtures", "ffprobe")


def main() -> None:
    os.makedirs(TARGET, exist_ok=True)
    for name, raw in build_all().items():
        with open(os.path.join(TARGET, f"{name}.json"), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(raw, handle, indent=1, ensure_ascii=False)
            handle.write("\n")
    print(f"wrote {len(build_all())} fixtures to {TARGET}")


if __name__ == "__main__":
    main()
