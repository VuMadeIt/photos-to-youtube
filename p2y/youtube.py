"""YouTube Data API: login, unlisted uploads, playlists and processing checks."""
from __future__ import annotations

import json
import random
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config

RETRYABLE_STATUS = {500, 502, 503, 504}
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded", "rateLimitExceeded"}
CHUNK = 16 * 1024 * 1024


class QuotaExceeded(Exception):
    """YouTube's daily limit is used up; try again after the reset."""


class NotConnected(Exception):
    pass


def is_signin_expired(err: Exception) -> bool:
    """Google ended the login (it does this after 7 days while the OAuth key is in Testing)."""
    try:
        from google.auth.exceptions import RefreshError
    except ImportError:
        RefreshError = ()
    return isinstance(err, RefreshError) or "invalid_grant" in str(err)


def next_quota_reset(now: datetime | None = None) -> datetime:
    """YouTube quotas reset at midnight Pacific time."""
    pacific = ZoneInfo("America/Los_Angeles")
    now = (now or datetime.now(tz=pacific)).astimezone(pacific)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return tomorrow


def parse_iso_duration(value: str | None) -> float | None:
    if not value:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return float(((d * 24 + h) * 60 + mi) * 60 + s)


def error_reason(err) -> str:
    try:
        payload = json.loads(err.content.decode("utf-8"))
        errors = payload.get("error", {}).get("errors") or []
        if errors:
            return errors[0].get("reason", "")
        return payload.get("error", {}).get("status", "")
    except Exception:
        return ""


def load_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not config.TOKEN_PATH.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(config.TOKEN_PATH), config.YOUTUBE_SCOPES)
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            config.TOKEN_PATH.unlink(missing_ok=True)  # login expired, so the app asks to sign in again
            return None
        config.TOKEN_PATH.write_text(creds.to_json())
        return creds
    return None


def connect_interactive():
    """Open the Google consent screen in the browser and store the token."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not config.CLIENT_SECRET_PATH.exists():
        raise NotConnected("Add your client_secret.json first.")
    flow = InstalledAppFlow.from_client_secrets_file(str(config.CLIENT_SECRET_PATH), config.YOUTUBE_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True, prompt="consent",
                                  success_message="Connected. You can close this tab and go back to the app.")
    config.ensure_data_dir()
    config.TOKEN_PATH.write_text(creds.to_json())
    return creds


def build_service(creds=None):
    from googleapiclient.discovery import build

    creds = creds or load_credentials()
    if creds is None:
        raise NotConnected("Connect your YouTube account first.")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


class YouTube:
    def __init__(self, service, db, sleep=time.sleep):
        self.svc = service
        self.db = db
        self.sleep = sleep
        self._playlists_loaded = False

    def _call(self, request):
        from googleapiclient.errors import HttpError

        for attempt in range(6):
            try:
                return request.execute()
            except HttpError as e:
                reason = error_reason(e)
                if reason in QUOTA_REASONS and reason != "rateLimitExceeded":
                    raise QuotaExceeded(reason) from e
                if e.resp.status in RETRYABLE_STATUS or reason in ("rateLimitExceeded", "SERVICE_UNAVAILABLE"):
                    self.sleep(min(60, 2 ** attempt + random.random()))
                    continue
                raise
            except (ConnectionError, TimeoutError, OSError):
                self.sleep(min(60, 2 ** attempt + random.random()))
        return request.execute()

    def channel(self) -> dict | None:
        res = self._call(self.svc.channels().list(part="snippet", mine=True))
        items = res.get("items") or []
        if not items:
            return None
        snip = items[0]["snippet"]
        thumb = (snip.get("thumbnails", {}).get("default") or {}).get("url")
        return {"id": items[0]["id"], "title": snip.get("title"), "thumbnail": thumb}

    def upload(self, path: Path, title: str, description: str, recorded_at: datetime | None,
               on_progress=lambda sent: None) -> str:
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        body = {
            "snippet": {"title": title, "description": description, "categoryId": "22"},
            "status": {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False, "embeddable": True},
        }
        if recorded_at:
            body["recordingDetails"] = {"recordingDate": recorded_at.astimezone().isoformat()}
        media = MediaFileUpload(str(path), chunksize=CHUNK, resumable=True)
        request = self.svc.videos().insert(
            part=",".join(body.keys()), body=body, media_body=media, notifySubscribers=False,
        )
        response = None
        failures = 0
        while response is None:
            try:
                status, response = request.next_chunk()
                failures = 0
                if status:
                    on_progress(status.resumable_progress)
            except HttpError as e:
                reason = error_reason(e)
                if reason in QUOTA_REASONS:
                    raise QuotaExceeded(reason) from e
                if e.resp.status not in RETRYABLE_STATUS:
                    raise
                failures += 1
                if failures > 8:
                    raise
                self.sleep(min(120, 2 ** failures + random.random()))
            except (ConnectionError, TimeoutError, OSError):
                failures += 1
                if failures > 8:
                    raise
                self.sleep(min(120, 2 ** failures + random.random()))
        on_progress(path.stat().st_size)
        return response["id"]

    def _load_playlists(self) -> None:
        if self._playlists_loaded:
            return
        known = {r["title"] for r in self.db.all("SELECT title FROM playlists")}
        token = None
        while True:
            res = self._call(self.svc.playlists().list(part="snippet,status", mine=True, maxResults=50, pageToken=token))
            for item in res.get("items", []):
                title = item["snippet"]["title"]
                if item.get("status", {}).get("privacyStatus") == "public":
                    continue  # never put unlisted videos in a playlist anyone can browse
                if title not in known:
                    self.db.execute("INSERT OR IGNORE INTO playlists(title, playlist_id) VALUES(?, ?)", (title, item["id"]))
                    known.add(title)
            token = res.get("nextPageToken")
            if not token:
                break
        self._playlists_loaded = True

    def playlist_id(self, title: str) -> str:
        self._load_playlists()
        row = self.db.one("SELECT playlist_id FROM playlists WHERE title=?", (title,))
        if row:
            return row["playlist_id"]
        res = self._call(self.svc.playlists().insert(part="snippet,status", body={
            "snippet": {"title": title[:150], "description": "Videos moved from Google Photos."},
            "status": {"privacyStatus": "unlisted"},
        }))
        self.db.execute("INSERT OR REPLACE INTO playlists(title, playlist_id) VALUES(?, ?)", (title, res["id"]))
        return res["id"]

    def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        self._call(self.svc.playlistItems().insert(part="snippet", body={
            "snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}},
        }))

    def statuses(self, video_ids: list[str]) -> dict[str, dict]:
        """Processing state for up to 50 videos per call (1 quota unit each call)."""
        out: dict[str, dict] = {}
        for i in range(0, len(video_ids), 50):
            batch = video_ids[i:i + 50]
            res = self._call(self.svc.videos().list(part="status,contentDetails,processingDetails", id=",".join(batch)))
            for item in res.get("items", []):
                status = item.get("status", {})
                details = item.get("contentDetails", {})
                processing = item.get("processingDetails", {})
                out[item["id"]] = {
                    "upload_status": status.get("uploadStatus"),
                    "rejection": status.get("rejectionReason") or status.get("failureReason"),
                    "processing": processing.get("processingStatus"),
                    "duration": parse_iso_duration(details.get("duration")),
                    "restricted": bool(details.get("regionRestriction")),
                }
            for vid in batch:
                out.setdefault(vid, {"upload_status": "missing"})
        return out
