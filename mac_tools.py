"""Mac and media tools for Rose (macOS only).

Uses AppleScript (osascript) to control Apple Music, the volume and Notes, and
the browser to open pages. Text from the owner is always passed to AppleScript
as arguments, never pasted into the script, so it cannot inject commands.
"""
import base64
import html
import os
import re
import shutil
import subprocess
import tempfile
import time
import webbrowser
from urllib.parse import urlparse

import requests

note = lambda msg: None  # app.py replaces this so actions show on the dashboard


def _osa(script, *args, timeout=20):
    """Run AppleScript. Returns (ok, text)."""
    try:
        r = subprocess.run(["osascript", "-e", script, *args],
                           capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return False, str(e)
    if r.returncode == 0:
        return True, r.stdout.strip()
    err = r.stderr.strip()
    if "-1743" in err or "not allowed" in err.lower():
        err = ("macOS blocked this. Open System Settings > Privacy & Security > Automation "
               "(or Accessibility) and allow Visual Studio Code to control that app.")
    return False, err[:250]


# ------------------------------------------------------------ Apple Music
def music_control(action: str) -> str:
    """Control Apple Music. action is one of: play, pause, toggle (play or pause), next, previous."""
    cmds = {"play": "play", "pause": "pause", "toggle": "playpause",
            "next": "next track", "previous": "previous track"}
    a = action.strip().lower()
    if a not in cmds:
        return "Unknown action. Use play, pause, toggle, next or previous."
    ok, out = _osa(f'tell application "Music" to {cmds[a]}')
    note(f"Apple Music: {a}")
    return "Done." if ok else out


def play_music(query: str) -> str:
    """Search the owner's Apple Music library for a song, album, artist or playlist name and play the best match."""
    script = '''on run argv
  set q to item 1 of argv
  tell application "Music"
    set res to (search playlist 1 for q)
    if (count of res) is 0 then return "NOTFOUND"
    play item 1 of res
    return (name of item 1 of res) & " by " & (artist of item 1 of res)
  end tell
end run'''
    ok, out = _osa(script, query)
    if ok and out != "NOTFOUND":
        note(f"Playing {out}")
        return f"Playing {out}."
    if ok:  # not in the library: show Apple Music search instead
        webbrowser.open("https://music.apple.com/search?term=" + requests.utils.quote(query))
        note(f"Searching Apple Music for {query}")
        return "That isn't in the library, so I opened Apple Music search results. The owner has to pick one there."
    return out


def now_playing() -> str:
    """Say which song Apple Music is playing right now."""
    script = '''tell application "Music"
  if player state is playing then
    return (name of current track) & " by " & (artist of current track)
  end if
  return "Nothing is playing."
end tell'''
    ok, out = _osa(script)
    return out


# ----------------------------------------------------------------- volume
def set_volume(level: int) -> str:
    """Set the Mac's output volume to a level from 0 to 100."""
    n = max(0, min(int(level), 100))
    ok, out = _osa(f"set volume output volume {n}")
    note(f"Volume set to {n}")
    return f"Volume is now {n}." if ok else out


def adjust_volume(change: int) -> str:
    """Raise or lower the Mac's volume by a number of points (negative to lower). A normal step is 10."""
    ok, out = _osa("output volume of (get volume settings)")
    if not ok:
        return out
    try:
        return set_volume(int(out) + int(change))
    except ValueError:
        return "Couldn't read the current volume."


def mute_sound(muted: bool) -> str:
    """Mute or unmute the Mac's sound."""
    ok, out = _osa("set volume " + ("with" if muted else "without") + " output muted")
    note("Muted" if muted else "Unmuted")
    return "Done." if ok else out


# ------------------------------------------------------------------ notes
def take_note(title: str, text: str) -> str:
    """Create a new note in Apple Notes with the given title and text."""
    script = '''on run argv
  tell application "Notes"
    make new note at default account with properties {name:(item 1 of argv), body:(item 2 of argv)}
  end tell
end run'''
    body = "<div><b>" + html.escape(title) + "</b></div><div>" + html.escape(text).replace("\n", "<br>") + "</div>"
    ok, out = _osa(script, title, body)
    note(f"Saved note: {title}")
    return "Note saved in Apple Notes." if ok else out


# -------------------------------------------------------------------- web
def open_tabs(urls: list[str]) -> str:
    """Open several web pages at once, each in its own browser tab (up to 8 http or https links)."""
    opened = 0
    for u in urls[:8]:
        if urlparse(u).scheme in ("http", "https"):
            webbrowser.open_new_tab(u)
            opened += 1
            time.sleep(0.4)
    note(f"Opened {opened} tab(s)")
    return f"Opened {opened} tab(s)."


def _youtube_ids(query, count):
    key = os.getenv("YOUTUBE_API_KEY")
    if key:  # official API, if you add a key to .env
        r = requests.get("https://www.googleapis.com/youtube/v3/search", timeout=10,
                         params={"part": "snippet", "q": query, "type": "video",
                                 "maxResults": count, "key": key})
        r.raise_for_status()
        return [i["id"]["videoId"] for i in r.json().get("items", [])]
    r = requests.get("https://www.youtube.com/results", timeout=10,
                     params={"search_query": query},
                     headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
    r.raise_for_status()
    ids = []
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})"', r.text):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    return ids[:count]


def play_youtube(query: str, count: int = 1) -> str:
    """Find the top YouTube result(s) for a topic or title and open them in the browser so they start playing. count is how many videos to open, each in its own tab (1 to 5)."""
    try:
        ids = _youtube_ids(query, max(1, min(int(count), 5)))
    except Exception as e:
        return f"Couldn't search YouTube: {str(e)[:150]}"
    if not ids:
        return "I couldn't find any videos for that."
    for i in ids:
        webbrowser.open_new_tab(f"https://www.youtube.com/watch?v={i}")
        time.sleep(0.4)
    note(f"Playing top {len(ids)} YouTube result(s) for {query}")
    return f"Opened the top {len(ids)} video(s) for {query}."


# -------------------------------------------------------------- instagram
def _front_url():
    script = '''tell application "System Events" to set a to name of first application process whose frontmost is true
if a is "Safari" then
  tell application "Safari" to return URL of front document
else if a is "Google Chrome" then
  tell application "Google Chrome" to return URL of active tab of front window
end if
return ""'''
    ok, out = _osa(script)
    return out if ok else ""


def instagram_message(username: str, message: str) -> str:
    """Open the Instagram chat with a username and type the message into the box WITHOUT sending it. Then read the message to the owner and wait for their yes before calling press_send."""
    u = username.strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", u):
        return "That doesn't look like a valid Instagram username."
    webbrowser.open("https://ig.me/m/" + u)
    time.sleep(6)
    if "instagram.com" not in _front_url():
        return ("Instagram didn't open in the front browser (Safari or Chrome are supported). "
                "Make sure the owner is logged in to Instagram there.")
    subprocess.run(["pbcopy"], input=message.encode("utf-8"))
    ok, out = _osa('tell application "System Events" to keystroke "v" using command down')
    note(f"Typed a message to @{u} (not sent)")
    if not ok:
        return out
    return f"Typed the message in the chat with @{u}. It has NOT been sent yet."


def press_send() -> str:
    """Press Return to send the message currently typed in an Instagram chat. Only call this after the owner has heard the message and said yes."""
    if "instagram.com" not in _front_url():
        return "Instagram isn't the front tab, so I didn't press anything."
    ok, out = _osa('tell application "System Events" to key code 36')
    note("Sent the Instagram message")
    return "Sent." if ok else out


# ------------------------------------------------------- files: tidy folders
HOME = os.path.expanduser("~")
FOLDERS = {"desktop": os.path.join(HOME, "Desktop"),
           "downloads": os.path.join(HOME, "Downloads")}
MAX_ORGANIZE = 2000
FRESH_SECONDS = 120        # leave files that may still be downloading alone

_CATEGORY_EXT = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".heic", ".heif", ".webp",
               ".bmp", ".tif", ".tiff", ".svg", ".raw"},
    "Videos": {".mov", ".mp4", ".m4v", ".avi", ".mkv", ".webm", ".wmv", ".mpg", ".mpeg"},
    "Audio": {".mp3", ".m4a", ".wav", ".aiff", ".aif", ".flac", ".ogg", ".opus"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".rtf", ".pages", ".odt", ".md",
                  ".csv", ".xls", ".xlsx", ".numbers", ".ppt", ".pptx", ".key", ".epub"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz"},
    "Installers": {".dmg", ".pkg", ".mpkg", ".iso"},
    "Code": {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".json", ".sh",
             ".swift", ".java", ".c", ".cpp", ".h", ".rs", ".go", ".rb", ".php", ".xml"},
}
_SCREENSHOT_NAME = re.compile(r"^(?:screen ?shot|screenshot)\b", re.I)
KNOWN_CATEGORIES = set(_CATEGORY_EXT) | {"Screenshots", "Other"}


def _category_for(name):
    if _SCREENSHOT_NAME.search(name):
        return "Screenshots"
    ext = os.path.splitext(name)[1].lower()
    for category, extensions in _CATEGORY_EXT.items():
        if ext in extensions:
            return category
    return "Other"


def _unique_path(destination):
    """A non-existing path, so a move or download never overwrites anything."""
    if not os.path.exists(destination):
        return destination
    base, ext = os.path.splitext(destination)
    n = 2
    while True:
        candidate = f"{base} {n}{ext}"
        if not os.path.exists(candidate):
            return candidate
        n += 1


def _folder(key):
    return FOLDERS.get(str(key or "").strip().lower())


def _scan_folder(folder):
    """Loose, settled files at the top level (never folders, links or hidden files)."""
    moves = []
    try:
        names = sorted(os.listdir(folder))
    except OSError as e:
        return None, str(e)
    now = time.time()
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(folder, name)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        try:
            if now - os.path.getmtime(path) < FRESH_SECONDS:
                continue          # possibly still being written by a download
        except OSError:
            pass
        moves.append({"name": name, "category": _category_for(name)})
        if len(moves) >= MAX_ORGANIZE:
            break
    return moves, None


def organize_folder(key, confirm=False):
    """Preview or perform a tidy of Desktop/Downloads. Never deletes or overwrites."""
    folder = _folder(key)
    if not folder:
        return {"error": "Choose desktop or downloads."}
    if not os.path.isdir(folder):
        return {"error": "That folder doesn't exist."}
    moves, error = _scan_folder(folder)
    if error:
        return {"error": f"Couldn't read that folder: {error}"}
    counts = {}
    for item in moves:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    result = {"folder": key, "total": len(moves), "categories": counts,
              "preview": moves[:60], "truncated": len(moves) > 60}
    if not confirm:
        result["done"] = False
        return result
    moved, failed = 0, 0
    for item in moves:
        source = os.path.join(folder, item["name"])
        if os.path.islink(source) or not os.path.isfile(source):
            continue
        target_dir = os.path.join(folder, item["category"])
        try:
            os.makedirs(target_dir, exist_ok=True)
            shutil.move(source, _unique_path(os.path.join(target_dir, item["name"])))
            moved += 1
        except OSError:
            failed += 1
    result.update(done=True, moved=moved, failed=failed, preview=[])
    note(f"Tidied {key}: {moved} file(s)")
    return result


def _preview_text(result):
    if result.get("error"):
        return result["error"]
    parts = ", ".join(f"{n} {name.lower()}" for name, n in sorted(result["categories"].items()))
    total = result["total"]
    if not total:
        return f"{result['folder'].title()} is already tidy."
    return f"{result['folder'].title()}: {total} loose file(s) ({parts})."


def clean_desktop() -> str:
    """Preview tidying the Desktop. Shows how many loose files would move into category folders, without moving anything. To actually tidy, the owner must explicitly confirm."""
    result = organize_folder("desktop", confirm=False)
    return (_preview_text(result) + " Nothing moved yet — say confirm tidy to organize, "
            "or delete screenshots from desktop to move them to the Trash.")


def confirm_clean_desktop() -> str:
    """Actually tidy the Desktop after the owner explicitly said yes (for example "confirm clean desktop"). Moves files into category folders; never deletes or overwrites."""
    result = organize_folder("desktop", confirm=True)
    if result.get("error"):
        return result["error"]
    reply = f"Desktop tidied: moved {result['moved']} file(s) into folders."
    if result.get("failed"):
        reply += f" {result['failed']} could not be moved (permission or in use)."
    return reply


def arrange_downloads() -> str:
    """Preview arranging the Downloads folder into category folders, without moving anything. The owner must explicitly confirm before anything moves."""
    result = organize_folder("downloads", confirm=False)
    return (_preview_text(result) + " Nothing moved yet — say confirm arrange to organize, "
            "or delete old files from downloads to move them to the Trash.")


def confirm_arrange_downloads() -> str:
    """Actually arrange Downloads after the owner explicitly said yes. Moves files into category folders; never deletes or overwrites."""
    result = organize_folder("downloads", confirm=True)
    if result.get("error"):
        return result["error"]
    reply = f"Downloads arranged: moved {result['moved']} file(s) into folders."
    if result.get("failed"):
        reply += f" {result['failed']} could not be moved (permission or in use)."
    return reply


# ------------------------------------------------------- delete (to Trash)
TRASH_ALIASES = {
    "screenshot": "Screenshots", "screenshots": "Screenshots", "screen shots": "Screenshots",
    "image": "Images", "images": "Images", "photo": "Images", "photos": "Images", "pictures": "Images",
    "video": "Videos", "videos": "Videos", "movie": "Videos", "movies": "Videos",
    "audio": "Audio", "music": "Audio", "songs": "Audio",
    "document": "Documents", "documents": "Documents", "docs": "Documents",
    "archive": "Archives", "archives": "Archives", "zip": "Archives", "zips": "Archives",
    "installer": "Installers", "installers": "Installers", "dmg": "Installers",
    "code": "Code", "files": "Other", "other": "Other",
}


def _trash_category(category):
    text = str(category or "").strip().lower()
    if not text:
        return None
    return TRASH_ALIASES.get(text, text.title())


def _files_for_trash(folder, category=None, older_days=None):
    """Files at the top level and inside category folders, never hidden or links."""
    now = time.time()
    wanted = _trash_category(category)
    found = []
    pending = [(folder, 0)]
    while pending:
        current, depth = pending.pop(0)
        try:
            names = sorted(os.listdir(current))
        except OSError:
            continue
        for name in names:
            if name.startswith("."):
                continue
            path = os.path.join(current, name)
            if os.path.islink(path):
                continue
            if os.path.isdir(path):
                # only look inside Rose's own category folders, never the owner's projects
                if depth == 0 and name in KNOWN_CATEGORIES:
                    pending.append((path, 1))
                continue
            if not os.path.isfile(path):
                continue
            file_category = _category_for(name)
            if wanted and file_category != wanted:
                continue
            try:
                modified = os.path.getmtime(path)
                age_days = (now - modified) / 86400.0
                size = os.path.getsize(path)
            except OSError:
                continue
            if now - modified < FRESH_SECONDS:
                continue
            if older_days and age_days < float(older_days):
                continue
            found.append({"name": name, "category": file_category,
                          "age_days": round(age_days, 1), "bytes": size,
                          "rel": os.path.relpath(path, folder)})
    return found


def _move_to_trash(paths):
    """Move files to the macOS Trash so the owner can put them back."""
    trash = os.path.join(HOME, ".Trash")
    script = ('on run argv\n'
              'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)\n'
              'end run')
    moved, failed = 0, 0
    for path in paths:
        ok = False
        try:
            done = subprocess.run(["osascript", "-e", script, path],
                                  capture_output=True, text=True, timeout=20)
            ok = done.returncode == 0
        except Exception:
            ok = False
        if not ok:
            try:
                os.makedirs(trash, exist_ok=True)
                shutil.move(path, _unique_path(os.path.join(trash, os.path.basename(path))))
                ok = True
            except OSError:
                ok = False
        moved += 1 if ok else 0
        failed += 0 if ok else 1
    return moved, failed


def _trash_result_text(result, action="deleted"):
    if result.get("error"):
        return result["error"]
    total = result["total"]
    if not total:
        return "Nothing matched, so nothing was deleted."
    label = (result.get("category") or "files").lower()
    if result.get("older_days"):
        label += f" older than {result['older_days']} days"
    where = result["folder"].title()
    if not result.get("done"):
        return (f"{where}: found {total} {label}. Nothing deleted yet — "
                f"say \"confirm delete {label} from {result['folder']}\".")
    reply = f"Moved {result['moved']} {label} from {where} to the Trash."
    if result.get("failed"):
        reply += f" {result['failed']} could not be moved."
    return reply


def trash_folder_files(folder: str, category: str = "", older_days: int = 0) -> str:
    """Preview moving files from the Desktop or Downloads to the macOS Trash. Optionally filter by category (screenshots, images, videos, audio, documents, archives, installers, code) and minimum age in days. Shows what would be deleted but deletes nothing until the owner explicitly confirms."""
    key = str(folder or "").strip().lower()
    if key not in ("desktop", "downloads"):
        return "Choose desktop or downloads."
    base = _folder(key)
    if not os.path.isdir(base):
        return "That folder doesn't exist."
    files = _files_for_trash(base, category, older_days)
    counts = {}
    for item in files:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    result = {"folder": key, "category": _trash_category(category),
              "older_days": int(older_days or 0), "total": len(files),
              "categories": counts, "done": False, "preview": files[:60],
              "truncated": len(files) > 60}
    return _trash_result_text(result)


def confirm_trash_folder_files(folder: str, category: str = "", older_days: int = 0) -> str:
    """Actually move matching Desktop or Downloads files to the macOS Trash after the owner explicitly confirmed. Files go to the Trash and can be put back; nothing is permanently erased."""
    key = str(folder or "").strip().lower()
    if key not in ("desktop", "downloads"):
        return "Choose desktop or downloads."
    base = _folder(key)
    if not os.path.isdir(base):
        return "That folder doesn't exist."
    files = _files_for_trash(base, category, older_days)
    paths = [os.path.join(base, item["rel"]) for item in files]
    paths = [p for p in paths if os.path.isfile(p) and not os.path.islink(p)]
    moved, failed = _move_to_trash(paths)
    result = {"folder": key, "category": _trash_category(category),
              "older_days": int(older_days or 0), "total": len(files),
              "done": True, "moved": moved, "failed": failed}
    note(f"Moved {moved} file(s) to Trash from {key}")
    return _trash_result_text(result)


# ---------------------------------------------------------------- downloads
def _safe_filename(name):
    name = os.path.basename(str(name or "").split("?")[0].split("#")[0])
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip(" .")
    return name[:120] or f"download-{int(time.time())}"


def download_url(url):
    """Download an http(s) link straight into Downloads. Returns a small dict, never the URL or its query string."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"error": "Only http and https links can be downloaded."}
    name = _safe_filename(parsed.path.rsplit("/", 1)[-1])
    target = _unique_path(os.path.join(FOLDERS["downloads"], name))
    try:
        os.makedirs(FOLDERS["downloads"], exist_ok=True)
        result = subprocess.run(
            ["curl", "-L", "--fail", "--silent", "--show-error",
             "--connect-timeout", "15", "--max-time", "300",
             "--max-filesize", "536870912", "-o", target, parsed.geturl()],
            capture_output=True, text=True, timeout=320)
    except Exception as e:
        return {"error": f"Download failed: {str(e)[:120]}"}
    if result.returncode != 0:
        try:
            os.remove(target)
        except OSError:
            pass
        return {"error": f"Download failed from {parsed.netloc}."}
    try:
        size = os.path.getsize(target)
    except OSError:
        size = 0
    note("Downloaded a file to Downloads")
    return {"name": os.path.basename(target), "bytes": size, "folder": "Downloads"}


def safari_current_url():
    script = '''tell application "Safari"
  if (count of windows) is 0 then return ""
  return URL of current tab of front window
end tell'''
    ok, out = _osa(script)
    return out if ok else ""


def download_from_safari() -> str:
    """Download the page or file open in Safari's front tab into Downloads. Needs Automation permission for Safari."""
    url = safari_current_url()
    if not url:
        return ("Safari isn't open with a page, or macOS blocked access. Allow Rose to control Safari "
                "in System Settings > Privacy & Security > Automation.")
    result = download_url(url)
    if result.get("error"):
        return result["error"]
    return f"Downloaded {result['name']} to Downloads."


def download_link(link: str) -> str:
    """Download an http(s) link into the owner's Downloads folder. Use this when the owner gives a direct link."""
    result = download_url(link)
    if result.get("error"):
        return result["error"]
    return f"Downloaded {result['name']} to Downloads."


# ------------------------------------------------------------------ screen
def capture_screen():
    """Capture the screen once and return it as a data URL. The temporary file is deleted immediately; nothing is stored."""
    handle, path = tempfile.mkstemp(prefix="rose-screen-", suffix=".jpg")
    os.close(handle)
    try:
        result = subprocess.run(["screencapture", "-x", "-t", "jpg", path],
                                capture_output=True, text=True, timeout=30)
        if result.returncode != 0 or not os.path.exists(path) or os.path.getsize(path) == 0:
            return {"error": ("Couldn't capture the screen. Give Rose Screen Recording permission "
                              "in System Settings > Privacy & Security > Screen Recording.")}
        with open(path, "rb") as handle:
            data = base64.b64encode(handle.read()).decode("ascii")
        return {"image": "data:image/jpeg;base64," + data, "bytes": os.path.getsize(path)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ------------------------------------------------------------- permissions
PERMISSION_PANES = {
    "camera": "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "full_disk": "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles",
}


def open_rose_in_chrome() -> str:
    """Open the Rose dashboard in Chrome, where the microphone keeps working while the window is in the background. Useful when Safari pauses the mic as soon as the owner switches windows."""
    url = "http://127.0.0.1:8765/"
    for app in ("Google Chrome", "Brave Browser"):
        if os.path.isdir(f"/Applications/{app}.app"):
            subprocess.Popen(["open", "-a", app, url])
            note(f"Opened Rose in {app}")
            return (f"Opened Rose in {app}. Allow the microphone once when it asks, "
                    "and it will keep listening while you work in other windows.")
    return "Chrome isn't installed, so Rose will stay in Safari."


def open_permission(pane: str) -> str:
    """Open the right macOS privacy settings pane so the owner can grant access."""
    url = PERMISSION_PANES.get(str(pane or "").strip().lower())
    if not url:
        return "Unknown permission pane."
    subprocess.Popen(["open", url])
    note(f"Opened {pane} permissions")
    return f"Opened {pane} settings."


TOOLS = [music_control, play_music, now_playing, set_volume, adjust_volume, mute_sound,
         take_note, open_tabs, play_youtube, instagram_message, press_send,
         clean_desktop, confirm_clean_desktop, arrange_downloads, confirm_arrange_downloads,
         trash_folder_files, confirm_trash_folder_files,
         download_from_safari, download_link, open_permission, open_rose_in_chrome]