"""Video Saver: the download engine (shared, unchanged, by Video Saver and Link Transcriber's "Save a video").

Paste a link from YouTube, Instagram, TikTok, X, Facebook, Reddit, Vimeo, Pinterest, Snapchat, Twitch…
(anything yt-dlp knows) and the video is saved into the Finder folder you chose, made Mac-friendly (H.264/AAC)
so it opens in QuickTime, iMovie, CapCut and ThumbStudio Video.
"""
import copy, glob, json, logging, os, re, shutil, subprocess, sys, threading, time, uuid

MAC, WINDOWS = sys.platform == "darwin", os.name == "nt"
# FROZEN = the self-contained app (PyInstaller: Python and every package inside the app). Link Transcriber and the
# older Video Saver run from a Python setup instead, where updates are pip-installed.
FROZEN = getattr(sys, "frozen", False)
BUNDLE = getattr(sys, "_MEIPASS", "")   # the frozen app's own files

# Each app keeps its own settings and saved list: Link Transcriber sets SAVER_DATA / SAVER_FOLDER / SAVER_APP first.
DATA = os.environ.get("SAVER_DATA") or (
    os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Video Saver") if WINDOWS
    else os.path.expanduser("~/Library/Application Support/Video Saver"))
APP_NAME = os.environ.get("SAVER_APP") or "ThumbStudio Video Saver"
os.makedirs(DATA, exist_ok=True)
SETTINGS_FILE = os.path.join(DATA, "settings.json")
HISTORY_FILE = os.path.join(DATA, "history.json")
BIN = os.path.join(DATA, "bin")
os.makedirs(BIN, exist_ok=True)
PYLIB = os.path.join(DATA, "pylib")   # the newer downloader the self-contained app fetched (see update_downloader)


def _vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


def _use_newer_downloader():
    """Self-contained app: if a newer yt-dlp was fetched into PYLIB, load that one instead of the built-in one.
    If it's older than the built-in one (the app itself was updated) or doesn't load, the built-in one is used."""
    try:
        with open(os.path.join(PYLIB, "yt_dlp", "version.py")) as f:
            fetched = re.search(r"__version__\s*=\s*'([^']+)'", f.read()).group(1)
    except Exception:
        return
    try:
        import importlib.metadata
        built_in = importlib.metadata.version("yt-dlp")
    except Exception:
        built_in = ""
    if _vtuple(fetched) <= _vtuple(built_in):
        return
    sys.path.insert(0, PYLIB)
    try:
        import yt_dlp, yt_dlp.postprocessor  # noqa: F401
    except Exception:
        sys.path.remove(PYLIB)
        for m in [m for m in sys.modules if m.split(".")[0] in ("yt_dlp", "yt_dlp_ejs")]:
            del sys.modules[m]


if FROZEN:
    _use_newer_downloader()

import yt_dlp  # noqa: E402
import yt_dlp.postprocessor  # noqa: E402
import imageio_ffmpeg  # noqa: E402

_ff, FFMPEG = imageio_ffmpeg.get_ffmpeg_exe(), os.path.join(BIN, "ffmpeg")
if WINDOWS:
    FFMPEG = _ff   # Windows can't make shortcuts (symlinks) without admin rights: use it where it is
elif os.path.realpath(FFMPEG) != os.path.realpath(_ff):
    try:   # (re)point bin/ffmpeg at this app's ffmpeg (the app may have moved, or the old setup was removed)
        if os.path.lexists(FFMPEG):
            os.remove(FFMPEG)
        os.symlink(_ff, FFMPEG)
    except OSError:
        FFMPEG = _ff
os.environ["PATH"] = BIN + os.pathsep + os.environ.get("PATH", "")

# YouTube needs a JavaScript runtime to unlock its full-quality formats. The self-contained app brings its own
# (Deno or Node.js, in bin/ inside the app); otherwise Deno or Node.js from this computer is used. With none, YouTube still
# saves but often only in low quality, and some videos fail.
_EXE = ".exe" if WINDOWS else ""
_OWN = {rt: os.path.join(BUNDLE, "bin", rt + _EXE) for rt in ("deno", "node")} if BUNDLE else {}
JS_RUNTIMES = {rt: {"path": _OWN[rt]} if rt in _OWN and os.path.exists(_OWN[rt]) else {} for rt in ("deno", "node")}
# Windows: no black console window for ffmpeg, and its messages read as UTF-8 (file names in any language)
_NOWIN = {"creationflags": 0x08000000, "encoding": "utf-8", "errors": "replace"} if WINDOWS else {}

DEFAULTS = {
    "folder": os.environ.get("SAVER_FOLDER") or os.path.expanduser("~/Downloads/Video Saver"),
    "quality": "best",
    "site_folders": False,      # a sub-folder per app: YouTube, Instagram, TikTok…
    "mac_friendly": True,       # convert VP9/AV1/Opus to H.264/AAC so every Mac app opens it
    "browser": "",              # use my login from this browser (private / age-limited / Instagram stories)
    "notify": True,
    "reveal_when_done": False,  # open the Finder window on the new file
    "date_in_name": False,      # start the file name with the day it was posted: "2026-11-24 Title.mp4"
    "last_update_check": 0,
}

QUALITIES = {  # key: (label, max height or 0 for audio)
    "best": ("Best quality", 100000),  # the sharpest the site has (8K, 4K, …)
    "2160": ("4K", 2160),
    "1080": ("1080p", 1080),
    "720": ("720p", 720),
    "480": ("480p (small)", 480),
    "audio": ("Audio only (MP3)", 0),
}

SITE_NAMES = {"youtube": "YouTube", "youtubetab": "YouTube", "instagram": "Instagram", "instagramstory": "Instagram",
              "tiktok": "TikTok", "twitter": "X", "facebook": "Facebook", "reddit": "Reddit", "vimeo": "Vimeo",
              "pinterest": "Pinterest", "snapchat": "Snapchat", "twitch": "Twitch", "twitchclips": "Twitch",
              "twitchvod": "Twitch", "dailymotion": "Dailymotion", "threads": "Threads", "linkedin": "LinkedIn",
              "bilibili": "Bilibili", "soundcloud": "SoundCloud", "tumblr": "Tumblr", "weverse": "Weverse",
              "vlive": "V LIVE", "bluesky": "Bluesky", "kick": "Kick", "streamable": "Streamable"}

# H.264 + AAC first when the site has it (nothing to convert), then VP9 before AV1 (AV1 has no hardware
# decoder on M1/M2 Macs, so converting it is very slow).
FAST_SORT = "+codec:avc:m4a"
_CONVERT_LOCK = threading.Semaphore(1)   # the Mac has one hardware video encoder: one conversion at a time
_SLOTS = threading.Semaphore(3)          # up to 3 downloads at the same time

JOBS = {}          # id -> job (this session, plus paused / unfinished ones from last time: see restore_queue)
PARTIAL = os.path.join(DATA, "partial")        # half-downloaded pieces, one folder per save (so Pause can resume)
QUEUE_FILE = os.path.join(DATA, "queue.json")  # paused and unfinished saves, kept across quitting / restarting
PAUSED_TEXT = "Paused · press Resume to carry on from here"
_lock = threading.Lock()


# ---------------------------------------------------------------- settings & history
def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            s.update(json.load(f))
    except Exception:
        pass
    return s


def save_settings(changes):
    s = load_settings()
    s.update({k: v for k, v in changes.items() if k in DEFAULTS})
    with open(SETTINGS_FILE, "w") as f:
        json.dump(s, f, indent=1)
    return s


def load_history():
    try:
        with open(HISTORY_FILE) as f:
            return json.load(f)
    except Exception:
        return []


def _save_history(items):
    tmp = HISTORY_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(items[:500], f, ensure_ascii=False, indent=1)
    os.replace(tmp, HISTORY_FILE)


def add_history(entry):
    with _lock:
        same = set(entry.get("paths", []))
        items = [h for h in load_history() if h.get("id") != entry["id"] and not same & set(h.get("paths", []))]
        items.insert(0, entry)
        _save_history(items)


def remove_history(hid):
    with _lock:
        _save_history([h for h in load_history() if h.get("id") != hid])


def history_with_status():
    out = []
    for h in load_history():
        h = dict(h)
        h["files"] = [{"path": p, "name": os.path.basename(p), "exists": os.path.exists(p),
                       "size": os.path.getsize(p) if os.path.exists(p) else 0} for p in h.get("paths", [])]
        out.append(h)
    return out


def installed_browsers():
    apps = {"chrome": "Google Chrome", "safari": "Safari", "firefox": "Firefox", "edge": "Microsoft Edge",
            "brave": "Brave Browser", "opera": "Opera", "vivaldi": "Vivaldi", "chromium": "Chromium"}
    if WINDOWS:  # a browser counts when it has a profile folder (it has been used on this PC)
        from yt_dlp.cookies import _get_chromium_based_browser_settings, _firefox_browser_dirs
        found = []
        for k, n in apps.items():
            try:
                dirs = list(_firefox_browser_dirs()) if k == "firefox" else (
                    [] if k == "safari" else [_get_chromium_based_browser_settings(k)["browser_dir"]])
            except Exception:
                dirs = []
            if any(os.path.isdir(d) for d in dirs):
                found.append({"key": k, "name": n.replace(" Browser", ""),
                              "works": k == "firefox"})  # Chrome-type browsers lock their logins on Windows
        return found
    return [{"key": k, "name": n, "works": True} for k, n in apps.items()
            if os.path.exists(f"/Applications/{n}.app") or os.path.exists(os.path.expanduser(f"~/Applications/{n}.app"))]


# ---------------------------------------------------------------- links
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
BARE_RE = re.compile(r"(?<![\w/.])((?:www\.|m\.|vm\.|vt\.)?(?:youtube\.com|youtu\.be|instagram\.com|tiktok\.com|"
                     r"x\.com|twitter\.com|facebook\.com|fb\.watch|reddit\.com|vimeo\.com|pin\.it|pinterest\.com|"
                     r"snapchat\.com|twitch\.tv|threads\.net|threads\.com)/[^\s<>\"']+)", re.I)


def find_links(text):
    """Every link in pasted text (one per line, or mixed with other words). Links without https:// work too."""
    links = [u.rstrip(").,;!?»”'") for u in URL_RE.findall(text or "")]
    rest = URL_RE.sub(" ", text or "")
    links += ["https://" + u.rstrip(").,;!?»”'") for u in BARE_RE.findall(rest)]
    seen, out = set(), []
    for u in links:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def site_of(url, extractor=""):
    k = (extractor or "").lower().split(":")[0]
    if k in SITE_NAMES:
        return SITE_NAMES[k]
    host = re.sub(r"^(www|m|mobile|vm|vt)\.", "", (re.findall(r"https?://([^/]+)", url) or [""])[0].lower())
    for key, name in (("youtu", "YouTube"), ("instagram", "Instagram"), ("tiktok", "TikTok"), ("x.com", "X"),
                      ("twitter", "X"), ("facebook", "Facebook"), ("fb.watch", "Facebook"), ("reddit", "Reddit"),
                      ("vimeo", "Vimeo"), ("pin", "Pinterest"), ("snapchat", "Snapchat"), ("twitch", "Twitch"),
                      ("threads", "Threads")):
        if key in host:
            return name
    return host.split(":")[0] or "Other"


def safe_name(name, limit=90):
    name = re.sub(r"\s+", " ", "".join(c for c in (name or "") if c not in '/\\:*?"<>|\0')).strip(" .")
    return name[:limit].strip() or "Video"


# ---------------------------------------------------------------- one file per video
# Several videos can have the same title (Instagram calls every video of an account "Video by <account>"), so the
# file name could already belong to ANOTHER video. Then the downloader would skip the new one ("already there")
# and the app would show the old file. Each saved file is recorded with which video it is; a different video
# with the same name gets " (2)", " (3)"…
# ---------------------------------------------------------------- add the date to videos saved before
DATED = re.compile(r"^\d{4}-\d{2}-\d{2} ")
RENAME_HOOKS = []   # f(old path, new path), e.g. Link Transcriber keeps its transcripts pointing at the renamed file
DATING = {"state": "", "done": 0, "total": 0, "renamed": 0, "detail": ""}
_dating_lock = threading.Lock()


def _day_of(info):
    """The day a video was posted, as "2026-11-24", or "" if the site doesn't say."""
    day = str(info.get("upload_date") or info.get("release_date") or "")
    if not re.fullmatch(r"\d{8}", day) and info.get("timestamp"):
        day = time.strftime("%Y%m%d", time.localtime(info["timestamp"]))
    return f"{day[:4]}-{day[4:6]}-{day[6:]}" if re.fullmatch(r"\d{8}", day) else ""


class _Quiet:
    def debug(self, m): pass
    warning = error = info = debug


def _lookup_day(url, s):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 20,
            "js_runtimes": JS_RUNTIMES, "ffmpeg_location": FFMPEG, "logger": _Quiet()}
    if s["browser"]:
        prof = login_profile(s["browser"], site_of(url))
        opts["cookiesfrombrowser"] = (s["browser"], prof) if prof else (s["browser"],)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False, process=False) or {}
        day = _day_of(info)
        if not day and info.get("_type") in ("url", "url_transparent"):  # a short link: follow it
            day = _day_of(ydl.extract_info(info["url"], download=False, process=False) or {})
    return day


def _undated(h):
    return [p for p in h.get("paths", []) if os.path.exists(p) and not DATED.match(os.path.basename(p))]


def dating_status():
    todo = sum(1 for h in load_history() if _undated(h))
    return dict(DATING, todo=todo)


def add_dates():
    """Starts the posting day at the front of every saved video's name that doesn't have one yet (in the background)."""
    with _dating_lock:
        if DATING["state"] == "working":
            return dating_status()
        if busy():
            DATING.update(state="error", detail="Wait until the videos saving now are done, then try again.")
            return dating_status()
        DATING.update(state="working", done=0, total=0, renamed=0, detail="Looking up the dates…")
    threading.Thread(target=_date_all, daemon=True).start()
    return dating_status()


def _date_all():
    s = load_settings()
    todo = [h for h in load_history() if _undated(h)]
    DATING["total"] = len(todo)
    missing = 0
    for k, h in enumerate(todo):
        DATING["detail"] = f"Adding dates… {k + 1} of {len(todo)}"
        try:
            day = h.get("posted") or _lookup_day(h["url"], s)
        except Exception:
            day = ""
        if not day:
            missing += 1
        else:
            moved = {}
            for p in _undated(h):
                folder, name = os.path.split(p)
                new = os.path.join(folder, f"{day} {name}")
                stem, ext = os.path.splitext(new)
                n = 2
                while os.path.exists(new):
                    new = f"{stem} ({n}){ext}"
                    n += 1
                try:
                    os.rename(p, new)
                    moved[p] = new
                except OSError:
                    missing += 1
            _moved(h["id"], day, moved)
            DATING["renamed"] += len(moved)
        DATING["done"] = k + 1
    n = DATING["renamed"]
    DATING.update(state="done", detail=(f"Added the date to {n} video{'s' if n != 1 else ''}." if n else "No names to change.")
                  + (f" {missing} couldn't get a date (the post is gone, private, or the site doesn't say)." if missing else ""))


def _moved(hid, day, moved):
    """Keeps the saved list, the file index and Link Transcriber pointing at the new names."""
    with _lock:
        items = load_history()
        for h in items:
            if h.get("id") == hid:
                h["posted"] = day
            h["paths"] = [moved.get(p, p) for p in h.get("paths", [])]
        _save_history(items)
    with _names_lock:
        idx = {moved.get(k, k): v for k, v in _load_files().items()}
        with open(FILES_FILE + ".tmp", "w") as f:
            json.dump(idx, f, ensure_ascii=False)
        os.replace(FILES_FILE + ".tmp", FILES_FILE)
    for old, new in moved.items():
        for hook in RENAME_HOOKS:
            try:
                hook(old, new)
            except Exception:
                pass


FILES_FILE = os.path.join(DATA, "files.json")
_names_lock = threading.Lock()
_reserved = set()   # names being saved right now by other downloads


def _norm_url(u):
    return re.sub(r"^https?://(www\.|m\.)?", "", (u or "").split("?")[0].split("#")[0]).rstrip("/").lower()


def _load_files():
    try:
        with open(FILES_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def remember_files(paths, vid, url):
    with _names_lock:
        idx = _load_files()
        for p in paths:
            idx[p] = {"vid": vid, "url": _norm_url(url)}
        with open(FILES_FILE + ".tmp", "w") as f:
            json.dump(idx, f, ensure_ascii=False)
        os.replace(FILES_FILE + ".tmp", FILES_FILE)


def _owner(stem):
    """Which video a saved file with this name (any extension) is, or None if there's no such file."""
    files = [f for f in glob.glob(glob.escape(stem) + ".*") if not f.endswith((".part", ".ytdl"))
             and ".converting." not in f and not re.search(r"\.f[\w-]+\.\w+$", f)]
    if not files:
        return None
    idx = _load_files()
    for f in files:
        if f in idx:
            return idx[f]
    for h in load_history():  # saved before files.json existed
        if set(files) & set(h.get("paths", [])):
            return {"vid": "", "url": _norm_url(h.get("url"))}
    return {"vid": "?", "url": ""}  # a file the app didn't make


def _existing(stem):
    files = [f for f in glob.glob(glob.escape(stem) + ".*") if not f.endswith((".part", ".ytdl", ".json"))
             and ".converting." not in f and not re.search(r"\.f[\w-]+\.\w+$", f)]
    return files[0] if files else None


def to_trash(path):
    """Moves a file to the Trash / Recycle Bin (you can put it back from there)."""
    if WINDOWS:
        return _recycle(path)
    try:
        from Foundation import NSFileManager, NSURL
        ok, _, _ = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
            NSURL.fileURLWithPath_(path), None, None)
        if ok:
            return True
    except Exception:
        pass
    trash = os.path.expanduser("~/.Trash")
    dst = os.path.join(trash, os.path.basename(path))
    if os.path.exists(dst):
        dst = os.path.join(trash, f"{time.strftime('%H.%M.%S')} {os.path.basename(path)}")
    shutil.move(path, dst)
    return True


def _recycle(path):
    """Windows: the Recycle Bin (SHFileOperation with "allow undo"). If that fails the old file is kept, renamed."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    op = SHFILEOPSTRUCTW(wFunc=3, pFrom=os.path.abspath(path) + "\0",   # FO_DELETE; the list ends with two \0
                         fFlags=0x40 | 0x10 | 0x4 | 0x400)              # ALLOWUNDO, NOCONFIRMATION, SILENT, NOERRORUI
    try:
        if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not os.path.exists(path):
            return True
    except Exception:
        pass
    stem, ext = os.path.splitext(path)
    os.replace(path, f"{stem} (old copy {time.strftime('%H.%M.%S')}){ext}")
    return True


def _vid(info):
    return f"{info.get('extractor_key', '')}:{info.get('id', '')}"


def _better_title(info):
    """Instagram titles are just "Video by <account>": use the account and the start of the caption instead."""
    title = info.get("title") or ""
    if info.get("extractor_key", "").lower().startswith("instagram") and re.match(r"(Video|Post|Reel) by ", title):
        who = info.get("channel") or info.get("uploader_id") or info.get("uploader") or title.split(" by ", 1)[-1]
        cap = next((l for l in (info.get("description") or "").splitlines() if re.sub(r"[#@]\S+", "", l).strip()), "")
        cap = re.sub(r"\s+", " ", re.sub(r"[#@]\S+", "", cap)).strip(" -–—·.")
        if len(cap) > 60:
            cap = cap[:60].rsplit(" ", 1)[0] + "…"
        return f"{who} - {cap}" if cap else f"{who} - {info.get('id', '')}"
    return title


class _UniqueName(yt_dlp.postprocessor.PostProcessor):
    """Runs just before the file name is chosen: a clear title, and a name no other video uses."""

    def __init__(self, ydl, job, mine):
        super().__init__(ydl)
        self.job, self.mine = job, mine

    def run(self, info):
        # the parts about to be downloaded and their sizes, so the total is right from the first second
        self.job["_fmts"] = (info.get("playlist_index") or 1,
                             [(f.get("format_id"), f.get("filesize"), f.get("filesize_approx"))
                              for f in (info.get("requested_formats") or [info])])
        fmts = self.job["_fmts"][1]
        if not self.job.get("part") and not self.job.get("size") and (info.get("playlist_index") or 1) == 1 \
                and all(fs or fa for _, fs, fa in fmts):
            # shown on the card now, not only once the site starts sending (another 1-3 s on a slow line)
            self.job["size"] = sum(fs or fa for _, fs, fa in fmts)
            self.job["size_exact"] = all(fs for _, fs, _ in fmts)
        info["title"] = _better_title(info)
        base = info["title"]
        if self.job.get("part"):   # just a part: its times in the name, and how ffmpeg cuts it (see _part_args)
            info["saver_part"] = part_label(*self.job["part"])
            self.job.update(title=base, thumbnail=info.get("thumbnail") or self.job["thumbnail"],
                            uploader=info.get("uploader") or info.get("channel") or info.get("uploader_id") or "",
                            duration=info.get("duration") or 0,
                            site=site_of(self.job["url"], info.get("extractor_key", "")))
            self._downloader.params["external_downloader_args"] = {
                "ffmpeg_i": ["-rw_timeout", "30000000"],   # a connection silent for 30 s fails instead of waiting forever
                "ffmpeg_o": _part_args(self.job, info)}
        # the day it was posted (sites keep only that, not the day it was filmed): at the start of the name when
        # the setting is on, and kept in the saved list either way (so "Add dates" needs no lookup later)
        self.job["posted"] = _day_of(info)
        info["saver_date"] = self.job["posted"] + " " if self.job.get("date_in_name") and self.job["posted"] else ""
        vid, url = _vid(info), _norm_url(info.get("webpage_url") or info.get("original_url"))
        with _names_lock:
            n = 1
            while True:
                stem = os.path.splitext(self._downloader.prepare_filename(info))[0]
                owner = _owner(stem)
                if stem not in _reserved or stem in self.mine:
                    if owner is None:
                        break
                    if owner["vid"] == vid or (owner["url"] and owner["url"] in (url, _norm_url(self.job["url"]))):
                        # this same video was saved before: keep that file, unless the site now gives it sharper
                        # (e.g. Instagram after logging in): then save the better copy and the old one goes to Trash
                        old = _existing(stem)
                        new_q = min(info.get("width") or 0, info.get("height") or 0)
                        old_q = media_info(old)[1] if old else 0
                        if old and new_q and old_q and new_q > old_q + 8 and info.get("vcodec") != "none":
                            self.job["_upgrade"] = {"old": old, "stem": stem, "title": base, "from": old_q, "to": new_q}
                            info["title"] = f"{base} (better copy)"
                            continue
                        self.job["already"] = True
                        break
                if self.job.get("_upgrade") and info["title"].endswith("(better copy)") and stem.endswith("(better copy)"):
                    break
                n += 1
                info["title"] = f"{base} ({n})"
            _reserved.add(stem)
            self.mine.add(stem)
        return [], info


# ---------------------------------------------------------------- Mac-friendly conversion
def media_info(path):
    """(video codec, quality = the short side, so a vertical 1080x1920 is "1080p", audio codec, seconds)."""
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True, **_NOWIN)
    v = re.search(r"Stream #.*Video: (\w+)", r.stderr)
    h = re.search(r"Stream #.*Video:.*?, (\d{2,5})x(\d{2,5})", r.stderr)
    a = re.search(r"Stream #.*Audio: (\w+)", r.stderr)
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0
    return (v.group(1) if v else ""), (min(int(h.group(1)), int(h.group(2))) if h else 0), (a.group(1) if a else ""), dur


def make_mac_friendly(path, progress=None, cancelled=lambda: False):
    """VP9 / AV1 / Opus become H.264 / AAC in an MP4 (1440p and bigger: HEVC, much faster), so QuickTime, iMovie and
    editing apps open it. HEVC is tagged hvc1.
    Never stuck: a conversion whose progress doesn't move for a minute, or that would take longer than 1.5x the video
    (at least 10 minutes), is stopped. On a Mac the hardware HEVC encoder takes over when the H.264 one can't (8K) or
    got stuck; 1440p / 4K / 8K no hardware encoder could make keeps its original picture (only the sound made AAC):
    the software encoder would take hours. `progress` gets a fraction, None (waiting for another conversion) or a text
    (what is being done now)."""
    vcodec, height, acodec, total = media_info(path)
    raw = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True, **_NOWIN).stderr
    video_ok = not vcodec or vcodec in ("h264", "hevc")
    audio_ok = not acodec or acodec in ("aac", "mp3", "alac")
    hev1 = vcodec == "hevc" and "(hev1" in raw
    if video_ok and audio_ok and not hev1 and path.lower().endswith((".mp4", ".m4v", ".mov", ".mp3", ".m4a")):
        return path
    out = os.path.splitext(path)[0] + ".mp4"
    tmp = os.path.splitext(path)[0] + ".converting.mp4"
    cap = 45_000_000 if height >= 2000 else 22_000_000 if height >= 1400 else 12_000_000 if height >= 1000 else 6_000_000
    src = re.search(r"Duration:.*?bitrate: (\d+) kb/s", raw)

    def rate(factor):
        # sized from the original: H.264 needs ~1.6x VP9's bits for the same look, HEVC ~1.1x. A fixed rate made a
        # 1080p VP9 video (~2.5 Mbps) almost 5 times bigger
        bits = max(2_000_000, min(cap, int(int(src.group(1)) * 1000 * factor))) if src else cap
        return str(bits)

    software = ["-c:v", "libx264", "-crf", "18", "-preset", "fast", "-pix_fmt", "yuv420p"]
    keep = ["-c:v", "copy"] + (["-tag:v", "hvc1"] if vcodec == "hevc" else [])
    tries = [keep] if video_ok else []
    if not video_ok and MAC:   # the Mac's hardware encoders
        h264 = ["-c:v", "h264_videotoolbox", "-b:v", rate(1.6), "-pix_fmt", "yuv420p"]
        hevc = ["-c:v", "hevc_videotoolbox", "-b:v", rate(1.1), "-pix_fmt", "yuv420p", "-tag:v", "hvc1"]
        # 1440p / 4K / 8K: HEVC first. The H.264 encoder is the slow part there (4K at 60 fps: ~0.6x the video's
        # length, whatever reads the file). HEVC took ~1.7x less time in a test (both the same in Low Power Mode) and
        # makes a ~30% smaller file at the same quality; Macs, iPhones, QuickTime, iMovie, Final Cut and Chrome play
        # it. 1080p and smaller stay H.264 (plays everywhere; YouTube usually sends those as H.264 already)
        tries += [hevc, h264] if height >= 1400 else [h264, hevc]
    aargs = ["-c:a", "copy"] if audio_ok else ["-c:a", "aac", "-b:a", "192k"]
    base = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", path]
    limit = max(600.0, 1.5 * total) if total else 0

    def run(cmd):
        """ffmpeg's result: 0, an error code, or "stuck" / "too slow" when it was stopped for that."""
        p = subprocess.Popen(cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:], stdout=subprocess.PIPE,
                             text=True, **_NOWIN)
        state = {"at": -1, "moved": time.time(), "why": None}
        start = time.time()

        def watch():
            while p.poll() is None:
                time.sleep(2)
                now = time.time()
                why = ("stuck" if now - state["moved"] > 60 else
                       "too slow" if limit and state["at"] > 0 and (now - start) / state["at"] * total > limit
                       and now - start > 60 else
                       "too slow" if limit and now - start > limit else None)
                if why and p.poll() is None:
                    state["why"] = why
                    p.kill()

        threading.Thread(target=watch, daemon=True).start()
        for line in p.stdout:
            if cancelled():
                p.kill()
                break
            if line.startswith("out_time_us="):
                try:
                    at = int(line.split("=", 1)[1]) / 1e6
                except ValueError:
                    continue
                if at > state["at"]:
                    state["at"], state["moved"] = at, time.time()
                if total and progress:
                    progress(min(1.0, at / total))
        rc = p.wait()
        return state["why"] or rc

    if not _CONVERT_LOCK.acquire(blocking=False):
        if progress:
            progress(None)
        _CONVERT_LOCK.acquire()
    try:
        rc = 1
        for n, vargs in enumerate(tries):
            if n and progress:
                progress("Making it Mac-friendly (%s)…" % ("HEVC" if "hevc_videotoolbox" in vargs else "H.264"))
            rc = run(base + vargs + aargs + ["-movflags", "+faststart", tmp])
            if rc == 0 or cancelled():
                break
        if rc != 0 and not video_ok and not cancelled():
            if height >= 1400 or rc in ("stuck", "too slow"):
                # no hardware encoder could make it (or it got stuck / was far too slow): the software encoder would
                # take hours. The picture is kept as the site sent it (VP9 / AV1: browsers, VLC, IINA play it), only
                # the sound is made AAC; an MP4 like the others, in seconds
                if progress:
                    progress("Keeping the original picture (it can't be converted quickly)…")
                rc = run(base + keep + aargs + ["-movflags", "+faststart", tmp])
            else:   # no hardware encoder (Windows, an Intel Mac without one): the software one (1080p and smaller)
                rc = run(base + software + aargs + ["-movflags", "+faststart", tmp])
        if cancelled():
            raise Cancelled()
        if rc != 0:
            raise RuntimeError("Could not convert the video to a Mac-friendly MP4" + (f" ({rc})" if isinstance(rc, str) else ""))
    finally:
        _CONVERT_LOCK.release()
        if cancelled() and os.path.exists(tmp):
            os.remove(tmp)
    os.replace(tmp, out)
    if out != path and os.path.exists(path):
        os.remove(path)
    return out


# ---------------------------------------------------------------- jobs
class Cancelled(yt_dlp.utils.DownloadCancelled):
    """Pause / Stop. yt-dlp passes its own "cancelled" signal straight up (no retries, no "error"), so raising it from
    the logger or a hook stops the work at its next step: while looking at the link, between retries, before merging."""


# ffmpeg runs that yt-dlp starts (merging video + sound) per save, so Pause / Stop can close them at once
_PROCS = {}   # thread id -> ffmpeg processes it started
try:
    import yt_dlp.postprocessor.ffmpeg as _ffpp

    class _TrackedPopen(_ffpp.Popen):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            _PROCS.setdefault(threading.get_ident(), set()).add(self)

    _ffpp.Popen = _TrackedPopen
    import yt_dlp.downloader.external as _extfd   # ffmpeg cutting "just a part" straight from the site
    _extfd.Popen = _TrackedPopen
except Exception:
    pass


# YouTube's player code (a few MB of JavaScript): yt-dlp keeps it only in memory, so every save and every "Just a
# part" preview downloaded it again (5-10 s on a slow connection, the biggest part of "Looking at the link…"). Kept
# on disk here by its version id instead: YouTube changes it every few days, so only the first save after a change
# waits for it. The newest few are kept.
PLAYERS = os.path.join(DATA, "youtube-players")
try:
    from yt_dlp.extractor.youtube import _video as _ytv

    _load_player_orig = _ytv.YoutubeIE._load_player

    def _load_player_kept(self, video_id, player_url, fatal=True):
        try:
            key = self._player_js_cache_key(player_url)
            self._code_cache
        except Exception:   # a newer yt-dlp works differently: its own way
            return _load_player_orig(self, video_id, player_url, fatal)
        if key not in self._code_cache:
            path = os.path.join(PLAYERS, re.sub(r"[^\w.-]", "_", key) + ".js")
            try:
                with open(path, encoding="utf-8") as f:
                    code = f.read()
            except (OSError, UnicodeError):
                code = ""
            if len(code) > 100_000:   # a whole player (a cut-off file is fetched again)
                self._code_cache[key] = code
                try:
                    os.utime(path)   # used recently: kept when old ones are cleared
                except OSError:
                    pass
            else:
                code = _load_player_orig(self, video_id, player_url, fatal)
                if code and len(code) > 100_000:
                    try:
                        os.makedirs(PLAYERS, exist_ok=True)
                        with open(path + ".tmp", "w", encoding="utf-8") as f:
                            f.write(code)
                        os.replace(path + ".tmp", path)
                        old = sorted(glob.glob(os.path.join(PLAYERS, "*.js")), key=os.path.getmtime)[:-6]
                        for o in old:
                            os.remove(o)
                    except OSError:
                        pass
        return self._code_cache.get(key)

    _ytv.YoutubeIE._load_player = _load_player_kept
except Exception:
    pass


def _kill_work(job):
    for proc in list(_PROCS.get(job.get("_tid"), ())):
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass


class _Log:
    """Keeps yt-dlp's error messages so the page can say what really went wrong, and limits stall reconnects."""

    def __init__(self, job=None):
        self.errors, self.job, self.ydl, self.reconnects = [], job, None, 0

    def debug(self, msg):
        if self.job is not None and self.job["_cancel"]:  # yt-dlp says something at almost every step
            raise Cancelled()
        if "Re-extracting data" in msg and self.ydl:  # a stalled download was reconnected
            self.reconnects += 1
            if self.job is not None:
                self.job["detail"] = "Download stalled, reconnecting…"
            if self.reconnects >= 3:  # the line itself is this slow: stop reconnecting, just carry on
                self.ydl.params["throttledratelimit"] = None

    info = warning = debug

    def error(self, msg):
        self.errors.append(msg)


def public(job):
    return {k: v for k, v in job.items() if not k.startswith("_")}


def _new_job(url, quality, jid=None, **keep):
    quality = quality if quality in QUALITIES else load_settings()["quality"]
    job = {"id": jid or uuid.uuid4().hex[:10], "url": url, "site": site_of(url), "quality": quality,
           "quality_label": QUALITIES[quality][0], "status": "waiting", "detail": "Waiting…", "progress": 0, "title": "",
           "thumbnail": "", "uploader": "", "duration": 0, "count": 1, "index": 1, "paths": [], "error": "",
           "added": time.time(), "size": 0, "got": 0, "pending": [], "vids": [], "part": None, "whole": False, "cut": False,
           "_cancel": False, "_pause": False,
           "_done": threading.Event(), "_after": None}
    job.update({k: v for k, v in keep.items() if k in job and v is not None and k not in ("id", "url", "quality")})
    return job


def _start(job):
    JOBS[job["id"]] = job
    _save_queue()
    threading.Thread(target=_run, args=(job,), daemon=True).start()


def add(links, quality=None, part=None):
    """part: (start, end) in seconds to save just that part of the (one) video, else the whole video."""
    made = []
    for url in links:
        same = [j for j in JOBS.values() if j["url"] == url and j.get("part") == part
                and j["status"] in ("waiting", "working", "paused")]
        if same:  # already saving it, or paused: pasting it again carries on
            if same[0]["status"] == "paused":
                resume(same[0]["id"])
                made.append(same[0]["id"])
            continue
        job = _new_job(url, quality, part=part)
        if len(links) <= 3:   # read it the quick way (see look); a long list of links is read one by one as usual
            look(url, full=bool(part) and job.get("site") == "YouTube")
        _start(job)
        made.append(job["id"])
    return made


def pause(jid):
    """Stops the download but keeps what came in so far; Resume carries on from there. The card says Paused at once;
    the download itself stops at its next step (Resume waits for that before it touches the same files)."""
    j = JOBS.get(jid)
    if j and j["status"] in ("waiting", "working"):
        j["_pause"] = j["_cancel"] = True
        j.update(status="paused", detail=PAUSED_TEXT)
        _kill_work(j)
        _save_queue()


def resume(jid):
    j = JOBS.get(jid)
    if not j or j["status"] != "paused":
        return False
    fresh = _new_job(j["url"], j["quality"], jid=jid, **{k: j.get(k) for k in _QUEUE_KEYS})
    fresh["_after"] = j["_done"]   # the paused download may still be winding down
    _start(fresh)
    return True


def cancel(jid):
    j = JOBS.get(jid)
    if not j:
        return
    if j["status"] == "paused":  # Stop on a paused save: forget it and its half-downloaded pieces
        JOBS.pop(jid, None)
        j["_pause"] = False
        if j["_done"].is_set():
            _drop_partial(jid)
        # else: the download is still winding down; it throws its pieces away when it ends (see _stopped)
        _save_queue()
    elif j["status"] in ("waiting", "working"):
        j["_pause"], j["_cancel"] = False, True
        j.update(status="cancelled", detail="Stopped", progress=0)
        _kill_work(j)
        _save_queue()


def retry(jid):
    """Try again on the same save (and the same temp folder), so a failed download carries on where it stopped."""
    j = JOBS.get(jid)
    if not j or j["status"] in ("waiting", "working"):
        return []
    fresh = _new_job(j["url"], j["quality"], jid=jid, title=j.get("title"), thumbnail=j.get("thumbnail"),
                     part=j.get("part"))
    fresh["_after"] = j["_done"]
    _start(fresh)
    return [jid]


def clear_finished():
    for jid in [k for k, j in JOBS.items() if j["status"] in ("done", "error", "cancelled")]:
        JOBS.pop(jid, None)


def busy():
    """Saves still running (a paused one doesn't count: it doesn't hold anything up)."""
    return [j["title"] or j["url"] for j in JOBS.values() if j["status"] in ("waiting", "working")]


# ---------------------------------------------------------------- paused / unfinished saves survive a restart
_QUEUE_KEYS = ("title", "thumbnail", "site", "uploader", "duration", "added", "size", "got", "progress", "pending",
               "vids", "count", "index", "part", "whole", "cut")
_queue_lock = threading.Lock()
_restored = False


def _save_queue():
    with _queue_lock:
        items = [dict({k: j.get(k) for k in ("id", "url", "quality") + _QUEUE_KEYS}, paused=j["status"] == "paused")
                 for j in list(JOBS.values()) if j["status"] in ("waiting", "working", "paused")]
        try:
            with open(QUEUE_FILE + ".tmp", "w") as f:
                json.dump(items, f, ensure_ascii=False)
            os.replace(QUEUE_FILE + ".tmp", QUEUE_FILE)
        except OSError:
            pass


def _drop_partial(jid):
    shutil.rmtree(os.path.join(PARTIAL, jid), ignore_errors=True)


def restore_queue():
    """At start: paused saves come back paused, unfinished ones (the app was quit mid-download) carry on by themselves.
    Half-downloaded pieces that belong to no save any more are cleaned up."""
    global _restored
    if _restored:
        return
    _restored = True
    try:
        with open(QUEUE_FILE) as f:
            items = json.load(f)
    except Exception:
        items = []
    keep = set()
    for it in items:
        if not it.get("url") or not it.get("id"):
            continue
        job = _new_job(it["url"], it.get("quality"), jid=it["id"], **{k: it.get(k) for k in _QUEUE_KEYS})
        keep.add(job["id"])
        if it.get("paused"):
            job.update(status="paused", detail=PAUSED_TEXT)
            JOBS[job["id"]] = job
        else:
            _start(job)
    os.makedirs(PARTIAL, exist_ok=True)
    for name in os.listdir(PARTIAL):
        if name not in keep:
            p = os.path.join(PARTIAL, name)
            try:
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
            except OSError:
                pass
    _save_queue()


def _friendly_error(e, job, browser):
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
    low = msg.lower()
    login = any(w in low for w in ("401 unauthorized", "login", "log in", "logged-in", "logged in", "sign in", "cookies", "private", "rate-limit", "rate limit",
                                   "authentication", "confirm you", "not a bot", "age", "inappropriate",
                                   "followers", "unavailable for certain audiences"))
    if login and not browser:
        return (f"{job['site']} wants you to be logged in for this one. Open Settings → \"Use my login from\" and "
                f"pick the browser where you're logged in to {job['site']}, then press Try again.")
    if login and browser:
        return (f"{job['site']} still refused, even with your {browser.title()} login. Make sure you're logged in "
                f"to {job['site']} in {browser.title()} and can watch it there, then Try again. ({msg[:160]})")
    if "unsupported url" in low:
        return f"This link isn't a video or photo page {APP_NAME} knows. Copy the link of the post itself and try again."
    if "no video" in low or "there is no video" in low or "no results" in low:
        return "There's no video or photo in this post (only text), or it was deleted."
    if WINDOWS and browser and browser != "firefox" and ("cookie" in low or "decrypt" in low or "dpapi" in low):
        return (f"Windows doesn't let other apps read {browser.title()}'s login (Chrome, Edge, Brave, Opera and "
                "Vivaldi lock it). Log in to the site in Firefox and pick Firefox in Settings → \"Use my login from\".")
    if "failed to load cookies" in low and browser:
        return (f"Couldn't read your {browser.title()} login. Open Settings and press Test next to "
                "\"Use my login from\": it says what to do.")
    if "keyring" in low or "keychain" in low or "decrypt" in low or "operation not permitted" in low:
        return (f"Couldn't read your {browser.title() or 'browser'} login. If the Mac asked for your password for "
                f"\"Safe Storage\", choose Always Allow. For Safari, give {APP_NAME} Full Disk Access in System "
                "Settings → Privacy & Security. Or pick another browser in Settings.")
    if "requested format is not available" in low:
        return "That quality isn't available for this video. Try a lower quality or Best."
    return msg[:400] + "  (If a site stopped working, press Settings → Update downloader.)"


def nice_size(b):
    """Specific: 1.23 GB, 171 MB, 25.9 MB, 840 KB."""
    return (f"{b / 1e9:.2f} GB" if b >= 1e9 else f"{round(b / 1e6)} MB" if b >= 99.95e6 else
            f"{b / 1e6:.1f} MB" if b >= 1e6 else f"{round(b / 1e3)} KB" if b else "")


def _count_size(job, info, d):
    """How big the whole download is (video + sound, every video of a list) and how much has come in so far.
    Before a part starts, the site's own size for it is used, so the total is known from the first second.
    Exact sizes are shown as they are. A total that can only be guessed (a site that gives no size, or a stream of
    pieces) is shown as "about …" and only moves when it's more than 10% off, so it doesn't jump up and down."""
    parts = job.setdefault("_parts", {})
    i = job["index"]
    exact_tot = d.get("total_bytes")
    tot = exact_tot or d.get("total_bytes_estimate") or 0
    got = d.get("downloaded_bytes") or (tot if d.get("status") == "finished" else 0)
    parts[(i, info.get("format_id") or d.get("filename") or "")] = (
        got, max(tot, got), bool(exact_tot) or d.get("status") == "finished")
    # every part of this video (picture + sound), known before the download starts (see _UniqueName)
    fi, fmts = job.get("_fmts") or (i, [])
    if fi != i or not fmts:
        fmts = [(f.get("format_id"), f.get("filesize"), f.get("filesize_approx"))
                for f in (info.get("requested_formats") or [info])]
    waiting = [(fs, fa) for fid, fs, fa in fmts if (i, fid) not in parts]   # e.g. the sound, before it starts
    size = sum(t for _, t, _ in parts.values()) + sum(fs or fa or 0 for fs, fa in waiting)
    exact = all(e for _, _, e in parts.values()) and all(fs for fs, _ in waiting)
    old = job.get("size") or 0
    if exact or not old or job.get("size_exact") or abs(size - old) > old * 0.1:
        job["size"] = size
    job["size_exact"] = exact
    job["got"] = min(job["size"], sum(g for g, _, _ in parts.values()))


def _run(job):
    """One save, in its own thread: waits for an earlier run of the same save to end (after Pause), waits for a free
    slot (up to 3 at once) unless it's paused / stopped meanwhile, then does the work."""
    job["_tid"] = threading.get_ident()
    try:
        if job.get("_after"):
            job["_after"].wait()
        while not _SLOTS.acquire(timeout=0.3):
            if job["_cancel"]:
                _stopped(job)
                _save_queue()
                return
        try:
            if job["_cancel"]:  # paused / stopped just as the slot came free
                _stopped(job)
                _save_queue()
            else:
                _work(job)
        finally:
            _SLOTS.release()
    finally:
        _PROCS.pop(job["_tid"], None)
        job["_done"].set()


def _format_opts(quality):
    """Which version of a video is saved (see the notes in _work)."""
    label, height = QUALITIES[quality]
    if not height:
        return {"format": "ba/b"}
    return {"format": "bv*+ba/b", "merge_output_format": "mp4",
            "format_sort": (["res", "fps"] if quality == "best" else [f"res:{height}", "fps"]) + ["proto", FAST_SORT, "br"]}


def _work(job):
    s = load_settings()
    job.update(status="working", detail="Looking at the link…" + (
        " (YouTube takes about 20 seconds)" if job["site"] == "YouTube" else ""))
    label, height = QUALITIES[job["quality"]]
    folder = os.path.expanduser(s["folder"] or DEFAULTS["folder"])
    done_paths = []
    log = _Log(job)
    mine = set()   # file names this download reserved
    part = job.get("part")

    def hook(d):
        if job["_cancel"]:
            raise Cancelled()
        info = d.get("info_dict") or {}
        if info and not job["title"]:
            job.update(title=info.get("title") or info.get("description", "")[:80] or job["title"],
                       thumbnail=info.get("thumbnail") or job["thumbnail"],
                       uploader=info.get("uploader") or info.get("channel") or info.get("uploader_id") or "",
                       duration=info.get("duration") or 0,
                       site=site_of(job["url"], info.get("extractor_key", "")))
        n, i = info.get("n_entries") or info.get("playlist_count"), info.get("playlist_index")
        if n and i:
            job.update(count=n, index=i)
        if part and not job.get("whole"):   # ffmpeg cuts the part in one go; _watch_part shows how far it got
            if d.get("status") == "finished":
                job["detail"] = "Finishing…"
            return
        if d.get("status") in ("downloading", "finished"):
            _count_size(job, info, d)
        if d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate")
            frac = d.get("downloaded_bytes", 0) / tot if tot else 0
            each = 100 / max(1, job["count"])
            job["progress"] = min(97, round((job["index"] - 1) * each + frac * each * 0.95))
            sp, eta = d.get("speed"), d.get("eta")
            extra = (f" · {sp / 1e6:.1f} MB/s" if sp else "") + (f" · {int(eta)} s left" if eta else "")
            many = f" ({job['index']} of {job['count']})" if job["count"] > 1 else ""
            of = (f" · {nice_size(job['got'])} of {'' if job.get('size_exact') else 'about '}{nice_size(job['size'])}"
                  if job.get("size") else "")
            job["detail"] = f"Downloading{many}{of}{extra}"
        elif d.get("status") == "finished":
            job["detail"] = "Putting video and sound together…" if height else "Making the MP3…"

    def stop_check(d):  # before and after each step that follows the download (merging, MP3, moving)
        if job["_cancel"]:
            raise Cancelled()

    def post(path):  # called with each final file
        done_paths.append(path)

    try:
        os.makedirs(folder, exist_ok=True)
        opts = {
            "paths": {"home": folder, "temp": os.path.join(PARTIAL, job["id"])},  # this save's own pieces
            "outtmpl": (safe_name(job["site"], 40) + "/" if s["site_folders"] else "")
                       + "%(saver_date|)s%(playlist_index&{} - |)s%(title).90B%(saver_part|)s.%(ext)s",
            "windowsfilenames": True,
            "ffmpeg_location": FFMPEG, "js_runtimes": JS_RUNTIMES, "quiet": True, "no_warnings": True,
            "noplaylist": True, "playlistend": 300, "retries": 15, "fragment_retries": 15, "continuedl": True,
            "socket_timeout": 20,  # a connection that hangs is dropped and retried, not waited on
            # stall protection: below 50 KB/s the link is fetched again on a fresh connection (a stuck server
            # or a throttled one), and big files come in 10 MB pieces (YouTube slows unbroken downloads)
            "throttledratelimit": 50_000, "http_chunk_size": 10_485_760,
            # streamed videos (X, Facebook, Instagram, Vimeo…) come in small pieces: 6 at a time, not one by one
            "concurrent_fragment_downloads": 6,
            "progress_hooks": [hook], "post_hooks": [post], "ignoreerrors": "only_download",
            "postprocessor_hooks": [stop_check],
            "noprogress": True, "updatetime": False, "logger": log,  # file date = when you saved it, so it's on top in Finder
        }
        if job["site"] == "TikTok":   # TikTok answers its first page visit slowly (15-20 s seen): don't give up at 20
            opts["socket_timeout"] = 60
        if height:
            # "res" is the SHORT side, so 1080p means 1080x1920 for a vertical Reel/Short/TikTok too (a height
            # limit would pick 608x1080). Order: sharpest, then smoothest (60fps), then a plain file over a stream
            # of pieces ("proto": YouTube's https/DASH copy says its exact size, its HLS twin doesn't, so the size
            # would be unknown before saving and the "45 MB of 120 MB" total would jump around; it has to come
            # before the codec, or YouTube's streamed 1080p/720p with the sound already in it wins on "has AAC
            # sound"), then the Mac-friendly codec (H.264 avoids a lossy conversion), then the highest bitrate.
            opts.update(_format_opts(job["quality"]))
        else:
            opts.update(_format_opts(job["quality"]), postprocessors=[{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                                         "preferredquality": "192"}])
        if s["browser"]:
            prof = login_profile(s["browser"], job["site"])
            opts["cookiesfrombrowser"] = (s["browser"], prof) if prof else (s["browser"],)
        usual_format = opts["format"]
        if part and not job.get("whole"):
            # only that stretch is fetched: ffmpeg reads the site's file from the start time (the site sends just
            # those bytes) and stops at the end time, copying the picture as it is (see the "just a part" section)
            opts.update(download_ranges=yt_dlp.utils.download_range_func(None, [tuple(part)]),
                        force_keyframes_at_cuts=False)
            if job["site"] == "YouTube":
                # only the part's bytes are fetched, 6 pieces at a time: from a plain MP4 when it's as sharp and
                # smooth (its exact size is known up front, see _dash_part), else from the streamed version
                opts["format"] = _yt_part_format(height)
            os.makedirs(os.path.join(PARTIAL, job["id"]), exist_ok=True)
            threading.Thread(target=_watch_part, args=(job,), daemon=True).start()
        pending = job.get("pending") or []
        photos, video_error, vids, early = [], None, [], None
        if pending and all(os.path.exists(p) for p in pending):
            # paused while converting: the download itself was finished, so only the conversion is redone
            done_paths, vids = list(pending), job.get("vids") or []
        elif _yt_post(job["url"]):   # a YouTube post holds photos (yt-dlp doesn't read posts)
            photos = save_photos(job, s, folder)
        else:
            if height and not part and MIXED.search(job["url"]):   # its photos are looked for while the video comes
                early = _photos_meanwhile(job, s)

            def download(o):
                with yt_dlp.YoutubeDL(o) as ydl:
                    log.ydl = ydl
                    job["date_in_name"] = bool(s.get("date_in_name"))
                    ydl.add_post_processor(_UniqueName(ydl, job, mine), when="video")
                    raw = None if job.get("_read_again") else _looked(
                        job["url"], s["browser"], job, full=bool(part and not job.get("whole") and job["site"] == "YouTube"))
                    if raw is not None:   # the link was already read when it was pasted (see look)
                        _with_look_cookies(ydl, job["url"])
                        try:
                            return ydl.process_ie_result(raw, download=True)
                        except Cancelled:
                            raise
                        except Exception:
                            if job["_cancel"]:
                                raise
                            job["_read_again"] = True   # e.g. the site's file address ran out: read the link again
                            done_paths.clear()
                            log.errors.clear()
                    return ydl.extract_info(job["url"], download=True)
            try:
                try:
                    info = download(opts)
                    if part and not job.get("whole") and not job.get("already") and not job["_cancel"]:
                        if not done_paths:
                            raise RuntimeError(log.errors[-1] if log.errors else "The part couldn't be cut from the site")
                        if not _part_ok(job, done_paths[0]):   # cut too short / long: throw it away, use the whole video
                            for p in done_paths:
                                if os.path.exists(p):
                                    os.remove(p)
                            raise RuntimeError("The part from the site came out the wrong length")
                except Cancelled:
                    raise
                except Exception:
                    if not part or job.get("whole") or job["_cancel"]:
                        raise
                    # the site wouldn't send just the part (or stalled): get the whole video, then cut the part here
                    for k in ("download_ranges", "force_keyframes_at_cuts"):
                        opts.pop(k, None)
                    opts["format"] = usual_format   # the whole video: a plain file, not the streamed pieces
                    done_paths.clear()
                    log.errors.clear()
                    job.update(whole=True, progress=3, size=0, got=0, detail="Getting the whole video to cut your part from it…")
                    job.pop("_parts", None)
                    _save_queue()
                    shutil.rmtree(os.path.join(PARTIAL, job["id"]), ignore_errors=True)   # ffmpeg's half piece
                    info = download(opts)
                if job["_cancel"]:
                    raise Cancelled()
                if info and not job["title"]:
                    job.update(title=info.get("title") or "", thumbnail=info.get("thumbnail") or "")
                if not done_paths:  # already saved before: yt-dlp skips it, so find the existing file
                    for e in (info.get("entries") or [info]) if info else []:
                        for r in (e or {}).get("requested_downloads") or []:
                            if r.get("filepath") and os.path.exists(r["filepath"]):
                                done_paths.append(r["filepath"])
                if not done_paths:
                    raise RuntimeError(log.errors[-1] if log.errors else
                                       "There's no video in this post, or it couldn't be downloaded.")
                vids = [_vid(e) for e in ((info.get("entries") or [info]) if info else []) if e]
            except Cancelled:
                raise
            except Exception as e:   # no video here: it may be a photo post (or the photo downloader knows the site)
                if job["_cancel"] or part or not photo_link(job["url"]):
                    raise
                video_error = e
            if video_error is not None:
                try:
                    photos = save_photos(job, s, folder, early=early)
                except Cancelled:
                    raise
                except Exception as e:
                    raise (e if "no video" in str(video_error).lower() or "unsupported url" in str(video_error).lower()
                           else video_error)
                if not photos:
                    raise video_error
            elif height and not part and MIXED.search(job["url"]):   # a post with videos AND photos: the photos too
                photos = save_photos(job, s, folder, quiet=True, early=early)
        if part and job.get("whole") and not job.get("already") and not job.get("cut"):
            job["pending"] = list(dict.fromkeys(done_paths))   # paused while cutting: Resume cuts these again
            _save_queue()
            done_paths = [_cut_local(job, p) for p in dict.fromkeys(done_paths)]
            job["cut"] = True
            if done_paths and not _part_ok(job, done_paths[0]):
                raise RuntimeError("The part came out the wrong length. Try again, or save the whole video.")
        job.update(pending=list(dict.fromkeys(done_paths)), vids=vids)
        final = []
        for k, p in enumerate(dict.fromkeys(done_paths)):
            if height and s["mac_friendly"]:
                def conv(frac, k=k):
                    if frac is None:
                        job["detail"] = "Waiting for another video to finish converting…"
                    elif isinstance(frac, str):   # another way (HEVC, the original picture kept)
                        job["detail"] = job["_conv_step"] = frac
                    else:
                        job["detail"] = (job.get("_conv_step") or "Making it Mac-friendly (H.264)…") + f" {round(frac * 100)}%"
                        job["progress"] = 97 + min(2, int(frac * 3))
                job.pop("_conv_step", None)
                p = make_mac_friendly(p, conv, lambda: job["_cancel"])
            stem, ext = os.path.splitext(p)
            if stem.endswith("...") and not os.path.exists(stem[:-3].rstrip() + "…" + ext):
                os.replace(p, stem[:-3].rstrip() + "…" + ext)
                p = stem[:-3].rstrip() + "…" + ext
            final.append(p)
        up = job.get("_upgrade")
        if up and len(final) == 1 and os.path.exists(final[0]):
            target = up["stem"] + os.path.splitext(final[0])[1]
            to_trash(up["old"])
            os.replace(final[0], target)
            final = [target]
            job["title"] = up["title"]
            job["upgraded"] = f"Replaced your earlier {up['from']}p copy with {up['to']}p (the old one is in the Trash)"
        videos = list(final)
        final += [p for p in photos if p not in final]
        remember_files(final, vids[0] if len(vids) == 1 else "", job["url"])
        job["size"] = sum(os.path.getsize(p) for p in final if os.path.exists(p))  # the real size on disk
        job["size_exact"] = True
        job.update(status="done", progress=100, paths=final, photos=len(photos),
                   detail=job.get("upgraded") or ("Already in your folder (saved before)" if job.get("already") else ""))
        got, dur = (media_info(videos[0])[1], media_info(videos[0])[3]) if videos else (0, 0)
        job["height"] = got
        add_history({"id": job["id"], "url": job["url"], "site": job["site"], "title": job["title"] or
                     os.path.splitext(os.path.basename(final[0]))[0], "uploader": job["uploader"],
                     "thumbnail": job["thumbnail"], "quality": label if videos else "Photos", "height": got,
                     "duration": (job["duration"] or dur) if videos else 0, "paths": final, "saved": time.time(),
                     "posted": job.get("posted", ""), "photos": len(photos), "part": part})
        if s["notify"]:
            notify(f"Saved to {os.path.basename(folder)}", job["title"] or os.path.basename(final[0]))
        if s["reveal_when_done"]:
            reveal(final[0])
    except Cancelled:
        _stopped(job)
    except Exception as e:
        if job["_cancel"]:   # stopping made the merge / a request fail: that's the Pause / Stop, not an error
            _stopped(job)
        else:
            job.update(status="error", error=_friendly_error(e, job, s["browser"]), detail="")
    finally:
        with _names_lock:
            _reserved.difference_update(mine)
        if job["status"] == "done":
            job["pending"] = []
            _drop_partial(job["id"])
        _save_queue()


def _stopped(job):
    """After Pause (keep the pieces, show Resume) or Stop (throw the pieces away)."""
    if job.get("_pause"):
        job.update(status="paused", detail=PAUSED_TEXT)
    else:
        job.update(status="cancelled", detail="Stopped", progress=0)
        _drop_partial(job["id"])


# ---------------------------------------------------------------- looking at a link before it's saved
# Reading a link takes most of the wait (YouTube: its page and 2-4 more requests, one after another, 1-7 s each on a
# slow connection). So it starts the moment a link is pasted, dropped or offered from the clipboard (look), the sizes
# of every quality show under the box as soon as it's done (sizes), and Save / ✂ Just a part use what was read
# (_looked, waiting for it if it's still running) instead of reading the link a second time.
LOOKS = {}            # link -> {"t", "done", "info" (yt-dlp's raw result), "error", "browser", "sizes"}
_looks_lock = threading.Lock()
LOOK_FRESH = 20 * 60  # the site's file addresses stay valid much longer; a save that fails with one reads it again


def look(url, full=False):
    """Starts reading a link in the background (once; again after an error or 20 minutes). For YouTube the quick
    read leaves out the streamed (HLS) versions and tries without the browser login first (each saves 2-4 s);
    full=True reads everything, for "Just a part" (its 4K parts come from the streamed version)."""
    s = load_settings()
    key = url + ("\x00full" if full else "")
    with _looks_lock:
        for k in [k for k, v in LOOKS.items() if time.time() - v["t"] > LOOK_FRESH]:
            LOOKS.pop(k, None)
        old = LOOKS.get(key)
        if old and old["browser"] == s["browser"] and not (old["done"].is_set() and not old["info"]):
            return old
        entry = {"t": time.time(), "done": threading.Event(), "info": None, "error": "", "browser": s["browser"],
                 "sizes_lock": threading.Lock()}
        LOOKS[key] = entry
        while len(LOOKS) > 20:
            LOOKS.pop(next(iter(LOOKS)))
    threading.Thread(target=_look_run, args=(url, s, entry, full), daemon=True).start()
    if not full and site_of(url) == "YouTube":   # the sizes in about a second, while the full read goes on
        threading.Thread(target=_quick_run, args=(url, entry), daemon=True).start()
    return entry


_READERS = {}   # (login, YouTube quick read, time limit) -> [(made, YoutubeDL)] ready to read the next link
_readers_lock = threading.Lock()


def _reader(key, opts):
    """A yt-dlp kept open between links: its connections to the site stay open (each new one costs a handshake, ~1 s
    on a slow line) and it remembers what it fetched before, so reading a link is about a third faster. One link at a
    time each; renewed after 30 minutes (fresh login cookies)."""
    with _readers_lock:
        free = _READERS.setdefault(key, [])
        while free:
            made, ydl = free.pop()
            if time.time() - made < 1800:
                return made, ydl
            try:
                ydl.close()
            except Exception:
                pass
    ydl = yt_dlp.YoutubeDL(opts)
    _note_sts(ydl)
    return time.time(), ydl


def _reader_back(key, made, ydl, ok):
    with _readers_lock:
        free = _READERS.setdefault(key, [])
        if ok and len(free) < 2:
            free.append((made, ydl))
            return
    try:
        ydl.close()
    except Exception:
        pass


_warmed = [0.0]


def warm():
    """Opens the connection to YouTube ahead of time (when the window comes forward), so the first link pasted
    doesn't wait for the handshakes. At most every 2 minutes; nothing is read."""
    if time.time() - _warmed[0] < 120:
        return
    _warmed[0] = time.time()

    def go():
        key = (None, True, 20)
        made, ydl = _reader(key, {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": JS_RUNTIMES,
                                  "ffmpeg_location": FFMPEG, "socket_timeout": 20, "retries": 3, "logger": _Log(),
                                  "extractor_args": {"youtube": {"skip": ["hls"]}}})
        ok = True
        try:
            ydl.urlopen("https://www.youtube.com/generate_204").read()
        except Exception:
            ok = False
        _reader_back(key, made, ydl, ok)
    threading.Thread(target=go, daemon=True).start()


def _look_run(url, s, entry, full=False):
    try:
        if _yt_post(url):
            raise RuntimeError("a YouTube post (photos)")
        site = site_of(url)
        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": JS_RUNTIMES,
                "ffmpeg_location": FFMPEG, "socket_timeout": 20, "retries": 3, "logger": _Log()}
        if site == "TikTok":   # TikTok answers its first page visit slowly (15-20 s seen): don't give up at 20
            opts["socket_timeout"] = 60
        login = None
        if s["browser"]:
            prof = login_profile(s["browser"], site)
            login = (s["browser"], prof) if prof else (s["browser"],)
        tries = [login]
        if site == "YouTube" and not full:
            # the plain files are enough to save a whole video (and they have the exact sizes); without a login
            # YouTube is asked fewer questions. A video that needs the login (age-limited, private, members only,
            # "confirm you're not a bot") is read again with it
            opts["extractor_args"] = {"youtube": {"skip": ["hls"]}}
            tries = [None, login] if login else [None]
        for n, cookies in enumerate(tries):
            o = dict(opts, **({"cookiesfrombrowser": cookies} if cookies else {}))
            key = (cookies, bool(opts.get("extractor_args")), opts["socket_timeout"])
            made, ydl = _reader(key, o)
            try:
                info = ydl.extract_info(url, download=False, process=False)
                # the site's cookies from this read: some sites' file links only open with them (TikTok: 403)
                entry["cookies"] = [copy.copy(c) for c in ydl.cookiejar]
                _reader_back(key, made, ydl, True)
                break
            except Exception:
                _reader_back(key, made, ydl, False)
                if n == len(tries) - 1:
                    raise
        usable = [f for f in (info or {}).get("formats") or [] if f.get("url") or f.get("fragments")]
        if info and info.get("_type", "video") == "video" and "entries" not in info and usable:
            entry["info"] = info
        else:
            entry["error"] = "not a single video"   # a list, a post with photos, a link to another page: read as usual
    except Exception as e:
        entry["error"] = str(e) or "error"
    finally:
        entry["done"].set()


def _with_look_cookies(ydl, url, full=False):
    """Before a save uses what look() read: the cookies of that read. TikTok's file links only open with the
    cookies of the visit that found them (without them every TikTok save failed with "403 Forbidden")."""
    entry = LOOKS.get(url + ("\x00full" if full else ""))
    if not entry or site_of(url) == "YouTube":
        return
    for c in entry.get("cookies") or []:
        try:
            ydl.cookiejar.set_cookie(copy.copy(c))
        except Exception:
            pass


def _looked(url, browser, job=None, wait=120, full=False):
    """A copy of what look() read for this link (waiting for it if it's still reading), or None (then the link is
    read as usual)."""
    import copy
    entry = LOOKS.get(url + ("\x00full" if full else ""))
    if not entry or entry["browser"] != browser or time.time() - entry["t"] > LOOK_FRESH:
        return None
    end = time.time() + wait
    while not entry["done"].wait(0.3):
        if (job and job["_cancel"]) or time.time() > end:
            if job and job["_cancel"]:
                raise Cancelled()
            return None
    try:
        return copy.deepcopy(entry["info"]) if entry["info"] else None
    except Exception:
        return None


def sizes(url):
    """How big the link's video is in every quality: {"state": "looking" / "quick" / "done" / "error" / "none",
    "sizes": {"best": [bytes, exact], …}}."""
    entry = LOOKS.get(url)
    if not entry:
        return {"state": "none"}
    if not entry["done"].is_set():
        # YouTube: the quick read's sizes, while the full read goes on (state "quick": ask again for the final ones)
        return {"state": "quick", "sizes": entry["quick_sizes"]} if entry.get("quick_sizes") else {"state": "looking"}
    if not entry["info"]:
        if entry.get("quick_sizes"):   # the full read failed, the quick one didn't (Save then reads the link again)
            return {"state": "done", "sizes": entry["quick_sizes"]}
        return {"state": "error"}
    with entry["sizes_lock"]:   # worked out once (other sites' exact sizes take up to 6 s), however often it's asked
        if "sizes" not in entry:
            entry["sizes"] = _sizes_from(entry["info"], url)
    return {"state": "done", "sizes": entry["sizes"], "duration": entry["info"].get("duration") or 0}


# ---- YouTube sizes in about a second
# The full read above takes 3-6 s (YouTube's page, its 2.6 MB player script, the script's puzzle). For the sizes,
# YouTube's player API alone is enough: two of YouTube's apps are asked at the same time (visionos, and the TV app for
# the versions visionos lacks: 5.1 sound, the 360p file with sound), with no page and no script. Their sizes show
# at once; the full read still runs (Save uses it) and replaces the sizes if it finds others.
_VISITOR = os.path.join(DATA, "yt_visitor.txt")   # YouTube's visitor id (without it: "confirm you're not a bot")
_STS = os.path.join(DATA, "yt_sts.txt")           # the player script's "signature timestamp", noted by the full read
_SIZE_ONLY = "vs_size_only=1"                     # marks the TV app's locked links: their sizes only, never downloaded


def _yt_visitor(ydl, fresh=False):
    """YouTube's visitor id, kept 3 days."""
    import urllib.parse
    from yt_dlp.networking import Request
    try:
        if not fresh and time.time() - os.path.getmtime(_VISITOR) < 3 * 86400:
            with open(_VISITOR) as f:
                v = f.read().strip()
            if v:
                return v
    except OSError:
        pass
    ua = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")
    raw = ydl.urlopen(Request("https://www.youtube.com/sw.js_data", headers={"User-Agent": ua})).read().decode(
        "utf-8", "replace")
    m = re.search(r'"(Cg[A-Za-z0-9_%-]{20,})"', raw)
    if not m:
        raise RuntimeError("no visitor id")
    v = urllib.parse.unquote(m.group(1))
    with open(_VISITOR + ".tmp", "w") as f:
        f.write(v)
    os.replace(_VISITOR + ".tmp", _VISITOR)
    return v


def _note_sts(ydl):
    """The full read loads the player script anyway: note its timestamp for the quick read's TV request."""
    try:
        ie = ydl.get_info_extractor("Youtube")
        if getattr(ie, "_vs_sts_noted", False):
            return
        orig = ie._extract_signature_timestamp

        def noted(*a, **k):
            sts = orig(*a, **k)
            if sts:
                try:
                    with open(_STS + ".tmp", "w") as f:
                        f.write(str(sts))
                    os.replace(_STS + ".tmp", _STS)
                except OSError:
                    pass
            return sts
        ie._extract_signature_timestamp, ie._vs_sts_noted = noted, True
    except Exception:
        pass


def _size_only_tv(ie):
    """The TV app's answer: it needs the player script's timestamp (the last full read noted it), and its links are
    locked (only the script would open them) but their sizes are plain: taken as they are, marked size-only."""
    import urllib.parse
    try:
        with open(_STS) as f:
            sts = int(f.read().strip())
    except (OSError, ValueError):
        sts = 20787   # a recent one (Dec 2026), until a full read notes the current one
    tv = {"on": False}
    orig_pr, orig_ctx, orig_resp = ie._extract_player_response, ie._generate_player_context, ie._extract_response

    def player_response(client, *a, **k):
        tv["on"] = str(client).startswith("tv")
        try:
            return orig_pr(client, *a, **k)
        finally:
            tv["on"] = False

    def context(*a, **k):
        if tv["on"] and sts and not (a and a[0]) and not k.get("sts"):
            k["sts"] = sts
        return orig_ctx(*a, **k)

    def unlocked(*a, **k):
        r = orig_resp(*a, **k)
        if k.get("ep") == "player" and str(k.get("default_client") or "").startswith("tv") and isinstance(r, dict):
            for key in ("formats", "adaptiveFormats"):
                for f in (r.get("streamingData") or {}).get(key) or []:
                    sc = f.pop("signatureCipher", None)
                    u = (urllib.parse.parse_qs(sc).get("url") or [""])[0] if sc else f.get("url")
                    if u:
                        parts = urllib.parse.urlsplit(u)
                        q = [(a_, b) for a_, b in urllib.parse.parse_qsl(parts.query) if a_ != "n"]
                        f["url"] = parts._replace(query=urllib.parse.urlencode(q)).geturl() + "&" + _SIZE_ONLY
        return r
    ie._extract_player_response, ie._generate_player_context, ie._extract_response = player_response, context, unlocked


def _yt_quick(url):
    """A YouTube link's details from the player API alone (about a second), or None (another site, a live stream,
    a video that needs the login, or any problem: then the full read gives the sizes)."""
    from concurrent.futures import ThreadPoolExecutor
    from yt_dlp.extractor.youtube import YoutubeIE
    if not YoutubeIE.suitable(url):
        return None
    base = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 15, "retries": 1,
            "logger": _Log(), "js_runtimes": JS_RUNTIMES}
    for fresh in (False, True):
        try:
            with yt_dlp.YoutubeDL(dict(base)) as ydl:
                vd = _yt_visitor(ydl, fresh)

            def ask(client):
                # each app its own settings (YoutubeDL keeps the dict it's given: a shared one mixes the two up)
                with yt_dlp.YoutubeDL(dict(base, extractor_args={"youtube": {
                        "player_client": [client], "player_skip": ["webpage", "configs", "js", "initial_data"],
                        "skip": ["hls"], "visitor_data": [vd]}})) as ydl:
                    ie = ydl.get_info_extractor("Youtube")
                    if client.startswith("tv"):
                        _size_only_tv(ie)
                    return ydl.extract_info(url, download=False, process=False)
            with ThreadPoolExecutor(2) as pool:
                tv_job = pool.submit(ask, "tv_samsung")
                info = ask("visionos")
                try:
                    tv = tv_job.result()
                except Exception:
                    tv = None
            if tv:   # visionos first, then the versions only the TV app has (as yt-dlp merges its apps)
                have = {f.get("format_id") for f in info.get("formats") or []}
                info["formats"] = (info.get("formats") or []) + [f for f in tv.get("formats") or []
                                                                 if f.get("format_id") not in have]
            if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
                return None
            if not any(f.get("filesize") and (f.get("vcodec") or "none") != "none" for f in info.get("formats") or []):
                return None
            return info
        except Exception:
            continue
    return None


def _quick_run(url, entry):
    """The quick read's sizes, unless the full read was faster."""
    try:
        info = _yt_quick(url)
        if info and not entry["done"].is_set():
            sz = _sizes_from(info)
            if sz and not entry["done"].is_set():
                entry["quick_sizes"] = sz
    except Exception:
        pass


def _sizes_from(raw, url=""):
    """The size of every quality, from one read of a link: the same choice rules as a save. One YoutubeDL for them
    all (only its rules change between qualities). Sites that don't say their files' sizes get them asked
    (_exact_sizes)."""
    import copy
    out, picks = {}, {}
    ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "logger": _Log(), "js_runtimes": JS_RUNTIMES})
    try:
        for q, (_, height) in QUALITIES.items():
            try:
                fo = _format_opts(q)
                for k in ("format", "format_sort", "merge_output_format"):
                    ydl.params.pop(k, None)
                ydl.params.update(fo)
                ydl.format_selector = ydl.build_format_selector(fo["format"])
                info = ydl.process_ie_result(copy.deepcopy(raw), download=False)
                picks[q] = (info, info.get("requested_formats") or [info])
            except Exception:
                pass
        if url and site_of(url) != "YouTube":
            # the MP3's size comes from the length, not from a file: only the video qualities' files are asked
            _exact_sizes(ydl, url, [f for q, (_, fs) in picks.items() if QUALITIES[q][1] for f in fs],
                         [f for _, fs in picks.values() for f in fs])
        for q, (info, fmts) in picks.items():
            if not QUALITIES[q][1]:   # the MP3 is made at 192 kbit/s
                dur = info.get("duration") or next((f["filesize"] / (f["tbr"] * 125) for f in fmts
                                                    if f.get("filesize") and f.get("tbr")), 0)
                out[q] = [int(dur * 24000), False]
            else:
                out[q] = [int(sum(f.get("filesize") or f.get("filesize_approx") or 0 for f in fmts)),
                          all(f.get("filesize") for f in fmts)]
    finally:
        ydl.close()
    return out


def _exact_sizes(ydl, url, parts, also=()):
    """Sites that don't say how big their files are (Instagram, X's MP4s): each chosen file's server is asked (the
    first byte only), all at the same time, for at most 6 s. Streamed (HLS / DASH) versions keep their estimate."""
    todo = {}
    for f in parts:
        if not f.get("filesize") and f.get("url") and (f.get("protocol") or "https") in ("http", "https"):
            todo.setdefault(f["url"], []).append(f)
    if not todo:
        return
    _with_look_cookies(ydl, url)
    got = {}

    def ask(u, headers):
        try:
            got[u] = _file_size(ydl, u, headers)
        except Exception:
            pass

    threads = [threading.Thread(target=ask, args=(u, dict(fs[0].get("http_headers") or {})), daemon=True)
               for u, fs in todo.items()]
    for t in threads:
        t.start()
    end = time.time() + 6
    for t in threads:
        t.join(max(0.0, end - time.time()))
    for f in list(parts) + list(also):   # the same file chosen for another quality (the sound for the MP3)
        if not f.get("filesize") and got.get(f.get("url")):
            f["filesize"] = got[f["url"]]


# ---------------------------------------------------------------- just a part of a video
# You pick a start and an end (in the preview, or by typing the times) and only that stretch is saved: yt-dlp hands
# the part to ffmpeg, which asks the site for the bytes from the start time on and stops at the end time, so a 30 s
# piece of a 2-hour video takes seconds. The picture is COPIED, not encoded again (much faster, the original
# quality): a copy can only begin on a keyframe, so ffmpeg keeps the 1-2 s before your start too but writes an edit
# list into the MP4 that hides them, so players open the part exactly on the second you picked. Encoding again
# (_part_args(encode=True)) is only the fallback when a copy comes out wrong.
def _clock(t, sep=":"):
    t = int(t)
    h, m, s = t // 3600, t % 3600 // 60, t % 60
    return f"{h}{sep}{m:02d}{sep}{s:02d}" if h else f"{m}{sep}{s:02d}"


def part_label(start, end):
    """ " (1.23-2.05)" for the file name (a ':' isn't allowed in names)."""
    return f" ({_clock(start, '.')}-{_clock(end + 0.999, '.')})"


def _part_args(job, info, encode=False):
    """ffmpeg's settings for the part. Normally the picture and sound are copied as they are (yt-dlp adds "-c copy"),
    so this only adds +faststart and the progress file for _watch_part. encode=True (the fallback): the picture made
    again at a quality you can't tell from the original (the Mac's hardware encoder for 1440p / 4K, which is many
    times faster), H.264 + AAC so it plays everywhere, starting on the exact frame."""
    prog = ["-progress", os.path.join(PARTIAL, job["id"], "progress.txt")]
    if (info.get("vcodec") or "none") == "none" and not info.get("requested_formats"):
        # only sound (MP3): a sound-only file (YouTube's .webm) can't hide the seconds before the start like an MP4
        # can, so the sound is decoded and cut on the exact sample into a lossless FLAC (made into the MP3 next)
        return ["-c:a", "flac", "-bsf:a", "null", "-f", "matroska"] + prog
    if encode:
        h = min(info.get("width") or 0, info.get("height") or 0) or info.get("height") or 0
        video = (["-c:v", "h264_videotoolbox", "-b:v", "45M" if h >= 2000 else "24M", "-pix_fmt", "yuv420p"]
                 if MAC and h >= 1400 else ["-c:v", "libx264", "-crf", "17", "-preset", "fast", "-pix_fmt", "yuv420p"])
        out = video + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    else:
        out = ["-movflags", "+faststart"]
    if (info.get("ext") or "mp4") not in ("mp4", "m4v", "mov"):
        out += ["-f", "mp4"]
    return out + prog


def _watch_part(job):
    """While ffmpeg cuts the part: how far it is (from its progress file) and how big the part is so far."""
    folder = os.path.join(PARTIAL, job["id"])
    prog = os.path.join(folder, "progress.txt")
    start, end = job["part"]
    began, moved, last = None, time.time(), None
    while not job["_done"].is_set() and job["status"] == "working" and not job["_cancel"] and not job.get("whole"):
        time.sleep(0.5)
        try:
            with open(prog, errors="ignore") as f:
                text = f.read()[-2000:]
        except OSError:
            continue   # ffmpeg hasn't started yet
        began = began or time.time()
        length = max(0.1, min(end, job.get("duration") or end) - start)
        us = re.findall(r"out_time_us=(\d+)", text)
        frac = min(1.0, int(us[-1]) / 1e6 / length) if us else 0
        size = 0
        for name in os.listdir(folder):
            if name != "progress.txt":
                try:
                    size += os.path.getsize(os.path.join(folder, name))
                except OSError:
                    pass
        if job["status"] != "working" or job["_cancel"]:
            break
        if (frac, size) != last:
            last, moved = (frac, size), time.time()
        elif time.time() - max(moved, began) > 60 and frac == 0 and (job.get("duration") or 0) <= 900:
            # nothing came in for a minute: this site doesn't hand out just a part. Stop ffmpeg; _work then gets the
            # whole video and cuts the part out on this computer (only for videos up to 15 minutes: a long one just
            # waits, so a slow start never turns into downloading 2 hours)
            job["detail"] = "The site won't send just the part: getting the whole video instead…"
            _kill_work(job)
            break
        job["got"] = size
        job["progress"] = min(97, 3 + round(frac * 92))
        job["detail"] = (f"Saving your part ({_clock(start)}–{_clock(end + 0.999)}) · {round(frac * 100)}%"
                         + (f" · {nice_size(size)} so far" if size >= 100_000 else ""))
        if "progress=end" in text:
            job["detail"] = "Finishing…"
            break


def _part_ok(job, path):
    """The saved part is as long as the part you picked (give or take 1.5 s)."""
    start, end = job["part"]
    want = min(end, job.get("duration") or end) - start
    got = media_info(path)[3]
    return not got or abs(got - want) <= 1.5


def _cut_local(job, path):
    """Cuts the part out of a whole video saved under the part's name (when the site wouldn't send just the part):
    copied like the site route (seconds), or encoded again if the copy comes out the wrong length."""
    start, end = job["part"]
    vcodec, short, _, dur = media_info(path)
    job.update(detail="Cutting your part out…", progress=97)
    stem, ext = os.path.splitext(path)
    video = bool(vcodec)
    out = stem + (".mp4" if video else ext)
    tmp = stem + ".converting" + (".mp4" if video else ext)
    length = min(end, dur or end) - start

    def cut(codec):
        proc = subprocess.Popen([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-i", path,
                                 "-t", f"{length:.3f}"] + codec + [tmp], **_NOWIN)
        _PROCS.setdefault(threading.get_ident(), set()).add(proc)
        rc = proc.wait()
        if job["_cancel"]:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise Cancelled()
        return rc == 0 and os.path.exists(tmp)

    ok = cut(["-c", "copy", "-movflags", "+faststart"] if video else ["-c:a", "copy"])
    if video and not (ok and _part_ok(job, tmp)):
        ok = cut(_part_args(job, {"vcodec": vcodec, "width": short, "height": short, "ext": "mp4"}, encode=True)[:-2])
    if not ok:
        raise RuntimeError("Couldn't cut the part out of the video")
    os.replace(tmp, out)
    if out != path and os.path.exists(path):
        os.remove(path)
    return out


# ---- YouTube parts: the part's pieces fetched 6 at a time
# For a part, yt-dlp hands the site's stream to ffmpeg, which fetches its small pieces one after another and says
# nothing until it's done (the card sat at 0% for a long time). For YouTube the picture is taken from its streamed
# (HLS) version, so here only the pieces that cover the part are fetched, 6 at a time, with live MB, speed and time
# left; the sound (a plain file: small anyway) comes at the same time. Then ffmpeg joins them on this computer and
# cuts the exact part out (both copies, no re-encoding). Any problem: ffmpeg's own way, as before.
from yt_dlp.downloader.external import FFmpegFD as _FFmpegFD   # noqa: E402
_ffmpeg_call = _FFmpegFD._call_downloader


def _my_job():
    """The save this thread is working on (yt-dlp runs the download in the save's own thread)."""
    me = threading.get_ident()
    return next((j for j in list(JOBS.values()) if j.get("_tid") == me and j["status"] == "working"), None)


def _hls_pieces(ydl, fmt):
    """[(start s, length s, url)] of a stream's playlist, and its first "init" piece's url (or None)."""
    import urllib.parse
    from yt_dlp.networking import Request
    text = ydl.urlopen(Request(fmt["url"], headers=fmt.get("http_headers") or {})).read().decode("utf-8", "replace")
    if "#EXT-X-BYTERANGE" in text or ("#EXT-X-KEY" in text and "METHOD=NONE" not in text):
        raise RuntimeError("byte ranges / locked pieces: not handled here")
    pieces, t, dur, init = [], 0.0, None, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            init = urllib.parse.urljoin(fmt["url"], m.group(1)) if m else None
        elif line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            pieces.append((t, dur, urllib.parse.urljoin(fmt["url"], line)))
            t += dur
            dur = None
    if not pieces:
        raise RuntimeError("no pieces in the playlist")
    return pieces, init


def _ff(job, args, what):
    """Runs ffmpeg (Pause / Stop close it at once); an error says what failed."""
    proc = subprocess.Popen([FFMPEG, "-hide_banner", "-loglevel", "error", "-y"] + args,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, **_NOWIN)
    _PROCS.setdefault(threading.get_ident(), set()).add(proc)
    return proc, what


def _ff_wait(job, run):
    proc, what = run
    err = proc.communicate()[1] or ""
    if job["_cancel"]:
        raise Cancelled()
    if proc.returncode != 0:
        raise RuntimeError(f"{what} failed: {err.strip()[-200:]}")


def _fast_part(fd, tmpfilename, info, job):
    from concurrent.futures import ThreadPoolExecutor
    from yt_dlp.networking import Request
    s, e = float(info["section_start"]), float(info["section_end"])
    fmts = info.get("requested_formats") or [info]
    v, a = fmts[0], (fmts[1] if len(fmts) > 1 else None)
    if "m3u8" not in (v.get("protocol") or "") or (a and "m3u8" in (a.get("protocol") or "")):
        return None   # not a streamed picture with a plain sound: ffmpeg's own way
    ydl = fd.ydl
    folder = os.path.join(PARTIAL, job["id"], "pieces")   # kept on Pause: Resume skips the pieces already here
    os.makedirs(folder, exist_ok=True)
    pieces, init = _hls_pieces(ydl, v)
    want = [p for p in pieces if p[0] < e and p[0] + p[1] > s]
    if not want:
        raise RuntimeError("the part is outside the video")
    t0, t1 = want[0][0], want[-1][0] + want[-1][1]
    span = sum(p[1] for p in want)
    sound, sound_run = os.path.join(folder, "sound.m4a"), None
    if a:   # the sound for the same stretch, fetched at the same time as the pieces
        hdr = "".join(f"{k}: {val}\r\n" for k, val in (a.get("http_headers") or {}).items())
        sound_run = _ff(job, ["-rw_timeout", "30000000", "-ss", f"{t0:.3f}", "-to", f"{t1:.3f}"]
                        + (["-headers", hdr] if hdr else []) + ["-i", a["url"], "-vn", "-c", "copy", sound],
                        "the part's sound")
    ext = ".m4s" if init else ".ts"
    headers = v.get("http_headers") or {}
    lock = threading.Lock()
    prog = {"bytes": 0, "sizes": [], "last": 0.0, "new": 0}
    began = time.time()
    label = f"Saving your part ({_clock(s)}–{_clock(e + 0.999)})"

    def show(force=False):
        with lock:
            now = time.time()
            if not force and now - prog["last"] < 0.5:
                return
            prog["last"] = now
            got = prog["bytes"]
            # these pieces carry no size: bytes per second of the pieces done so far × the length of the whole part
            guess = max(got, sum(b for b, _ in prog["sizes"]) / max(0.1, sum(d for _, d in prog["sizes"])) * span
                        ) if prog["sizes"] else 0
            speed = prog["new"] / max(0.5, now - began)   # only what came in now (not pieces kept from before a Pause)
            took = now - began
        rate = f" · {speed / 1e6:.1f} MB/s" if took >= 1.5 and speed > 1000 else ""
        if not guess:   # no piece finished yet: no number that would only be wrong
            job.update(size=0, got=got, size_exact=False, progress=3)
            job["detail"] = f"{label} · {nice_size(got) or '0 KB'} so far{rate}"
            return
        old = job.get("size") or 0
        if not old or abs(guess - old) > old * 0.1 or got > old:   # a guess only moves when it's >10% off
            job["size"] = int(guess)
        job["size_exact"] = False
        job["got"] = min(got, job["size"])
        job["progress"] = min(95, 3 + round(92 * got / job["size"]))
        left = f" · {int((job['size'] - got) / speed)} s left" if rate and got < job["size"] else ""
        job["detail"] = f"{label} · {nice_size(got) or '0 KB'} of about {nice_size(job['size'])}{rate}{left}"

    def fetch(item):
        k, url = item
        if job["_cancel"]:
            raise Cancelled()
        out = os.path.join(folder, f"p{k:05d}{ext}" if k >= 0 else "init.mp4")
        if os.path.exists(out) and os.path.getsize(out) > 0:   # came in before a Pause
            n = os.path.getsize(out)
            with lock:
                prog["bytes"] += n
        else:
            for attempt in range(4):
                n = 0
                try:
                    with ydl.urlopen(Request(url, headers=headers)) as r, open(out + ".tmp", "wb") as f:
                        while True:
                            if job["_cancel"]:
                                raise Cancelled()
                            chunk = r.read(65536)
                            if not chunk:
                                break
                            f.write(chunk)
                            n += len(chunk)
                            with lock:
                                prog["bytes"] += len(chunk)
                                prog["new"] += len(chunk)
                            show()
                    os.replace(out + ".tmp", out)
                    break
                except Cancelled:
                    raise
                except Exception:
                    with lock:
                        prog["bytes"] -= n
                        prog["new"] -= n
                    if attempt == 3:
                        raise
                    time.sleep(1 + attempt)
        if k >= 0:
            with lock:
                prog["sizes"].append((n, want[k][1]))
        show(force=True)

    show(force=True)
    items = ([(-1, init)] if init else []) + [(k, p[2]) for k, p in enumerate(want)]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(fetch, items))
    playlist = os.path.join(folder, "part.m3u8")
    with open(playlist, "w") as f:
        f.write("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-MEDIA-SEQUENCE:0\n")
        f.write(f"#EXT-X-TARGETDURATION:{int(max(p[1] for p in want)) + 1}\n")
        if init:
            f.write('#EXT-X-MAP:URI="init.mp4"\n')
        for k, p in enumerate(want):
            f.write(f"#EXTINF:{p[1]:.6f},\np{k:05d}{ext}\n")
        f.write("#EXT-X-ENDLIST\n")
    job.update(detail="Putting your part together…", progress=96)
    # 1) the pieces and their sound into one file (a copy; the picture starts at the first piece = time 0).
    #    Joined first: cutting the pieces directly made the picture start 1.5 s late.
    joined = os.path.join(folder, "joined.mp4")
    cmd = ["-allowed_extensions", "ALL", "-i", playlist]
    if sound_run:
        _ff_wait(job, sound_run)
        if not os.path.exists(sound):
            raise RuntimeError("the part's sound didn't come in")
        cmd += ["-i", sound, "-map", "0:v:0", "-map", "1:a:0"]
    else:
        cmd += ["-map", "0:v:0", "-map", "0:a:0?"]
    _ff_wait(job, _ff(job, cmd + ["-c", "copy", joined], "joining the pieces"))
    # 2) the exact part out of it (a copy: it keeps the lead-in from the keyframe before the start, with the marker
    #    that makes players begin exactly on the second you picked)
    _ff_wait(job, _ff(job, ["-ss", f"{s - t0:.3f}", "-to", f"{e - t0:.3f}", "-i", joined, "-map", "0", "-c", "copy",
                            "-movflags", "+faststart", "-f", "mp4", tmpfilename], "cutting the part"))
    if not os.path.exists(tmpfilename) or os.path.getsize(tmpfilename) < 1000:
        raise RuntimeError("cutting the part made no file")
    shutil.rmtree(folder, ignore_errors=True)
    return 0


# ---- YouTube parts with an exact size: the plain MP4 / M4A files
# A plain YouTube file starts with its index (sidx): where every few seconds of it sit in the file. Reading it (a few
# KB) gives the exact bytes the part needs, so the size is known before anything is fetched and never changes. Only
# those bytes are fetched, in 1 MB pieces, 6 at a time; then each file is put together (its header + the part's bytes)
# and ffmpeg cuts the exact part out (a copy, no re-encoding). The streamed (HLS) route above is only used when the
# plain file isn't as sharp or smooth; its pieces carry no size, so it can only estimate.
_SELECTOR = []   # one YoutubeDL just for picking formats (it doesn't download anything)


def _yt_part_format(height):
    """The "format" for a YouTube part: the version the quality rules pick, taken from a plain MP4 / M4A when one is as
    sharp and smooth (exact size), else from the streamed (HLS) version, else as picked."""
    def short(f):
        f = (f.get("requested_formats") or [f])[0]
        w, h = f.get("width") or 0, f.get("height") or 0
        return min(w, h) if w and h else (w or h)

    def fps(f):
        return (f.get("requested_formats") or [f])[0].get("fps") or 0

    def first(ctx, spec):
        try:
            if not _SELECTOR:
                _SELECTOR.append(yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "logger": _Log()}))
            return next(iter(_SELECTOR[0].build_format_selector(spec)(dict(ctx))), None)
        except Exception:
            return None

    def pick(ctx):
        if not height:
            f = first(ctx, "ba[protocol^=http][ext=m4a]/ba[protocol^=http]/ba/b")
        else:
            f = best = first(ctx, "bv*+ba/b")
            if best:
                for spec in ("bv*[protocol^=http][ext=mp4]+ba[protocol^=http][ext=m4a]",
                             "bv*[protocol*=m3u8]+ba[protocol^=http]/b[protocol*=m3u8]"):
                    alt = first(ctx, spec)
                    if alt and short(alt) >= short(best) and fps(alt) >= fps(best) - 1:
                        f = alt
                        break
        if f:
            yield f
    return pick


def _mp4_index(ydl, f):
    """(bytes before the index = the file's header, [(start s, length s, first byte, size)]) of a plain MP4 / M4A,
    or None when it has no simple index."""
    import struct
    from yt_dlp.networking import Request

    def read(a, b):
        return ydl.urlopen(Request(f["url"], headers={**(f.get("http_headers") or {}),
                                                      "Range": f"bytes={a}-{b}"})).read()

    head, at, header = read(0, 65535), 0, None
    while at + 8 <= len(head):
        size, typ = struct.unpack(">I4s", head[at:at + 8])
        hdr = 8
        if size == 1:
            size, hdr = struct.unpack(">Q", head[at + 8:at + 16])[0], 16
        if size < 8:
            return None
        if typ == b"sidx":
            if at + size > len(head):   # a very long video: its index goes past the first 64 KB
                head += read(len(head), at + size - 1)
            b = head[at + hdr:at + size]
            scale = struct.unpack(">I", b[8:12])[0]
            if b[0] == 0:
                first_t, first_byte = struct.unpack(">II", b[12:20])
                p = 20
            else:
                first_t, first_byte = struct.unpack(">QQ", b[12:28])
                p = 28
            count = struct.unpack(">H", b[p + 2:p + 4])[0]
            p += 4
            refs, pos, t = [], at + size + first_byte, first_t / scale
            for _ in range(count):
                rsize, dur, _sap = struct.unpack(">III", b[p:p + 12])
                p += 12
                if rsize & 0x80000000:   # an index of indexes: YouTube doesn't use them
                    return None
                refs.append((t, dur / scale, pos, rsize))
                pos += rsize
                t += dur / scale
            return (header or at), refs
        if typ in (b"moof", b"mdat"):
            return None
        if typ == b"moov":
            header = at + size
        at += size
    return None


def _dash_plan(ydl, info, s, e):
    """For each file of a YouTube part (picture, sound): its header and the stretch of it that covers [s, e], with the
    exact bytes. None when a file isn't a plain MP4 / M4A with an index."""
    from concurrent.futures import ThreadPoolExecutor
    fmts = info.get("requested_formats") or [info]
    if not all((f.get("protocol") or "").startswith("http") and f.get("ext") in ("mp4", "m4a") and f.get("url")
               for f in fmts):
        return None
    with ThreadPoolExecutor(len(fmts)) as pool:
        idx = list(pool.map(lambda f: _mp4_index(ydl, f), fmts))
    plan = []
    for f, ix in zip(fmts, idx):
        if not ix:
            return None
        header, refs = ix
        want = [r for r in refs if r[0] < e and r[0] + r[1] > s]
        if not want:
            return None
        lo, hi = want[0][2], want[-1][2] + want[-1][3] - 1
        plan.append({"f": f, "header": header, "lo": lo, "hi": hi, "t0": want[0][0],
                     "size": header + hi - lo + 1, "video": (f.get("vcodec") or "none") != "none"})
    return plan


def _dash_part(fd, tmpfilename, info, job):
    from concurrent.futures import ThreadPoolExecutor
    from yt_dlp.networking import Request
    s, e = float(info["section_start"]), float(info["section_end"])
    ydl = fd.ydl
    plan = _dash_plan(ydl, info, s, e)
    if not plan:
        return None
    total = sum(p["size"] for p in plan)
    folder = os.path.join(PARTIAL, job["id"], "ranges")   # kept on Pause: Resume skips the pieces already here
    os.makedirs(folder, exist_ok=True)
    pieces = []   # (file, first byte, last byte, piece file): each has an exact size, so a half one is fetched again
    for k, p in enumerate(plan):
        fid = re.sub(r"[^\w-]", "_", str(p["f"].get("format_id") or k))
        pieces.append((k, 0, p["header"] - 1, os.path.join(folder, f"{fid}_head.bin")))
        a = p["lo"]
        while a <= p["hi"]:
            b = min(p["hi"], a + (1 << 20) - 1)
            pieces.append((k, a, b, os.path.join(folder, f"{fid}_{a}.bin")))
            a = b + 1
    lock = threading.Lock()
    prog = {"got": 0, "new": 0, "last": 0.0}
    began = time.time()
    label = f"Saving your part ({_clock(s)}–{_clock(e + 0.999)})"
    job.update(size=total, size_exact=True, got=0, progress=3, detail=f"{label} · {nice_size(total)} to download")

    def show(force=False):
        with lock:
            now = time.time()
            if not force and now - prog["last"] < 0.5:
                return
            prog["last"] = now
            got, new = prog["got"], prog["new"]
        took = now - began
        speed = new / max(0.5, took)   # only what came in now (not pieces kept from before a Pause)
        rate = f" · {speed / 1e6:.1f} MB/s" if took >= 1.5 and speed > 1000 else ""   # a fair reading takes a moment
        left = f" · {int((total - got) / speed)} s left" if rate and got < total else ""
        job.update(size=total, size_exact=True, got=got, progress=min(95, 3 + round(92 * got / total)),
                   detail=f"{label} · {nice_size(got) or '0 KB'} of {nice_size(total)}{rate}{left}")

    def fetch(piece):
        k, a, b, out = piece
        if job["_cancel"]:
            raise Cancelled()
        need = b - a + 1
        if os.path.exists(out) and os.path.getsize(out) == need:   # came in before a Pause
            with lock:
                prog["got"] += need
            return
        f = plan[k]["f"]
        for attempt in range(4):
            n = 0
            try:
                req = Request(f["url"], headers={**(f.get("http_headers") or {}), "Range": f"bytes={a}-{b}"})
                with ydl.urlopen(req) as r, open(out + ".tmp", "wb") as w:
                    while n < need:
                        if job["_cancel"]:
                            raise Cancelled()
                        chunk = r.read(min(65536, need - n))
                        if not chunk:
                            break
                        w.write(chunk)
                        n += len(chunk)
                        with lock:
                            prog["got"] += len(chunk)
                            prog["new"] += len(chunk)
                        show()
                if n != need:
                    raise RuntimeError(f"got {n} of {need} bytes")
                os.replace(out + ".tmp", out)
                return
            except Cancelled:
                raise
            except Exception:
                with lock:
                    prog["got"] -= n
                    prog["new"] -= n
                if attempt == 3:
                    raise
                time.sleep(1 + attempt)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(fetch, pieces))
    show(force=True)
    job.update(detail="Putting your part together…", progress=96)
    files = []
    for k, p in enumerate(plan):
        path = os.path.join(folder, f"file{k}.mp4")
        with open(path, "wb") as w:
            for pk, a, b, out in pieces:
                if pk == k:
                    with open(out, "rb") as r:
                        shutil.copyfileobj(r, w, 1 << 20)
        files.append(path)
    # each file from its own start (it begins at its first piece): the picture from the keyframe before the start,
    # with the marker that makes players begin exactly on the second you picked; both end at the end
    cmd = []
    for p, path in zip(plan, files):
        cmd += ["-ss", f"{max(0.0, s - p['t0']):.3f}", "-to", f"{e - p['t0']:.3f}", "-i", path]
    if any(p["video"] for p in plan):
        for k, p in enumerate(plan):
            cmd += ["-map", f"{k}:v:0" if p["video"] else f"{k}:a:0"]
        cmd += ["-c", "copy", "-movflags", "+faststart", "-f", "mp4"]
    else:   # only sound (MP3): decoded and cut on the exact sample, like the other sound-only parts (see _part_args)
        cmd += ["-map", "0:a:0", "-c:a", "flac", "-f", "matroska"]
    _ff_wait(job, _ff(job, cmd + [tmpfilename], "cutting the part"))
    if not os.path.exists(tmpfilename) or os.path.getsize(tmpfilename) < 1000:
        raise RuntimeError("cutting the part made no file")
    shutil.rmtree(folder, ignore_errors=True)
    return 0


def part_size(pid, quality, start, end):
    """The size of a part before saving it (for the part picker): {"size": bytes, "exact": True} for YouTube's plain
    files, else the site's bitrate × the length as "about" (exact False), or size 0 when there's nothing to go on."""
    import copy
    p = PREVIEWS.get(pid)
    if not p or not p.get("info"):
        return {"size": 0, "exact": False}
    p["t"] = time.time()
    start, end = float(start), float(end)
    label, height = QUALITIES.get(quality) or QUALITIES["best"]
    o = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 20, "logger": _Log(),
         "js_runtimes": JS_RUNTIMES}
    o.update(_format_opts(quality))
    if p["site"] == "YouTube":
        o["format"] = _yt_part_format(height)
    if p.get("cookies"):
        o["cookiesfrombrowser"] = p["cookies"]
    with yt_dlp.YoutubeDL(o) as ydl:
        info = ydl.process_ie_result(copy.deepcopy(p["info"]), download=False)
        plan = _dash_plan(ydl, info, start, end) if p["site"] == "YouTube" else None
    if plan:
        return {"size": sum(x["size"] for x in plan), "exact": True}
    length = max(0.0, min(end, info.get("duration") or end) - start)
    rate = sum((f.get("tbr") or 0) * 125 for f in (info.get("requested_formats") or [info]))
    return {"size": int(rate * length), "exact": False}


def _call_downloader(self, tmpfilename, info_dict):
    job = _my_job() if info_dict.get("section_end") is not None else None
    if job is not None and job["site"] == "YouTube" and os.environ.get("SAVER_NO_FAST_PART") != "1":
        try:
            r = _dash_part(self, tmpfilename, info_dict, job)
            if r is None:
                r = _fast_part(self, tmpfilename, info_dict, job)
            if r is not None:
                return r
        except Cancelled:
            raise
        except Exception as ex:
            if job["_cancel"]:
                raise Cancelled()
            logging.warning("fast part failed, using ffmpeg's own way: %s", ex)
            job.update(size=0, got=0, size_exact=None, progress=3, detail="Saving your part…")
    return _ffmpeg_call(self, tmpfilename, info_dict)


_FFmpegFD._call_downloader = _call_downloader


# ---------------------------------------------------------------- whole files in pieces, several at a time
# yt-dlp fetches a plain video file over one connection, and sites slow each connection down (YouTube to about the
# playing speed). So a file of known size (4 MB or more) is fetched in pieces, 6 at a time, each written into its place
# in the .part file; the finished pieces are noted next to it (.part.pieces), so Pause / Resume keeps them. Small files,
# a server that ignores piece requests, a site that needs a browser's handshake, or a .part begun the old way:
# yt-dlp's own single connection, as before.
from yt_dlp.downloader.http import HttpFD as _HttpFD   # noqa: E402
_http_download = _HttpFD.real_download
PIECE_WORKERS = 6


def _file_size(ydl, url, headers):
    from yt_dlp.networking import Request
    with ydl.urlopen(Request(url, headers=dict(headers, Range="bytes=0-0"))) as r:
        m = re.search(r"/(\d+)", r.headers.get("Content-Range") or "")
        return int(m.group(1)) if r.status == 206 and m else None


def _drop(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _parallel_http(fd, filename, info):
    from concurrent.futures import ThreadPoolExecutor
    from yt_dlp.networking import Request
    if os.environ.get("SAVER_ONE_CONNECTION") == "1" or info.get("request_data") or filename == "-":
        return None
    try:
        if fd._get_impersonate_target(info) is not None:   # needs a browser's handshake: yt-dlp's own way
            return None
    except Exception:
        pass
    url = info["url"]
    headers = dict(info.get("http_headers") or {})
    headers["Accept-Encoding"] = "identity"
    if "Range" in headers or (info.get("downloader_options") or {}).get("is_live"):
        return None
    tmp = fd.temp_name(filename)
    note = tmp + ".pieces"
    if os.path.exists(tmp) and not os.path.exists(note):
        return None   # begun the old way: carry on that way
    size = info.get("filesize")
    if not size:
        try:
            size = _file_size(fd.ydl, url, headers)
        except Exception:
            return None
    if not size or size < 4 * 1024 * 1024:
        return None
    piece = 2 * 1024 * 1024 if size < 40 * 1024 * 1024 else 4 * 1024 * 1024
    pieces = [(o, min(o + piece, size) - 1) for o in range(0, size, piece)]
    done = set()
    try:
        with open(note) as f:
            saved = json.load(f)
        if saved.get("size") == size and saved.get("piece") == piece and os.path.getsize(tmp) == size:
            done = set(saved.get("done") or [])
    except Exception:
        pass
    lock = threading.Lock()
    got = [sum(pieces[i][1] - pieces[i][0] + 1 for i in done)]
    first, t0 = got[0], time.time()
    failed, stop = [], threading.Event()
    fd.report_destination(filename)

    def save_note():
        with open(note + ".tmp", "w") as f:
            json.dump({"size": size, "piece": piece, "done": sorted(done)}, f)
        os.replace(note + ".tmp", note)
    if not done:   # a fresh start: the file at its full size, and its note at once (so a Pause right away resumes)
        os.makedirs(os.path.dirname(os.path.abspath(tmp)), exist_ok=True)
        with open(tmp, "wb") as f:
            f.truncate(size)
        save_note()
    out = os.open(tmp, os.O_RDWR | getattr(os, "O_BINARY", 0))

    def write_at(chunk, pos):
        if hasattr(os, "pwrite"):
            os.pwrite(out, chunk, pos)
        else:   # Windows: no pwrite, so one writer at a time
            with lock:
                os.lseek(out, pos, 0)
                os.write(out, chunk)

    def fetch(i):
        a, b = pieces[i]
        for attempt in range(8):
            if stop.is_set():
                return
            pos, n = a, 0
            try:
                with fd.ydl.urlopen(Request(url, headers=dict(headers, Range=f"bytes={a}-{b}"))) as r:
                    if r.status != 206:
                        raise RuntimeError(f"the server sent the whole file ({r.status}), not the piece")
                    while pos <= b:
                        if stop.is_set():   # Pause / Stop / another piece failed
                            with lock:
                                got[0] -= n
                            return
                        chunk = r.read(min(131072, b - pos + 1))
                        if not chunk:
                            break
                        write_at(chunk, pos)
                        pos += len(chunk)
                        n += len(chunk)
                        with lock:
                            got[0] += len(chunk)
                if pos > b:
                    with lock:
                        done.add(i)
                        save_note()
                    return
                raise RuntimeError("the piece ended early")
            except Exception as e:
                with lock:
                    got[0] -= n
                if "whole file" in str(e) or attempt == 7:
                    failed.append(e)
                    stop.set()
                    return
                time.sleep(min(8, 1 + attempt * 2))

    pool = ThreadPoolExecutor(PIECE_WORKERS)
    jobs = [pool.submit(fetch, i) for i in range(len(pieces)) if i not in done]
    try:
        while not all(j.done() for j in jobs):
            time.sleep(0.5)
            now = time.time()
            with lock:
                have = got[0]
            speed = (have - first) / max(0.5, now - t0)
            # the progress hook raises Cancelled on Pause / Stop: the pieces stop at their next read
            fd._hook_progress({"status": "downloading", "downloaded_bytes": have, "total_bytes": size,
                               "tmpfilename": tmp, "filename": filename, "speed": speed,
                               "eta": int((size - have) / speed) if speed > 1000 else None,
                               "elapsed": now - t0, "ctx_id": info.get("ctx_id")}, info)
    except BaseException:
        stop.set()
        raise
    finally:
        pool.shutdown(wait=True)
        os.close(out)
    if failed or len(done) != len(pieces):
        if not done and failed and "whole file" in str(failed[0]):
            _drop(tmp)
            _drop(note)
            return None   # the server doesn't do pieces: the usual way
        raise failed[0] if failed else RuntimeError("some pieces are missing")
    fd.try_rename(tmp, filename)
    _drop(note)
    fd._hook_progress({"downloaded_bytes": size, "total_bytes": size, "filename": filename, "status": "finished",
                       "elapsed": time.time() - t0, "ctx_id": info.get("ctx_id")}, info)
    return True


def _http_real_download(self, filename, info_dict):
    r = _parallel_http(self, filename, info_dict)
    return _http_download(self, filename, info_dict) if r is None else r


_HttpFD.real_download = _http_real_download


# the preview you pick the part in: a small copy streamed from the site through this app (so logins and the site's
# own headers work, and nothing is saved), kept for 30 minutes
PREVIEWS = {}
_preview_lock = threading.Lock()


def preview(url):
    """Looks at a link for "Just a part": title, length, and a small playable copy when the site has one."""
    s = load_settings()
    site = site_of(url)
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": JS_RUNTIMES,
            "ffmpeg_location": FFMPEG, "socket_timeout": 20, "retries": 3, "logger": _Log(),
            # a small file with picture and sound that any player can play (H.264 first: Windows can't play H.265
            # without an extra), else a picture-only one; a stream of pieces (HLS) gives no preview
            "format": "/".join(f"{k}[protocol=https]{h}{c}{a}" for k, a in (("b", "[acodec!=none]"), ("bv", ""))
                               for c in ("[vcodec~='^(avc|h264)']", "[vcodec!=none]") for h in ("[height<=540]", ""))
                      + "/b/bv*"}
    if s["browser"]:
        prof = login_profile(s["browser"], site)
        opts["cookiesfrombrowser"] = (s["browser"], prof) if prof else (s["browser"],)
    ydl = yt_dlp.YoutubeDL(opts)
    try:
        raw = _looked(url, s["browser"])   # already read when the link was pasted (see look)
        if site == "YouTube":
            look(url, full=True)   # everything (with the streamed versions) for the part, while the times are picked
        info = None
        if raw is not None:
            try:
                info = ydl.process_ie_result(raw, download=False)
            except Exception:
                info = None
        if info is None:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        ydl.close()
        low = str(e).lower()
        if _yt_post(url) or (("no video" in low or "unsupported url" in low) and photo_link(url)):
            return {"error": "This post has no video to take a part from (it's photos or text). Save it as usual."}
        if "timed out" in low or "connection" in low:
            return {"error": f"{site} didn't answer in time (slow internet?). Try again."}
        return {"error": _friendly_error(e, {"site": site}, s["browser"])}
    if info.get("entries") is not None:
        ydl.close()
        return {"error": "This link is a list of videos. Open the one you want and copy its own link."}
    if info.get("is_live"):
        ydl.close()
        return {"error": "This is a live stream: a part can only be saved once it has ended."}
    playable = (info.get("url") and info.get("protocol") in ("https", "http") and not info.get("requested_formats")
                and (info.get("vcodec") or "") != "none")
    pid = uuid.uuid4().hex[:12]
    with _preview_lock:
        for k in [k for k, p in PREVIEWS.items() if time.time() - p["t"] > 1800] + list(PREVIEWS)[:-5]:
            old = PREVIEWS.pop(k, None)
            if old:
                old["ydl"].close()
        PREVIEWS[pid] = {"ydl": ydl, "url": info.get("url") if playable else "", "t": time.time(),
                         "headers": dict(info.get("http_headers") or {}), "info": info,
                         "site": site_of(url, info.get("extractor_key", "")), "cookies": opts.get("cookiesfrombrowser")}
    return {"pid": pid, "url": info.get("webpage_url") or url, "title": _better_title(info) or info.get("id", ""),
            "duration": info.get("duration") or 0, "thumbnail": info.get("thumbnail") or "",
            "site": site_of(url, info.get("extractor_key", "")), "preview": bool(playable),
            "sound": bool(playable) and (info.get("acodec") or "") != "none"}


def preview_open(pid, rng=None):
    """The preview's bytes from the site (the part the player asks for), or None if the preview is gone."""
    p = PREVIEWS.get(pid)
    if not p or not p["url"]:
        return None
    p["t"] = time.time()
    from yt_dlp.networking import Request
    headers = dict(p["headers"])
    if rng:
        headers["Range"] = rng
    return p["ydl"].urlopen(Request(p["url"], headers=headers))


# ---------------------------------------------------------------- photos
# Photo posts (Instagram photos and carousels, X, TikTok photo posts, Facebook, Pinterest, Reddit, Tumblr, Bluesky…)
# come from gallery-dl, which asks each site for the original upload (X "orig", Instagram's biggest version). YouTube
# posts are read straight from the post's page. Videos still come from yt-dlp: photos are looked for when a link has
# no video, and also next to the videos of a post that can mix both (an Instagram carousel, an X post).
PHOTO_EXT = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif", "avif", "bmp", "tif", "tiff"}
MIXED = re.compile(r"instagram\.com/(?:[^/?#]+/)?p/|(?:x|twitter)\.com/[^/?#]+/status/|bsky\.app/profile/[^/]+/post/")
_photo_lock = threading.Lock()   # gallery-dl keeps its settings in one place, so one photo post at a time
_find_lock = threading.Lock()


def _yt_post(url):
    """The id of a YouTube post (youtube.com/post/<id>, or a channel's community tab ?lb=<id>), else ''."""
    if "youtube.com" not in (url or ""):
        return ""
    m = re.search(r"youtube\.com/post/([\w-]+)", url) or re.search(r"[?&]lb=([\w-]+)", url)
    return m.group(1) if m else ""


def photo_link(url):
    """True when the link can hold photos: a site gallery-dl knows, or a YouTube post."""
    if _yt_post(url):
        return True
    with _find_lock:   # gallery-dl loads its list of sites on first use, which isn't safe from two saves at once
        try:
            from gallery_dl import extractor
            return extractor.find(url) is not None
        except Exception:
            return False


def _walk(o, key):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                yield v
            yield from _walk(v, key)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v, key)


def _text_of(t):
    return "".join(r.get("text", "") for r in (t or {}).get("runs") or []) or (t or {}).get("simpleText", "")


def _yt_post_photos(job, s, tmp):
    """The photos of a YouTube post at their original size ("=s0" asks YouTube for the uploaded picture)."""
    opts = {"quiet": True, "no_warnings": True, "socket_timeout": 20, "logger": _Quiet()}
    if s["browser"]:
        prof = login_profile(s["browser"], "YouTube")
        opts["cookiesfrombrowser"] = (s["browser"], prof) if prof else (s["browser"],)
    out = []
    with yt_dlp.YoutubeDL(opts) as ydl:
        html = ydl.urlopen(f"https://www.youtube.com/post/{_yt_post(job['url'])}").read().decode("utf-8", "replace")
        m = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", html, re.S)
        if not m:
            return out
        data = json.loads(m.group(1))
        post = next(_walk(data, "backstagePostRenderer"), None) or {}
        meta = {"title": _text_of(post.get("contentText")), "uploader": _text_of(post.get("authorText"))}
        for n, r in enumerate(_walk(post, "backstageImageRenderer"), 1):
            if job["_cancel"]:
                raise Cancelled()
            u = r["image"]["thumbnails"][-1]["url"]
            u = re.sub(r"=[^/=]*$", "", u) + "=s0"
            job["detail"] = f"Saving photo {n}…"
            resp = ydl.urlopen(u)
            ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(
                (resp.headers.get("Content-Type") or "").split(";")[0], "jpg")
            p = os.path.join(tmp, f"{n:03d}.{ext}")
            with open(p, "wb") as f:
                shutil.copyfileobj(resp, f)
            out.append((p, dict(meta), u))
    return out


class _PhotoLog(logging.Handler):
    """Keeps gallery-dl's error messages (from this thread only) so the page can say what went wrong."""

    def __init__(self):
        super().__init__(level=40)
        self.tid, self.errors = threading.get_ident(), []

    def emit(self, record):
        if record.thread == self.tid:
            self.errors.append(record.getMessage())


def _gallery_photos(job, s, tmp, quiet=False):
    """The photos of a post, as the site's original files. Videos and music in the post are skipped here. `quiet`:
    the photos next to a post's video, looked for while the video downloads (no progress of their own, no second
    try: a post with a video and no photos is the usual case, not a slow site)."""
    from gallery_dl import config as gconf, job as gjob, exception as gexc
    found = []

    class _Job(gjob.DownloadJob):
        def handle_url(self, url, kwdict):
            if job["_cancel"]:
                raise gexc.StopExtraction()
            if (kwdict.get("extension") or "").lower() not in PHOTO_EXT:
                return
            n = len(found) + 1
            if not quiet:
                job["detail"] = f"Saving photo {n}" + (f" of {kwdict['count']}" if kwdict.get("count") else "") + "…"
            super().handle_url(url, kwdict)
            p = self.pathfmt.path
            if p and os.path.exists(p):
                found.append((p, dict(kwdict), url))
                if not quiet:
                    job["got"] = job["size"] = job.get("got", 0) + os.path.getsize(p)

    while not _photo_lock.acquire(timeout=0.3):
        if job["_cancel"]:
            raise Cancelled()
    log = _PhotoLog()
    logging.getLogger().addHandler(log)
    cookies = os.path.join(tmp, "..", "cookies.txt")
    try:
        gconf.clear()
        gconf.set(("cache",), "file", os.path.join(DATA, "photos-cache.sqlite3"))
        gconf.set(("output",), "mode", "null")
        for k, v in {"base-directory": tmp, "directory": [], "videos": False, "audio": False, "timeout": 20,
                     "retries": 3, "skip": False, "image-range": "1-500"}.items():
            gconf.set(("extractor",), k, v)
        if s["browser"]:   # the same login the videos use (read the same way, so it works wherever that works)
            from yt_dlp.cookies import extract_cookies_from_browser
            prof = login_profile(s["browser"], job["site"])
            jar = extract_cookies_from_browser(s["browser"], prof, logger=_CookieLog())
            jar.filename = cookies
            jar.save(ignore_discard=True, ignore_expires=True)
            gconf.set(("extractor",), "cookies", cookies)
        for attempt in range(2):   # a site that is slowing us down sometimes answers with nothing: ask once more
            _Job(job["url"]).run()
            if found or job["_cancel"] or attempt or quiet:
                break
            job["detail"] = "Looking for photos again…"
            for _ in range(15):
                if job["_cancel"]:
                    break
                time.sleep(0.2)
    finally:
        logging.getLogger().removeHandler(log)
        gconf.clear()
        _photo_lock.release()
        if os.path.exists(cookies):
            os.remove(cookies)
    if job["_cancel"]:
        raise Cancelled()
    if not found and log.errors:
        raise RuntimeError(log.errors[-1])
    return found


def _photo_meta(kw):
    """Title, who posted it and the posted day, from what gallery-dl tells about a photo (each site names them
    differently)."""
    title = next((kw.get(k) for k in ("content", "desc", "description", "caption", "title", "text")
                  if isinstance(kw.get(k), str) and kw.get(k).strip()), "")
    who = kw.get("author") if isinstance(kw.get("author"), dict) else {}
    user = kw.get("user") if isinstance(kw.get("user"), dict) else {}
    uploader = next((v for v in (kw.get("uploader"), kw.get("username"), kw.get("fullname"), who.get("nick"),
                                 who.get("name"), who.get("uniqueId"), user.get("name"),
                                 kw.get("user") if isinstance(kw.get("user"), str) else "") if v), "")
    d = kw.get("date")
    day = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else (d[:10] if isinstance(d, str) and DATED.match(d[:10] + " ") else "")
    return title.strip().split("\n")[0], uploader, day


def _photos_saved_before(url):
    key = (_norm_url(url), _yt_post(url))
    for h in load_history():
        if h.get("photos") and (_norm_url(h.get("url")), _yt_post(h.get("url"))) == key and h.get("paths") \
                and all(os.path.exists(p) for p in h["paths"]) and not any(
                    p.lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".mp3", ".m4a")) for p in h["paths"]):
            return h
    return None


def _photos_meanwhile(job, s):
    """Starts looking for a mixed post's photos (X, Instagram /p/, Bluesky) now, while its video downloads: they
    were looked for after it, a second reading of the post. Returns what save_photos waits on."""
    box = {}
    tmp = os.path.join(PARTIAL, job["id"], "photos-meanwhile")

    def run():
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp, exist_ok=True)
            box["got"] = _gallery_photos(job, s, tmp, quiet=True)
        except BaseException as e:
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()

    def result():
        t.join(120)
        if "error" in box:
            raise box["error"]
        return box.get("got") or []
    return result


def save_photos(job, s, folder, quiet=False, early=None):
    """Saves the post's photos into the folder and returns their paths ([] when the post has none). `quiet` (photos
    next to the videos of a mixed post) never fails the save: a problem only means no extra photos. `early`: the
    look started while the video downloaded (_photos_meanwhile)."""
    tmp = os.path.join(PARTIAL, job["id"], "photos")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    if not quiet:
        before = _photos_saved_before(job["url"])
        if before:
            job.update(already=True, title=job["title"] or before.get("title", ""),
                       thumbnail=job["thumbnail"] or before.get("thumbnail", ""), photo_count=len(before["paths"]))
            return list(before["paths"])
        job["detail"] = "Looking for photos…"
    got = None
    if early:   # it must end before another look: gallery-dl's settings are shared
        try:
            got = early()
        except Cancelled:
            raise
        except Exception:
            if quiet:
                return []
            got = None
    try:
        if got is None or (not got and not quiet):
            got = _yt_post_photos(job, s, tmp) if _yt_post(job["url"]) else _gallery_photos(job, s, tmp)
    except Cancelled:
        raise
    except Exception:
        if quiet:
            return []
        raise
    if not got:
        return []
    title, uploader, day = _photo_meta(got[0][1])
    if quiet and job["title"]:   # photos next to a post's videos are named like the videos
        title = job["title"]
    else:
        title = title or job["title"] or (f"Photo by {uploader}" if uploader else f"{job['site']} photo")
        job["title"] = title[:120]
    job["uploader"] = job.get("uploader") or uploader
    job["thumbnail"] = job.get("thumbnail") or got[0][2]
    job["posted"] = job.get("posted") or day
    where = os.path.join(folder, safe_name(job["site"], 40)) if s["site_folders"] else folder
    os.makedirs(where, exist_ok=True)
    stem = (day + " " if s.get("date_in_name") and day else "") + safe_name(title, 90)
    final = []
    with _names_lock:
        for n, (p, _, _) in enumerate(got, 1):
            ext = os.path.splitext(p)[1].lower().replace(".jpeg", ".jpg")
            name = f"{stem} {n}" if len(got) > 1 else stem
            target, k = os.path.join(where, name + ext), 1
            while os.path.exists(target) or target in _reserved:
                k += 1
                target = os.path.join(where, f"{name} ({k}){ext}")
            shutil.move(p, target)
            final.append(target)
    shutil.rmtree(tmp, ignore_errors=True)
    job["photo_count"] = job.get("photo_count", 0) + len(final)
    return final


# ---------------------------------------------------------------- other sites: fewer requests per look
# Every request costs a second or more. X asked for a new guest pass before each read (it lasts hours) and Instagram
# made two requests whose answers are only used for a request yt-dlp can't make here (it needs a browser's
# handshake, curl_cffi), before the one that has the video.
X_GUEST = os.path.join(DATA, "x_guest.json")


def _speed_up_sites():
    from yt_dlp.extractor import twitter, instagram
    tw = twitter.TwitterBaseIE
    if not getattr(tw, "_vs_patched", False):
        get_token, call_api = tw._fetch_guest_token, tw._call_api

        def fetch_token(self, display_id):
            try:
                with open(X_GUEST) as f:
                    kept = json.load(f)
                if time.time() - kept.get("t", 0) < 3600 and kept.get("token"):
                    self._vs_kept_token = True
                    return kept["token"]
            except Exception:
                pass
            token = get_token(self, display_id)
            try:
                tmp = f"{X_GUEST}.{threading.get_ident()}.tmp"
                with open(tmp, "w") as f:
                    json.dump({"t": time.time(), "token": token}, f)
                os.replace(tmp, X_GUEST)
            except OSError:
                pass
            return token

        def call(self, *a, **k):
            try:
                return call_api(self, *a, **k)
            except Exception:
                if not getattr(self, "_vs_kept_token", False):
                    raise
                self._vs_kept_token = False   # the kept pass was refused: a new one, once
                try:
                    os.remove(X_GUEST)
                except OSError:
                    pass
                return call_api(self, *a, **k)

        # X's videos come as plain MP4 files (picture + sound, H.264 + AAC: "/vid/avc1/" in their address) and as
        # HLS streams. X doesn't say the MP4s' codecs, so the H.264-first rule passed them over for the HLS (two
        # streams of small pieces, one after the other, then joined: twice as slow, for the same size). Marked, the
        # MP4 of the same height is chosen, and the HLS list isn't fetched at all (one request less) unless a post
        # has no MP4 (then the post is read again the usual way).
        variants, real_extract = tw._extract_variant_formats, twitter.TwitterIE._real_extract

        def q_variants(self, variant, video_id):
            if ".m3u8" in (variant.get("url") or "") and getattr(self, "_vs_skip_hls", False):
                self._vs_skipped_hls = True
                return [], {}
            fmts, subs = variants(self, variant, video_id)
            for f in fmts:
                if "/vid/avc1/" in (f.get("url") or "") and not f.get("vcodec"):
                    f.update(vcodec="avc1", acodec="mp4a", ext="mp4")
            return fmts, subs

        def has_video(r):
            if isinstance(r.get("entries"), list):
                return all(has_video(e or {}) for e in r["entries"])
            return bool(r.get("formats") or r.get("url"))

        def q_extract(self, url):
            self._vs_skip_hls, self._vs_skipped_hls = True, False
            try:
                r = real_extract(self, url)
            finally:
                self._vs_skip_hls = False
            if self._vs_skipped_hls and not has_video(r or {}):
                r = real_extract(self, url)
            return r

        tw._fetch_guest_token, tw._call_api = fetch_token, call
        tw._extract_variant_formats, twitter.TwitterIE._real_extract, tw._vs_patched = q_variants, q_extract, True

    ig = instagram.InstagramIE
    if not getattr(ig, "_vs_patched", False):
        init, extract, get_json = ig._real_initialize, ig._real_extract, ig._download_json

        def quick(self):
            return getattr(self, "_vs_quick", True) and not self._is_logged_in and not self._can_impersonate

        def q_init(self):
            if not quick(self):
                return init(self)

        def q_json(self, url_or_request, *a, **k):
            if quick(self) and "get_ruling_for_content" in str(getattr(url_or_request, "url", url_or_request)):
                return {}
            return get_json(self, url_or_request, *a, **k)

        def q_extract(self, url):
            if not quick(self):
                return extract(self, url)
            try:
                return extract(self, url)
            except Exception:
                # private, removed, rate-limited…: the usual way, for its exact message (this reader is kept for
                # the next links: they try the quick way again, the session set up here stays)
                self._vs_quick = False
                try:
                    if not getattr(self, "_vs_inited", False):
                        init(self)
                        self._vs_inited = True
                    return extract(self, url)
                finally:
                    self._vs_quick = True

        ig._real_initialize, ig._download_json, ig._real_extract, ig._vs_patched = q_init, q_json, q_extract, True


try:
    _speed_up_sites()
except Exception as e:   # a newer yt-dlp changed these: everything works as before, just without the shortcuts
    sys.stderr.write(f"speed-ups: {e}\n")


# ---------------------------------------------------------------- "Use my login from" test
LOGIN_COOKIES = {"Instagram": ("instagram.com", "sessionid"), "TikTok": ("tiktok.com", "sessionid"),
                 "YouTube": ("youtube.com", "SAPISID"), "X": ("x.com", "auth_token"),
                 "Facebook": ("facebook.com", "c_user"), "Threads": ("threads.com", "sessionid"),
                 "Reddit": ("reddit.com", "reddit_session"), "Pinterest": ("pinterest.com", "_auth")}


class _Bar:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def print(self, *a):
        pass


class _CookieLog:
    def __init__(self):
        self.lines = []

    def debug(self, msg, *a, **k):
        self.lines.append(str(msg))

    info = warning = error = debug

    def progress_bar(self):
        return _Bar()


def test_login(browser):
    """Reads the browser's login the same way downloads do and says plainly what worked or why not."""
    if not browser:
        return {"ok": False, "message": "Pick a browser first."}
    from yt_dlp.cookies import extract_cookies_from_browser, _get_chromium_based_browser_settings
    log, name = _CookieLog(), browser.title()
    if WINDOWS and browser != "firefox":
        return {"ok": False, "message": (
            f"On Windows, {name} locks its logins so no other app can read them (Chrome, Edge, Brave, Opera and "
            f"Vivaldi all do this now). Use Firefox instead: log in to the site in Firefox, pick Firefox here and "
            f"press Test again.")}
    if browser not in ("firefox", "safari"):  # Chrome-type browsers: can the app see the folder at all?
        root = _get_chromium_based_browser_settings(browser)["browser_dir"]
        try:
            entries = os.listdir(root)
        except FileNotFoundError:
            return {"ok": False, "message": f"{name} hasn't been used on this Mac (no {name} data). Pick another browser."}
        except PermissionError:
            return {"ok": False, "message": (
                f"macOS is blocking {APP_NAME} from reading {name}'s files. Open System Settings → Privacy & Security → "
                f"Full Disk Access, switch on {APP_NAME} (press + and pick it from Applications if it isn't listed), "
                f"then quit and reopen {APP_NAME} and press Test again.")}
        profiles = [e for e in entries if e == "Default" or e.startswith("Profile ")]
        if not profiles:
            return {"ok": False, "message": f"{name} is installed but has no profile with logins yet. Open {name}, "
                                            "log in to Instagram there, then Test again."}
    try:
        found = {}   # profile -> sites logged in there
        for prof in _profiles(browser):
            jar = extract_cookies_from_browser(browser, prof, logger=log)
            found[prof] = _sites_in(jar)
            ig = sorted({c.name for c in jar if c.domain.lstrip(".").lower().endswith("instagram.com")})
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        if isinstance(e, PermissionError) or "not permitted" in err.lower():
            msg = (f"macOS blocked {APP_NAME} from reading {name}'s files. Open System Settings → Privacy & Security → "
                   f"Full Disk Access, switch on {APP_NAME} (press + and pick it from Applications if it isn't "
                   f"listed), then quit and reopen {APP_NAME} and press Test again.")
        elif isinstance(e, FileNotFoundError):
            msg = f"{name} has no saved logins on this Mac yet. Open {name}, log in to the site, then Test again."
        else:
            msg = f"Couldn't read {name}'s login: {err[:200]}"
        return {"ok": False, "message": msg, "log": log.lines[-6:]}
    if any("find-generic-password failed" in l for l in log.lines):
        return {"ok": False, "log": log.lines[-6:], "message": (
            f"The Mac didn't give {APP_NAME} the key to {name}'s logins. Press Test again: when the Mac asks for "
            f"\"{name} Safe Storage\", type your Mac password and click Always Allow.")}
    _login_cache.clear()
    sites = [x for x in LOGIN_COOKIES if any(x in v for v in found.values())]
    return {"ok": True, "profiles": len(found), "sites": sites, "instagram_cookie_names": ig,
            "skipped": [l for l in log.lines if "decrypt" in l.lower() or "skipp" in l.lower()][-3:],
            "message": (f"Working. Logged in to: {', '.join(sites)}." if sites else
                        f"Read {name}, but you're not logged in to Instagram, TikTok, YouTube or X there. "
                        f"Log in to them in {name}, then Test again.")}


def _profiles(browser):
    """Every profile of a Chrome-type browser (Default, Profile 1…); [None] = the browser's own choice."""
    if browser in ("firefox", "safari"):
        return [None]
    from yt_dlp.cookies import _get_chromium_based_browser_settings
    root = _get_chromium_based_browser_settings(browser)["browser_dir"]
    try:
        profs = sorted(e for e in os.listdir(root) if (e == "Default" or e.startswith("Profile "))
                       and (os.path.exists(os.path.join(root, e, "Cookies"))
                            or os.path.exists(os.path.join(root, e, "Network", "Cookies"))))
    except OSError:
        return [None]
    return profs or [None]


def _sites_in(jar):
    have = {(c.domain.lstrip(".").lower(), c.name) for c in jar}
    return [site for site, (dom, key) in LOGIN_COOKIES.items()
            if any(d == dom or d.endswith("." + dom) for d, n in have if n == key)]


_login_cache = {}   # (browser, site) -> (profile, time)


def login_profile(browser, site):
    """The profile of `browser` that is logged in to `site` (several Chrome profiles = several accounts)."""
    hit = _login_cache.get((browser, site))
    if hit and time.time() - hit[1] < 600:
        return hit[0]
    best = None
    profs = _profiles(browser)
    if len(profs) > 1 and site in LOGIN_COOKIES:
        from yt_dlp.cookies import extract_cookies_from_browser
        for prof in profs:
            try:
                if site in _sites_in(extract_cookies_from_browser(browser, prof, logger=_CookieLog())):
                    best = prof
                    break
            except Exception:
                pass
    _login_cache[(browser, site)] = (best, time.time())
    return best


# ---------------------------------------------------------------- Mac helpers
def notify(title, message):
    if WINDOWS:
        return _toast(title, message)
    q = lambda t: '"' + t.replace("\\", "\\\\").replace('"', '\\"') + '"'
    subprocess.run(["osascript", "-e", f"display notification {q(message[:120])} with title {q(APP_NAME)} "
                                       f"subtitle {q(title)}"], capture_output=True)


def _toast(title, message):
    """Windows 10/11 notification (through PowerShell, which every Windows has; nothing to install)."""
    x = lambda t: (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{x(APP_NAME)}: {x(title)}</text>"
          f"<text>{x(message[:120])}</text></binding></visual></toast>');"
          "$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show("
          "[Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        import base64   # -EncodedCommand: no quoting problems with titles that have quotes in them
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                          base64.b64encode(ps.encode("utf-16-le")).decode()], **_NOWIN)
    except OSError:
        pass


def reveal(path):
    """Show the file in Finder (Mac) or File Explorer (Windows), selected."""
    if path and os.path.exists(path):
        if WINDOWS:
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
        else:
            subprocess.run(["open", "-R", path])
        return True
    return False


def open_path(path):
    if path and os.path.exists(path):
        if WINDOWS:
            os.startfile(path)
        else:
            subprocess.run(["open", path])
        return True
    return False


_update = {"state": "idle", "detail": ""}


def update_downloader(background=False):
    """Sites change often; a newer yt-dlp fixes most "it stopped working" problems. Used on the next start."""
    if _update["state"] == "working":
        return _update
    _update.update(state="working", detail="Updating the downloader…")

    def go():
        if FROZEN:
            return _update_frozen()
        uv = shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")
        cmd = ([uv, "pip", "install", "-q", "--python", sys.executable, "-U", "yt-dlp[default]", "gallery-dl"]
               if os.path.exists(uv) else [sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp[default]", "gallery-dl"])
        r = subprocess.run(cmd, capture_output=True, text=True)
        out = subprocess.run([sys.executable, "-c", "import yt_dlp;print(yt_dlp.version.__version__)"],
                             capture_output=True, text=True).stdout.strip()
        save_settings({"last_update_check": time.time()})
        if r.returncode == 0:
            now = yt_dlp.version.__version__
            _update.update(state="done", detail=(f"Updated to {out}. Quit and reopen {APP_NAME} to use it."
                                                 if out and out != now else f"Already the newest ({now})."))
        else:
            _update.update(state="error", detail="Couldn't update (no internet?) " + r.stderr[-200:])

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return _update


def _update_frozen():
    """Self-contained app: pip can't install into it, so fetch the newest yt-dlp (and the YouTube helper scripts
    version it asks for) straight from PyPI into PYLIB, checking each file's fingerprint (sha256)."""
    import hashlib, io, ssl, urllib.request, zipfile
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    get = lambda u, t=60: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": APP_NAME}),
                                                 timeout=t, context=ctx).read()
    now = yt_dlp.version.__version__
    try:
        meta = json.loads(get("https://pypi.org/pypi/yt-dlp/json"))
        newest = meta["info"]["version"]
        save_settings({"last_update_check": time.time()})
        if _vtuple(newest) <= _vtuple(now):
            return _update.update(state="done", detail=f"Already the newest ({now}).")
        ejs = next((re.search(r"==\s*([\w.]+)", r).group(1) for r in meta["info"].get("requires_dist") or []
                    if r.startswith("yt-dlp-ejs") and "==" in r), None)
        wanted = [("yt_dlp", meta)] + ([("yt_dlp_ejs", json.loads(get(f"https://pypi.org/pypi/yt-dlp-ejs/{ejs}/json")))]
                                       if ejs else [])
        new = PYLIB + ".new"
        shutil.rmtree(new, ignore_errors=True)
        os.makedirs(new)
        for top, m in wanted:
            whl = next(u for u in m["urls"] if u["packagetype"] == "bdist_wheel" and u["filename"].endswith("-any.whl"))
            data = get(whl["url"], 300)
            if hashlib.sha256(data).hexdigest() != whl["digests"]["sha256"]:
                raise RuntimeError("the download was damaged, try again")
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                z.extractall(new, [n for n in z.namelist() if n.startswith(top + "/")])
        old = PYLIB + ".old"
        shutil.rmtree(old, ignore_errors=True)
        if os.path.exists(PYLIB):
            os.replace(PYLIB, old)
        os.replace(new, PYLIB)
        shutil.rmtree(old, ignore_errors=True)
        _update.update(state="done", detail=f"Updated to {newest}. Quit and reopen {APP_NAME} to use it.")
    except Exception as e:
        _update.update(state="error", detail=f"Couldn't update (no internet?) {str(e)[:200]}")


def auto_update():
    """Once a week, quietly fetch the newest downloader (it's used from the next start)."""
    if time.time() - load_settings().get("last_update_check", 0) > 7 * 86400:
        update_downloader(background=True)
