from datetime import datetime, timezone
from pathlib import Path

import pytest

from p2y.db import DB
from p2y.pipeline import ActivityLog, Pipeline, durations_match
from p2y.takeout import TakeoutVideo
from p2y.youtube import QuotaExceeded, next_quota_reset, parse_iso_duration


class FakeYT:
    def __init__(self, upload_limit=99, playlist_limit=999):
        self.uploads = {}
        self.playlists = {}
        self.items = []
        self.upload_limit = upload_limit
        self.playlist_limit = playlist_limit
        self.remote = {}

    def upload(self, path, title, desc, dt, on_progress):
        if len(self.uploads) >= self.upload_limit:
            raise QuotaExceeded("uploadLimitExceeded")
        vid = f"yt{len(self.uploads)}"
        self.uploads[vid] = {"title": title, "desc": desc, "path": path}
        on_progress(path.stat().st_size)
        return vid

    def playlist_id(self, title):
        return self.playlists.setdefault(title, f"pl{len(self.playlists)}")

    def add_to_playlist(self, pid, vid):
        if len(self.items) >= self.playlist_limit:
            raise QuotaExceeded("quotaExceeded")
        self.items.append((pid, vid))

    def statuses(self, ids):
        return {i: self.remote.get(i, {"upload_status": "uploaded"}) for i in ids}


def _setup(tmp_path, n=2, place="Toronto, Canada"):
    db = DB(tmp_path / "db.sqlite")
    vids = []
    for i in range(n):
        p = tmp_path / f"v{i}.mp4"
        p.write_bytes(b"\0" * 10)
        vids.append(TakeoutVideo(path=p, filename=p.name, size=10, duration=30.0,
                                 taken_at=datetime(2023, 7, 14 + i, 12, tzinfo=timezone.utc)))
    db.upsert_scan(vids, [place] * n)
    return db, vids


def _pipe(db, yt):
    return Pipeline(db, lambda: yt, ActivityLog(), sleep=lambda s: None)


def test_upload_organize_verify(tmp_path):
    db, vids = _setup(tmp_path)
    yt = FakeYT()
    pipe = _pipe(db, yt)
    pipe._last_verify = 1e18
    assert pipe.step(yt) is True and pipe.step(yt) is True
    assert len(yt.uploads) == 2
    assert set(yt.playlists) == {"2023-07 July", "Toronto, Canada"}
    assert len(yt.items) == 4
    assert all("Toronto" in u["title"] for u in yt.uploads.values())

    yt.remote = {"yt0": {"upload_status": "processed", "duration": 30.0},
                 "yt1": {"upload_status": "processed", "duration": 30.0, "restricted": True}}
    pipe.verify(yt)
    states = {r["key"]: r["state"] for r in db.all("SELECT key, state FROM videos")}
    assert states[vids[0].key] == "verified"
    assert states[vids[1].key] == "restricted"
    pipe._last_verify = 1e18
    assert pipe.step(yt) == "done"


def test_quota_pauses_and_resumes(tmp_path):
    db, vids = _setup(tmp_path, n=3)
    yt = FakeYT(upload_limit=1)
    pipe = _pipe(db, yt)
    pipe._last_verify = 1e18
    pipe.step(yt)
    with pytest.raises(QuotaExceeded):
        pipe.step(yt)
    assert db.counts()["pending"] == 2
    yt.upload_limit = 99
    pipe.step(yt)
    pipe.step(yt)
    assert db.counts()["uploaded"] == 3


def test_playlist_quota_finishes_later(tmp_path):
    db, vids = _setup(tmp_path, n=1)
    yt = FakeYT(playlist_limit=1)
    pipe = _pipe(db, yt)
    pipe._last_verify = 1e18
    with pytest.raises(QuotaExceeded):
        pipe.step(yt)
    assert db.counts()["uploaded"] == 1
    yt.playlist_limit = 99
    assert pipe.step(yt) is True
    assert len(yt.items) == 2


def test_length_mismatch_and_rejection(tmp_path):
    db, vids = _setup(tmp_path)
    yt = FakeYT()
    pipe = _pipe(db, yt)
    pipe._last_verify = 1e18
    pipe.step(yt); pipe.step(yt)
    yt.remote = {"yt0": {"upload_status": "processed", "duration": 12.0},
                 "yt1": {"upload_status": "rejected", "rejection": "duplicate"}}
    pipe.verify(yt)
    rows = {r["key"]: r for r in db.all("SELECT * FROM videos")}
    assert rows[vids[0].key]["state"] == "failed"
    assert rows[vids[1].key]["state"] == "rejected"
    assert "duplicate" in rows[vids[1].key]["error"]


def test_missing_file_fails(tmp_path):
    db, vids = _setup(tmp_path, n=1)
    vids[0].path.unlink()
    yt = FakeYT()
    pipe = _pipe(db, yt)
    pipe._last_verify = 1e18
    pipe.step(yt)
    assert db.counts()["failed"] == 1 and not yt.uploads


def test_helpers():
    assert parse_iso_duration("PT1H2M3S") == 3723
    assert parse_iso_duration("PT45S") == 45
    assert parse_iso_duration("P0D") == 0
    assert durations_match(30, 31) and not durations_match(30, 20)
    assert not durations_match(None, 30) and not durations_match(30, None)
    reset = next_quota_reset(datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc))
    assert reset.hour == 0 and reset.day == 2


def test_upload_from_zip_unpacks_one_at_a_time(tmp_path, monkeypatch):
    import zipfile
    from p2y import takeout
    zpath = tmp_path / "takeout-001.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Takeout/Google Photos/a.mp4", b"\0" * 10)
    db = DB(tmp_path / "db.sqlite")
    v = TakeoutVideo(path=f"{zpath}::Takeout/Google Photos/a.mp4", filename="a.mp4", size=10,
                     taken_at=datetime(2023, 7, 14, tzinfo=timezone.utc))
    db.upsert_scan([v], [None])
    monkeypatch.setattr(takeout, "read_duration", lambda p: 30.0)
    yt = FakeYT()
    pipe = Pipeline(db, lambda: yt, ActivityLog(), sleep=lambda s: None, staging_dir=tmp_path / "staging")
    pipe.upload_one(yt, db.video(v.key))
    row = db.video(v.key)
    assert row["state"] == "uploaded" and row["duration"] == 30.0
    assert not (tmp_path / "staging" / "a.mp4").exists()


def test_expired_signin_pauses_instead_of_failing_everything(tmp_path):
    from google.auth.exceptions import RefreshError

    db, vids = _setup(tmp_path, n=3)
    yt = FakeYT()

    def expired(*a, **k):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    yt.upload = expired
    signed_out = []
    pipe = Pipeline(db, lambda: yt, ActivityLog(), sleep=lambda s: None, on_signed_out=lambda: signed_out.append(1))
    pipe._last_verify = 1e18
    pipe.run()
    assert db.counts()["pending"] == 3 and not db.counts().get("failed")
    assert pipe.phase == "signin" and signed_out


def test_signed_out_at_start_asks_to_sign_in(tmp_path):
    from p2y.youtube import NotConnected

    db, _ = _setup(tmp_path, n=1)

    def factory():
        raise NotConnected("Connect your YouTube account first.")

    pipe = Pipeline(db, factory, ActivityLog(), sleep=lambda s: None)
    pipe.run()
    assert pipe.phase == "signin" and db.counts()["pending"] == 1
