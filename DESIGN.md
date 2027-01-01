# Upgradarr: design

Upgradarr checks each download that Radarr or Sonarr completes against the file it would replace. It reads what is
inside both files and says, in plain words, whether the new one is a real upgrade.

Radarr and Sonarr decide from the release name and the quality label. They never open the file. So a release that
*calls itself* better wins, even when the file inside is worse. Upgradarr is the second opinion that opens the file.

Status of this document: design for version 0.1. Section 1 says which facts were checked and how.

---

## 1. Research: what exists, and what the apps allow

### 1.1 Existing tools

Searched GitHub and the Sonarr and Radarr forums on 22 December 2026. Nothing found compares the contents of a new
download with the contents of the file it replaces.

| Tool | What it does | Why it is not this |
|---|---|---|
| arr-media-guard | Import hook. Fixes default tracks and subtitle timing, re-grabs broken files, can put back the old file from the recycle bin. | Checks whether a file is *broken* or *wrong content*. Does not judge whether it is *better* than the old one. |
| Inspectarr (o51r15) | Watches the download client for dangerous files (programs, archives, tiny main file) and blocks those releases. | Judges file names and types, not picture or sound quality. |
| Checkrr | Scans the library for corrupt files. | Corruption only. |
| Upgradinatorr, Huntarr and similar | Trigger searches for upgrades. | They cause more upgrades. They do not check them. |

Requests for exactly this exist and were turned down as built-in features:

- Sonarr forum thread 21925 (2019), "Mark downloads as failed based on MediaInfo". The developers answered that
  there are no plans, because media info is not known when a release is grabbed.
- Sonarr forum thread 31654 (2023). A 4.76 GB file was replaced by a 1.45 GB file and called an upgrade.
- Radarr issue 11730 (2026, closed). A mislabelled file satisfies the quality cutoff for ever.

Limit of this search: it covered GitHub repository search, a general web search and the two forums. It did not
cover Reddit, Discord servers or private trackers' own tools. A tool that is not on GitHub could have been missed.

### 1.2 Facts verified in source code

Read in the Radarr source (`develop` branch, and re-checked against the tag `v7.0.3.10918`) and the Sonarr source
(`develop` branch, the 4.x line, and re-checked against the tag `v5.0.0.3250`). File names are given so anyone can check.
Sonarr 5 adds `/api/v5` and keeps `/api/v3`, which is what Upgradarr uses for both versions.

| # | Fact | Where |
|---|---|---|
| V1 | **The old file is removed before the new file is moved in.** `UpgradeMovieFile` first calls the recycle bin's `DeleteFile` on the existing file and deletes its database record. Only then does it move or copy the new file. Sonarr's `UpgradeEpisodeFile` has the same order. | `MediaFiles/UpgradeMediaFileService.cs` (both apps) |
| V2 | **"Import Using Script" runs too late to protect the old file.** The script is called from inside the move step, which comes after V1. The script even receives the list of already-deleted paths (`Radarr_DeletedPaths`). | `MediaFiles/MovieFileMovingService.cs`, `MediaFiles/ScriptImportDecider.cs` |
| V3 | If that script exits with an error, the import fails, but the old file is already gone from the library and from the database. So this hook must never be used to reject a file. | `ScriptImportDecider.cs`, `MovieImport/ImportApprovedMovie.cs` |
| V4 | With no Recycling Bin folder set, the old file is **deleted permanently**. With one set, it is moved there and the new path is recorded. | `MediaFiles/RecycleBinProvider.cs` |
| V5 | The Connect → Webhook "import" message (`eventType: Download`) carries the new file's path, `isUpgrade`, the download id, and `deletedFiles[]` with each old file's path and its `recycleBinPath`. The "grab" message carries the movie id and the download id. | `Notifications/Webhook/WebhookBase.cs`, `WebhookImportPayload.cs`, `WebhookMovieFile.cs`; Sonarr `WebhookEpisodeFile.cs` |
| V6 | Turning off "Completed Download Handling" does **not** give a place to hold imports. A completed download then stops being tracked and vanishes from the queue. | `Download/TrackedDownloads/DownloadMonitoringService.cs` (`DownloadIsTrackable`), `Download/DownloadProcessingService.cs` |
| V7 | A download is imported only when the download client reports it as completed. For SABnzbd, any history status other than Completed or Failed counts as still downloading. | `Download/CompletedDownloadService.cs`, `Download/Clients/Sabnzbd/Sabnzbd.cs` |
| V8 | SABnzbd sets a job to "Running" while its post-processing script runs, and to Completed only afterwards. A script's exit code does not fail the job unless the special setting `script_can_fail` is on. It is off by default. | SABnzbd `sabnzbd/postproc.py`, `sabnzbd/cfg.py` |
| V9 | `DELETE /api/v3/queue/{id}` with `removeFromClient=false` and `blocklist=false` is the app's own "ignore this download": it writes a history entry and the download is not imported. With `blocklist=true` it marks the release as failed, which blocklists it and searches again unless `skipRedownload=true`. | `Radarr.Api.V3/Queue/QueueController.cs`, `Download/IgnoredDownloadService.cs`, `TrackedDownloadService.cs` |
| V10 | `POST /api/v3/history/failed/{id}` marks a grab as failed. `GET /api/v3/manualimport?folder=…` lists the files in a folder with the app's own matching. The `ManualImport` command imports files given by path. `GET /api/v3/config/mediamanagement` exposes the recycle bin folder. `GET /api/v3/system/status` gives the app name and version. | `History/HistoryController.cs`, `ManualImport/ManualImportController.cs`, `MovieImport/Manual/*`, `Config/MediaManagementConfigResource.cs`, `System/SystemResource.cs` |

### 1.3 Not verified

- None of this has been run against a live Radarr, Sonarr or SABnzbd. All of it comes from reading code and
  documentation. The first real run is step 3 of the test plan (section 11).
- The exact JSON that a real app sends was reconstructed from the source classes, not captured from a running app.
- Whether `GET /manualimport?folder=…` answers correctly while SABnzbd is still running its script.
- Whether removing a queue item works while the download client still reports the job as running.
- NZBGet's script hook, and whether any torrent client has a hook that delays "completed". Not looked at.
- Hold, reject and import with a real SABnzbd and a real indexer on Sonarr 5. They were run on Sonarr 5.0.0.3250 and
  4.0.20.3014 with a stand-in for SABnzbd and without an indexer: hold and reject mode, a real upgrade, dry run, and the
  Import and Reject buttons, on held downloads and on downloads Sonarr refused itself. Both versions ended with the same
  file, queue, history and blocklist. Without an indexer, the new search after a reject had nothing to find.

### 1.4 What this means

The central question was how to judge a file before it replaces a good one.

- Inside Radarr and Sonarr there is **no** hook that runs before the old file is removed (V1, V2, V6).
- The only point that is truly "before" is inside the download client, between "finished downloading" and
  "reported as completed" (V7, V8).
- After the import, the old file can still be compared if it was measured earlier or sits in the recycle bin (V4, V5).

---

## 2. Integration approach

Upgradarr is one separate container. It never changes Radarr, Sonarr or SABnzbd themselves and never reads their
databases. It talks to them only through their documented API and their Connect → Webhook messages. Two hooks feed
the same checking engine.

### Hook A: Webhook (after import). Works with every download client

1. **On Grab.** The app tells Upgradarr that a release was grabbed. If the movie or episode already has a file,
   Upgradarr measures that file now, while it is still there, and stores the result.
2. **On Import / On Upgrade.** The app tells Upgradarr where the new file is. Upgradarr measures it and compares it
   with the stored measurement of the old file. If there is none, it measures the old file in the recycle bin.
3. It records a verdict and shows it.

This hook can only report. The swap has already happened when the import message arrives. If the Recycling Bin is
set, the report says where the old file is, so a bad upgrade can be undone by hand.

### Hook B: SABnzbd script (before import). Needed for hold and reject

A small script runs in SABnzbd after a download is unpacked. It asks Upgradarr to check the download and waits for
the answer. While it waits, SABnzbd has not yet reported the job as completed, so the app cannot import it (V7, V8).

- Verdict fine: the script ends, the job completes, the app imports as usual.
- Verdict bad, in hold mode: Upgradarr first tells the app to ignore the download (V9). Then the script ends.
  Nothing is imported, nothing is deleted, and the download stays in the downloads folder until the user decides.
- The script always ends with "success". If Upgradarr is down, slow or confused, the import goes ahead as if
  Upgradarr were not installed. A broken checker must never block the library.

### Alternatives rejected

| Alternative | Why rejected |
|---|---|
| "Import Using Script" (Settings → Media Management) | Runs after the old file is removed (V2). A rejection there leaves the movie with no file (V3). |
| Connect → Custom Script | Same timing as the webhook, but the script must live inside the app's container, which survives image updates badly. The webhook needs nothing inside the app. |
| Turn off Completed Download Handling and import through the API | Completed downloads vanish from the queue (V6). The tool would have to rebuild the app's own import matching. If the tool stopped, nothing would ever import. |
| Poll the queue and act before the app imports | A race. The app checks every minute or so and imports at once. |
| Sit between the app and the download client as a proxy | Works for any client, but is a large moving part that breaks whenever either side changes. |
| Put the old file back after a bad upgrade | Needs write access to the library. Upgradarr mounts the library read-only on purpose (section 8). |
| Patch or fork Radarr and Sonarr | Breaks on every update. |

Download clients other than SABnzbd get Hook A only in this version, so report only. An NZBGet script is a likely
later addition. Torrent clients have no place to wait, as far as is known.

---

## 3. Modes

| Mode | What Upgradarr does | Needs |
|---|---|---|
| **report** (default) | Measures, compares, shows the verdict. Changes nothing anywhere. Makes only read requests to the apps. | Hook A or B |
| **hold** (opt-in) | As report. For the verdicts listed in `hold_on`, tells the app to ignore the download and waits for the user to press **Import anyway** or **Reject and search again**. | Hook B |
| **reject** (opt-in) | As hold. For the verdicts listed in `reject_on`, blocklists the release and lets the app search again, without asking. | Hook B |

Rules that apply in every mode:

- `dry_run` is on by default. In hold or reject mode with dry run on, Upgradarr only records what it *would* have
  done. The user turns dry run off after watching it for a while.
- Upgradarr holds or rejects only when the verdict is confident enough. Hold needs at least medium confidence, reject
  needs high. A verdict built on an estimated bitrate is never high.
- "Could not check" never holds or rejects.
- By default Upgradarr deletes nothing. A rejected download stays in the downloads folder, and its page shows the
  folder so the user can remove it in SABnzbd.
- **Opt-in: `delete_rejected_from`.** A held download has left the app's queue, so the app cannot remove it. With
  this list set, a Reject button on a held download deletes that download itself. All deleting lives in one small
  module (`cleanup.py`) with one caller. It refuses links, the listed folder itself and anything outside the list.

### 3.1 "Does it pause the import until I approve?" Hold mode, step by step

Short answer: **not by default.** Out of the box Upgradarr only reports. Hold mode is something the user switches
on. When it is on, a download that looks like a downgrade, a fake or a different cut waits in the downloads folder,
the existing file stays exactly where it is, and nothing happens until the user presses a button on the web page.

Why it has to work this way: Radarr and Sonarr remove the old file *before* they move the new one in (V1), and they
have no hook that runs before that (V2, V3). The only moment to stop a swap is before the app starts importing. That
moment exists inside SABnzbd, while its script is running (V7, V8).

What happens to one download in hold mode:

1. SABnzbd finishes unpacking and runs the Upgradarr script. The job shows as "Running script".
2. Upgradarr finds the download in the app's queue, measures the new file and the existing file, and reaches a verdict.
   A big file takes a minute or two.
3. **Verdict fine** (real upgrade, equal but smaller, new file): nothing is done. The script ends and the app
   imports as usual.
4. **Verdict is one the user listed in `hold_on`** (by default downgrade, suspicious, different cut), and the
   confidence is at least medium: Upgradarr asks the app to *ignore* the download (V9). That is the same as pressing
   "Remove" in the app's queue with "remove from download client" and "blocklist" both unticked. Then the script ends.
5. The result: the app no longer tries to import it. The downloaded files stay in the downloads folder. The existing
   file in the library has not been touched. Nothing has been blocklisted.
6. The download appears at the top of the Upgradarr page under **Waiting for you**, with the verdict, the reasons,
   the two files side by side, and two buttons.

The two buttons:

| Button | What Upgradarr asks the app to do | Result |
|---|---|---|
| **Import anyway** (approve) | A manual import of the files in that download folder, the same as Activity → Manual Import in the app. | The app imports it in its normal way, replacing the existing file (to the recycle bin, if one is set). |
| **Reject and search again** | Mark the grab as failed, the same as the app's own "mark as failed" in History. | The app blocklists that release and searches for another. The existing file stays. |

Both buttons only *ask the app*. Upgradarr never moves, imports or deletes a file itself.

What the user should know before switching it on:

- **Doing nothing is safe.** A held download simply waits. The existing file stays. The cost is disk space in the
  downloads folder, because nothing clears a held download automatically.
- **After Reject, the downloaded files are still in the downloads folder.** The page shows which folder.
  The user removes it in SABnzbd, unless `delete_rejected_from` is set.
- **If Upgradarr cannot decide in time, the import goes ahead.** Stopped, slow (over `hook_timeout`, 10 minutes by
  default), cannot reach the app, cannot measure the file, or not confident enough: in every such case nothing is
  held and the app imports as if Upgradarr were not installed. A hold is never the result of a fault.
- **If a button fails** (for example the app is restarting), the page says so in plain words, the download stays
  held, and the user can press again or do the same thing in the app.
- **SABnzbd only** in this version. With any other download client Upgradarr can only report after the import.
- **Two switches, not one.** `mode: hold` *and* `dry_run: false`. With dry run still on, Upgradarr only writes
  "would have held" next to the verdict, so the user can watch what it would do for a few weeks first.
- **Not yet proven on a live system.** Steps 2 and 4 and the Import anyway button rest on the two unverified points
  in section 1.3 (whether the app answers a manual-import question, and removes a queue item, while SABnzbd still
  says the job is running). Until the first real trial confirms them, hold mode should be treated as experimental
  and tried with dry run on.

### 3.2 Downloads the app itself refuses, and the manual override

Separate from hold mode. Radarr and Sonarr often finish a download and then refuse to import it ("Not an upgrade
for existing movie file", "Not a Custom Format upgrade"). The download sits in the queue with a warning.

- **Finding them.** Every `queue_check_minutes` (default 5), and when the user presses the button on the page,
  Upgradarr reads each app's queue. An entry counts when it is completed, its tracked state is import blocked,
  pending or failed, and the app marks it with a warning or error. This only reads.
- **Comparing.** The waiting download and the existing file are measured and judged exactly like any other check.
  The record keeps the app's own reasons, and whether the app has a recycle bin set.
- **Showing.** It appears under "Waiting for you" with the app's reason, the verdict, the reason for each thing
  compared, and both files side by side (size, runtime, picture, video bitrate, frame rate, encoder, HDR, main
  sound, every sound track, subtitles, chapters).
- **Acting.** Only with `manual_override: true`, and only when the user presses a button. **Import anyway** asks
  the app for a manual import of that download folder; the app's manual import skips its own "is it an upgrade"
  rules and replaces the existing file. Both **Reject** buttons use the app's own "remove from queue" with
  "remove from download client" and "blocklist" on, one with a new search and one without. (Marking the grab as
  failed, as hold mode does, is only acted on when the app next processes its queue, which waits behind any
  import that is running; a live trial showed a rejected download sitting in the queue for that reason.) The bigger button is the one the verdict points to.
- **The right file.** Import anyway asks the app for the files of the download by download id and folder, never
  by movie or series id: with a title id both apps list the files already in the library, and "importing" those
  leaves the old file in place while the download is counted as imported. (Found in the first live trial.) Every
  file offered must lie inside the download folder or nothing is sent; for a film only the biggest file is sent;
  and a download the app is already importing is not sent again.
- **Hold every replacement (`hold_replacements`).** Opt-in. In hold mode any download with an existing file
  is held, whatever the verdict or confidence; new files never are. The mechanism is the same app-side
  "ignore" (V9), so a held download is no longer in the app's queue: Reject on it can blocklist through
  history but cannot have the app remove the download, and "don't search again" sends nothing at all.
- **Settings page.** `settings.py` lays `settings.json` over the file and environment settings and `Engine.apply`
  takes them on while running. Keys are write-only on screen and dropped when an address changes; the delete
  folder cannot be named from the web.
- **MediaInfo as a second reader.** `mediainfo.py` runs the MediaInfo program on both files (plain report for
  the page, JSON for a small cross-check) and stores the result with the check. It is display and cross-check
  only: `judge()` never sees it. Missing, slow or failing MediaInfo means no report, never a failed check.
- **Free space.** Before Import anyway is offered, and again when it is pressed, the app is asked for its
  drives' free space. The import must fit on the existing file's drive, counting the room that file frees
  when it moves to a recycle bin on another drive (or is deleted). If it does not fit, or the app complains
  about space and the answer cannot be worked out, the button is hidden and the request is refused.
- **Safety.** With `manual_override: false` (the default) the API client refuses every changing request, the same
  gate that report mode uses. Before the button is pressed the page says whether the existing file will go to the
  app's recycle bin or be deleted for good. A listing clears itself when the app stops refusing the download.
  A download the user already decided on is not listed again.

`api_key: auto` is offered because both apps hand their key to a browser on the local network when "Authentication
Required" is set to "Disabled for Local Addresses". The key is read once from `/initialize.json` and kept in memory.

### 3.3 The web page

Upgradarr is a self-contained app with its own page on its own port (7373 by default), opened in a browser like
Radarr or Sonarr: `http://<server>:7373`. It is protected by a password generated at first start.

- **Checks** (the home page): downloads waiting for a decision at the top with their two buttons, then a count for
  each verdict, then the latest checks, one line each in plain words.
- **One check:** the verdict as a sentence, the reason for each thing compared (resolution, picture, HDR, sound,
  extras, runtime), and the incoming file and the existing file side by side in a table.
- **Status:** whether each app is reachable, the mode in use, and a log of everything Upgradarr asked an app to do.
- A theme selector, top right, with 16 themes. The choice is remembered in the browser.

---

## 4. Measuring a file

For each file Upgradarr runs `ffprobe` twice and reads a small part of the file once.

1. `ffprobe -show_format -show_streams -show_chapters`: container, duration, size, every track.
2. `ffprobe` on the first video frame only: finds HDR10+ and Dolby Vision data that only appear on frames.
3. The first 32 MB of the file are searched for the settings text that x264 and x265 write into the video
   (`x265 (build …) … options: … crf=11.0 … no-sao …`).

What is taken from that:

| Item | Source |
|---|---|
| Stored picture size, resolution class (2160p, 1080p, 720p, SD) | width and height. Class goes by width or height, so a cropped 3840×1600 encode is still 2160p. |
| Video bitrate | 1. Matroska statistics tag `BPS`, if the tags add up to the file size. 2. The stream's own `bit_rate`. 3. An estimate: whole-file bitrate minus the known audio bitrates. The source is kept and shown. |
| Video codec, bit depth, frame rate, interlacing | stream fields |
| HDR type | transfer function (PQ, HLG), HDR10+ frame data, Dolby Vision configuration record (profile, level, enhancement layer flag, fallback compatibility) |
| Encoder settings | CRF or target bitrate, `sao`, `deblock`, `aq-mode`, `psy-rd` |
| Audio tracks | codec, profile (TrueHD, Atmos, DTS-HD MA, DTS:X, DD+), channels, bitrate, language, commentary flag |
| Subtitle tracks | format, language, forced, hearing-impaired |
| Chapters, container title | format fields |

Every raw `ffprobe` answer is stored. Verdicts can be recomputed after a rule change without touching the disk again.

---

## 5. The checks and how each is scored

Each check gives a grade from −2 to +2 for the new file against the old one: **clearly worse, slightly worse, same,
slightly better, clearly better**. It also gives a plain sentence and a confidence (high, medium, low).

All thresholds below are defaults. They are rules of thumb, not laws, and every one can be changed in the config.

### 5.1 Core checks (these decide the verdict)

**Resolution.** Higher class is clearly better, lower is clearly worse. Two exceptions:

- *Starved.* A file whose video bitrate is too low to carry its resolution gets no credit for it
  (below 8 Mbit/s for 2160p, 1.8 for 1080p, 0.9 for 720p, counted as HEVC-equivalent).
- *Upscale.* A file marked as an upscale (section 5.3) is treated as its source resolution, not the stored one.

**Picture fidelity** (only when both files are the same resolution class). Bitrates are first made comparable across
codecs: HEVC ×1, AV1 ×1.15, H.264 ×0.6, VC-1 ×0.55, MPEG-2 ×0.35.

- *New file is an encode with known settings, old file has none, and the new one is smaller.* The old file is taken
  as the reference (a disc copy or untouched web file). An encode of it cannot be better, only equal or worse:

  | Encoder CRF, 2160p | 1080p | Grade |
  |---|---|---|
  | up to 14 | up to 16 | same ("near-transparent") |
  | up to 17 | up to 19 | slightly worse |
  | above | above | clearly worse |

  *Grain.* A reference with a very high bitrate (60 Mbit/s or more at 2160p, 28 or more at 1080p) is treated as
  grainy or very detailed, and each limit drops by 2. With no CRF in the file, the bitrate ratio is used instead:
  60% of the reference or more is same, 40 to 60% slightly worse, under 40% clearly worse.

- *Any other pair.* Compared by comparable bitrate: 150% or more is clearly better, 120 to 150% slightly better,
  83 to 120% same, 67 to 83% slightly worse, under 67% clearly worse. When both files carry a CRF and it points the
  opposite way, the grade becomes "same" with low confidence.

- Encoder settings are also reported as notes: `sao` left on with a grainy source (smooths grain), strong deblocking.

**HDR.** Ranked: SDR < HLG < HDR10 < HDR10+ or Dolby Vision with fallback < Dolby Vision plus HDR10+. Crossing
between SDR and any HDR is clear. A step within HDR is slight. Dolby Vision with no HDR10 fallback (profile 5) is
ranked as HDR10 and flagged, because it plays wrongly on screens without Dolby Vision. Dual-layer (profile 7)
becoming single-layer (profile 8) is noted but not graded.

**Main audio.** The best non-commentary track is picked, in the original language when the app knows it.

| Tier | Examples |
|---|---|
| 5 | lossless with object audio: TrueHD Atmos, DTS-HD MA with DTS:X |
| 4 | lossless: TrueHD, DTS-HD MA, FLAC, PCM |
| 3 | lossy with object audio: DD+ Atmos |
| 2 | lossy surround: DTS, DD+, AC-3, AAC, Opus with 5.1 or more |
| 1 | lossy stereo or mono |

Lossless against lossy is clear, and so is surround against stereo. Losing or gaining object audio or channels within
a tier is slight. Within the same lossy tier a bitrate 1.5 times higher is slightly better.

### 5.2 Minor checks (reported, and can trigger a hold, but do not decide the verdict)

- **Lost tracks.** Audio languages, commentary tracks, subtitle languages, forced subtitles and chapters that the old
  file has and the new one lacks. `languages` in the config limits this to the languages the user cares about.
- **Runtime.** A difference above 45 seconds (or 0.5% for very long films) means a **different cut**. A ratio of
  about 4% with one file at 25 frames per second is flagged as PAL speed-up.

### 5.3 Checks on the new file alone (fake or mislabelled)

| Finding | Result |
|---|---|
| No video track, zero length, or `ffprobe` cannot read it | Suspicious |
| Runtime under 60% or over 170% of the runtime the app lists (films only) | Suspicious |
| Name says 2160p but the picture is 1080p or smaller | Suspicious |
| Name says HDR or Dolby Vision but the file is SDR | Suspicious |
| Name says REMUX but the video carries encoder settings | Suspicious |
| Video bitrate absurdly low for the resolution (under 2.5 Mbit/s at 2160p) | Suspicious |
| "Upscale", "AI upscale" and similar in the release name, file title or track title | Suspicious (configurable) |
| Old Windows Media or RealMedia container | Suspicious |
| Name promises an audio format the file does not have | Note |
| Container length and video length differ by more than 5% | Note |
| Frame rate 48 or more where the old file is film rate (frame-interpolated?) | Note |

### 5.4 From grades to a verdict

Checked in this order:

1. New file fails a "Suspicious" check → **Suspicious**.
2. A file could not be measured → **Could not check**.
3. There is no old file → **New file**.
4. Runtime says different cut → **Different cut** (the quality comparison is still shown).
5. A core check is clearly better and none clearly worse → **Real upgrade**.
6. A core check is clearly worse and none clearly better → **Downgrade**.
7. Both → **Sidegrade** (a trade-off).
8. Only slight differences: all better → **Real upgrade** (worded as "small upgrade"); all worse and not at least
   10% smaller → **Downgrade** (worded as "slight downgrade"); otherwise → **Sidegrade**.
9. All core checks the same: at least 10% smaller → **Equal but smaller**; otherwise → **Sidegrade**
   ("no real difference").

The overall confidence is the lowest confidence among the checks that decided the verdict.

---

## 6. How verdicts are worded

Each result has one verdict word, one headline sentence, and a short list of reasons. No jargon in the headline.

| Verdict | Meaning for the user | Example headline |
|---|---|---|
| Real upgrade | Keep it. | "Real upgrade: true 4K with Dolby Vision replaces 1080p. Sound is the same lossless track." |
| Equal but smaller | Same quality on paper, saves space. | "Equal but smaller: picture and sound measure the same, saves 38 GB. Loses 1 commentary track." |
| Sidegrade | Different, not clearly better. Your call. | "Sidegrade: a trade-off. Gains 4K and HDR, loses lossless sound." |
| Downgrade | The old file was better. | "Downgrade: heavily compressed picture (CRF 22) replacing an untouched disc copy." |
| Different cut | Not the same version of the film. | "Different cut: 2 min 04 s longer than the file you have." |
| Suspicious | May be fake, mislabelled or an upscale. | "Suspicious: labelled 4K, but it is an AI upscale." |
| New file | Nothing to compare with. | "New file: looks genuine." |
| Could not check | Upgradarr could not measure it. | "Could not check: the old file was removed before it could be measured." |

Under the headline: the reasons in order of weight, a side-by-side table of both files, what the app thought
(quality label and custom format score), and what Upgradarr did, if anything.

---

## 7. Known limits

- **It measures files. It cannot see the picture.** A high bitrate does not prove a good picture, and a careful
  encode can look better than its numbers. The verdict is a strong second opinion, not a viewing test.
- **Different masters.** Two discs of the same film can come from different scans or colour grades. Upgradarr cannot
  tell which looks better.
- **Container bitrate data can be wrong.** Statistics tags are written once and go stale if a file is later edited by
  a tool that does not update them. Upgradarr cross-checks them against the file size and falls back to an estimate,
  which it marks as an estimate.
- **Encoder settings can be missing or stripped.** Then only bitrate is left to go on.
- **Grain is inferred, not measured.** A high reference bitrate is taken as a sign of grain.
- **Upscales are found by labels only** in this version. An unlabelled upscale passes. Measuring real detail in the
  picture is possible but slow, and is left for a later version.
- **Dolby Vision.** The file shows the profile, not whether a dual-layer track has a full or minimal enhancement
  layer.
- **Black bars.** A disc copy stores the bars and an encode crops them. Bitrates are compared, not bits per pixel,
  so this matters little, but the "starved" limits are slightly kind to disc copies.
- **Hold and reject work only with SABnzbd** in this version.
- **Before-import checking of a TV season pack** is judged as a whole: the worst file decides.

---

## 8. Safety

- The library and downloads folders are mounted **read-only**. Upgradarr cannot delete or change a media file even
  if it has a bug. A test fails the build if any file-deleting or file-moving call appears in the code outside
  `cleanup.py`, the opt-in deletion of a rejected download, which needs its one folder mounted read-write.
- Every change it can cause goes through the app's own API, only in an opt-in mode, and is written to an audit log
  with the reason.
- Fail open: any error, timeout or missing data lets the import proceed and is recorded as "Could not check".
- Release names and track titles come from strangers. They are never passed to a shell and are always escaped on the
  web page.
- API keys come from the config file or environment variables, are never logged and never shown.
- The web page and the hooks need a password, which is generated on first start.
- At start-up Upgradarr checks: `ffprobe` works; each app answers and which version it is (with a plain warning if it
  is a version Upgradarr was not tested with); a sample library file can be read through the path mapping; whether a
  Recycling Bin is set (and warns if not, because then a replaced file is gone for good).

### Keeping up with new app versions

Everything Upgradarr knows about Radarr and Sonarr sits in one module per API version. The documented API and the
webhook messages change rarely. When they do, as Sonarr 5 will, the change is confined to that module, and the test
suite has a set of sample messages per version to prove the adapter still reads them.

---

## 9. Configuration

One file, `config.yml`, created on first start with comments. Every value can also be set as an environment variable.

```yaml
mode: report            # report | hold | reject
dry_run: true           # hold/reject only record what they would do
hold_on: [downgrade, suspicious, different_cut]
hold_on_flags: []       # e.g. [loses_commentary, loses_subtitles]
reject_on: [suspicious]
languages: []           # e.g. [eng]; empty means every language counts

instances:
  - name: radarr
    type: radarr
    url: http://radarr:7878
    api_key: ""          # or UPGRADARR_INSTANCE_RADARR_API_KEY
    path_maps: []        # only if the paths differ between containers

download_path_maps: []   # SABnzbd path -> path inside this container
rules: {}                # any threshold from section 5
```

---

## 10. Installing

One image for amd64 and arm64, with its own `ffprobe`. It does not depend on the copy inside Radarr.

Needed everywhere: a config folder (read-write), the media and downloads folders **at the same paths Radarr and
Sonarr use** (read-only), one port (7373), and the user and group ids of the apps.

- **Plain Docker / Compose.** A `docker-compose.example.yml` is provided.
- **QNAP Container Station.** Applications → Create → paste the compose text, with host paths under `/share/…`.
- **Synology Container Manager.** Project → Create → paste the compose text, with host paths under `/volume1/…`.
- **Unraid.** Add Container with the same four settings, or the Compose Manager plugin with the same file.

Then, in each app: Settings → Connect → Webhook, with the address `http://<host>:7373/hook/arr/<name>`, the generated
password, and the events On Grab, On File Import and On File Upgrade. For hold or reject: copy one script into
SABnzbd's scripts folder and select it for the movie and TV categories.

---

## 11. Test plan

1. **Automated, no media needed.** Synthetic `ffprobe` output with made-up titles for every case that started this
   project: an AI upscale grabbed as 4K; a 4K encode at CRF 22 of a grainy film against a disc copy; a 4K encode at
   CRF 11 with the same TrueHD Atmos track; 1080p with lossy sound against a 4K disc copy; a different cut two
   minutes longer; an encode that drops commentary and subtitles. Also: stale statistics tags, missing fields, files
   with no tags, hostile file names. Plus checks that apply to every pair: a file against itself is never an upgrade
   or downgrade; swapping the two files flips upgrade and downgrade; no input makes the engine crash.
2. **Automated, safety.** No file-deleting calls in the code. Report mode sends only read requests to a fake Radarr.
   Dry run sends no changing requests. Each error path lets the import go ahead.
3. **Against the real apps, read-only.** Report mode, for at least two weeks, with the verdicts compared against
   checks done by hand. Not done yet.
4. **Hold mode against the real apps**, first with dry run on, then on one test film. Not done yet.
5. **The image.** Build and start it on amd64 and arm64. Not done yet: there is no Docker on the build machine.

---

## 12. Decisions still open

- **Name.** "Upgradarr" is already used by four small, unrelated GitHub projects, one of them active. It is not
  taken on PyPI or Docker Hub. The name appears in one place in the code, so changing it later is cheap.
- **Licence.** GPL-3.0, the same as Radarr and Sonarr: anyone may use and change it, and shared changes stay open.
- **Where it is published.** https://github.com/IZ1984/upgradarr, with a ready-made image at
  `ghcr.io/iz1984/upgradarr` built by GitHub for Intel/AMD and ARM.
