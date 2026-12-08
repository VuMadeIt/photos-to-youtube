"""Local web app: http://localhost:8765"""
from __future__ import annotations

import json
import os
import threading
import webbrowser
import zipfile
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, places, takeout, youtube
from .db import DB
from .deleter import Deleter
from .pipeline import ActivityLog, Pipeline, durations_match

STATIC = Path(__file__).parent / "static"
DEMO = os.environ.get("P2Y_DEMO") == "1"


class State:
    def __init__(self):
        config.ensure_data_dir()
        self.db = DB(config.DB_PATH)
        self.log = ActivityLog(config.LOG_PATH)
        self.deleter = Deleter(self.db, self.log, confirm=self.still_on_youtube)
        self._check_yt = None
        self.pipeline = Pipeline(self.db, self._youtube, self.log, on_verified=self.maybe_delete,
                                 on_signed_out=self.signed_out)
        self.scan = {"running": False, "message": None, "stats": None}
        self.connecting = False
        self.channel = self.db.get("channel")

    def _youtube(self):
        if DEMO:
            if not hasattr(self, "_demo"):
                from .demo import DemoYouTube
                self._demo = DemoYouTube(self.db)
            return self._demo
        return youtube.YouTube(youtube.build_service(), self.db)

    def still_on_youtube(self, row) -> bool:
        """Re-check right before removing from Photos, in case the YouTube copy was deleted since."""
        if self._check_yt is None:
            self._check_yt = self._youtube() if DEMO else youtube.YouTube(youtube.build_service(), self.db)
        try:
            info = self._check_yt.statuses([row["youtube_id"]]).get(row["youtube_id"], {})
        except Exception:
            self._check_yt = None  # rebuild with the latest login next time
            raise
        return (info.get("upload_status") == "processed" and not info.get("restricted")
                and durations_match(row["duration"], info.get("duration")))

    def signed_out(self) -> None:
        if not DEMO:
            config.TOKEN_PATH.unlink(missing_ok=True)  # shows the Sign in with Google button again
        self._check_yt = None

    def maybe_delete(self) -> None:
        if not self.db.get("auto_delete", True):
            return
        d = self.deleter
        if d.state["signed_in"] and d.state["busy"] is None and d.jobs.empty():
            d.request("delete")


app = FastAPI(title="Photos to YouTube")
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Block other websites from driving the app: POSTs need our header (which forces a CORS preflight we never allow)
    and the Host must be localhost (stops DNS rebinding)."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        return JSONResponse({"detail": "Open the app at http://localhost."}, status_code=403)
    if request.method != "GET" and request.headers.get("x-p2y") != "1":
        return JSONResponse({"detail": "Request blocked."}, status_code=403)
    return await call_next(request)
S: State | None = None


def state() -> State:
    global S
    if S is None:
        S = State()
    return S


@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text(encoding="utf-8")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/api/status")
def status():
    s = state()
    return {
        "setup": {
            "client_secret": DEMO or config.CLIENT_SECRET_PATH.exists(),
            "demo": DEMO,
            "connected": DEMO or config.TOKEN_PATH.exists(),
            "connecting": s.connecting,
            "channel": s.channel,
            "takeout_root": s.db.get("takeout_root"),
            "auto_delete": s.db.get("auto_delete", True),
        },
        "scan": s.scan,
        "counts": s.db.counts(),
        "pipeline": s.pipeline.status(),
        "photos": s.deleter.state,
        "log": s.log.tail(60),
    }


@app.post("/api/client-secret")
async def client_secret(file: UploadFile):
    raw = await file.read()
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "That file isn't JSON. Download the OAuth client file from Google Cloud.")
    if "installed" not in data:
        raise HTTPException(400, "Use a 'Desktop app' OAuth client. This one is a different type.")
    config.CLIENT_SECRET_PATH.write_bytes(raw)
    return {"ok": True}


@app.post("/api/connect")
def connect():
    s = state()
    if s.connecting:
        return {"ok": True}
    s.connecting = True

    def run():
        try:
            creds = youtube.connect_interactive()
            yt = youtube.YouTube(youtube.build_service(creds), s.db)
            s._check_yt = None
            before = s.channel
            s.channel = yt.channel()
            s.db.set("channel", s.channel)
            if s.channel:
                s.log.add(f"Connected to YouTube channel \"{s.channel['title']}\".")
            else:
                s.log.add("Connected, but this Google account has no YouTube channel yet. Create one at youtube.com first.", "warn")
            if s.pipeline.phase == "signin":
                s.pipeline.phase = "idle"
            same = s.channel and (not before or before.get("id") == s.channel["id"])
            if same and s.db.get("running") and s.db.counts()["total"]:
                s.log.add("Signed in again. Carrying on.")
                start_all(s)
        except Exception as e:
            s.log.add(f"YouTube login didn't finish: {e}", "error")
        finally:
            s.connecting = False

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


@app.post("/api/pick-folder")
def pick_folder():
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="Choose your Google Takeout folder")
        root.destroy()
    except Exception:
        raise HTTPException(501, "Folder picker isn't available. Paste the folder path instead.")
    return {"path": path or None}


class ScanBody(BaseModel):
    path: str


@app.post("/api/scan")
def scan(body: ScanBody):
    s = state()
    root = Path(body.path.strip().strip('"'))
    if not root.is_dir():
        raise HTTPException(400, "That folder doesn't exist.")
    if s.scan["running"]:
        return {"ok": True}
    s.db.set("takeout_root", str(root))
    run_scan(s, root)
    return {"ok": True}


def run_scan(s: State, root: Path) -> None:
    s.scan = {"running": True, "message": "Reading the Takeout files…", "stats": None}

    def run():
        try:
            s.scan["message"] = "Finding videos and reading their dates…"
            videos, stats = takeout.scan(root)
            s.scan["message"] = "Looking up places…"
            with_gps = [v for v in videos if v.latitude is not None]
            names = places.place_names([(v.latitude, v.longitude) for v in with_gps])
            lookup = {v.key: n for v, n in zip(with_gps, names)}
            new = s.db.upsert_scan(videos, [lookup.get(v.key) for v in videos])
            stats.update(videos=len(videos), new=new, with_place=len(with_gps))
            s.scan = {"running": False, "message": None, "stats": stats}
            s.log.add(f"Found {len(videos)} videos ({new} new). Skipped {stats['motion_photos']} motion-photo clip{'s' if stats['motion_photos'] != 1 else ''}.")
        except Exception as e:
            s.scan = {"running": False, "message": None, "stats": None, "error": str(e)}
            s.log.add(f"Scan failed: {e}", "error")
        finally:
            if s.db.get("running") and s.db.get("auto_delete", True) and not DEMO:
                s.deleter.request("open")
                s.deleter.request("delete")

    threading.Thread(target=run, daemon=True).start()


@app.get("/api/videos")
def videos():
    rows = state().db.all("""SELECT key, filename, size, taken_at, place, duration, keep, state,
                             youtube_id, error FROM videos ORDER BY taken_at DESC""")
    return rows


class KeepBody(BaseModel):
    keys: list[str]
    keep: bool


@app.post("/api/keep")
def keep(body: KeepBody):
    s = state()
    with s.db.lock:
        for k in body.keys:
            s.db.conn.execute("UPDATE videos SET keep=? WHERE key=?", (1 if body.keep else 0, k))
        s.db.conn.commit()
    return {"ok": True}


class SettingBody(BaseModel):
    auto_delete: bool


@app.post("/api/settings")
def settings(body: SettingBody):
    s = state()
    s.db.set("auto_delete", body.auto_delete)
    if not body.auto_delete:
        s.deleter.stop()
    return {"ok": True}


VIDEO_TYPES = {".mov": "video/mp4", ".m4v": "video/mp4", ".mp4": "video/mp4", ".webm": "video/webm"}


@app.get("/media/{key}")
def media(key: str):
    row = state().db.video(key)
    if not row or not takeout.source_exists(row["path"]):
        raise HTTPException(404)
    inside = takeout.split_source(row["path"])
    if inside:
        zpath, member = inside

        def chunks():
            with zipfile.ZipFile(zpath) as zf, zf.open(member) as f:
                while block := f.read(1024 * 1024):
                    yield block

        return StreamingResponse(chunks(), media_type=VIDEO_TYPES.get(Path(member).suffix.lower(), "application/octet-stream"))
    path = Path(row["path"])
    return FileResponse(path, media_type=VIDEO_TYPES.get(path.suffix.lower(), "application/octet-stream"))


@app.post("/api/start")
def start():
    s = state()
    if not DEMO and not config.TOKEN_PATH.exists():
        raise HTTPException(400, "Connect YouTube first.")
    if not s.db.counts()["total"]:
        raise HTTPException(400, "Scan your Takeout folder first.")
    s.db.set("running", True)
    start_all(s)
    return {"ok": True}


def retry_failed_uploads(db) -> None:
    """Nothing is removed from Photos until its upload is checked, so failed uploads are safe to try again."""
    db.execute("UPDATE videos SET state='pending', error=NULL "
               "WHERE state='failed' AND youtube_id IS NULL AND error LIKE 'Upload failed:%'")


def start_all(s: State, remove: bool = True) -> None:
    retry_failed_uploads(s.db)
    s.pipeline.start()
    s.db.execute("UPDATE videos SET delete_attempts=0 WHERE state='verified'")
    if remove and s.db.get("auto_delete", True) and not DEMO:
        s.deleter.request("open")
        s.deleter.request("delete")


def resume_on_launch() -> None:
    """After a restart: fill in any missing Photos links from the Takeout, and carry on if it was running."""
    s = state()
    root = s.db.get("takeout_root")
    rescan = bool(root and Path(root).is_dir()
                  and s.db.one("SELECT 1 FROM videos WHERE photos_url IS NULL AND state<>'deleted'"))
    if rescan:
        s.log.add("Reading each video's Photos link from the Takeout.")
        run_scan(s, Path(root))
    if s.db.get("running") and (DEMO or config.TOKEN_PATH.exists()) and s.db.counts()["total"]:
        s.log.add("Picking up where it left off.")
        start_all(s, remove=not rescan)  # the scan starts removal once the links are back


@app.post("/api/stop")
def stop():
    s = state()
    s.db.set("running", False)
    s.pipeline.stop()
    s.deleter.stop()
    s.log.add("Stopping after the current step.")
    return {"ok": True}


@app.post("/api/photos/{action}")
def photos(action: str):
    s = state()
    if action not in {"open", "delete", "empty_trash"}:
        raise HTTPException(404)
    if DEMO:
        raise HTTPException(400, "Demo mode doesn't touch Google Photos.")
    if action == "delete":
        s.db.execute("UPDATE videos SET delete_attempts=0 WHERE state='verified'")
        s.deleter.request("open")
    s.deleter.request(action)
    return {"ok": True}


@app.post("/api/retry")
def retry():
    state().db.execute("UPDATE videos SET state='pending', error=NULL WHERE state='failed' AND youtube_id IS NULL")
    return {"ok": True}


def main():
    import socket

    import uvicorn

    url = f"http://localhost:{config.PORT}"
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", config.PORT)) == 0:
            print(f"\n  Photos to YouTube is already running at {url}\n")
            webbrowser.open(url)
            return
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    threading.Timer(2.0, resume_on_launch).start()
    print(f"\n  Photos to YouTube is running at {url}\n  Keep this window open. Close it to stop.\n")
    uvicorn.run(app, host="127.0.0.1", port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
