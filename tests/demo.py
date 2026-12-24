"""A demo of the web page with made-up films. Nothing real is contacted.

    python tests/demo.py            then open http://127.0.0.1:7399

Uses the test fixtures and the fake Radarr from the tests, so it needs neither ffprobe
nor a real Radarr. Buttons work, but only ever talk to the fake.
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from conftest import load_raw, make_engine  # noqa: E402
from scenarios import RELEASE_NAMES  # noqa: E402
from upgradarr.web import create_app  # noqa: E402

# (film, year, new file, the file it replaced)
IMPORTS = [
    ("Harbour of Glass", 2011, "harbour_2160_remux", "harbour_1080_remux"),
    ("The Lantern Keeper", 1974, "lantern_uhd_crf11", "lantern_uhd_remux"),
    ("The Lantern Keeper", 1974, "lantern_uhd_crf22", "lantern_uhd_remux"),
    ("Quiet Meridian", 1999, "meridian_1080_webdl", "meridian_uhd_remux"),
    ("Quiet Meridian", 1999, "meridian_uhd_dv_lossy_encode", "meridian_uhd_remux"),
    ("Saltwater Parade", 1986, "parade_extended", "parade_theatrical"),
    ("Harbour of Glass", 2011, "harbour_2160_ai_upscale", "harbour_1080_remux"),
    ("The Lantern Keeper", 1974, "lantern_uhd_crf11_stripped", "lantern_uhd_remux"),
]
HELD = ("Harbour of Glass", 2011, "harbour_2160_starved", "harbour_1080_remux")


def build():
    engine, fake, analyser, cfg = make_engine("hold", dry_run=False, manual_override=True)
    for number, (title, year, new, old) in enumerate(IMPORTS + [HELD], start=1):
        folder = f"/media/films/{title} ({year})"
        old_path, new_path = f"{folder}/old-{number}.mkv", f"{folder}/new-{number}.mkv"
        analyser.files[f"old-{number}.mkv"], analyser.files[f"new-{number}.mkv"] = old, new
        fake.movies[number] = {"id": number, "title": title, "year": year, "runtime": 0,
                               "originalLanguage": {"id": 1, "name": "English"},
                               "movieFile": {"id": number * 10, "path": old_path, "size": load_raw(old)["size"],
                                             "quality": {"quality": {"name": "Existing"}}}}
        name, job = RELEASE_NAMES.get(new, new), f"demo_job_{number}"
        movie = {"id": number, "title": title, "year": year}
        if (title, year, new, old) == HELD:
            job_folder = os.path.join(tempfile.mkdtemp(prefix="upgradarr-demo-"), "job")
            os.makedirs(job_folder)
            with open(os.path.join(job_folder, f"new-{number}.mkv"), "wb") as handle:
                handle.write(b"\0" * 4096)
            fake.queue.append({"id": 500 + number, "movieId": number, "downloadId": job, "title": name,
                               "outputPath": job_folder})
            fake.history = [{"id": 900, "eventType": "grabbed", "downloadId": job}]
            engine.handle_download_hook({"client": "sabnzbd", "download_id": job, "path": job_folder, "name": name})
            continue
        engine.handle_arr_webhook("radarr", {"eventType": "Grab", "movie": movie, "downloadId": job,
                                             "release": {"releaseTitle": name}})
        engine.wait_idle()
        engine.handle_arr_webhook("radarr", {
            "eventType": "Download", "movie": movie, "movieFile": {"id": number * 10 + 1, "path": new_path},
            "isUpgrade": True, "downloadId": job, "release": {"releaseTitle": name},
            "deletedFiles": [{"path": old_path, "quality": "Existing", "recycleBinPath": None}]})
        engine.wait_idle()
    # One download that the pretend Radarr finished but refuses to import ("Not an upgrade").
    number = len(IMPORTS) + 2
    title, year, new, old = "The Lantern Keeper", 1974, "lantern_uhd_crf11", "lantern_uhd_remux"
    analyser.files[f"old-{number}.mkv"], analyser.files[f"new-{number}.mkv"] = old, new
    fake.movies[number] = {"id": number, "title": title, "year": year, "runtime": 0,
                           "originalLanguage": {"id": 1, "name": "English"},
                           "movieFile": {"id": number * 10, "path": f"/media/films/{title} ({year})/old-{number}.mkv",
                                         "size": load_raw(old)["size"], "quality": {"quality": {"name": "Remux-2160p"}}}}
    job_folder = os.path.join(tempfile.mkdtemp(prefix="upgradarr-demo-"), "refused")
    os.makedirs(job_folder)
    with open(os.path.join(job_folder, f"new-{number}.mkv"), "wb") as handle:
        handle.write(b"\0" * 4096)
    fake.queue.append({"id": 700, "movieId": number, "downloadId": "demo_refused", "title": RELEASE_NAMES.get(new, new),
                       "outputPath": job_folder, "status": "completed", "trackedDownloadState": "importBlocked",
                       "trackedDownloadStatus": "warning", "statusMessages": [{"title": "", "messages": [
                           "Not an upgrade for existing movie file(s). Existing quality: Remux-2160p. "
                           "New quality: Bluray-2160p."]}]})
    engine.scan_queue().result()
    return create_app(engine, cfg)


if __name__ == "__main__":
    from waitress import serve

    port = int(os.environ.get("PORT", "7399"))
    print(f"Demo with made-up films on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    serve(build(), host="127.0.0.1", port=port)
