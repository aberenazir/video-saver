"""The web routes for saving videos (shared by Video Saver at /api and Link Transcriber at /api/saver)."""
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

import saver

router = APIRouter()
saver.restore_queue()   # paused saves come back, unfinished ones carry on


@router.get("/state")
def state():
    jobs = sorted((saver.public(j) for j in saver.JOBS.values()), key=lambda j: -j["added"])
    return {"settings": saver.load_settings(), "jobs": jobs, "history": saver.history_with_status(),
            "browsers": saver.installed_browsers(), "update": saver._update,
            "qualities": [{"key": k, "label": v[0]} for k, v in saver.QUALITIES.items()],
            "dating": saver.dating_status(), "version": saver.yt_dlp.version.__version__, "platform": "windows" if saver.WINDOWS else "mac"}


@router.get("/busy")
def busy():
    return saver.busy()


@router.post("/add")
async def add(req: Request):
    body = await req.json()
    links = saver.find_links(body.get("text", ""))
    if not links:
        return JSONResponse({"error": "No link found. Copy the video's link (Share → Copy link) and paste it here."},
                            400)
    part = body.get("part")
    if part is not None:   # just a part: [start, end] in seconds, of one video
        try:
            part = [round(max(0.0, float(part[0])), 2), round(float(part[1]), 2)]
        except (TypeError, ValueError, IndexError):
            part = [0, 0]
        if part[1] - part[0] < 0.5:
            return JSONResponse({"error": "The end has to come after the start."}, 400)
        links = links[:1]
    return {"added": saver.add(links, body.get("quality"), part), "links": links}


@router.post("/preview")
def preview(body: dict):
    links = saver.find_links(body.get("text", ""))
    if not links:
        return JSONResponse({"error": "No link found. Paste the video's link first."}, 400)
    r = saver.preview(links[0])
    return JSONResponse(r, 400) if r.get("error") else r


@router.post("/partsize")
def part_size(body: dict):
    """How big a part will be, before it's saved (the part picker shows it)."""
    try:
        return saver.part_size(body.get("pid"), body.get("quality"), body.get("start"), body.get("end"))
    except Exception:
        return {"size": 0, "exact": False}


@router.get("/preview/{pid}/video")
def preview_video(pid: str, request: Request):
    """The preview's small copy, streamed from the site as the player asks for it (it jumps around by byte ranges)."""
    try:
        r = saver.preview_open(pid, request.headers.get("range"))
    except Exception:
        return Response(status_code=502)
    if r is None:
        return Response(status_code=404)
    headers = {k: r.headers[k] for k in ("Content-Length", "Content-Range") if r.headers.get(k)}
    headers["Accept-Ranges"] = "bytes"

    def body():
        try:
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            r.close()
    return StreamingResponse(body(), status_code=r.status, headers=headers,
                             media_type=r.headers.get("Content-Type") or "video/mp4")


@router.post("/look")
def look(body: dict):
    """Starts reading a pasted link in the background, so its sizes show at once and Save starts sooner."""
    links = saver.find_links(body.get("text", ""))
    if len(links) != 1:
        return {"url": ""}
    saver.look(links[0])
    return {"url": links[0]}


@router.post("/warm")
def warm():
    """Opens the connection to YouTube ahead of time (the window came forward)."""
    saver.warm()
    return {"ok": True}


@router.post("/sizes")
def sizes(body: dict):
    """The sizes of every quality of a link look() is reading (state "looking" until it's done)."""
    try:
        return saver.sizes(body.get("url", ""))
    except Exception:
        return {"state": "error"}


@router.post("/links")
async def links(req: Request):
    return {"links": saver.find_links((await req.json()).get("text", ""))}


@router.post("/cancel/{jid}")
def cancel(jid: str):
    saver.cancel(jid)
    return {"ok": True}


@router.post("/pause/{jid}")
def pause(jid: str):
    saver.pause(jid)
    return {"ok": True}


@router.post("/resume/{jid}")
def resume(jid: str):
    return {"ok": saver.resume(jid)}


@router.post("/retry/{jid}")
def retry(jid: str):
    return {"added": saver.retry(jid)}


@router.post("/clear")
def clear():
    saver.clear_finished()
    return {"ok": True}


@router.post("/settings")
async def settings(req: Request):
    body = await req.json()
    if "folder" in body:
        body["folder"] = os.path.expanduser(body["folder"] or saver.DEFAULTS["folder"])
    return saver.save_settings(body)


@router.post("/reveal")
async def reveal(req: Request):
    return {"ok": saver.reveal((await req.json()).get("path"))}


@router.post("/open")
async def open_(req: Request):
    return {"ok": saver.open_path((await req.json()).get("path"))}


@router.post("/open-folder")
def open_folder():
    f = os.path.expanduser(saver.load_settings()["folder"])
    os.makedirs(f, exist_ok=True)
    return {"ok": saver.open_path(f)}


@router.post("/history/remove/{hid}")
def history_remove(hid: str):
    saver.remove_history(hid)
    return {"ok": True}


@router.post("/update-downloader")
def update_downloader():
    return saver.update_downloader()


@router.post("/test-login")
def test_login():
    return saver.test_login(saver.load_settings()["browser"])


@router.post("/add-dates")
def add_dates():
    return saver.add_dates()
