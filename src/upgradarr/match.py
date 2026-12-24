"""Putting a film file under the right title in Radarr, when you say which one it is.

Radarr cannot change the title of an entry, so this takes the wrong entry out of Radarr's list
(never deleting a file) and adds the right one pointing at the same folder. If adding fails, the
old entry is put back."""

from __future__ import annotations

from typing import Any

from .arr import ArrClient, ArrError

_KEEP = ("qualityProfileId", "monitored", "minimumAvailability", "tags")


class MatchError(Exception):
    pass


def entry_for_file(client: ArrClient, file_id: int) -> dict[str, Any]:
    """The Radarr film that holds this file now."""
    try:
        movie_id = client.movie_file(file_id).get("movieId")
        movie = client.movie(movie_id) if movie_id else {}
    except (ArrError, TypeError, ValueError):
        movie = {}
    if not movie.get("id"):
        raise MatchError("Radarr no longer lists this file. Press “Read it again” on the Library page.")
    return movie


def candidates(client: ArrClient, term: str) -> list[dict[str, Any]]:
    out = []
    for found in client.lookup_movies(term)[:12]:
        out.append({"tmdb": found.get("tmdbId"), "title": found.get("title"), "year": found.get("year"),
                    "runtime": found.get("runtime"), "overview": str(found.get("overview") or "")[:300],
                    "language": str((found.get("originalLanguage") or {}).get("name") or ""),
                    "listed": bool(found.get("id")), "poster": _poster(found)})
    return [c for c in out if c["tmdb"]]


def _poster(found: dict[str, Any]) -> str:
    """A small picture from the film database, for telling search results apart."""
    url = str(found.get("remotePoster") or "")
    if not url.startswith("https://image.tmdb.org/"):
        return ""
    return "/t/p/w185/".join(url.split("/t/p/original/", 1))


def fix(client: ArrClient, file_id: int, tmdb_id: int, term: str) -> str:
    """Move the film's folder to the chosen title. Returns the new title."""
    old = entry_for_file(client, file_id)
    chosen = next((f for f in client.lookup_movies(term) if f.get("tmdbId") == tmdb_id), None)
    if not chosen:
        raise MatchError("That film is no longer in the search results. Search again.")
    if chosen.get("id"):
        raise MatchError("Radarr already lists that film. Sort that entry out in Radarr first.")
    folder = str(old.get("path") or "")
    if not folder:
        raise MatchError("Radarr does not say which folder this film is in.")
    if sum(1 for m in client.all_movies() if m.get("path") == folder) != 1:
        raise MatchError("More than one film in Radarr uses this folder, so it is left alone.")
    new = {**chosen, **{k: old[k] for k in _KEEP if k in old}, "path": folder,
           "addOptions": {"searchForMovie": False}}
    client.drop_movie_entry(old["id"])
    try:
        added = client.add_movie(new)
    except ArrError as exc:
        back = {k: v for k, v in old.items() if k not in ("id", "movieFile", "movieFileId")}
        try:
            restored = client.add_movie({**back, "addOptions": {"searchForMovie": False}})
            client.rescan_movie(restored["id"])
        except (ArrError, KeyError):
            raise MatchError(f"Radarr refused the new title and the old entry could not be put back. Your file has not "
                             f"been touched: add “{old.get('title')}” again in Radarr at {folder}. ({exc})") from None
        raise MatchError(f"Radarr refused the new title, so the old entry was put back. {exc}") from None
    client.rescan_movie(added["id"])
    year = chosen.get("year")
    return f"{chosen.get('title')} ({year})" if year else str(chosen.get("title"))
