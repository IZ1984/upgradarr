"""The user's own taste: ranked release groups, words they like and things they do not want.

Read from the file names only. It settles close calls; it never outweighs a clear difference in
what was measured.
"""

from __future__ import annotations

import re
from typing import Sequence


def _flat(text: str) -> str:
    return " " + " ".join(re.sub(r"[._\-\[\]\(\)\{\},]+", " ", text.lower()).split()) + " "


def _rank(name: str, words: Sequence[str]) -> int | None:
    """Position of the best-placed word found in the name, or None."""
    return next((i for i, word in enumerate(words) if _flat(word).strip() and _flat(word) in name), None)


def compare(new_name: str | None, old_name: str | None, groups: Sequence[str],
            words: Sequence[str], avoid: Sequence[str]) -> tuple[int, str, str]:
    """(grade, sentence, short) for the new name against the old one. Grade is -1, 0 or +1."""
    if not new_name or not old_name:
        return 0, "", ""
    new, old = _flat(new_name), _flat(old_name)

    bad_new, bad_old = _rank(new, avoid), _rank(old, avoid)
    if (bad_new is None) != (bad_old is None):
        if bad_new is not None:
            return -1, f"Your choices: the new file has \u201c{avoid[bad_new]}\u201d, which you do not want.", \
                f"has {avoid[bad_new]}, which you do not want"
        return 1, f"Your choices: the file you have has \u201c{avoid[bad_old]}\u201d, which you do not want.", \
            f"gets rid of {avoid[bad_old]}"

    for ranked, what in ((groups, "group"), (words, "word")):
        a, b = _rank(new, ranked), _rank(old, ranked)
        if a == b:
            continue
        if b is None or (a is not None and a < b):
            return 1, f"Your choices: the new file has the {what} \u201c{ranked[a]}\u201d, which you rank higher.", \
                f"a {what} you rank higher ({ranked[a]})"
        return -1, f"Your choices: the file you have has the {what} \u201c{ranked[b]}\u201d, which you rank higher.", \
            f"loses a {what} you rank higher ({ranked[b]})"
    return 0, "", ""
