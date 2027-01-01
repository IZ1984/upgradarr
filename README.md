# Upgradarr

**Is that "upgrade" really an upgrade?**

Radarr and Sonarr decide what to download from the *name* of a release. Upgradarr looks
*inside* the finished download and inside the file it would replace, compares the two, and
gives a plain verdict:

| Verdict | Meaning |
| --- | --- |
| **Real upgrade** | Better picture and/or sound, measured, not claimed. |
| **Equal, and smaller** | Same quality in practice, and it saves space. |
| **Sidegrade** | A trade-off: gains one thing, loses another. |
| **Downgrade** | Worse than what you have, whatever the name says. |
| **Different cut** | The running time differs, so it is not the same version of the film. |
| **Suspicious** | Fake, mislabelled, an upscale, a sample, or far too small to be what it claims. |
| **Could not check** | Something could not be measured. Upgradarr says why. |

Each verdict comes with the reasons, a confidence level and a side-by-side table.

Examples of what it catches:

- a "2160p" release that is an AI upscale of a 1080p source
- a small 4K encode replacing a remux of a very grainy film (a downgrade), while a
  careful high-quality encode with the same lossless sound is correctly called equal and smaller
- a 1080p file with lossy sound replacing a 4K remux
- a theatrical cut replacing an extended cut (or the other way round)
- encodes that silently drop the commentary, a language, or the forced subtitles
- Dolby Vision with no HDR10 fallback, a dropped Dolby Vision layer, PAL speed-up

> **Status: early (version 0.1).** The comparison engine is covered by an automated test
> suite built on made-up sample data. It has **not yet been proven against many real
> libraries**. Run it in the default report-only mode first and judge its verdicts for
> yourself before letting it act on anything.

## Safe by default

- Out of the box Upgradarr **only reports**. It changes nothing, anywhere.
  The one exception is off by default: `suspicious_tag` puts a tag of your choice on suspicious films in Radarr.
- It **never moves, renames or overwrites a media file**, in any mode, and it never deletes
  one by itself. A test fails the build if such code is ever added. Mount your media
  read-only, as the example does.
- One opt-in exception, off by default: with `delete_rejected_from` set, pressing **Reject**
  on a held download also deletes that rejected download. Nothing else, and never your library.
- The stronger modes work only by asking Radarr/Sonarr, through their official API, to set a
  download aside or blocklist it. They are off until you switch them on, and even then
  `dry_run` stays on until you switch that off too.
- The **Import anyway** and **Reject** buttons are off until you set `manual_override: true`,
  and even then nothing is sent unless you press one.
- If Upgradarr is stopped, slow or broken, downloads carry on exactly as if it were not there.
- It cannot see the picture. It measures files. Treat a verdict as a well-informed second
  opinion, not as proof.

## How it works

Radarr and Sonarr remove the old file *before* the new one is moved in, and offer no hook
that runs before that moment. So Upgradarr uses two hooks:

1. **Webhook (report only, works with every download client).** When Radarr/Sonarr grab a
   release, Upgradarr measures the file you already have. When the import finishes, it
   measures the new file and reports. If the grab was missed, it looks for the old file in
   the app's recycle bin.
2. **SABnzbd script (optional, needed for hold and reject).** SABnzbd runs a small script
   when a download is unpacked, before Radarr/Sonarr import it. Upgradarr compares the
   files at that point, while the old file is still in place.

[DESIGN.md](DESIGN.md) explains every check, the thresholds, and what was verified in the
apps' source code.

## Requirements

- Docker (plain Docker, Compose, QNAP Container Station, Synology Container Manager, Unraid…)
- Radarr 6 or 7, and/or Sonarr 4. Other versions may work; Upgradarr warns at start-up
  when it meets a version it has not been written against.
- For hold and reject: SABnzbd. (NZBGet and torrent clients get report-only mode.)

## Install

A ready-made image for Intel/AMD and ARM is published with every release:

```
ghcr.io/iz1984/upgradarr:latest
```

Or build it yourself:

```sh
git clone https://github.com/IZ1984/upgradarr.git
cd upgradarr
docker build -t upgradarr .
```

Then start it. Copy [docker-compose.example.yml](docker-compose.example.yml), change the
left-hand side of each folder line, and run `docker compose up -d`. The important parts:

```yaml
services:
  upgradarr:
    image: ghcr.io/iz1984/upgradarr:latest
    user: "1000:1000"                 # whoever owns the config folder
    ports: ["7373:7373"]
    volumes:
      - /path/to/appdata/upgradarr:/config
      - /path/to/movies:/movies:ro    # same right-hand paths as Radarr/Sonarr use
      - /path/to/tv:/tv:ro
      - /path/to/downloads:/downloads:ro
```

Instead of `user:` you can set `PUID` and `PGID` under `environment`, the same way as the
linuxserver.io Radarr and Sonarr images. Upgradarr never runs as root either way.

**Same Docker network.** Upgradarr must be able to reach Radarr and Sonarr, and they must be able to
reach it. A compose project normally gets a network of its own; if the Status page says it "could
not connect", put Upgradarr on the network the other apps use. On a NAS whose apps were created one
by one (not from a compose file) that is usually the default one: add `network_mode: bridge`.

**Use the same container paths that Radarr, Sonarr and SABnzbd use** (the right-hand side).
Then nothing needs mapping. If you cannot, see `path_maps` in the settings file.

- **QNAP Container Station:** Applications → Create, paste the compose text, adjust the
  folders (for example `/share/Container/upgradarr:/config`), Create.
- **Synology Container Manager:** Project → Create, paste the compose text.
- **Unraid:** add a container from the image, port 7373, the same folder mappings, media read-only.

### First start

1. Start the container once. It creates `config.yml` and `password.txt` in the config folder.
2. Open `config.yml`, fill in the `instances:` section with the address and API key of your
   Radarr and/or Sonarr (the key is under Settings → General in each app), and restart.
3. Open `http://<your-server>:7373`. Sign in with the user name `upgradarr` and the password
   from `password.txt`.
4. Open the **Status** page. It tells you whether each app is reachable, whether the folders
   are visible, and whether anything is set up unsafely.

API keys can also be given as environment variables instead of in the file, for example
`UPGRADARR_INSTANCE_RADARR_URL`, `UPGRADARR_INSTANCE_RADARR_API_KEY`.

If only you use your home network, `auth_skip_local: true` stops Upgradarr asking for the password
from private addresses (the same idea as "Disabled for Local Addresses" in Radarr and Sonarr). The
webhook then needs no username or password either. The password is still asked from anywhere else,
behind a reverse proxy, and when the page is opened through an internet name.

Instead of pasting a key you can write `api_key: auto` (or `UPGRADARR_INSTANCE_RADARR_API_KEY=auto`).
Upgradarr then reads the key from the app itself and keeps it in memory only. That works when
the app does not ask local addresses to sign in (Settings → General → Authentication Required:
"Disabled for Local Addresses").

### Connect Radarr and Sonarr (report-only mode)

In each app: Settings → Connect → + → **Webhook**

| Field | Value |
| --- | --- |
| Name | Upgradarr |
| Triggers | **On Grab**, **On File Import**, **On File Upgrade** |
| URL | `http://<upgradarr-address>:7373/hook/arr/<name>` where `<name>` is the instance name from `config.yml`, e.g. `radarr` |
| Method | POST |
| Username | `upgradarr` |
| Password | the password from `password.txt` |

Press **Test**, then Save. From now on every import that replaces a file shows up on the
Upgradarr page with a verdict.

Tip: switch on the recycle bin in Radarr/Sonarr (Settings → Media Management → Recycling
Bin). Then a bad replacement can always be undone by hand.

### SABnzbd: two separate, optional links

| Link | What it is for | How to set it up |
| --- | --- | --- |
| SABnzbd tells Upgradarr | A download is checked before it is imported (needed for hold and reject) | The script below |
| Upgradarr tells SABnzbd | What you import or reject is taken off SABnzbd's history list | Settings page: SABnzbd's address and API key |

Upgradarr never asks SABnzbd to delete files. Radarr and Sonarr do the importing and, when a
download is removed, ask SABnzbd to remove it.

### Optional: check before the import (SABnzbd)

This is what makes hold and reject possible. It is also useful in report mode, because the
verdict then appears before the old file is touched.

1. Copy [scripts/upgradarr-sabnzbd.py](scripts/upgradarr-sabnzbd.py) into SABnzbd's scripts
   folder (SABnzbd → Config → Folders → Scripts Folder).
2. Next to it, create `upgradarr-sabnzbd.conf`:

   ```
   UPGRADARR_URL=http://<upgradarr-address>:7373
   UPGRADARR_PASSWORD=<the password from password.txt>
   ```

3. In SABnzbd → Config → Categories, choose the script for the categories Radarr and Sonarr
   use.

The script always reports success to SABnzbd. A check can take a minute or two for a big
file; SABnzbd shows the job as "Running script" meanwhile.

## Modes

Set in `config.yml`:

| `mode` | What happens |
| --- | --- |
| `report` (default) | Measure and report. Nothing else. |
| `hold` | A download with a bad verdict is set aside in Radarr/Sonarr ("ignored") and waits on the Upgradarr page for your decision: **Import anyway** or **Reject and search again**. |
| `reject` | As hold, and the worst verdicts (by default only *Suspicious*) are blocklisted and searched again without asking. |

`dry_run: true` (the default) means hold and reject only write down what they *would* have
done. Leave it on until you have watched the results and agree with them.

Upgradarr only acts when it is sure enough: a hold needs at least medium confidence, a
reject needs high confidence. When in doubt it reports and lets the import go ahead.

### Does it pause the import until I approve?

Not by default. In **hold** mode (with `dry_run: false`), yes, for the verdicts you chose:

1. SABnzbd finishes a download and runs the Upgradarr script.
2. Upgradarr compares the new file with the one you have.
3. If it looks fine, nothing is done and Radarr/Sonarr import as usual.
4. If it looks like a downgrade, a fake or a different cut, Upgradarr asks Radarr/Sonarr to
   ignore that download. The download stays in the downloads folder. **Your existing file is
   not touched.**
5. It appears at the top of the Upgradarr page under **Waiting for you**, with the reasons,
   both files side by side, and two buttons:
   - **Import anyway**: asks Radarr/Sonarr to import it after all (a normal manual import).
   - **Reject and search again**: asks Radarr/Sonarr to blocklist that release and look for another.

Good to know:

- Doing nothing is safe. A held download just waits and takes up space.
- After a reject, the downloaded files are still in the downloads folder. Remove them in
  SABnzbd, or set `delete_rejected_from` (below) to have Reject delete them.
- If Upgradarr is stopped, too slow or unsure, nothing is held and the import goes ahead.
- Hold mode has not yet been proven on a live system. Try it with `dry_run: true` first:
  it then only notes "would have held" beside the verdict.

### Decide every replacement yourself

Set `hold_replacements: true` (with `mode: hold` and `dry_run: false`, and the SABnzbd script
installed). Then **every** download that would replace a file you already have is held, whether
the verdict is good or bad, and waits under **Waiting for you** with both files side by side.
Brand-new films and episodes are never held.

What to expect:

- A held download leaves the Radarr/Sonarr queue (that is how the apps "ignore" a download).
  It is listed in Upgradarr until you decide.
- **Import it** asks the app for a normal manual import. It is switched off when the file would
  not fit on the drive.
- After **Reject**, the download stays in the downloads folder until you remove it in your
  download client. To have Reject delete it instead, set
  `delete_rejected_from: [/downloads/complete]` (your completed-downloads folder) and mount
  that one folder read-write. Upgradarr then deletes the rejected download for good, only when
  you press Reject, and only inside the folders you listed. Leave your library read-only.
- **Reject, don't search again** on a held download only leaves it un-imported. The app can
  pick the same release again later if it meets it in a new search.
- **Clear finished checks** on the front page empties Upgradarr's own list of past checks.
  Anything still waiting stays.

## Blocklisting by hand

A held download also has **Blocklist, don't search**: the release is banned in Radarr or Sonarr and
no replacement is looked for. The apps cannot do that in one step, so Upgradarr switches their
"Redownload Failed" setting off for that one moment and puts it back.

**Bitrate slider** (Settings page, or `UPGRADARR_BITRATE_PERCENT`): how much higher or lower the
video bitrate must be to count as better or worse. 0 counts any difference; the default is 20.

**Ticking several:** each waiting download shows its full release name and a tick box. The buttons
above the list do what the four buttons on a download do, to every ticked one, after asking once.
When importing, free space is counted for all of them at once and any that might not fit are left
waiting.

**All, Films (Radarr), TV (Sonarr)** buttons split the lists, and your choice is remembered.
**Search** at the top of the list filters by name, release, group or result as you type.

## Library

The **Library** page lists every film and episode you already have, each with stars, the app's custom
format score, picture, sound and size. Worst first, sortable by any column heading, filtered by file type, stars, score, resolution, HDR, sound and possible wrong matches, searchable, by drive, series or season, and it saves as a
spreadsheet. It only reads what Radarr and Sonarr already know; open a file for the full breakdown.

**Check names** is for the files that are already in your library. It reads the library again, measures every file
and checks it against the name it was downloaded under, just like a new download. That name comes from the app's
history: every import, upgrade, delete and rename of that movie or episode has to lead to the file you have now. If
the history does not prove it, or two releases fit, the file is counted but not judged, and the log says why.
Upgradarr also remembers each import it gets a webhook for, so this keeps working when the app's history is cleared.

A file that changed after the import, for example in Tdarr, is only checked on what a conversion should keep:
resolution, HDR, Dolby Vision, upscale marks and running time. The result then says that the conversion may be the
cause. Files that do not fit their name show up as Suspicious on the first page. It is a report only, in every mode.

## Picture check

When you open a comparison, Upgradarr looks at eight moments of both files with ffmpeg's blur and
block filters and says which looks softer or blockier. A hint only; it never changes the verdict.

## Fix match

When Radarr has a film under the wrong title, **Fix match** (on the film's Library page) searches for
the right one and, after you confirm, swaps Radarr's entry for it on the same folder. No file is
deleted or moved, and if Radarr refuses the new title the old entry is put back.

## Posters

The Library and Fix match pages show posters. Library posters are passed through from Radarr and
Sonarr and are not stored by Upgradarr; search results load theirs from themoviedb.org.

## Quality breakdown

Each comparison page rates both files with stars, explains the key numbers in plain words and, where
a file carries its x264 or x265 settings, lists what is good and less ideal about them.

## Tier scores

While a download waits, its comparison page also shows Radarr's or Sonarr's own custom format score
and matched formats for it and for the file you have. It does not change the verdict.

## Waiting downloads

Copies of the same film or episode sit together, with **Keep this one, reject the other**. Several
sidegrades can be rejected with one button. The room on the drive is worked out again each time the
page opens, and after **Import** a check says "confirmed in your library" once the new file is there.

For a message on your phone, put an [ntfy](https://ntfy.sh) topic address on the Settings page.
The title and verdict are sent to that service.

## Recycle bins

The Recycle bins page shows what Radarr and Sonarr have put aside. To delete from there, name exactly those folders in the setup file (`empty_bins_in` or `UPGRADARR_EMPTY_BINS_IN`) and give Upgradarr write access to them only. Nothing is ever deleted unless you press a button and confirm.

## What counts as an upgrade to you

On the Settings page you can list release groups (best first), words you prefer and things you do not want. They are read from file names and settle close calls only: a clearly worse picture or sound stays worse, and a download is never rejected automatically because of them.

## SABnzbd (optional)

Add SABnzbd's address and API key on the Settings page (or `UPGRADARR_SABNZBD_URL` and
`UPGRADARR_SABNZBD_API_KEY`), and a download you import or reject is also taken off SABnzbd's
history list. Upgradarr never asks SABnzbd to delete files.

## The Settings page

**Settings** in the top bar changes how Upgradarr behaves while it is running: mode, dry run,
"ask me before replacing", the buttons, what gets held, languages, the queue check, MediaInfo,
notifications, and the Radarr and Sonarr connections.

- What you save there is kept in `settings.json` in the config folder and **wins over
  `config.yml` and the environment**. Delete that file and restart to go back to them.
- Saved API keys and notification addresses are never shown again. Change an app's address and
  its old key is forgotten.
- Not changeable on screen, on purpose: the password, who may sign in, the port, and *which*
  folder a rejected download may be deleted from (you can only switch that off and back on).
- Anyone who can open the page can change these, so leave the password on unless everyone on
  your home network may.

## The MediaInfo report

The comparison page also shows the usual **MediaInfo report** for both files, side by side,
for anyone used to reading it. MediaInfo is a second reader only:

- It never changes a verdict. The verdict always comes from Upgradarr's own measurements.
- Where the two readings differ (picture size, runtime, Dolby Vision, HDR10+, the encoder's
  CRF, Atmos or DTS:X) the page says so in plain words.
- If MediaInfo is missing, slow or cannot read a file, the check just has no report.
- The container has MediaInfo built in. `mediainfo: off` in `config.yml` switches it off.

## When Radarr or Sonarr refuse a download: your own override

Sometimes Radarr or Sonarr finish a download and then will not import it: "Not an upgrade for
existing movie file", "Not a Custom Format upgrade" and so on. It sits in the queue with a
warning and you have to guess whether the app is right.

Upgradarr looks in both queues every few minutes (and when you press **Check the Radarr and
Sonarr queues now**). Each refused download appears at the top of the page under **Waiting for
you** with:

- the app's own reason for refusing it
- Upgradarr's verdict in plain words
- **both files side by side**: size, runtime, resolution and codec, video bitrate, frame rate,
  encoder settings, HDR, main sound, every sound track with its bitrate, subtitles, chapters
- the reason behind each part of the verdict (picture, HDR, sound, extras, runtime)

Looking never changes anything. To be able to act on what you see, switch on your buttons in
`config.yml`:

```yaml
manual_override: true
```

| Button | What it asks the app to do |
| --- | --- |
| **Import anyway (replaces your file)** | A manual import, the same as Activity → Manual Import in the app. The app replaces your existing file. The page tells you first whether the old file goes to the app's recycle bin or is deleted for good. |
| **Reject and search again** | Blocklist that release, take it out of the queue, have the download client remove the download, and search for another. Your existing file stays. |
| **Reject, don't search again** | The same, without the new search. Your existing file stays. |

Both use the app's own "remove from queue" with "remove from download client" and "blocklist" ticked, so
the entry leaves the queue at once, even while the app is busy importing something else.

**Free space is checked first.** If the new file would not fit on the drive, even after your
existing file has moved out, Import anyway is switched off and nothing is sent. An import that
runs out of room can fail after the old file has already been removed. When the app complains
about space but the new file is smaller than the one it replaces, Upgradarr says that it fits.

Nothing is sent unless you press a button, and the bigger button is the one the verdict points
to. This works in report mode and with every download client; it does not need the SABnzbd script.

## Trying it on two files by hand

```sh
docker run --rm -v /path/to/movies:/movies:ro upgradarr \
  python -m upgradarr compare "/movies/new file.mkv" "/movies/old file.mkv"
```

## Known limits

- It measures data, not picture. A high bitrate from a poor source still measures well.
  Upscales are caught from the release name and from an impossibly low data rate, not by
  analysing the image.
- Grain is inferred from how much data the existing file needed, not seen.
- Bitrate comes from statistics stored in the file where they exist and add up; otherwise
  it is estimated from the file size, and the confidence is lowered.
- Different cuts are detected by running time only.
- Season packs are matched to episodes by the SxxEyy in the file names.
- Hold and reject need SABnzbd. They were designed from the Radarr/Sonarr and SABnzbd
  source code; see DESIGN.md for what has and has not been verified on live systems.
- Not written for Lidarr, Readarr or Whisparr.

## Keeping up with new Radarr/Sonarr versions

Upgradarr is a separate container and only uses the apps' documented webhook and API. An
app update cannot break your library through Upgradarr; the worst case is that Upgradarr
stops getting answers, says so on its Status page, and imports continue untouched.

## Settings

All settings, with explanations, are in
[src/upgradarr/config.sample.yml](src/upgradarr/config.sample.yml). Every threshold used
by the checks can be changed under `rules:`; the defaults are in
[src/upgradarr/rules.py](src/upgradarr/rules.py).

The page has a theme selector (top right) with 16 themes. The choice is
remembered in the browser.

## Development

```sh
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python tests/make_fixtures.py   # only after changing tests/scenarios.py
python -m pytest
```

The tests need neither ffprobe nor a running Radarr/Sonarr: they use ffprobe-shaped sample
data with made-up titles, and a fake API that records every call.

Please keep real titles, paths, addresses and keys out of issues, fixtures and commits.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE). Upgradarr is not affiliated with Radarr, Sonarr or SABnzbd.
