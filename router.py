"""Rose's front door (Gemini only).

  1. fast_command()  Simple commands ("volume 30", "pause", "timer 10 minutes", "open Safari") run directly
                     with no AI at all, so they are instant and cost no Gemini quota.
  2. decide()        Everything else goes to Gemini. This only labels the message: does it need tools
                     (email, calendar, music, reminders, research...) and is it important? quota_guard uses
                     that to decide what is allowed when the daily quota runs low.

No dependencies, and it never touches the rest of Rose, so it is easy to test on its own.
"""
import os
import re

# ------------------------------------------------------------ text helpers
_FILLER = re.compile(r"^(?:(?:hey|ok|okay|hi)\s+)?(?:rose[,\s]+)?(?:please\s+)?"
                     r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?", re.I)
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
          "thirty": 30, "forty": 40, "forty five": 45, "fifty": 50, "sixty": 60, "half an": 0.5, "half a": 0.5}
_UNIT = {"second": 1 / 60, "sec": 1 / 60, "minute": 1, "min": 1, "hour": 60, "hr": 60}


def _clean(text):
    t = text.strip().lower()
    t = re.sub(r"[^\w\s.:+'-]", " ", t)
    t = _FILLER.sub("", t)
    t = re.sub(r"\s+(?:please|now|for me|thanks|thank you)$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


def _trash_category(word):
    """Map a spoken word to the folder-organizer category."""
    word = (word or "").strip().lower()
    if word.startswith("screen"):
        return "screenshots"
    if word.startswith(("image", "photo", "picture")):
        return "images"
    if word.startswith(("video", "movie")):
        return "videos"
    if word in ("audio", "music", "song", "songs"):
        return "audio"
    if word.startswith(("document", "doc")):
        return "documents"
    if word.startswith(("archive", "zip")):
        return "archives"
    if word.startswith(("installer", "dmg")):
        return "installers"
    if word == "code":
        return "code"
    return ""          # "files", "everything" or no word: whole folder


def _num(s):
    s = s.strip().lower()
    if s in _WORDS:
        return _WORDS[s]
    try:
        return float(s)
    except ValueError:
        return None


def _minutes(qty, unit):
    n = _num(qty)
    u = _UNIT.get(unit.rstrip("s").lower())
    return None if n is None or u is None else n * u


_QTY = r"(\d+(?:\.\d+)?|half an|half a|forty five|an|a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty)"
_UNITS = r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)"

_apps_cache = None


def installed_apps():
    """Apps on this Mac as {lowercase name: real name} (cached), so 'open X' only fires for real apps."""
    global _apps_cache
    if _apps_cache is None:
        names = {}
        for d in ("/Applications", "/System/Applications", os.path.expanduser("~/Applications"),
                  "/System/Applications/Utilities", "/Applications/Utilities"):
            try:
                names.update({f[:-4].lower(): f[:-4] for f in os.listdir(d) if f.endswith(".app")})
            except OSError:
                pass
        names.setdefault("apple music", "Music")
        _apps_cache = names
    return _apps_cache


# ------------------------------------------------------------ 1. instant commands
def fast_command(text, tools):
    """Runs a simple command directly. Returns the reply text, or None if this isn't a simple command.

    tools is a dict of Rose's tool functions by name, for example {t.__name__: t for t in TOOLS}.
    Only messages that match a pattern exactly are handled, so real questions are never hijacked.
    """
    t = _clean(text)
    if not t or len(t.split()) > 14:
        return None

    def call(name, *a, **k):
        fn = tools.get(name)
        return fn(*a, **k) if fn else None

    # volume
    m = re.fullmatch(r"(?:set |turn |put )?(?:the )?(?:sound |system )?volume (?:to |at )?(\d{1,3})(?: percent)?", t)
    if m:
        return call("set_volume", int(m.group(1)))
    if re.fullmatch(r"(?:volume up|turn (?:it |the volume )?up|louder|raise the volume|turn up the volume)", t):
        return call("adjust_volume", 10)
    if re.fullmatch(r"(?:volume down|turn (?:it |the volume )?down|quieter|softer|lower the volume|turn down the volume)", t):
        return call("adjust_volume", -10)
    if re.fullmatch(r"(?:mute|mute (?:the )?(?:sound|volume|mac))", t):
        return call("mute_sound", True)
    if re.fullmatch(r"(?:unmute|unmute (?:the )?(?:sound|volume|mac))", t):
        return call("mute_sound", False)

    # music
    if re.fullmatch(r"(?:pause|stop|pause the music|stop the music|pause music|pause the song)", t):
        return call("music_control", "pause")
    if re.fullmatch(r"(?:play|resume|play music|resume music|play the music|resume the music|continue)", t):
        return call("music_control", "play")
    if re.fullmatch(r"(?:next|skip|next song|next track|skip this|skip song|skip the song|skip this song)", t):
        return call("music_control", "next")
    if re.fullmatch(r"(?:previous|previous song|previous track|go back|last song)", t):
        return call("music_control", "previous")
    if re.fullmatch(r"(?:what(?:'s| is) playing|what song is this|what(?:'s| is) this song|now playing)", t):
        return call("now_playing")

    # time
    if re.fullmatch(r"(?:what(?:'s| is) the time|what time is it|time please|tell me the time|current time)", t):
        return call("current_time")

    # timers and reminders
    m = re.fullmatch(rf"(?:set |start |make )?(?:a |an )?{_QTY} {_UNITS} timer(?: for (.+))?", t) \
        or re.fullmatch(rf"(?:set |start )?(?:a |an )?timer for {_QTY} {_UNITS}(?: for (.+))?", t)
    if m:
        mins = _minutes(m.group(1), m.group(2))
        if mins and 0 < mins <= 24 * 60 and "set_timer" in tools:
            return call("set_timer", mins, (m.group(3) or "").strip())
    m = re.fullmatch(rf"remind me (?:in|after) {_QTY} {_UNITS} (?:to|that|about) (.+)", t) \
        or re.fullmatch(rf"remind me (?:to|that|about) (.+) in {_QTY} {_UNITS}", t)
    if m and "set_reminder" in tools:
        g = m.groups()
        qty, unit, msg = (g[0], g[1], g[2]) if re.fullmatch(_QTY, g[0]) and re.fullmatch(_UNITS, g[1]) else (g[1], g[2], g[0])
        mins = _minutes(qty, unit)
        if mins and mins > 0:
            return call("set_reminder", msg, in_minutes=mins)

    # open an app (only if it really is an installed app)
    m = re.fullmatch(r"(?:open|launch|start) (?:the )?([a-z0-9 .+-]{2,30}?)(?: app)?", t)
    if m and m.group(1) in installed_apps():
        return call("open_app", installed_apps()[m.group(1)])

    # YouTube
    m = re.fullmatch(r"(?:play|open|put on|find) (.+?) (?:on|in) youtube", t) \
        or re.fullmatch(r"youtube (.+)", t) or re.fullmatch(r"(?:open youtube and )?play (.+) video(?:s)?", t)
    if m:
        return call("play_youtube", m.group(1).strip())

    # Apple Music by name ("play perfect song", "play perfect on music")
    m = re.fullmatch(r"(?:play|put on) (?:the )?(?:song|track) (.+)", t) \
        or re.fullmatch(r"(?:play|put on) (?!this |that |a |the |some |my )(.+?) (?:song|track)", t) \
        or re.fullmatch(r"(?:play|put on) (.+?) on (?:apple )?music", t) \
        or re.fullmatch(r"(?:open|launch) (?:apple )?music and play (.+)", t)
    if m and "play_music" in tools:
        return call("play_music", m.group(1).strip())

    # Folder tidying (preview first; "confirm ..." actually moves files)
    if re.fullmatch(r"(?:clean ?up|cleanup|clean|tidy|organize|organise|sort|arrange) (?:my |the )?desktop", t):
        return call("clean_desktop")
    if re.fullmatch(r"confirm (?:clean ?up|cleanup|clean|tidy|organize|organise|sort|arrange) (?:my |the )?desktop", t):
        return call("confirm_clean_desktop")
    if re.fullmatch(r"(?:clean ?up|cleanup|clean|tidy|organize|organise|sort|arrange) (?:my |the )?downloads(?: folder)?", t):
        return call("arrange_downloads")
    if re.fullmatch(r"confirm (?:clean ?up|cleanup|clean|tidy|organize|organise|sort|arrange) (?:my |the )?downloads(?: folder)?", t):
        return call("confirm_arrange_downloads")

    # Delete (to the macOS Trash) with a preview first
    if "trash_folder_files" in tools:
        trash = re.fullmatch(
            r"(?:delete|trash|remove|get rid of|erase) (?:all |the |my )?(old )?"
            r"(?:(screenshots?|screen shots?|images?|photos?|pictures?|videos?|movies?|audio|music|songs?|"
            r"documents?|docs?|archives?|zips?|installers?|dmgs?|code|files?) )?"
            r"(?:(?:older than|over|past) (\d+) days? )?"
            r"(?:from |on |in )(?:my |the )?(desktop|downloads)(?: folder)?", t)
        if trash:
            old, word, days, folder = trash.groups()
            category = _trash_category(word)
            age = int(days) if days else (30 if old else 0)
            return call("trash_folder_files", folder, category, age)
        confirmed = re.fullmatch(
            r"confirm (?:delete|trash|remove|erase) (?:all |the |my )?(old )?"
            r"(?:(screenshots?|screen shots?|images?|photos?|pictures?|videos?|movies?|audio|music|songs?|"
            r"documents?|docs?|archives?|zips?|installers?|dmgs?|code|files?) )?"
            r"(?:(?:older than|over|past) (\d+) days? )?"
            r"(?:from |on |in )(?:my |the )?(desktop|downloads)(?: folder)?", t)
        if confirmed:
            old, word, days, folder = confirmed.groups()
            category = _trash_category(word)
            age = int(days) if days else (30 if old else 0)
            return call("confirm_trash_folder_files", folder, category, age)

    # Download the current Safari page/file
    if re.fullmatch(r"(?:download|save) (?:this|(?:the )?current (?:page|tab|link)) from safari", t):
        return call("download_from_safari")

    # Keep the mic alive in the background: Chrome doesn't pause speech in hidden tabs
    if re.fullmatch(r"(?:open|launch|show|move) (?:rose |the hud |this )?(?:in|to) (?:google )?chrome", t):
        return call("open_rose_in_chrome")

    # Open a macOS privacy pane so the owner can grant access
    m = re.fullmatch(r"(?:open |show )?(camera|microphone|screen recording|automation|accessibility|full disk access) (?:permissions?|settings)", t)
    if m:
        pane = {"screen recording": "screen", "full disk access": "full_disk"}.get(m.group(1), m.group(1))
        return call("open_permission", pane)

    # quick note
    if re.fullmatch(r"(?:take|make|write|save) (?:a )?note(?: that| saying| to myself| called)?:? .+", t):
        body = re.search(r"note(?: that| saying| to myself| called)?[:,]?\s+(.+)$", text.strip(), re.I)
        if body:
            return call("take_note", "Note from Rose", body.group(1).strip())
    return None


_ACTION = re.compile(r"\b(remind|schedule|calendar|meeting|event|email|e-mail|mail|inbox|draft|send|text|message|dm|"
                     r"instagram|whatsapp|call|book|add|create|delete|cancel|save|routine|play|open|set|turn|"
                     r"briefing|brief me|good morning|note|alarm|timer|volume|find (?:my )?file|search my|remember|forget|"
                     r"research|look up|look into|investigate|find out)\b", re.I)
_WEB = re.compile(r"\b(search|google|latest|news|headline|today'?s|tonight|tomorrow'?s|this week|this month|this year|"
                  r"right now|currently|current|who (?:is|was|are)|president|prime minister|\bceo\b|champion|winner|mayor|price|prices|"
                  r"cost of|stock|crypto|score|who won|release date|released|announced|launch(?:ed|es)?|rumou?rs?|leak(?:s|ed)?|"
                  r"specs?|specifications?|features? of|review|reviews|deal|discount|where to buy|buy|weather|forecast|"
                  r"near me|compare|versus|\bvs\b|recommend|best|"
                  r"version|update|patch notes|20[2-3]\d|iphone\s*\d+|galaxy\s*s?\d+|pixel\s*\d+|macbook|playstation|ps5|"
                  r"xbox|gpt-?\d|gemini|claude|chatgpt|windows\s*\d+|ios\s*\d+|android\s*\d+)\b", re.I)
_HEAVY = re.compile(r"\b(explain|why (?:is|does|do|did|are)|how (?:do|does|can|should|would|to)|step by step|"
                    r"write (?:me )?(?:a|an|the)|essay|code|python|javascript|function|debug|error|translate|analy[sz]e|"
                    r"summari[sz]e|plan|strategy|pros and cons|difference between|important|advanced|detailed?|"
                    r"in depth|calculate|solve|equation|prove|legal|medical|doctor|diagnos|invest|tax)\b", re.I)
_MATH = re.compile(r"\d\s*[-+*/x^]\s*\d")

# ------------------------------------------------------------ 2. what kind of message is this?
def decide(text):
    """Returns {"provider": "gemini", "reason", "tools", "important"}.

    tools=True   the message needs Rose's tools, so send them along (plain chat gets only memory tools).
    important=True  email, calendar, reminders, research or current information: these keep working
                    even when the daily quota is nearly used up, while casual chat pauses first.
    """
    raw = text.strip()
    d = {"provider": "gemini", "reason": "chat", "tools": False, "important": False}
    if _ACTION.search(raw):
        d.update(reason="needs tools or research", tools=True, important=True)
    elif _WEB.search(raw):
        d.update(reason="needs current information", important=True)
    elif _HEAVY.search(raw) or _MATH.search(raw):
        d.update(reason="needs deeper reasoning")
    return d
