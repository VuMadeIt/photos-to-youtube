import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = os.environ.get("P2Y_DEMO") == "1"
# Demo runs get their own folder so fake "checked" records can never authorize real deletions.
DATA_DIR = Path(os.environ.get("P2Y_DATA_DIR", ROOT / ("data-demo" if DEMO else "data")))
DB_PATH = DATA_DIR / "library.db"
CLIENT_SECRET_PATH = DATA_DIR / "client_secret.json"
TOKEN_PATH = DATA_DIR / "token.json"
CHROME_PROFILE_DIR = DATA_DIR / "chrome-profile"
LOG_PATH = DATA_DIR / "activity.log"

PORT = int(os.environ.get("P2Y_PORT", "8765"))
CHROME_DEBUG_PORT = int(os.environ.get("P2Y_CHROME_PORT", "9333"))

# videos.insert has its own bucket of 100 calls a day; playlist calls share the 10,000-unit bucket.
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube"]


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
