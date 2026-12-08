from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from p2y import deleter
from p2y.app import app
from p2y.db import DB, IN_BIN
from p2y.pipeline import ActivityLog
from p2y.takeout import TakeoutVideo


def _video(name, day):
    return TakeoutVideo(path=Path(f"/t/{day}/{name}"), filename=name, size=5,
                        taken_at=datetime(2020, 1, day, tzinfo=timezone.utc))


def test_shared_file_names_wait_for_the_other_video(tmp_path, monkeypatch):
    monkeypatch.setattr(deleter.Deleter, "_loop", lambda self: None)
    db = DB(tmp_path / "x.db")
    a, b, c = _video("IMG_0001.MOV", 1), _video("img_0001.mov", 2), _video("IMG_0002.MOV", 3)
    db.upsert_scan([a, b, c], [None] * 3)
    for v in (a, c):
        db.update(v.key, state="verified", youtube_id="y" + v.key)
    d = deleter.Deleter(db, ActivityLog())
    assert d.next_to_remove()["key"] == c.key  # b isn't on YouTube yet, so a must wait
    db.update(c.key, state="deleted")
    db.update(b.key, state="verified", youtube_id="yb")
    assert d.next_to_remove()["key"] == a.key
    db.update(b.key, keep=1)
    assert d.next_to_remove() is None


def test_stop_drops_queued_removals(tmp_path, monkeypatch):
    monkeypatch.setattr(deleter.Deleter, "_loop", lambda self: None)
    d = deleter.Deleter(DB(tmp_path / "x.db"), ActivityLog())
    for job in ("open", "delete", "empty_trash", "delete"):
        d.request(job)
    d.stop()
    assert [d.jobs.get_nowait() for _ in range(d.jobs.qsize())] == ["open", "empty_trash"]


def test_only_local_app_requests():
    local = TestClient(app, base_url="http://localhost")
    assert local.post("/api/nope").status_code == 403
    assert local.post("/api/nope", headers={"X-P2Y": "1"}).status_code == 404
    assert TestClient(app, base_url="http://evil.example").get("/").status_code == 403


def test_stop_cancels_scheduled_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(deleter.Deleter, "_loop", lambda self: None)
    monkeypatch.setattr(deleter, "RETRY_CHECK_MIN", 0.002)
    d = deleter.Deleter(DB(tmp_path / "x.db"), ActivityLog())
    d._retry_later()
    assert d.state["retry_at"]
    d.stop()
    assert d.state["retry_at"] is None
    import time
    time.sleep(0.3)
    assert d.jobs.empty()


def test_retry_skips_when_auto_delete_off(tmp_path, monkeypatch):
    monkeypatch.setattr(deleter.Deleter, "_loop", lambda self: None)
    monkeypatch.setattr(deleter, "RETRY_CHECK_MIN", 0.002)
    db = DB(tmp_path / "x.db")
    d = deleter.Deleter(db, ActivityLog())
    d._retry_later()
    db.set("auto_delete", False)
    import time
    time.sleep(0.3)
    assert d.jobs.empty() and d.state["retry_at"] is None
    db.set("auto_delete", True)
    d._retry_later()
    time.sleep(0.3)
    assert d.jobs.get_nowait() == "delete"


def test_videos_already_in_the_photos_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(deleter.Deleter, "_loop", lambda self: None)
    db = DB(tmp_path / "x.db")
    binned = TakeoutVideo(path="C:\\t.zip::Takeout/Google Photos/Bin/IMG_1225.MOV", filename="IMG_1225.MOV", size=9)
    kept = _video("IMG_0001.MOV", 1)
    db.upsert_scan([binned, kept], [None] * 2)
    assert db.one(f"SELECT key FROM videos WHERE state='pending' ORDER BY {IN_BIN}, size DESC")["key"] == kept.key
    for v in (binned, kept):
        db.update(v.key, state="verified", youtube_id="y" + v.key)
    d = deleter.Deleter(db, ActivityLog())
    d.mark_already_binned()
    assert db.video(binned.key)["state"] == "deleted"
    assert d.next_to_remove()["key"] == kept.key


def test_failed_uploads_are_retried_on_start(tmp_path):
    from p2y.app import retry_failed_uploads

    db = DB(tmp_path / "x.db")
    expired, missing = _video("a.MOV", 1), _video("b.MOV", 2)
    db.upsert_scan([expired, missing], [None] * 2)
    db.update(expired.key, state="failed", error="Upload failed: ('invalid_grant: Token has been expired or revoked.')")
    db.update(missing.key, state="failed", error="File is missing from the Takeout folder.")
    retry_failed_uploads(db)
    assert db.video(expired.key)["state"] == "pending" and db.video(expired.key)["error"] is None
    assert db.video(missing.key)["state"] == "failed"


def test_closed_photos_window_reopens(tmp_path, monkeypatch):
    import time

    def closed(self):
        raise RuntimeError("Page.wait_for_timeout: Target page, context or browser has been closed")

    retries = []
    monkeypatch.setattr(deleter.Deleter, "_ensure_page", closed)
    monkeypatch.setattr(deleter.Deleter, "_retry_later", lambda self, minutes=None, reset_attempts=False: retries.append(minutes))
    d = deleter.Deleter(DB(tmp_path / "x.db"), ActivityLog())
    d.request("delete")
    for _ in range(50):
        if retries:
            break
        time.sleep(0.05)
    assert retries == [1] and not d.state["browser"]
