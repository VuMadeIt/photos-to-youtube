"""Background job: upload every video, sort it into playlists, then confirm YouTube has it."""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from . import config, places, takeout
from .db import IN_BIN
from .youtube import NotConnected, QuotaExceeded, is_signin_expired

VERIFY_EVERY = 45


def durations_match(local: float | None, remote: float | None) -> bool:
    if local is None or local <= 0 or remote is None:
        return False
    return abs(local - remote) <= max(2.0, local * 0.02)


class ActivityLog:
    def __init__(self, path: Path | None = None, size: int = 200):
        self.items: deque = deque(maxlen=size)
        self.path = path
        self.lock = threading.Lock()

    def add(self, text: str, level: str = "info") -> None:
        entry = {"t": time.time(), "text": text, "level": level}
        with self.lock:
            self.items.append(entry)
            if self.path:
                try:
                    with self.path.open("a", encoding="utf-8") as f:
                        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{level}] {text}\n")
                except OSError:
                    pass

    def tail(self, n: int = 50) -> list[dict]:
        with self.lock:
            return list(self.items)[-n:]


class Pipeline:
    def __init__(self, db, youtube_factory, log: ActivityLog, on_verified=lambda: None, sleep=time.sleep,
                 staging_dir: Path | None = None, on_signed_out=lambda: None):
        self.db = db
        self.staging_dir = staging_dir or config.DATA_DIR / "staging"
        self.youtube_factory = youtube_factory
        self.log = log
        self.on_verified = on_verified
        self.on_signed_out = on_signed_out
        self.sleep = sleep
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.current: dict | None = None
        self.phase = "idle"
        self._last_verify = 0.0

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> None:
        if self.running:
            return
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run_safe, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_flag.set()
        if not self.running:
            self.phase = "stopped"

    def status(self) -> dict:
        return {
            "running": self.running,
            "phase": self.phase,
            "current": self.current,
            "paused_until": self.db.get("paused_until"),
        }

    def _wait(self, seconds: float) -> None:
        end = time.time() + seconds
        while not self.stop_flag.is_set() and time.time() < end:
            self.sleep(min(2.0, max(0.0, end - time.time())))

    def _run_safe(self) -> None:
        try:
            self.run()
        except Exception as e:  # keep the app alive and tell the user
            self.log.add(f"Stopped because of an error: {e}", "error")
        finally:
            if self.stop_flag.is_set():
                self.phase = "stopped"
            elif self.phase not in ("done", "signin"):
                self.phase = "idle"
            self.current = None

    def _pause_for_quota(self, reason: str) -> None:
        from .youtube import next_quota_reset

        until = next_quota_reset()
        self.db.set("paused_until", until.timestamp())
        local = until.astimezone()
        self.log.add(f"YouTube's daily limit reached ({reason}). Resuming automatically at {local:%a %H:%M}.", "warn")

    def _signed_out(self) -> None:
        self.phase = "signin"
        self.on_signed_out()
        self.log.add("Google signed the app out of YouTube. Click Sign in with Google and it carries on.", "warn")

    def run(self) -> None:
        try:
            yt = self.youtube_factory()
        except NotConnected:
            self._signed_out()
            return
        self.log.add("Started.")
        while not self.stop_flag.is_set():
            paused = self.db.get("paused_until")
            if paused and paused > time.time():
                self.phase = "paused"
                self._wait(min(60, paused - time.time()))
                continue
            if paused:
                self.db.set("paused_until", None)
            try:
                did_work = self.step(yt)
            except QuotaExceeded as e:
                self._pause_for_quota(str(e))
                continue
            except Exception as e:
                if not is_signin_expired(e):
                    raise
                self._signed_out()
                return
            if did_work == "done":
                self.phase = "done"
                problems = self.db.one("SELECT COUNT(*) n FROM videos WHERE state IN ('failed','restricted','rejected')")["n"]
                if problems:
                    self.log.add(f"Finished. {problems} video{'s need' if problems != 1 else ' needs'} a look under Problems.", "warn")
                else:
                    self.log.add("Every video is on YouTube and checked.")
                return
            if not did_work:
                self.phase = "waiting"
                self._wait(15)

    def step(self, yt):
        """Do one unit of work. Returns True if something happened, False to wait, 'done' when finished."""
        if time.time() - self._last_verify > VERIFY_EVERY:
            self._last_verify = time.time()
            if self.verify(yt):
                return True

        video = self.db.one(f"SELECT * FROM videos WHERE state='pending' ORDER BY {IN_BIN}, size DESC, taken_at LIMIT 1")
        if video:
            self.phase = "uploading"
            self.upload_one(yt, video)
            return True

        if self.organize_one(yt):
            return True

        waiting = self.db.one("SELECT COUNT(*) n FROM videos WHERE state='uploaded'")["n"]
        if waiting:
            self.phase = "processing"
            if time.time() - self._last_verify > 20:
                self._last_verify = time.time()
                return self.verify(yt)
            return False
        return "done"

    def playlists_for(self, video: dict) -> list[str]:
        dt = places.local_time(video["taken_at"]) if video["taken_at"] else None
        names = []
        if dt:
            names.append(places.month_playlist(dt))
        if video["place"]:
            names.append(video["place"])
        return names

    def upload_one(self, yt, video: dict) -> None:
        key = video["key"]
        if not takeout.source_exists(video["path"]):
            self.db.update(key, state="failed", error="File is missing from the Takeout folder.")
            self.log.add(f"{video['filename']}: file missing, skipped.", "error")
            return
        dt = places.local_time(video["taken_at"]) if video["taken_at"] else None
        albums = json.loads(video["albums"] or "[]")
        title = places.video_title(dt, video["place"]) if dt else video["filename"]
        desc = places.video_description(video["filename"], dt, video["place"], albums) if dt else video["filename"]
        self.current = {"key": key, "filename": video["filename"], "size": video["size"], "sent": 0, "title": title}
        self.db.update(key, state="uploading", error=None)

        def progress(sent):
            if self.current:
                self.current["sent"] = sent

        try:
            with takeout.staged(video["path"], self.staging_dir) as path:
                if video["duration"] is None:
                    self.db.update(key, duration=takeout.read_duration(path))
                vid = yt.upload(path, title, desc, dt, on_progress=progress)
        except Exception as e:
            if isinstance(e, QuotaExceeded) or is_signin_expired(e):
                self.db.update(key, state="pending")
                self.current = None
                raise
            self.db.update(key, state="failed", error=f"Upload failed: {e}")
            self.log.add(f"{video['filename']}: upload failed ({e}).", "error")
            self.current = None
            return
        self.db.update(key, state="uploaded", youtube_id=vid, uploaded_bytes=video["size"])
        self.log.add(f"Uploaded {video['filename']} as \"{title}\".")
        self.current = None
        self._organize(yt, key, vid, self.playlists_for(video))

    def _organize(self, yt, key: str, vid: str, names: list[str]) -> None:
        done = {r["title"] for r in self.db.all("SELECT title FROM playlist_items WHERE key=?", (key,))}
        for name in names:
            if name in done:
                continue
            yt.add_to_playlist(yt.playlist_id(name), vid)
            self.db.execute("INSERT OR IGNORE INTO playlist_items(key, title) VALUES(?, ?)", (key, name))

    def organize_one(self, yt) -> bool:
        """Finish playlist adds that were cut off by the daily limit."""
        rows = self.db.all("""SELECT v.* FROM videos v WHERE v.youtube_id IS NOT NULL
                              AND v.state IN ('uploaded','verified','deleted','restricted')""")
        for video in rows:
            names = self.playlists_for(video)
            done = {r["title"] for r in self.db.all("SELECT title FROM playlist_items WHERE key=?", (video["key"],))}
            if set(names) - done:
                self.phase = "organizing"
                self._organize(yt, video["key"], video["youtube_id"], names)
                return True
        return False

    def verify(self, yt) -> bool:
        rows = self.db.all("SELECT * FROM videos WHERE state='uploaded'")
        if not rows:
            return False
        info = yt.statuses([r["youtube_id"] for r in rows])
        changed = False
        verified = 0
        for r in rows:
            s = info.get(r["youtube_id"], {})
            st = s.get("upload_status")
            if st == "processed":
                if s.get("restricted"):
                    self.db.update(r["key"], state="restricted", yt_duration=s.get("duration"),
                                   error="YouTube blocked or limited this video (likely music). Kept in Photos.")
                    self.log.add(f"{r['filename']}: limited by YouTube, will stay in Photos.", "warn")
                elif durations_match(r["duration"], s.get("duration")):
                    self.db.update(r["key"], state="verified", yt_duration=s.get("duration"), error=None)
                    verified += 1
                else:
                    error = (f"Length on YouTube ({s.get('duration')}s) doesn't match the file ({r['duration']:.0f}s)."
                             if r["duration"] else "Couldn't read this file's length to compare, so it stays in Photos.")
                    self.db.update(r["key"], state="failed", yt_duration=s.get("duration"), error=error)
                    self.log.add(f"{r['filename']}: length mismatch, kept in Photos.", "error")
                changed = True
            elif st in ("rejected", "failed", "deleted"):
                self.db.update(r["key"], state="rejected", error=f"YouTube refused it: {s.get('rejection') or st}.")
                self.log.add(f"{r['filename']}: YouTube refused it ({s.get('rejection') or st}). Kept in Photos.", "warn")
                changed = True
            elif st == "missing":
                self.db.update(r["key"], state="failed", error="Video is no longer on YouTube.")
                changed = True
        if verified:
            self.log.add(f"Checked {verified} video{'s' if verified != 1 else ''}: safe to remove from Photos.")
            self.on_verified()
        return changed
