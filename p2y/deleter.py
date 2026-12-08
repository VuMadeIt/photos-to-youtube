"""Removes uploaded videos from Google Photos by driving your own Chrome window.

Google offers no API for deleting from Photos, so this opens Chrome with a separate
profile, you sign in once, and it searches each file name, checks the info panel shows
that exact file, and moves it to the trash.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import config
from .db import IN_BIN

PHOTOS_URL = os.environ.get("P2Y_PHOTOS_URL", "https://photos.google.com").rstrip("/")
MAX_ATTEMPTS = 2
RETRY_CHECK_MIN = 15
RETRY_MISSED_MIN = 60

DELETE_BUTTON = re.compile(r"^(delete|move to (trash|bin)|trash|bin)$", re.IGNORECASE)
CONFIRM_BUTTON = re.compile(r"^(move to (trash|bin)|delete|remove)$", re.IGNORECASE)
EMPTY_TRASH = re.compile(r"^empty (trash|bin)$", re.IGNORECASE)


def find_browser() -> str | None:
    if sys.platform.startswith("win"):
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rels = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"]
        for rel in rels:
            for root in roots:
                if root and Path(root, rel).exists():
                    return str(Path(root, rel))
        return None
    if sys.platform == "darwin":
        for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"):
            if Path(p).exists():
                return p
        return None
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(name)
        if found:
            return found
    return None


SIGN_IN_URL = (f"https://accounts.google.com/ServiceLogin?continue={PHOTOS_URL}/"
               if PHOTOS_URL == "https://photos.google.com" else f"{PHOTOS_URL}/")
SIGNED_OUT_PATHS = ("/about", "/apps", "/login")


def is_signed_in_url(url: str) -> bool:
    if not url.startswith(PHOTOS_URL) or "accounts.google" in url:
        return False
    path = url[len(PHOTOS_URL):]
    return not path.startswith(SIGNED_OUT_PATHS)


def _filename_visible(page, filename: str, timeout_ms: int = 2500) -> bool:
    pattern = re.compile(rf"^\s*{re.escape(filename)}\s*$", re.IGNORECASE)
    loc = page.get_by_text(pattern)
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        try:
            for i in range(loc.count()):
                if loc.nth(i).is_visible():
                    return True
        except Exception:
            pass
        page.wait_for_timeout(250)
    return False


def shows_file(page, filename: str) -> bool:
    """True when the open item is exactly this file. Opens the info panel if needed."""
    if _filename_visible(page, filename, 3000):
        return True
    page.keyboard.press("i")
    return _filename_visible(page, filename, 3000)


def _click_visible(loc, name: re.Pattern, seconds: float) -> bool:
    """Click the first visible element whose text matches; Photos keeps old hidden dialogs in the page."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            for i in range(loc.count()):
                el = loc.nth(i)
                if el.is_visible() and name.match(el.inner_text().strip()):
                    el.click()
                    return True
        except Exception:
            pass
        loc.page.wait_for_timeout(250)
    return False


def trash_open_item(page) -> None:
    before = page.url
    button = page.get_by_role("button", name=DELETE_BUTTON)
    clicked = False
    for i in range(button.count()):
        if button.nth(i).is_visible():
            button.nth(i).click()
            clicked = True
            break
    if not clicked:
        page.keyboard.press("#")
    if not _click_visible(page.locator('[role="dialog"] button, [role="alertdialog"] button'), CONFIRM_BUTTON, 8):
        raise RuntimeError("Photos didn't show the Move to bin confirmation.")
    deadline = time.time() + 10
    while time.time() < deadline:
        if page.url != before or not page.locator('[role="dialog"]:visible, [role="alertdialog"]:visible').count():
            return
        page.wait_for_timeout(250)
    raise RuntimeError("Photos didn't confirm the delete.")


def photo_links(page, timeout_ms: int = 8000) -> list[str]:
    try:
        page.wait_for_selector('a[href*="/photo/"]', timeout=timeout_ms)
    except Exception:
        return []
    # e.href resolves against the page's <base href>, which Google Photos sets to the site root
    hrefs = page.eval_on_selector_all('a[href*="/photo/"]', "els => els.map(e => e.href)")
    seen, out = set(), []
    for h in hrefs:
        if h and h not in seen:
            seen.add(h)
            out.append(h)
    return out[:8]


def _open_and_trash(page, link: str, filename: str, still_ok) -> str | None:
    page.goto(link, wait_until="domcontentloaded")
    if not shows_file(page, filename):
        return None
    if still_ok and not still_ok():
        return "skipped"
    trash_open_item(page)
    return "deleted"


def direct_link(photos_url: str | None) -> str | None:
    """The item's own page from the Takeout sidecar, e.g. https://photos.google.com/photo/AF1Qip..."""
    if not photos_url or "/photo/" not in photos_url:
        return None
    return f"{PHOTOS_URL}/photo/{photos_url.rsplit('/photo/', 1)[1]}"


def delete_by_filename(page, filename: str, still_ok=None, photos_url: str | None = None) -> str:
    """Returns 'deleted', 'not_found', 'no_match' or 'skipped' (still_ok() said no right before trashing).
    Opens the item's Takeout link first; falls back to searching Photos by file name."""
    link = direct_link(photos_url)
    if link:
        result = _open_and_trash(page, link, filename, still_ok)
        if result:
            return result
    queries = [filename]
    stem = Path(filename).stem
    if stem and stem != filename:
        queries.append(stem)
    links: list[str] = []
    for q in queries:
        page.goto(f"{PHOTOS_URL}/search/{quote(q)}", wait_until="domcontentloaded")
        links = photo_links(page)
        if links:
            break
    if not links:
        return "not_found"
    for link in links:
        result = _open_and_trash(page, link, filename, still_ok)
        if result:
            return result
    return "no_match"


def empty_trash(page) -> bool:
    page.goto(f"{PHOTOS_URL}/trash")
    button = page.get_by_role("button", name=EMPTY_TRASH)
    try:
        button.first.wait_for(state="visible", timeout=8000)
    except Exception:
        return False
    button.first.click()
    confirm = page.get_by_role("dialog").get_by_role("button", name=EMPTY_TRASH)
    confirm.first.wait_for(state="visible", timeout=8000)
    confirm.first.click()
    page.wait_for_timeout(3000)
    return True


class Deleter:
    """Owns the Chrome window. All Playwright calls happen on one worker thread."""

    def __init__(self, db, log, confirm=None):
        self.db = db
        self.log = log
        self.confirm = confirm  # row -> True if the YouTube copy is still there and good
        self.jobs: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.state = {"browser": False, "signed_in": False, "busy": None, "current": None, "error": None,
                      "retry_at": None}
        self._pw = None
        self._browser = None
        self._page = None
        self._chrome = None
        self.stop_flag = threading.Event()
        self._retry_lock = threading.Lock()
        self._retry_timer: threading.Timer | None = None
        self.thread.start()

    def request(self, job: str) -> None:
        self.jobs.put(job)

    def stop(self) -> None:
        with self._retry_lock:
            self.stop_flag.set()
            if self._retry_timer:
                self._retry_timer.cancel()
            self._retry_timer = None
            self.state["retry_at"] = None
        keep = []
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                break
            if job != "delete":
                keep.append(job)
        for job in keep:
            self.jobs.put(job)

    def _loop(self) -> None:
        while True:
            job = self.jobs.get()
            self.state["busy"] = job
            self.state["error"] = None
            try:
                if job == "open":
                    self._ensure_page()
                    self._check_signed_in()
                elif job == "delete":
                    self.stop_flag.clear()
                    self._delete_all()
                elif job == "empty_trash":
                    self._ensure_page()
                    if empty_trash(self._page):
                        self.log.add("Emptied the Google Photos trash.")
                    else:
                        self.log.add("Trash is already empty.")
            except Exception as e:
                self.state["error"] = str(e)
                self.log.add(f"Photos window: {e}", "error")
                if "closed" in str(e).lower() or "target" in str(e).lower():
                    self._reset()
                    if job == "delete":
                        self.log.add("The Photos window was closed. Reopening it in a minute.", "warn")
                        self._retry_later(1)
            finally:
                self.state["busy"] = None
                self.state["current"] = None

    def _reset(self) -> None:
        self._page = self._browser = None
        self.state["browser"] = self.state["signed_in"] = False

    def _launch_chrome(self) -> None:
        exe = find_browser()
        if not exe:
            raise RuntimeError("Couldn't find Chrome or Edge. Install Google Chrome and try again.")
        config.CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self._chrome = subprocess.Popen([
            exe, f"--remote-debugging-port={config.CHROME_DEBUG_PORT}",
            f"--user-data-dir={config.CHROME_PROFILE_DIR}", "--no-first-run",
            "--no-default-browser-check", f"{PHOTOS_URL}/",
        ])

    def _ensure_page(self):
        from playwright.sync_api import sync_playwright

        if self._page is not None:
            try:
                self._page.title()
                return self._page
            except Exception:
                self._reset()
        if self._pw is None:
            self._pw = sync_playwright().start()
        endpoint = f"http://127.0.0.1:{config.CHROME_DEBUG_PORT}"
        try:
            self._browser = self._pw.chromium.connect_over_cdp(endpoint, timeout=3000)
        except Exception:
            self._launch_chrome()
            for _ in range(40):
                time.sleep(0.5)
                try:
                    self._browser = self._pw.chromium.connect_over_cdp(endpoint, timeout=3000)
                    break
                except Exception:
                    continue
            else:
                raise RuntimeError("Chrome opened but the app couldn't connect to it.")
        ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        self._page = ctx.pages[0] if ctx.pages else ctx.new_page()
        self.state["browser"] = True
        return self._page

    def _check_signed_in(self) -> bool:
        page = self._page
        if not is_signed_in_url(page.url):
            page.goto(f"{PHOTOS_URL}/")
        page.wait_for_timeout(1500)
        ok = is_signed_in_url(page.url)
        self.state["signed_in"] = ok
        if not ok:
            if "accounts.google" not in page.url:
                page.goto(SIGN_IN_URL)
            self.log.add("Sign in to Google Photos in the Chrome window that opened, then press Start again.", "warn")
        return ok

    def _retry_later(self, minutes: float | None = None, reset_attempts: bool = False) -> None:
        minutes = minutes or RETRY_CHECK_MIN
        def again():
            with self._retry_lock:
                if self._retry_timer is not timer:
                    return  # cancelled by Stop
                self._retry_timer = None
                self.state["retry_at"] = None
                if reset_attempts:
                    self.db.execute("UPDATE videos SET delete_attempts=0 WHERE state='verified'")
                if self.db.get("auto_delete", True) and self.jobs.empty():
                    self.request("delete")

        with self._retry_lock:
            if self.stop_flag.is_set():
                return
            if self._retry_timer:
                self._retry_timer.cancel()
            timer = threading.Timer(minutes * 60, again)
            timer.daemon = True
            self._retry_timer = timer
            self.state["retry_at"] = time.time() + minutes * 60
            timer.start()

    def mark_already_binned(self) -> None:
        """Videos that were in the Photos bin when the Takeout was made aren't in the library, so there's nothing to open."""
        for r in self.db.all(f"SELECT key, filename FROM videos WHERE state='verified' AND keep=0 AND {IN_BIN}"):
            self.db.update(r["key"], state="deleted", error=None)
            self.log.add(f"{r['filename']} was already in your Photos bin. It's on YouTube now.")

    def next_to_remove(self):
        # Photos is searched by file name, so skip names shared with a video that must stay.
        return self.db.one("""SELECT * FROM videos v WHERE state='verified' AND keep=0
                             AND COALESCE(delete_attempts,0) < ?
                             AND NOT EXISTS (SELECT 1 FROM videos o WHERE o.key<>v.key
                                 AND LOWER(o.filename)=LOWER(v.filename)
                                 AND (o.keep=1 OR o.state NOT IN ('verified','deleted')))
                             ORDER BY size DESC, taken_at LIMIT 1""", (MAX_ATTEMPTS,))

    def _delete_all(self) -> None:
        self._ensure_page()
        if not self._check_signed_in():
            return
        while not self.stop_flag.is_set():
            self.mark_already_binned()
            row = self.next_to_remove()
            if not row:
                if self.db.one("""SELECT 1 FROM videos WHERE state='verified' AND keep=0
                                  AND COALESCE(delete_attempts,0) >= ?""", (MAX_ATTEMPTS,)):
                    self._retry_later(RETRY_MISSED_MIN, reset_attempts=True)
                return
            self.state["current"] = row["filename"]
            if self.confirm:
                try:
                    ok = self.confirm(row)
                except Exception as e:
                    self.log.add(f"Couldn't check YouTube before removing ({e}). Trying again in {RETRY_CHECK_MIN} minutes.", "warn")
                    self._retry_later()
                    return
                if not ok:
                    self.db.update(row["key"], state="failed", error="The YouTube copy is gone or changed. Kept in Photos.")
                    self.log.add(f"{row['filename']}: YouTube copy is gone or changed, kept in Photos.", "error")
                    continue

            def still_ok(key=row["key"]):
                r = self.db.video(key)
                return bool(r) and r["state"] == "verified" and not r["keep"] and not self.stop_flag.is_set()

            try:
                result = delete_by_filename(self._page, row["filename"], still_ok, row.get("photos_url"))
            except Exception as e:
                if "has been closed" in str(e):
                    raise
                result = f"error: {e}"
            if result == "skipped":
                continue
            if result == "deleted":
                self.db.update(row["key"], state="deleted", error=None)
                self.log.add(f"Removed {row['filename']} from Photos.")
            else:
                msg = {
                    "not_found": "Couldn't find it in Photos (maybe already deleted).",
                    "no_match": "Search results didn't include this exact file.",
                }.get(result, result)
                self.db.execute("UPDATE videos SET delete_attempts=COALESCE(delete_attempts,0)+1, error=? WHERE key=?",
                                (msg, row["key"]))
                self.log.add(f"{row['filename']}: {msg}", "warn")
