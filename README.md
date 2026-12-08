# Photos to YouTube

Moves every video out of Google Photos and onto your YouTube channel as **unlisted**. Each video goes into a month playlist (like `2023-07 July`) and a place playlist (like `Toronto, Canada`). Once YouTube has processed a video and its length matches the original, the app removes that video from Google Photos.

Runs on your own computer. Nothing is sent anywhere except to Google.

## What you need

- A Windows PC with Google Chrome (Edge also works)
- A Google Takeout export of your Google Photos
- About 10 minutes the first time

## 1. Get your videos out with Google Takeout

1. Go to [takeout.google.com](https://takeout.google.com).
2. Click **Deselect all**, then tick only **Google Photos**.
3. Click **Next step**. Choose **Export once**, file type **.zip**, size **50 GB**.
4. Click **Create export**. Google emails you when it's ready, usually within a few hours.
5. Download every zip into one folder, for example `Downloads\Takeout`. You don't have to unzip them.

## 2. Make a YouTube login key (one time)

Google needs a key to let this app upload to your channel. It's free.

1. Open [console.cloud.google.com](https://console.cloud.google.com) and create a project. Any name works, for example "Photos to YouTube".
2. Go to **APIs & Services → Library**, search for **YouTube Data API v3**, and click **Enable**.
3. Go to **Google Auth Platform** (also called the **OAuth consent screen**) and click **Get started**:
   - App name: anything. Support email: yours.
   - Audience: **External**.
   - Under **Audience → Test users**, add your own Gmail address.
4. Go to **Clients → Create client**, choose **Desktop app**, and create it.
5. Click **Download JSON**. That file is your key.

When you sign in later, Google warns that the app isn't verified. That's expected, since it's your own app. Click **Continue**.

## 3. Run it

1. Download this project (**Code → Download ZIP**) and unzip it somewhere.
2. Double-click **`start.bat`**. The first run installs what it needs, including Python if it's missing. Then it opens the app in your browser at `http://localhost:8765`. It also adds itself to Windows startup, so a restart doesn't stop the cleanup: it reopens and carries on. To turn that off, delete `Photos to YouTube.bat` from the folder that `Win+R` → `shell:startup` opens.
3. In the app:
   1. **Connect YouTube:** choose your key file, then sign in.
   2. **Find your videos:** pick your Takeout folder and click **Scan folder**.
   3. Look through your videos. Tick **Keep in Photos** on any you want to keep in Photos. Those still get uploaded but aren't deleted.
   4. Press **Start**. A separate Chrome window opens to Google Photos. Sign in there once. After that, leave both windows open.

That's it. The app uploads, sorts, checks, and removes on its own. If you close it, press **Continue** next time and it picks up where it left off.

## How long it takes

YouTube limits how much an app can do each day:

| Limit | Per day |
|---|---|
| Uploads | 100 videos |
| Playlist adds (2 per video) | about 95 videos |

So roughly **90 to 100 videos a day**. When the limit runs out, the app shows when it will carry on, then continues by itself at midnight Pacific time (3 AM Eastern). Leave it running, or close it and press Continue later.

## How removing from Photos works

Google doesn't let apps delete from Google Photos, so the app works the Photos website the way you would, in its own Chrome window:

1. It searches Photos for the video's file name.
2. It opens each result and checks the info panel shows that **exact** file name.
3. Only then does it move the video to the trash.

It only touches videos that are already on YouTube, processed, the right length and not marked Keep. If it can't find an exact match, it leaves the video alone and shows it under **Problems**.

Removed videos stay in the Photos trash for 60 days. To free the space now, use **Empty Google Photos trash** under Tools. That also deletes anything else you had in the trash.

Your Google Photos needs to be in English for the delete step, because the app looks for the "Delete" and "Move to trash" buttons by name.

## Things to know

- **YouTube re-compresses videos.** Playback looks great, but re-downloading from YouTube Studio won't give you the original file. To be safe, keep the Takeout zips on a drive.
- **Copyrighted music:** most of these videos just get a claim and still play. If YouTube blocks a video, the app keeps it in Photos.
- **Location:** YouTube doesn't keep GPS data. Each description lists the date, place and original file name.
- **Shorts:** vertical clips under 3 minutes show up as Shorts. They're still unlisted and in your playlists.
- **Unlisted** means anyone with the link can watch. Nobody can find them by searching.
- **Login expiry:** while your key is in "Testing" mode, Google signs you out after 7 days. The app then pauses (nothing fails) until you click **Sign in with Google** again, and carries on by itself. To stop the 7-day sign-outs, publish the key: in Google Auth Platform → **Branding**, set the homepage and privacy policy links (this repo's GitHub page works for both), then **Audience → Publish app**. You don't need Google's verification for your own account; sign in again once after publishing.
- **Videos over 15 minutes** need a phone-verified channel. Verify at [youtube.com/verify](https://www.youtube.com/verify).

## Where your data lives

Everything is stored in the `data` folder next to `start.bat`:

| File | What it is |
|---|---|
| `client_secret.json`, `token.json` | your key and login |
| `library.db` | progress, so it can resume |
| `activity.log` | everything the app did |
| `chrome-profile` | the separate Chrome window's sign-in |

Delete the `data` folder to start over. That doesn't touch YouTube or Photos.

## Try it without an account

Set `P2Y_DEMO=1` before starting. A fake YouTube takes the uploads and nothing is deleted. Demo runs keep their progress in a separate `data-demo` folder.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium   # only for the delete-bot tests
.venv/bin/python -m pytest
```
