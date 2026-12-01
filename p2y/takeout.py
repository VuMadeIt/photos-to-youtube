"""Find every real video in a Google Takeout export of Google Photos."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

VIDEO_EXTS = {
    ".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".avi", ".mkv", ".webm",
    ".mts", ".m2ts", ".wmv", ".mpg", ".mpeg", ".flv",
}
# Pixel motion photo clips come out of Takeout as .MP files.
MOTION_ONLY_EXTS = {".mp"}
IMAGE_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".dng", ".webp", ".raw"}
MOTION_PHOTO_MAX_SECONDS = 5.0

_NUMBERED = re.compile(r"^(?P<base>.*?)(?P<num>\(\d+\))$")
_EDITED = re.compile(r"-(edited|bearbeitet|modifié|editado)$", re.IGNORECASE)
# Videos inside a Takeout zip are referenced as "<zip path>::<member>" and only unpacked one at a time to upload.
ZIP_SEP = "::"


@dataclass
class TakeoutVideo:
    path: Path | str
    filename: str
    size: int
    taken_at: datetime | None = None
    latitude: float | None = None
    longitude: float | None = None
    duration: float | None = None
    albums: list[str] = field(default_factory=list)
    folder: str = ""
    photos_url: str | None = None

    @property
    def key(self) -> str:
        stamp = int(self.taken_at.timestamp()) if self.taken_at else 0
        raw = f"{self.filename.lower()}|{self.size}|{stamp}"
        return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _json_base(json_name: str) -> str:
    """'IMG_1.MOV.supplemental-metadata(1).json' -> ('IMG_1.MOV', '(1)') style base, minus the suffixes."""
    base = json_name[: -len(".json")]
    num = ""
    m = _NUMBERED.match(base)
    if m:
        base, num = m.group("base"), m.group("num")
    # Takeout truncates long names, so '.supplemental-metadata' may be cut anywhere.
    dot = base.rfind(".")
    if dot != -1:
        tail = base[dot + 1:].lower()
        if tail and "supplemental-metadata".startswith(tail):
            base = base[:dot]
    return base + num


def _normalise_media_name(name: str) -> str:
    """'IMG_1(1).MOV' -> 'IMG_1.MOV(1)' to match how Takeout numbers sidecars."""
    stem, ext = Path(name).stem, Path(name).suffix
    m = _NUMBERED.match(stem)
    if m:
        return f"{m.group('base')}{ext}{m.group('num')}"
    return name


def find_sidecar(media: Path, jsons: dict[str, Path]) -> Path | None:
    """Pick the JSON metadata file Takeout wrote for this media file."""
    name = media.name
    stem, ext = media.stem, media.suffix
    candidates = [_normalise_media_name(name), name]
    unedited = _EDITED.sub("", stem)
    if unedited != stem:
        candidates.append(unedited + ext)
    for cand in candidates:
        if cand in jsons:
            return jsons[cand]
    # Truncated sidecar names: take the longest JSON base that prefixes the media name.
    best: tuple[int, Path] | None = None
    norm = _normalise_media_name(name)
    for base, path in jsons.items():
        if len(base) < 8:
            continue
        for target in (norm, name, unedited + ext):
            if target.startswith(base) and (best is None or len(base) > best[0]):
                best = (len(base), path)
    return best[1] if best else None


def _coords(meta: dict) -> tuple[float | None, float | None]:
    for key in ("geoData", "geoDataExif"):
        geo = meta.get(key) or {}
        lat, lon = geo.get("latitude"), geo.get("longitude")
        if lat is not None and lon is not None and (abs(lat) > 1e-6 or abs(lon) > 1e-6):
            return float(lat), float(lon)
    return None, None


def _taken_at(meta: dict) -> datetime | None:
    for key in ("photoTakenTime", "creationTime"):
        ts = (meta.get(key) or {}).get("timestamp")
        if ts:
            try:
                return datetime.fromtimestamp(int(ts), tz=timezone.utc)
            except (ValueError, OverflowError, OSError):
                continue
    return None


def read_duration(path: Path) -> float | None:
    try:
        from hachoir.metadata import extractMetadata
        from hachoir.parser import createParser
    except ImportError:
        return None
    try:
        parser = createParser(str(path))
        if not parser:
            return None
        with parser:
            meta = extractMetadata(parser)
        if meta and meta.has("duration"):
            return meta.get("duration").total_seconds()
    except Exception:
        return None
    return None


def _album_name(folder: str) -> str | None:
    name = PurePosixPath(folder).name
    if re.fullmatch(r"Photos from \d{4}", name) or name in {"Google Photos", "Google Foto", "Takeout"}:
        return None
    return name


def split_source(source: str) -> tuple[Path, str] | None:
    """(zip path, member) for a video that lives inside a zip, else None."""
    if ZIP_SEP in source:
        zpath, member = source.split(ZIP_SEP, 1)
        return Path(zpath), member
    return None


def source_exists(source: str) -> bool:
    inside = split_source(source)
    if not inside:
        return Path(source).exists()
    zpath, member = inside
    if not zpath.exists():
        return False
    with zipfile.ZipFile(zpath) as zf:
        try:
            zf.getinfo(member)
        except KeyError:
            return False
    return True


@contextmanager
def staged(source: str, staging_dir: Path):
    """Yield a real file for this video, unpacking it from its zip first (and removing it afterwards)."""
    inside = split_source(source)
    if not inside:
        yield Path(source)
        return
    zpath, member = inside
    shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    suffix = PurePosixPath(member).suffix.lower()
    dest = staging_dir / f"video{suffix if suffix in VIDEO_EXTS else ''}"
    try:
        with zipfile.ZipFile(zpath) as zf, zf.open(member) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        yield dest
    finally:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass  # still held open (Windows); the next staged() clears the folder


@dataclass
class _Entry:
    name: str
    folder: str
    size: int
    mtime: float
    source: str
    zf: zipfile.ZipFile | None = None
    member: str | None = None

    @property
    def suffix(self) -> str:
        return Path(self.name).suffix

    @property
    def stem(self) -> str:
        return Path(self.name).stem

    def read_bytes(self) -> bytes:
        if self.zf:
            return self.zf.read(self.member)
        return Path(self.source).read_bytes()


def _entries(root: Path, zips: list[zipfile.ZipFile]):
    has_zips = any(root.glob("*.zip"))
    for p in root.rglob("*"):
        old_unzip = has_zips and p.relative_to(root).parts[0] == "extracted"
        if p.is_file() and p.suffix.lower() != ".zip" and not old_unzip:
            st = p.stat()
            yield _Entry(p.name, p.parent.relative_to(root).as_posix(), st.st_size, st.st_mtime, str(p))
    for zpath in sorted(root.glob("*.zip")):
        zf = zipfile.ZipFile(zpath)
        zips.append(zf)
        for info in zf.infolist():
            if info.is_dir():
                continue
            member = PurePosixPath(info.filename)
            try:
                mtime = datetime(*info.date_time).timestamp()
            except (ValueError, OverflowError):
                mtime = 0
            yield _Entry(member.name, member.parent.as_posix(), info.file_size, mtime,
                         f"{zpath}{ZIP_SEP}{info.filename}", zf, info.filename)


def _read_sidecar(entry: _Entry) -> dict:
    try:
        return json.loads(entry.read_bytes().decode("utf-8"))
    except (OSError, ValueError, KeyError):
        return {}


def _probe(entry: _Entry, probe_duration) -> float | None:
    if not entry.zf:
        return probe_duration(Path(entry.source))
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / entry.name
        with entry.zf.open(entry.member) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        return probe_duration(dest)


def scan(root: Path, probe_duration=read_duration) -> tuple[list[TakeoutVideo], dict]:
    """Walk a Takeout folder (plain files and/or the zips themselves) and return unique real videos plus scan stats.
    Videos in zips aren't unpacked; their length is measured when they're uploaded."""
    root = Path(root)
    stats = {"files": 0, "motion_photos": 0, "duplicates": 0}
    zips: list[zipfile.ZipFile] = []
    try:
        return _scan(root, probe_duration, stats, zips)
    finally:
        for zf in zips:
            zf.close()


def _scan(root, probe_duration, stats, zips):
    # Group by folder inside the export, so a video and its sidecar match even if Takeout split them across zips.
    by_dir: dict[str, list[_Entry]] = {}
    for e in _entries(root, zips):
        if e.folder == "extracted" or e.folder.startswith("extracted/"):
            continue
        by_dir.setdefault(e.folder, []).append(e)

    found: dict[str, TakeoutVideo] = {}
    for folder, files in by_dir.items():
        jsons = {_json_base(f.name): f for f in files if f.suffix.lower() == ".json"}
        image_stems = {f.stem.lower() for f in files if f.suffix.lower() in IMAGE_EXTS}
        album = _album_name(folder)
        for f in files:
            ext = f.suffix.lower()
            if ext in MOTION_ONLY_EXTS:
                stats["motion_photos"] += 1
                continue
            if ext not in VIDEO_EXTS:
                continue
            stats["files"] += 1
            has_photo = f.stem.lower() in image_stems
            duration = _probe(f, probe_duration) if has_photo or not f.zf else None
            if has_photo and (duration is None or duration <= MOTION_PHOTO_MAX_SECONDS):
                stats["motion_photos"] += 1
                continue
            sidecar = find_sidecar(Path(f.name), jsons)
            meta = _read_sidecar(sidecar) if sidecar else {}
            lat, lon = _coords(meta)
            taken = _taken_at(meta)
            if taken is None:
                taken = datetime.fromtimestamp(f.mtime, tz=timezone.utc)
            original = meta.get("title") or f.name
            url = meta.get("url")
            video = TakeoutVideo(
                path=f.source if f.zf else Path(f.source), filename=original, size=f.size, taken_at=taken,
                latitude=lat, longitude=lon, duration=duration, folder=folder,
                photos_url=url if isinstance(url, str) and "/photo/" in url else None,
            )
            existing = found.get(video.key)
            if existing:
                stats["duplicates"] += 1
                existing.photos_url = existing.photos_url or video.photos_url
                if album and album not in existing.albums:
                    existing.albums.append(album)
                if _album_name(existing.folder) and not album:
                    existing.path, existing.folder = video.path, folder
                    existing.duration = existing.duration or duration
                continue
            if album:
                video.albums.append(album)
            found[video.key] = video
    videos = sorted(found.values(), key=lambda v: v.taken_at or datetime.min.replace(tzinfo=timezone.utc))
    return videos, stats
