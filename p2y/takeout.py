"""Find every real video in a Google Takeout export of Google Photos."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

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


@dataclass
class TakeoutVideo:
    path: Path
    filename: str
    size: int
    taken_at: datetime | None = None
    latitude: float | None = None
    longitude: float | None = None
    duration: float | None = None
    albums: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        stamp = int(self.taken_at.timestamp()) if self.taken_at else 0
        raw = f"{self.filename.lower()}|{self.size}|{stamp}"
        return hashlib.sha1(raw.encode()).hexdigest()[:16]


def extract_zips(root: Path) -> list[Path]:
    return extract_zips_with_progress(root, lambda message: None)


def extract_zips_with_progress(root: Path, report) -> list[Path]:
    """Unpack any Takeout .zip files sitting in root so they can be scanned."""
    done = []
    for zpath in sorted(root.glob("*.zip")):
        target = root / "extracted" / zpath.stem
        marker = target / ".extracted"
        if marker.exists():
            continue
        target.mkdir(parents=True, exist_ok=True)
        report(f"Unzipping {zpath.name}…")
        with zipfile.ZipFile(zpath) as zf:
            zf.extractall(target)
        marker.touch()
        done.append(zpath)
    return done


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


def _read_sidecar(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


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


def _album_name(folder: Path) -> str | None:
    name = folder.name
    if re.fullmatch(r"Photos from \d{4}", name) or name in {"Google Photos", "Google Foto", "Takeout"}:
        return None
    return name


def scan(root: Path, probe_duration=read_duration) -> tuple[list[TakeoutVideo], dict]:
    """Walk a Takeout folder and return unique real videos plus scan stats."""
    root = Path(root)
    stats = {"files": 0, "motion_photos": 0, "duplicates": 0}
    by_dir: dict[Path, list[Path]] = {}
    for p in root.rglob("*"):
        if p.is_file():
            by_dir.setdefault(p.parent, []).append(p)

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
            duration = probe_duration(f)
            if f.stem.lower() in image_stems and (duration is None or duration <= MOTION_PHOTO_MAX_SECONDS):
                stats["motion_photos"] += 1
                continue
            sidecar = find_sidecar(f, jsons)
            meta = _read_sidecar(sidecar) if sidecar else {}
            lat, lon = _coords(meta)
            taken = _taken_at(meta)
            if taken is None:
                taken = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
            original = meta.get("title") or f.name
            video = TakeoutVideo(
                path=f, filename=original, size=f.stat().st_size, taken_at=taken,
                latitude=lat, longitude=lon, duration=duration,
            )
            existing = found.get(video.key)
            if existing:
                stats["duplicates"] += 1
                if album and album not in existing.albums:
                    existing.albums.append(album)
                if _album_name(existing.path.parent) and not album:
                    existing.path = f
                continue
            if album:
                video.albums.append(album)
            found[video.key] = video
    videos = sorted(found.values(), key=lambda v: v.taken_at or datetime.min.replace(tzinfo=timezone.utc))
    return videos, stats
