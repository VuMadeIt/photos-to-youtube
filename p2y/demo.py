"""Pretend YouTube for trying the app without an account (set P2Y_DEMO=1)."""
from __future__ import annotations

import time


class DemoYouTube:
    def __init__(self, db):
        self.db = db
        self.uploaded: dict[str, float] = {}

    def upload(self, path, title, description, recorded_at, on_progress=lambda sent: None) -> str:
        size = path.stat().st_size
        for i in range(1, 11):
            time.sleep(0.15)
            on_progress(size * i // 10)
        vid = f"demo{len(self.uploaded)}{int(time.time()) % 1000}"
        self.uploaded[vid] = time.time()
        return vid

    def playlist_id(self, title: str) -> str:
        row = self.db.one("SELECT playlist_id FROM playlists WHERE title=?", (title,))
        if row:
            return row["playlist_id"]
        pid = f"PLdemo{abs(hash(title)) % 10**8}"
        self.db.execute("INSERT OR REPLACE INTO playlists(title, playlist_id) VALUES(?, ?)", (title, pid))
        return pid

    def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        time.sleep(0.05)

    def statuses(self, ids):
        out = {}
        for vid in ids:
            rows = self.db.all("SELECT duration FROM videos WHERE youtube_id=?", (vid,))
            done = time.time() - self.uploaded.get(vid, 0) > 3
            out[vid] = {"upload_status": "processed" if done else "uploaded",
                        "duration": rows[0]["duration"] if rows else None, "restricted": False}
        return out
