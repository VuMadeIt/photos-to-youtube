"""Turn dates and GPS into playlist names and video titles."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def local_time(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()


def month_playlist(dt: datetime) -> str:
    return f"{dt.year}-{dt.month:02d} {MONTHS[dt.month - 1]}"


@lru_cache(maxsize=None)
def country_name(cc: str) -> str:
    try:
        import pycountry
        c = pycountry.countries.get(alpha_2=cc)
        if c:
            return getattr(c, "common_name", None) or c.name
    except Exception:
        pass
    return cc


def place_names(coords: list[tuple[float, float]]) -> list[str]:
    """Nearest town or city for each (lat, lon), e.g. 'Toronto, Canada'. Runs offline."""
    if not coords:
        return []
    import reverse_geocoder as rg
    results = rg.search(coords, mode=1, verbose=False)
    return [f"{r['name']}, {country_name(r['cc'])}" for r in results]


def video_title(dt: datetime, place: str | None) -> str:
    hour = dt.strftime("%I").lstrip("0") or "12"
    stamp = f"{dt:%Y-%m-%d} {hour}:{dt:%M} {dt:%p}"
    title = f"{stamp} · {place.split(',')[0]}" if place else stamp
    return title.replace("<", "").replace(">", "")[:100]


def video_description(filename: str, dt: datetime, place: str | None, albums: list[str]) -> str:
    lines = [f"Original file: {filename}", f"Recorded: {dt:%A, %B %d, %Y at %H:%M}"]
    if place:
        lines.append(f"Place: {place}")
    if albums:
        lines.append("Albums: " + ", ".join(albums))
    lines.append("Moved from Google Photos.")
    return "\n".join(lines).replace("<", "").replace(">", "")
