# ThumbStudio Video Saver (formerly Video Saver)

Paste a link from YouTube, Instagram, TikTok, X, Facebook, Threads, Reddit, Pinterest, Snapchat, Vimeo, Twitch,
Dailymotion, Bilibili, SoundCloud (and ~1,800 other sites) and the video is saved into a Finder folder you choose.

## Open it

Double-click **ThumbStudio Video Saver** in Applications (or Launchpad / Spotlight). The app file is still
`Video Saver.app` underneath, so updates, settings and the Downloads › Video Saver folder carry on. It opens in its own window with its icon in
the Dock. Close the window or press ⌘Q to quit.

## Use it

1. In any app, press **Share → Copy link** on a video.
2. Switch to Video Saver: it offers **"Link on your clipboard: Save it"**. Or paste into the box and press
   **Save video** (or Enter). Several links at once (one per line, or mixed with other text) work too.
   You can also drag a link from a browser onto the window.
3. Pick the quality: **Best quality** (up to 4K/8K when the site has it), 1080p, 720p, 480p, or **Audio only (MP3)**.
4. When it's done: **Show in Finder** or **Open**. Everything you saved stays in the **Saved** list (searchable).

Videos go to **Downloads › Video Saver** until you press **Change…** and pick another folder.

**Sizes as soon as you paste:** the moment a link is pasted (or offered from the clipboard) the app starts reading
it in the background, and every quality's size shows under the box and on the quality menu (YouTube: about 8-12 s
on a slow connection, Instagram ~2 s). Save and ✂ Just a part then start from what was read instead of reading the
link again, so a save starts at once and the part picker opens in a moment. YouTube's player code (a few MB) is kept
in `<data>/youtube-players`, so it's only downloaded again when YouTube changes it.
Since 2.8 YouTube is read the quick way (3-6 s instead of 9-17 s on a slow line): without the streamed (HLS) versions
(the plain files have the exact sizes), without the browser login first (read again with it when YouTube asks: age-
limited, private, members only), and with a yt-dlp kept open between links (its connections stay open; opened ahead
of time when the window comes forward). Every save starts this way, also drag-and-drop and "Save again". "Just a part"
also reads everything (with the streamed versions, for its 4K parts) in the background while you pick the times.
Other sites' sizes are exact too (since 3.1): when a site doesn't say how big its files are (X, Instagram), each
chosen file's server is asked for its first byte, all at once (at most 6 s). X is read in one request instead of three
(the guest pass is kept an hour in `<data>/x_guest.json`; the streamed HLS list is only fetched when a post has no
MP4) and its plain MP4 is saved instead of two streams joined (same size, 2-20× faster). Instagram without a login
skips its home page and "ruling" requests (only used for a request that needs curl_cffi, which the app doesn't have).
TikTok's slow first page gets 60 s instead of 20. A post that can hold videos and photos (X, Instagram /p/, Bluesky)
has its photos looked for while the video downloads, once.

**✂ Just a part:** paste the link and press **✂ Just a part** (or ✂ on a saved video). A small preview plays from
the site (nothing is saved); press **Start here** and **End here**, or type the times (`1:23`, `1:02:03`), check it
with **▶ Play the part**, pick the quality and press **Save this part**. Only that stretch is downloaded (yt-dlp's
`download_ranges`: ffmpeg asks the site for the bytes from the start time on), so a 30 s piece of a 2-hour video takes
seconds and a few MB. The picture and sound are **copied**, not encoded again (since 2.4: about twice as fast, the
original quality). A copy can only begin on a keyframe, so the file also holds the few seconds before your start, but
ffmpeg writes an MP4 edit list that hides them: QuickTime, browsers and ThumbStudio Video (Mediabunny) open it exactly
on your second; the end can run ~0.2 s over. MP3 parts are decoded and cut on the exact sample. If a copy comes out the
wrong length, the part is encoded again (libx264 CRF 17, or the Mac's hardware encoder for 1440p/4K). The name gets the times:
`Title (1.23-2.05).mp4`. Sites with only a stream of pieces (HLS) have no preview: type the times. Instagram's
preview has no sound (the saved part has). Pause on a part starts the part again on Resume (parts are short).

**Pause / Resume:** a save that's running has **Pause** and **Stop**. Pause keeps what came in so far (each save has
its own folder in `<data>/partial/<id>`); **Resume** carries on from there. Paused saves stay paused after quitting
or restarting the Mac, and saves that were still running when you quit carry on by themselves next time
(`<data>/queue.json`). Stop on a paused save forgets it and throws its pieces away.

## Settings

| Setting | What it does |
|---|---|
| Save videos to | The Finder folder for new videos |
| A folder per app | YouTube, Instagram, TikTok, X… sub-folders inside your save folder |
| Make every video Mac-friendly | Converts VP9/AV1/Opus to H.264/AAC MP4 (1440p / 4K / 8K: HEVC) so QuickTime, iMovie, CapCut and ThumbStudio Video open it (on by default) |

**Never stuck converting (3.2):** a conversion whose progress doesn't move for a minute, or that would take longer than
1.5× the video (at least 10 minutes), is stopped. When the Mac's H.264 encoder can't make a video (8K) or got stuck,
its HEVC encoder takes over (QuickTime plays it). 1440p / 4K / 8K that no hardware encoder could make keeps its original
picture (VP9 / AV1 in an MP4, the sound made AAC) instead of hours of software encoding. The copy's bitrate follows the
original (1.6× for H.264, 1.1× for HEVC, at most the old fixed 45 / 22 / 12 / 6 Mbit/s): a 58 s 4K VP9 video (120 MB)
became 186 MB instead of 309 MB, same speed, the same look (SSIM 0.971 vs 0.975).

**1440p / 4K / 8K become HEVC (3.2):** on a Mac they are converted to HEVC first, H.264 only if that fails. For 4K
the H.264 encoder is the slow part (a 4K 60 fps video takes ~0.6x its length; reading the file with the Mac's
video chip doesn't change that). HEVC made a 31 s 4K VP9 clip 119 MB instead of 168 MB at slightly better quality
(SSIM 0.988 vs 0.987) and took 11.7 s instead of 19.9 s in one test on an M3 Max (both ~19.5 s in Low Power Mode).
QuickTime, iMovie, Final Cut, Photos, iPhones and Chrome play it. 1080p and smaller stay H.264.

| Use my login from | For posts that need you logged in (Instagram stories, private / age-limited videos): reads that browser's login on this Mac. Chrome asks once for your Mac password ("Always Allow"); Safari needs Full Disk Access for Video Saver |
| Notifications / Show in Finder when saved | Optional |
| Update downloader | Sites change often; it also updates itself once a week (used from the next start) |

## Install it on any Mac or Windows PC (no Python, Terminal or Claude Code needed)

- **Mac:** `Install/Mac/Video Saver.dmg` (built by `bash installer/build_mac.sh`): a self-contained app with Python,
  yt-dlp, ffmpeg and Deno inside. Built on Apple Silicon for Apple Silicon Macs; the GitHub workflow also builds an
  Intel one.
- **Windows:** built on GitHub's computers by `.github/workflows/build.yml` (a Mac can't make a Windows .exe):
  `Video Saver Setup.exe` and a portable zip.
- The self-contained app updates its downloader (yt-dlp) by fetching the newest one from PyPI into
  `<data folder>/pylib` (it can't pip-install into itself); it's used from the next start, and a broken or older one
  is skipped automatically.
- YouTube needs a JavaScript runtime for full quality. The app brings Deno. Without any runtime (only when running
  from source with neither Deno nor Node.js installed), YouTube still saves but often only in low quality and some
  videos fail.

### Updates (the ✨ Update button)

The self-contained app checks GitHub Releases of `aberenazir/video-saver` (`REPO` in `app_update.py`) when it starts
and twice a day. A newer version shows **✨ Update to x.y** at the top; it downloads the right file for that computer
(Apple Silicon or Intel .dmg, Windows Setup .exe, checked against GitHub's sha256), then **Restart now** swaps it in
(Mac: replaces the app where it is and reopens it; Windows: runs the Setup silently and reopens). Settings and the
saved list are kept. Settings → "Video Saver version" has **Check for updates**.

To publish a new version: change the number in `installer/VERSION`, then push a tag with that number, for example
`git tag v2.1 && git push origin v2.1`. The workflow builds every installer and attaches them to a GitHub Release; every
installed copy then offers the update. (Until the repository and a first release exist, the button simply never
shows.) `VIDEO_SAVER_RELEASES=<url>` points the check at a test file instead of GitHub (only for testing).

### The Android download link

Each Android version is its own release (`android-v1.10`…, never marked Latest; phones read those tags). The workflow
`.github/workflows/android-link.yml` copies the newest one's `Video-Saver.apk` into the fixed release `android`
whenever an Android version is published (or from the Actions page, "Run workflow"), so this link always gives the
newest Android app: https://github.com/aberenazir/video-saver/releases/download/android/Video-Saver.apk

### Signing (so macOS remembers Full Disk Access)

`build_mac.sh` signs the app with the "Video Saver Local Signing" certificate in this Mac's login Keychain (self-made,
valid to 2046, no Apple account). macOS ties Full Disk Access to that certificate, so it survives rebuilds and
updates; without it (or on GitHub's computers) the app gets an ad-hoc signature and macOS asks again after every
new build. So build Mac releases on this Mac (`bash installer/build_mac.sh`) and attach that .dmg to the GitHub
Release, rather than using the GitHub-built Mac .dmg. Back up the certificate (Keychain Access → export) if you want
to build on another Mac with the same identity.

### What differs on Windows

| Mac | Windows |
|---|---|
| Finder (`open -R`, `open`) | File Explorer (`explorer /select,`, `os.startfile`) |
| Notifications via `osascript` | Windows notification via PowerShell (built in) |
| Clipboard via NSPasteboard | Clipboard via the Windows API (ctypes) |
| Trash via NSFileManager | Recycle Bin via SHFileOperation (if that fails, the old copy is kept, renamed) |
| H.264 conversion with the hardware encoder (`h264_videotoolbox`; `hevc_videotoolbox` for 1440p and bigger) | Software encoder `libx264` (1080p and smaller; 1440p+ keeps its picture) |
| Browsers found in /Applications | Browsers found by their profile folders |
| Data in `~/Library/Application Support/Video Saver` | Data in `%APPDATA%\Video Saver` |
| "Use my login from" works with Safari, Chrome, Brave, Firefox… | **Only Firefox** works: Chrome, Edge, Brave, Opera and Vivaldi lock their logins on Windows (app-bound encryption, and the file is locked while the browser is open) |

## Files
- `saver.py`: the download engine (yt-dlp), Mac-friendly conversion, settings, saved list
- `saver_api.py`: its web routes. Both files are also used, unchanged, by Link Transcriber's "⬇ Save a video" (copy them across when one changes)
- `server.py`: the local web server (127.0.0.1:8766, only this Mac)
- `window.py`: the app window (starts the server and shows the page), folder chooser, clipboard (Mac and Windows)
- `app_update.py`: Video Saver's own updates (the ✨ Update button), from GitHub Releases
- `index.html`: the page
- `installer/build_mac.sh`: builds the self-contained app and `Install/Mac/Video Saver.dmg` (doesn't touch /Applications)
- `installer/VideoSaver.spec`: the PyInstaller recipe (Mac and Windows); `installer/requirements.txt`: what it bundles
- `installer/windows/`: the Windows installer recipe (Inno Setup), version info and a Windows self-test
- `.github/workflows/build.yml`: builds Windows (Setup .exe + portable zip) and Mac (Apple Silicon + Intel) on GitHub
- `installer/install.sh`: **not the installer any more**: the old way (an app that needs a Python setup on this Mac). It refuses to run unless given `--old-python-version`, because it would replace the self-contained app
- `installer/make_icon.py`: draws the icon

Settings and the saved list live in `~/Library/Application Support/Video Saver` (Windows: `%APPDATA%\Video Saver`), kept when you reinstall.
