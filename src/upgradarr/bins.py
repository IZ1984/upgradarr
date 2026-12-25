"""The Recycle bins page: what Radarr and Sonarr have put aside, and deleting it when the user asks.

Nothing here runs by itself. A bin can only be emptied if the setup file lists exactly that folder
under `empty_bins_in`; the deleting itself goes through cleanup.py, which refuses anything that is
not strictly inside the folder it was given.
"""

from __future__ import annotations

import os
from typing import Any

from .arr import ArrError
from .cleanup import CleanupRefused, delete_rejected_download
from .config import map_path

_MOST = 500      # entries shown per bin


def _measure(path: str) -> tuple[int, int]:
    """(bytes, files) under a path, without following links."""
    if not os.path.isdir(path) or os.path.islink(path):
        try:
            return os.lstat(path).st_size, 1
        except OSError:
            return 0, 0
    total = files = 0
    for folder, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
                files += 1
            except OSError:
                pass
    return total, files


def _allowed(local: str, roots: list[str]) -> bool:
    here = os.path.normcase(os.path.realpath(local))
    return any(os.path.normcase(os.path.realpath(root)) == here for root in roots)


def look(engine: Any) -> list[dict[str, Any]]:
    """One card per app: where its bin is, what is in it, and whether it may be emptied from here."""
    cards = []
    for name, client in engine.clients.items():
        instance = engine.cfg.instance(name)
        card: dict[str, Any] = {"name": name, "app": client.kind.capitalize(), "folder": "", "local": "",
                                "entries": [], "size": 0, "can_delete": False, "problem": ""}
        cards.append(card)
        try:
            card["folder"] = client.recycle_bin()
        except ArrError as exc:
            card["problem"] = f"{card['app']} could not be asked: {exc}"
            continue
        if not card["folder"]:
            card["problem"] = f"No recycle bin is set in {card['app']}, so it deletes replaced files straight away."
            continue
        maps = (list(instance.path_maps) if instance else []) + list(engine.cfg.download_path_maps)
        card["local"] = map_path(card["folder"], maps)
        try:
            found = sorted(os.scandir(card["local"]), key=lambda e: e.name.lower())
        except OSError:
            card["problem"] = f"Upgradarr cannot see this folder ({card['local']}). Check the folders it was given."
            continue
        for entry in found:
            size, files = _measure(entry.path)
            card["size"] += size
            if len(card["entries"]) < _MOST:
                card["entries"].append({"name": entry.name, "size": size, "files": files,
                                        "when": entry.stat(follow_symlinks=False).st_mtime})
        card["can_delete"] = _allowed(card["local"], engine.cfg.empty_bins_in)
    return cards


def delete(engine: Any, app: str, entry: str | None) -> str:
    """Delete one entry of one app's bin, or (entry None) everything in it. Returns what to say."""
    card = next((c for c in look(engine) if c["name"] == app), None)
    if card is None or card["problem"]:
        return "Nothing was deleted: that recycle bin could not be read."
    if not card["can_delete"]:
        return "Nothing was deleted: emptying this bin is not switched on in your setup file."
    if not engine.cfg.can_write:
        return "Nothing was deleted: Upgradarr is set to change nothing."
    names = [e["name"] for e in card["entries"]]
    if entry is not None:
        names = [entry] if entry in names else []
    done, failed = 0, []
    for name in names:
        try:
            delete_rejected_download(os.path.join(card["local"], name), [card["local"]])
            done += 1
        except CleanupRefused as exc:
            failed.append(f"{name}: {exc}")
    engine.store.add_audit(None, "recycle bin", f"{card['app']}: deleted {done} from the recycle bin"
                           + (f" ({entry})" if entry else ""))
    if failed:
        return f"Deleted {done}. Could not delete {len(failed)}: {failed[0]}"
    return f"Deleted {done} from the {card['app']} recycle bin." if done else "Nothing was there to delete."
