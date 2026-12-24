"""The one place where Upgradarr deletes something: a download the user rejected.

Switched off unless `delete_rejected_from` lists a folder. It runs only when the user presses a
Reject button on a held download, and it refuses anything that is not strictly inside one of the
listed folders. The library is never touched: it is not listed, and should be mounted read-only.
"""

from __future__ import annotations

import os
import shutil


class CleanupRefused(Exception):
    """The download was left alone; the message says why."""


def delete_rejected_download(path: str, roots: list[str]) -> str:
    """Delete one rejected download (a job folder, or a single file). Returns "deleted" or "gone"."""
    if not roots:
        raise CleanupRefused("deleting rejected downloads is switched off.")
    if not path or not os.path.isabs(path):
        raise CleanupRefused("the download folder of this check is not known.")
    plain = os.path.abspath(path)
    if os.path.islink(plain):
        raise CleanupRefused("the download folder is a link, so it was left alone.")
    real = os.path.realpath(plain)
    inside = False
    for root in roots:
        base = os.path.realpath(root)
        try:
            common = os.path.commonpath([real, base])
        except ValueError:                      # different drives
            continue
        if os.path.normcase(common) == os.path.normcase(base) and os.path.normcase(real) != os.path.normcase(base):
            inside = True
            break
    if not inside:
        raise CleanupRefused("the download is not inside a folder listed in delete_rejected_from, so it was left alone.")
    if not os.path.lexists(real):
        return "gone"
    try:
        if os.path.isdir(real):
            shutil.rmtree(real)
        else:
            os.unlink(real)
    except OSError as exc:
        raise CleanupRefused(f"it could not be deleted ({exc.strerror or type(exc).__name__}). "
                             "Is the downloads folder mounted read-only?") from exc
    return "deleted"
