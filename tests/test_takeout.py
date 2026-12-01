import json
import os
import zipfile
from pathlib import Path

from p2y import takeout


def _meta(path: Path, title: str, ts: int, lat=0.0, lon=0.0):
    path.write_text(json.dumps({
        "title": title,
        "photoTakenTime": {"timestamp": str(ts)},
        "geoData": {"latitude": lat, "longitude": lon},
    }))


def _video(path: Path, size=1000):
    path.write_bytes(b"\0" * size)


def _durations(mapping):
    return lambda p: mapping.get(p.name, 30.0)


def test_basic_sidecar_and_location(tmp_path):
    year = tmp_path / "Takeout" / "Google Photos" / "Photos from 2023"
    year.mkdir(parents=True)
    _video(year / "VID_20230714.mp4")
    _meta(year / "VID_20230714.mp4.supplemental-metadata.json", "VID_20230714.mp4", 1689360000, 43.65, -79.38)
    videos, stats = takeout.scan(tmp_path, probe_duration=_durations({}))
    assert len(videos) == 1
    v = videos[0]
    assert v.latitude == 43.65 and v.longitude == -79.38
    assert int(v.taken_at.timestamp()) == 1689360000
    assert stats["files"] == 1


def test_truncated_and_numbered_sidecars(tmp_path):
    d = tmp_path / "Photos from 2022"
    d.mkdir()
    long_name = "PXL_20220101_123456789.TS.LS.mp4"
    _video(d / long_name)
    _meta(d / "PXL_20220101_123456789.TS.LS.mp4.supplemen.json", long_name, 1641040000, 1.0, 2.0)
    _video(d / "IMG_0001(1).MOV", size=2000)
    _meta(d / "IMG_0001.MOV.supplemental-metadata(1).json", "IMG_0001.MOV", 1641050000, 3.0, 4.0)
    _video(d / "IMG_0001.MOV", size=3000)
    _meta(d / "IMG_0001.MOV.supplemental-metadata.json", "IMG_0001.MOV", 1641060000, 5.0, 6.0)
    videos, _ = takeout.scan(tmp_path, probe_duration=_durations({}))
    by_path = {v.path.name: v for v in videos}
    assert by_path[long_name].latitude == 1.0
    assert by_path["IMG_0001(1).MOV"].latitude == 3.0
    assert by_path["IMG_0001.MOV"].latitude == 5.0


def test_edited_uses_original_sidecar(tmp_path):
    d = tmp_path / "Photos from 2021"
    d.mkdir()
    _video(d / "clip-edited.mp4")
    _meta(d / "clip.mp4.json", "clip.mp4", 1610000000, 7.0, 8.0)
    videos, _ = takeout.scan(tmp_path, probe_duration=_durations({}))
    assert videos[0].latitude == 7.0


def test_motion_photos_skipped(tmp_path):
    d = tmp_path / "Photos from 2020"
    d.mkdir()
    (d / "IMG_5.HEIC").write_bytes(b"x")
    _video(d / "IMG_5.MOV")
    (d / "PXL_1.MP").write_bytes(b"x")
    (d / "IMG_6.HEIC").write_bytes(b"x")
    _video(d / "IMG_6.MOV")  # long clip that happens to share a name: keep it
    videos, stats = takeout.scan(tmp_path, probe_duration=_durations({"IMG_5.MOV": 2.5, "IMG_6.MOV": 60}))
    assert [v.path.name for v in videos] == ["IMG_6.MOV"]
    assert stats["motion_photos"] == 2


def test_album_copies_are_deduped(tmp_path):
    year = tmp_path / "Photos from 2019"
    album = tmp_path / "Cottage Weekend"
    year.mkdir()
    album.mkdir()
    for d in (year, album):
        _video(d / "beach.mp4", size=4242)
        _meta(d / "beach.mp4.json", "beach.mp4", 1560000000)
    videos, stats = takeout.scan(tmp_path, probe_duration=_durations({}))
    assert len(videos) == 1
    assert videos[0].path.parent == year
    assert videos[0].albums == ["Cottage Weekend"]
    assert stats["duplicates"] == 1
    assert videos[0].latitude is None


def test_missing_sidecar_falls_back_to_mtime(tmp_path):
    _video(tmp_path / "lonely.mp4")
    os.utime(tmp_path / "lonely.mp4", (1500000000, 1500000000))
    videos, _ = takeout.scan(tmp_path, probe_duration=_durations({}))
    assert int(videos[0].taken_at.timestamp()) == 1500000000


def test_scans_zips_without_unpacking(tmp_path):
    folder = "Takeout/Google Photos/Photos from 2019"
    with zipfile.ZipFile(tmp_path / "takeout-001.zip", "w") as zf:
        zf.writestr(f"{folder}/clip.mp4", b"\0" * 50)
        zf.writestr(f"{folder}/IMG_9.HEIC", b"\0")
        zf.writestr(f"{folder}/IMG_9.MOV", b"\0" * 5)
    with zipfile.ZipFile(tmp_path / "takeout-002.zip", "w") as zf:
        zf.writestr(f"{folder}/clip.mp4.supplemental-metadata.json", json.dumps({
            "title": "clip.mp4", "photoTakenTime": {"timestamp": "1560000000"},
            "geoData": {"latitude": 43.65, "longitude": -79.38}}))
    videos, stats = takeout.scan(tmp_path, probe_duration=_durations({"IMG_9.MOV": 2.0}))
    assert not (tmp_path / "extracted").exists()
    assert stats["motion_photos"] == 1
    [v] = videos
    assert v.filename == "clip.mp4" and v.size == 50 and v.latitude == 43.65 and v.duration is None
    assert int(v.taken_at.timestamp()) == 1560000000
    assert takeout.source_exists(v.path)
    staging = tmp_path / "staging"
    with takeout.staged(v.path, staging) as f:
        assert f.read_bytes() == b"\0" * 50
    assert not any(staging.iterdir())


def test_staged_stays_inside_staging_dir(tmp_path):
    zpath = tmp_path / "t.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Takeout/..\\..\\evil.mp4", b"x")
    staging = tmp_path / "staging"
    with takeout.staged(f"{zpath}::Takeout/..\\..\\evil.mp4", staging) as f:
        assert f.parent == staging and f.name == "video.mp4"


def test_keeps_photos_link_from_sidecar(tmp_path):
    year = tmp_path / "Takeout" / "Google Photos" / "Photos from 2022"
    year.mkdir(parents=True)
    _video(year / "20220807_065156_99.mp4")
    (year / "20220807_065156_99.mp4.supplemental-metadata.json").write_text(json.dumps({
        "title": "20220807_065156_99.mp4", "photoTakenTime": {"timestamp": "1659869516"},
        "url": "https://photos.google.com/photo/AF1QipMYiy6",
    }))
    videos, _ = takeout.scan(tmp_path, probe_duration=_durations({}))
    assert videos[0].photos_url == "https://photos.google.com/photo/AF1QipMYiy6"
