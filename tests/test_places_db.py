from datetime import datetime, timezone
from pathlib import Path

from p2y import places
from p2y.db import DB
from p2y.takeout import TakeoutVideo


def test_month_and_title():
    dt = datetime(2023, 7, 14, 18, 5)
    assert places.month_playlist(dt) == "2023-07 July"
    assert places.video_title(dt, "Toronto, Canada") == "2023-07-14 6:05 PM · Toronto"
    assert places.video_title(datetime(2023, 1, 2, 0, 30), None) == "2023-01-02 12:30 AM"


def test_place_names_offline():
    names = places.place_names([(43.6532, -79.3832), (48.8566, 2.3522)])
    assert names == ["Toronto, Canada", "Paris, France"]


def test_upsert_keeps_progress(tmp_path):
    db = DB(tmp_path / "x.db")
    v = TakeoutVideo(path=Path("/a/b.mp4"), filename="b.mp4", size=5,
                     taken_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert db.upsert_scan([v], [None]) == 1
    db.update(v.key, state="verified", youtube_id="abc")
    v.path = Path("/new/b.mp4")
    assert db.upsert_scan([v], [None]) == 0
    row = db.video(v.key)
    assert row["state"] == "verified" and row["path"] == str(Path("/new/b.mp4"))
    assert db.counts()["verified"] == 1


def test_interrupted_upload_resets(tmp_path):
    db = DB(tmp_path / "x.db")
    v = TakeoutVideo(path=Path("/a.mp4"), filename="a.mp4", size=5)
    db.upsert_scan([v], [None])
    db.update(v.key, state="uploading", uploaded_bytes=3)
    db.conn.close()
    assert DB(tmp_path / "x.db").video(v.key)["state"] == "pending"
