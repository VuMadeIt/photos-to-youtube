"""SQLite state so the job can stop and pick up where it left off."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL,
    taken_at INTEGER,
    lat REAL,
    lon REAL,
    duration REAL,
    albums TEXT DEFAULT '[]',
    place TEXT,
    keep INTEGER DEFAULT 0,
    state TEXT DEFAULT 'pending',
    youtube_id TEXT,
    yt_duration REAL,
    error TEXT,
    uploaded_bytes INTEGER DEFAULT 0,
    delete_attempts INTEGER DEFAULT 0,
    photos_url TEXT
);
CREATE TABLE IF NOT EXISTS playlists (
    title TEXT PRIMARY KEY,
    playlist_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playlist_items (
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    PRIMARY KEY (key, title)
);
CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""

# pending -> uploading -> uploaded -> verified -> deleted
# side exits: failed, restricted (blocked or claimed region lock), rejected (YouTube refused it)
# Takeout puts videos that were already in the Photos bin in a Bin (or Trash) folder.
IN_BIN = ("(REPLACE(path, '\\', '/') LIKE '%/Google Photos/Bin/%'"
          " OR REPLACE(path, '\\', '/') LIKE '%/Google Photos/Trash/%')")
STATES = ("pending", "uploading", "uploaded", "verified", "deleted", "failed", "restricted", "rejected")


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(videos)")}
            if "photos_url" not in cols:
                self.conn.execute("ALTER TABLE videos ADD COLUMN photos_url TEXT")
            self.conn.execute("UPDATE videos SET state='pending', uploaded_bytes=0 WHERE state='uploading'")
            self.conn.commit()

    def execute(self, sql: str, params=()):
        with self.lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def all(self, sql: str, params=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params=()) -> dict | None:
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def get(self, k: str, default=None):
        row = self.one("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(row["v"]) if row else default

    def set(self, k: str, v) -> None:
        self.execute("INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    def upsert_scan(self, videos, places: list[str | None]) -> int:
        """Add newly found videos; keep progress on ones already known. Returns how many are new."""
        new = 0
        with self.lock:
            known = {r[0] for r in self.conn.execute("SELECT key FROM videos")}
            for v, place in zip(videos, places):
                if v.key in known:
                    self.conn.execute("UPDATE videos SET path=?, photos_url=COALESCE(?, photos_url) WHERE key=?",
                                      (str(v.path), v.photos_url, v.key))
                    continue
                self.conn.execute(
                    """INSERT INTO videos(key, path, filename, size, taken_at, lat, lon, duration, albums, place, photos_url)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (v.key, str(v.path), v.filename, v.size,
                     int(v.taken_at.timestamp()) if v.taken_at else None,
                     v.latitude, v.longitude, v.duration, json.dumps(v.albums), place,
                     getattr(v, "photos_url", None)),
                )
                new += 1
            self.conn.commit()
        return new

    def video(self, key: str) -> dict | None:
        return self.one("SELECT * FROM videos WHERE key=?", (key,))

    def update(self, key: str, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE videos SET {cols} WHERE key=?", (*fields.values(), key))

    def counts(self) -> dict:
        rows = self.all("SELECT state, keep, COUNT(*) n, COALESCE(SUM(size),0) bytes FROM videos GROUP BY state, keep")
        out = {s: 0 for s in STATES}
        out.update(total=0, keep=0, total_bytes=0, freed_bytes=0)
        for r in rows:
            out[r["state"]] += r["n"]
            out["total"] += r["n"]
            out["total_bytes"] += r["bytes"]
            if r["keep"]:
                out["keep"] += r["n"]
            if r["state"] == "deleted":
                out["freed_bytes"] += r["bytes"]
        return out
