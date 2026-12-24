#!/usr/bin/env python3
"""SABnzbd post-processing script for Upgradarr.

SABnzbd runs this after a download is unpacked and before it reports the job as completed.
The script asks Upgradarr to check the download and waits for the answer. In hold or reject
mode Upgradarr tells Radarr or Sonarr what to do while this script is still waiting.

This script ALWAYS exits with success. If Upgradarr is switched off, slow or broken, the
download simply carries on as if Upgradarr were not installed.

Settings, either as environment variables of the SABnzbd container or in a file called
upgradarr-sabnzbd.conf next to this script (one "name=value" per line):

    UPGRADARR_URL=http://upgradarr:7373
    UPGRADARR_PASSWORD=the password from Upgradarr's config folder (password.txt)
    UPGRADARR_TIMEOUT=600

Uses only the Python standard library.
"""

import json
import os
import sys
import urllib.request


def settings():
    values = {}
    conf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "upgradarr-sabnzbd.conf")
    try:
        with open(conf, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    values[key.strip().upper()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    for key in ("UPGRADARR_URL", "UPGRADARR_PASSWORD", "UPGRADARR_TIMEOUT"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


def argument(position):
    return sys.argv[position] if len(sys.argv) > position else ""


def main():
    conf = settings()
    url = conf.get("UPGRADARR_URL", "").rstrip("/")
    if not url:
        print("Upgradarr: no UPGRADARR_URL set, so nothing was checked.")
        return
    status = os.environ.get("SAB_PP_STATUS") or argument(7) or "0"
    if status != "0":
        print("Upgradarr: the download itself failed, so it was not checked.")
        return
    payload = {
        "client": "sabnzbd",
        "download_id": os.environ.get("SAB_NZO_ID", ""),
        "path": os.environ.get("SAB_COMPLETE_DIR") or argument(1),
        "name": os.environ.get("SAB_FINAL_NAME") or argument(3),
        "category": os.environ.get("SAB_CAT") or argument(5),
    }
    if not payload["download_id"] or not payload["path"]:
        print("Upgradarr: SABnzbd did not pass a job id and a folder, so nothing was checked.")
        return
    try:
        timeout = int(conf.get("UPGRADARR_TIMEOUT", "600"))
    except ValueError:
        timeout = 600
    request = urllib.request.Request(
        url + "/hook/download", data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "X-Upgradarr-Token": conf.get("UPGRADARR_PASSWORD", "")})
    with urllib.request.urlopen(request, timeout=timeout + 15) as response:
        answer = json.loads(response.read().decode("utf-8", "replace"))
    line = answer.get("headline") or answer.get("message") or "checked."
    done = answer.get("upgradarr_action") or "none"
    if done not in ("none", ""):
        line += " [" + str(done) + "]"
    print("Upgradarr: " + str(line))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:      # never let a problem here fail the download
        print("Upgradarr: could not be reached (" + type(error).__name__ + "); download carries on.")
    sys.exit(0)
