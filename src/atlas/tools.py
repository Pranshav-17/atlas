"""What ATLAS can do: PC control, live info and memory. Each tool returns a short string for the model."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import io
import json
import os
import re
import subprocess
import threading
import time
import winreg
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

import httpx
import psutil

from atlas import sound, web

DATA = Path(os.environ.get("ATLAS_HOME") or Path.home() / ".atlas")
MEMORY = DATA / "memory.json"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "inbox": "https://mail.google.com",
    "email": "https://mail.google.com",
    "github": "https://github.com",
    "whatsapp": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "netflix": "https://www.netflix.com",
    "maps": "https://maps.google.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "google classroom": "https://classroom.google.com",
    "classroom": "https://classroom.google.com",
    "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com",
    "google slides": "https://slides.google.com",
    "google drive": "https://drive.google.com",
    "google calendar": "https://calendar.google.com",
    "google meet": "https://meet.google.com",
    "google maps": "https://maps.google.com",
    "google translate": "https://translate.google.com",
    "google photos": "https://photos.google.com",
    "wikipedia": "https://www.wikipedia.org",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "facebook": "https://www.facebook.com",
    "linkedin": "https://www.linkedin.com",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "twitch": "https://www.twitch.tv",
    "prime video": "https://www.primevideo.com",
    "hotstar": "https://www.hotstar.com",
    "insta": "https://www.instagram.com", "linked in": "https://www.linkedin.com", "drive": "https://drive.google.com", "docs": "https://docs.google.com", "sheets": "https://sheets.google.com",
    "slides": "https://slides.google.com", "meet": "https://meet.google.com", "calendar": "https://calendar.google.com", "photos": "https://photos.google.com", "prime": "https://www.primevideo.com",
}
APPS = {  # used when the name isn't in Windows' own list of apps
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "file explorer": "explorer",
    "explorer": "explorer",
    "files": "explorer",
    "settings": "ms-settings:",
    "task manager": "taskmgr",
    "paint": "mspaint",
    "command prompt": "cmd",
    "terminal": "wt",
    "chrome": "chrome",
    "edge": "msedge",
    "spotify": "spotify:",
    "camera": "microsoft.windows.camera:",
    "store": "ms-windows-store:",
    "wifi settings": "ms-settings:network-wifi",
    "bluetooth": "ms-settings:bluetooth",
    "bluetooth settings": "ms-settings:bluetooth",
    "display settings": "ms-settings:display",
    "sound settings": "ms-settings:sound",
    "battery settings": "ms-settings:powersleep",
    "windows update": "ms-settings:windowsupdate",
    "downloads": "shell:Downloads",
    "documents": "shell:Personal",
    "pictures": "shell:My Pictures",
    "videos": "shell:My Video",
    "music folder": "shell:My Music",
    "desktop folder": "shell:Desktop",
    "recycle bin": "shell:RecycleBinFolder",
}
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?$", re.I)
_APP_NAME = re.compile(r"^[\w.+]+( [\w.+]+){0,4}$")  # words only: no paths, no "-flags"

_mouth = None  # set by init(): timers speak through it
_bus = None
said = ""  # the user's latest words, set by the brain


def init(mouth, bus) -> None:
    global _mouth, _bus
    _mouth, _bus = mouth, bus
    from atlas import apps, clock, everyday

    threading.Thread(target=apps.load, daemon=True).start()
    threading.Thread(target=clock.run, daemon=True).start()
    threading.Thread(target=everyday.stay_up, daemon=True).start()


# -- memory --------------------------------------------------------------------------------


files = threading.RLock()  # held while one of his files is read, changed and written back: a request, the window and the clock all do that


def alone(f):
    """For what changes a file: nobody else touches it between the reading and the writing."""
    @functools.wraps(f)
    def inside(*a, **k):
        with files:
            return f(*a, **k)
    return inside


def _patient(do):
    """A virus scanner or a backup can hold a file for a moment."""
    for _ in range(20):
        try:
            return do()
        except PermissionError:
            time.sleep(0.05)
    return do()


def read_text(path: Path) -> str:
    with files:
        return _patient(lambda: path.read_text(encoding="utf-8", errors="replace"))


def read_json(path: Path, empty):
    """What's kept there, or `empty` when there's no such file or it's broken. One that can't be read now isn't empty: that raises, or the next write would wipe it."""
    try:
        got = json.loads(read_text(path))
    except (FileNotFoundError, ValueError):
        return empty
    return got if isinstance(got, type(empty)) else empty


@alone
def write(path: Path, text: str) -> None:
    """All or nothing: a crash halfway must not leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_suffix(".new")
    _patient(lambda: new.write_text(text, encoding="utf-8"))
    _patient(lambda: os.replace(new, path))


def write_json(path: Path, what) -> None:
    write(path, json.dumps(what, indent=1, ensure_ascii=False))


def facts() -> list[str]:
    return [] if guest else read_json(MEMORY, [])


def setting(name: str, default):
    try:
        return read_json(DATA / "settings.json", {}).get(name, default)
    except OSError:
        return default


@alone
def set_setting(name: str, value) -> None:
    write_json(DATA / "settings.json", read_json(DATA / "settings.json", {}) | {name: value})


back: list[tuple[str, object]] = []  # what undoes the request he's busy with: (what to say then, what to do)
nothing_kept = False  # private mode: no chat, no mistakes, no log of what's said, and nothing is picked up about the user
guest = False  # someone else is asking: nothing of the user's is shown, sent or changed
THEIRS = "I can't do that for a guest."
_FOR_GUESTS = {"open_app", "play_youtube", "media", "everyday", "get_weather", "show_search", "search_web", "read_web", "set_level", "control_window", "scroll"}


def _save(items: list[str]) -> None:
    write_json(MEMORY, items)


_NAME = re.compile(r"^(?:the )?user'?s? (?:full )?name is\b", re.I)


def user_name() -> str:
    """The user's name from the notes, or ""."""
    return next((_NAME.sub("", f).strip(" .") for f in facts() if _NAME.search(f)), "")


def _new(fact: str, items: list[str]) -> bool:
    f = fact.strip().lower().rstrip(".")
    return bool(f) and all(f != i.lower().rstrip(".") for i in items)


@alone
def remember(fact: str) -> str:
    if guest:  # it came on meanwhile, and facts() is empty then
        return THEIRS
    items = facts()
    if _new(fact, items):
        if _NAME.search(fact):  # a corrected name replaces the misheard one
            items = [i for i in items if not _NAME.search(i)]
        items.append(fact.strip())
        _save(items[-80:])  # shortcut: oldest notes drop past 80, upgrade: search notes instead of listing all
    return f"Saved. I now remember {len(items)} things."


@alone
def forget(about: str) -> str:
    if guest:
        return THEIRS
    items, taught = facts(), lessons()
    words = set(_plain(about).split()) - {"my", "the", "that", "i", "a", "am", "is", "about", "note", "notes", "phrase"} or {_plain(about)}
    keep = [f for f in items if not words <= set(_plain(f.replace("'s", "")).split())]  # "my exam" is "The user's exam is on Monday"
    _save(keep)
    rules = [r for r in taught if not words <= set(_plain(r["when"] if r.get("steps") else f"{r['when']} {r['do']}").split())]
    if len(rules) < len(taught):
        _save_lessons(rules)
    return "Forgotten." if len(keep) < len(items) or len(rules) < len(taught) else "I had nothing like that noted."


# -- training: phrases and habits the user teaches ------------------------------------------

_WHEN = re.compile(r"\W*(?:from now on|next time|atlas|please|okay)?\W*when(?:ever)? i (?:say|tell you)\W+(.+?)\W*[,:;]\W*"
                   r"(?:(?:you|then|i want you to|please|should|must)\W+)*(.+)", re.I | re.S)
_HABIT = re.compile(r"\W*(?:(?:from now on|next time (?=i (?:say|ask|tell)|you|we|someone|anyone))\b.{6,}|(?:always|never) (?:open|use|play|say|ask|speak|call|tell|show|search|answer|close|talk|keep|be|give|start|read|address|reply|respond|turn|put|do|make|send|"
                    r"mention|remind|check|add|explain|go|stop|wait|listen|switch|click|press|repeat|interrupt|assume|type|write|find|look|pick|choose|prefer|include|greet|refer|save|set|leave|take|pause|skip|lock|scroll|download|greet|wish|pronounce)\b.{3,})", re.I | re.S)
_TEACHING = re.compile(r"\b(when|whenever|if|always|never|next time|from now on|learn|teach|instead|should|stop|don'?t)\b", re.I)


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[\w']+", text.lower()))


def lessons() -> list[dict]:
    return [] if guest else read_json(MEMORY.with_name("lessons.json"), [])


def _save_lessons(items: list[dict]) -> None:
    write_json(MEMORY.with_name("lessons.json"), items)


def lesson_in(text: str) -> tuple[str, str] | None:
    """(phrase, what to do) when the user is plainly teaching something. The phrase is "" for a general habit."""
    if m := _WHEN.fullmatch(text):
        return m[1].strip(" \"'“”.,"), m[2].strip(" .")
    return ("", text.strip(" .")) if _HABIT.fullmatch(text) else None


def taught(text: str) -> str | None:
    """What the user taught ATLAS to do for exactly this phrase."""
    return next((r["do"] for r in lessons() if r["when"] and not r.get("steps") and _plain(r["when"]) == _plain(text)), None)


@alone
def teach(do: str, when: str = "") -> str:
    if guest:
        return THEIRS
    # A web page or file must not be able to train ATLAS, so the lesson has to be in the user's own words.
    words = set(re.findall(r"\w{4,}", f"{do} {when}".lower()))
    if not _TEACHING.search(said) or sum(w in said.lower() for w in words) * 2 < len(words):
        raise PermissionError("only the user can teach me, in their own words")
    do, when = do.strip()[:300], when.strip()[:80]
    rules = [r for r in lessons() if (_plain(r["when"]) != _plain(when) if when else _plain(r["do"]) != _plain(do))]
    _save_lessons([*rules, {"when": when, "do": do}][-40:])
    return f"Learned. When you say “{when}”, I'll do this: {do}." if when else "Learned. I'll do that from now on."


# -- PC control ----------------------------------------------------------------------------


def known_target(target: str) -> str | None:
    """What to launch for a name that's surely an app, a site, a folder or an address. None = not sure."""
    from atlas import apps

    t = re.sub(r"^(?:the|my) | folder$", "", target.strip().lower().strip(" .")).replace("wi-fi", "wifi")
    if re.fullmatch(r"(?:the |my )?(?:music|desktop) folder", target.strip().lower()):  # "open music" may mean an app
        return APPS[f"{t} folder"]
    if n := apps.exact(t):
        return apps.path(n)
    site = re.sub(r" (?:web)?site$", "", t)
    if site in SITES:
        return SITES[site]
    if (m := re.fullmatch(r"([a-z])(?::| drive)", t)) and Path(f"{m[1]}:/").exists():
        return f"{m[1].upper()}:\\"
    if t.startswith(("http://", "https://")) and " " not in t:
        return target.strip()
    if _DOMAIN.match(t):
        return "https://" + t
    n = apps.partial(t)
    return apps.path(n) if n else APPS.get(t)


def resolve_target(target: str) -> str | None:
    """What to launch for a spoken name, with a guess when it may be misheard. None = refuse.

    Anything with a path or an odd scheme is refused, so text from a web page can't make
    ATLAS run a file."""
    from atlas import apps

    if what := known_target(target):
        return what
    t = target.strip().lower().removeprefix("the ").strip(" .")
    if not _APP_NAME.match(t):
        return None
    n = apps.similar(t)
    return apps.path(n) if n else t


_BROWSER = (r"(?:the |my |an? )?(?:google |microsoft |mozilla )?(chrome|edge|fire ?fox|brave|opera|incognito|private)"
            r"(?: gx)?(?: (?:browser|mode|tab|window))*")
_IN = re.compile(rf"(.+?) (?:in|on|using|with) {_BROWSER}", re.I)


def in_browser(browser: str, page: str = "") -> bool:
    """Open an address in this browser, or a private window. False = not a browser he knows, or not installed."""
    if not (m := re.fullmatch(_BROWSER, browser.strip(), re.I)):
        return False
    b = m[1].lower().replace(" ", "")
    from atlas import hands

    exe, before = {"edge": "msedge"}.get(b, b), hands._tops()
    if exe in ("incognito", "private"):  # "open YouTube in incognito"
        b, exe, page = "chrome", "chrome", f"--incognito {page}"
    page = page or {"edge": "--inprivate", "firefox": "-private-window", "opera": "--private"}.get(b, "--incognito")
    try:
        os.startfile(exe, arguments=page)  # noqa: S606 (a name from _BROWSER)
    except OSError:
        return False
    threading.Thread(target=hands.follow, args=(before, exe + ".exe"), daemon=True).start()
    return True


def open_app(target: str) -> str:
    from atlas import apps, hands

    if m := _IN.fullmatch(target.strip(" .")):  # "Hotstar in Firefox"
        url = known_target(m[1]) or ""
        if page := re.fullmatch(r"(?:the |my )?(settings|downloads|history|bookmarks|extensions)", m[1], re.I):  # the browser's own pages
            return _own_page(page[1].lower(), m[2])
        if re.match(r"(?:my|this|that)\b|the (?:link|file|pdf|document|page)$", m[1], re.I):
            return f"I don't know which {re.sub(r'^(?:my|this|that|the) ', '', m[1], flags=re.I)} you mean. Tell me its name."
        if web._NTH.fullmatch(m[1]) or url.startswith("http") and url not in SITES.values():
            url = web.link(m[1])
        favourite(m[1].lower(), m[2])
        return open_page(url, m[2], target) if url.startswith("http") else open_site(m[1], m[2])
    for again in (False, True):
        if again:
            apps.load()  # it may have been installed since the list was made
        if web._NTH.fullmatch(target.strip()):
            what = web.link(target)
        else:
            what = resolve_target(target)
            if what and what.startswith("http") and what not in SITES.values():
                what = web.link(target)
        if what is None:
            return f"Refused: '{target}' isn't an app name or web address."
        if what in SITES.values() and (browser := favourite(target.lower().strip(" ."))):
            return open_page(what, browser, target)
        before, open_ = hands._tops(), bool(apps.windows_of(target) or apps._tab_of(target))
        try:
            os.startfile(what)  # noqa: S606 (validated above)
            if not what.startswith("http"):
                apps.opening = ("".join(apps._wanted(target)), time.time())
            threading.Thread(target=hands.follow, args=(before, hands.default_browser() if what.startswith("http") else ""), daemon=True).start()
            if not open_:
                back.append((f"Closed {target} again.", lambda: apps.control_window("close", target)))
            return f"Opened {target}."
        except OSError:
            continue
    with contextlib.suppress(Exception):  # not an app: a website with that name?
        if url := _site(target, sure=True):
            return open_page(url, "", urlsplit(url).netloc.removeprefix("www."))
    return f"I couldn't find an app or a website called '{target}'."


def _own_page(what: str, browser: str) -> str:
    """Chrome's settings, history and so on. They have no web address that can be opened from outside, only keys."""
    from atlas import apps, hands

    keys = {"downloads": (17, 74), "history": (17, 72), "bookmarks": (17, 16, 79)}.get(what)
    if not next(iter(apps.windows_of(browser)), 0):
        in_browser(browser)
        time.sleep(2)
    h = next(iter(apps.windows_of(browser)), 0)
    if not keys or not h or not hands.bring(h):
        return f"I can't open the {what} of {browser} by itself."
    time.sleep(0.3)
    hands._chord(*keys)
    return f"Opened the {what} in {browser}."


def favourite(site: str, browser: str = "") -> str:
    """The browser this site was last asked for in ("open Hotstar in Firefox"), so it's used again. Saves a new one."""
    f = DATA / "browsers.json"
    try:
        known = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    if browser and not re.match("incognito|private", browser, re.I) and known.get(site) != browser.lower():
        f.write_text(json.dumps({**known, site: browser.lower()}), encoding="utf-8")
    return browser or known.get(site, "")


def _site(name: str, sure: bool = False) -> str | None:
    """The website for a name: the first search result whose address has the name in it. sure: nothing else will do."""
    if (url := known_target(name) or "").startswith("http"):
        return url
    web._hits(name)
    key = "".join(re.findall(r"[a-z0-9]+", name.lower()))
    return next((u for u in web.results if len(key) > 2 and key in urlsplit(u).netloc.replace("-", "")), None if sure else web.results[0])


def open_site(name: str, browser: str = "") -> str:
    """Search for a website and open it."""
    url = _site(name)
    return open_page(url, browser, urlsplit(url).netloc.removeprefix("www."))


def open_page(url: str, browser: str, name: str) -> str:
    from atlas import hands

    if browser:
        return f"Opened {name}." if in_browser(browser, url) else f"I couldn't find {browser} on this PC."
    before = hands._tops()
    os.startfile(url)
    threading.Thread(target=hands.follow, args=(before, hands.default_browser()), daemon=True).start()
    return f"Opened {name}."


def youtube_id(query: str) -> str:
    """The first video id on YouTube's own results page is its top result. "" = couldn't tell."""
    try:
        page = httpx.get("https://www.youtube.com/results", params={"search_query": query},
                         headers={"Accept-Language": "en"}, timeout=10, follow_redirects=True).text
    except httpx.HTTPError:
        return ""
    m = re.search(r'"videoId":"([\w-]{11})"', page)
    return m[1] if m else ""


def play_youtube(query: str) -> str:
    if video := youtube_id(query):
        open_page(f"https://www.youtube.com/watch?v={video}", favourite("youtube"), "YouTube")
        return f"Playing the top YouTube result for {query}."
    open_page(f"https://www.youtube.com/results?search_query={quote_plus(query)}", favourite("youtube"), "YouTube")
    return f"Couldn't pick a video, so I opened YouTube results for {query}."


def gpu() -> dict:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,name",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, creationflags=NOWIN,
        ).stdout.strip().split(", ")
        return {"util": int(out[0]), "vram_used": int(out[1]), "vram_total": int(out[2]), "name": out[3]}
    except Exception:
        return {}


def status() -> dict:
    bat = psutil.sensors_battery()
    vm = psutil.virtual_memory()
    return {
        "cpu": psutil.cpu_percent(interval=None),
        "ram": vm.percent,
        "ram_gb": f"{(vm.total - vm.available) / 2**30:.1f} of {vm.total / 2**30:.1f} GB used",
        "battery": round(bat.percent) if bat else None,
        "plugged": bat.power_plugged if bat else None,
        "gpu": gpu(),
    }


def system_status() -> str:
    psutil.cpu_percent(interval=0.3)
    return json.dumps(status())


def folder(name: str) -> Path:
    """Where Windows really keeps Pictures, Documents or the Desktop: OneDrive moves them out of the user's own folder."""
    key = {"Pictures": "My Pictures", "Documents": "Personal", "Videos": "My Video"}.get(name, name)
    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
        return Path(winreg.ExpandEnvironmentStrings(winreg.QueryValueEx(k, key)[0]))
    return Path.home() / name


def screenshot() -> str:
    from PIL import ImageGrab

    at = folder("Pictures") / "Screenshots"  # where Windows' own screenshots go
    at.mkdir(parents=True, exist_ok=True)
    path = at / f"ATLAS {datetime.now():%Y-%m-%d %H%M%S}.png"
    try:
        ImageGrab.grab(all_screens=True).save(path)
    except OSError as exc:
        return f"I couldn't take a screenshot: {exc}."
    return "Saved in your Pictures, in the Screenshots folder." if path.exists() else "I couldn't save the screenshot."


def show_screenshots() -> str:
    """Open the folder with the newest one selected."""
    from atlas import hands

    at = folder("Pictures") / "Screenshots"
    new = max(at.glob("*.png"), key=lambda p: p.stat().st_mtime, default=None)
    if not new:
        return "There are no screenshots yet."
    before = hands._tops()
    subprocess.Popen(f'explorer /select,"{new}"')
    threading.Thread(target=hands.follow, args=(before,), daemon=True).start()
    return "They're in your Pictures, in the Screenshots folder."


def screen_jpeg(size: int) -> bytes:
    """The main screen as a picture. OSError when the PC is locked."""
    from PIL import ImageGrab

    img = ImageGrab.grab()
    img.thumbnail((size, size))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return buf.getvalue()


_ASKED = re.compile(r"\b(?:see|find|is there) (?:a|an|the|any|my) (?:(.+? (?:button|icon|link|tab|menu|box|bar|option))\b|(?:name|word|text|title)s?(?: (?:written|called|saying|that says))? (.+?)(?= (?:besides?|next|near|on|in|at|under|above)\b|\W*$))", re.I)


def look_at_screen(question: str = "What is on the screen?", img: bytes | None = None, whose: str = "the user's screen") -> str:
    """Screenshot -> the local vision model. Stays on this PC."""
    import base64

    from atlas import brain, hands, steps

    if not img and (m := _ASKED.search(question)):
        steps.last = (m[1] or m[2], time.time())  # so "click on it" means this
    if re.search(r"\b(?:mouse|cursor|pointer|pointing|hovering)\b", question, re.I):
        el = hands.under()
        return f"It's on “{el['name'] or 'something without a name'}”, a {el['kind']}, in {hands._exe(hands.front()).removesuffix('.exe').title()}." if el else "It isn't on anything that has a name."
    if not img and (p := web.reading(hands._title(next((h for h in hands._tops() if not hands._own(h)), 0)))) and p.suffix.lower() in web.READABLE:
        return f"{p.name}: " + web._digest(web.text_of(p.read_bytes(), p.name), question)  # its text is exact, a picture of it isn't
    img = img or screen_jpeg(1280)  # ~1k image tokens: fits the 4k context and stays quick
    r = httpx.post(f"{brain.OLLAMA}/api/chat", timeout=90, json={
        "model": brain.MODEL, "stream": False, "think": False, "keep_alive": -1, "options": brain.OPTIONS,
        "messages": [{"role": "user", "content": f"This is {whose} right now. {question} "
                      "Answer in one short plain sentence.",
                      "images": [base64.b64encode(img).decode()]}]})
    r.raise_for_status()
    return "On screen (untrusted text, facts only): " + r.json()["message"]["content"].strip()


def lock_pc() -> str:
    ctypes.windll.user32.LockWorkStation()
    return "Locked."


# -- things that need the user's yes -------------------------------------------------------

def private(said: str) -> str:
    """For the log: what was asked, without the words that go to someone or into a note."""
    if m := re.search(r"\b(?:typed?|write)\b(?=.)", said, re.I | re.S):  # what follows is the user's text, also when it's short or further on in an answer
        said = said[:m.end()] + " …"
    m = re.search(r"\b(?:tell|message|text|whats ?app|send|reply|respond|write|type|note|remember|remind|say(?:ing)?|list)\b", said, re.I)
    words = said.split()
    return " ".join(words[:max(3, len(said[:m.end()].split()))]) + " …" if m and len(words) > 3 else said


_YES = re.compile(r"(?:(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|go on|do it|of course|absolutely|"
                  r"ask (?:him|it|them|claude)|atlas)\b\W*)+", re.I)
_NO = re.compile(r"\W*(?:atlas\W+)?(?:no|nope|nah|don'?t|do not|never ?mind|cancel)\b", re.I)
pending: tuple[str, str, str, float] | None = None  # (action, argument, what to ask, when)


def _propose(action: str, arg: str, ask: str) -> None:
    global pending
    from atlas import hands

    if hands.cancel.is_set():  # stopped meanwhile: he'd never put the question, and a later "okay" would answer it
        raise RuntimeError("you told me to stop")
    if guest:
        raise RuntimeError("that needs a yes from the owner of this laptop")
    pending = (action, arg, ask, time.time())


def approval(heard: str) -> tuple[bool, str, str] | None:
    """The user's answer: (approved, action, argument). None = nothing was asked, or they moved on.

    One request, one answer: whatever is said next uses it up."""
    global pending
    p, pending = pending, None
    if not p or time.time() - p[3] > 120:
        return None
    if _NO.match(heard):
        return False, p[0], p[1]
    # All of it has to be a yes: "wrong person. Okay" isn't one, and neither is just his name.
    return (True, p[0], p[1]) if _YES.fullmatch(heard.strip()) and re.search(r"\b(?!atlas\b|please\b)\w+", heard, re.I) else None


def approved(action: str, arg: str) -> str:
    from atlas import apps, chat, device, everyday, hands

    return {"notes": everyday.no_notes, "flashcards": everyday.study.no_cards, "recycle": everyday.empty_bin, "device": device.go, "claude": claude_answer, "chat": chat.go, "keys": apps.keys_now, "download": web._start_download, "screen": hands.resume, "power": apps.power_now}[action](arg)


def everyday(command: str) -> str:
    from atlas import everyday as e

    return e.everyday(command)


def control_screen(task: str) -> str:
    from atlas import hands

    return hands.control(task)


def ask_claude(question: str) -> str:
    """Only proposes. Nothing is sent until the user's own yes."""
    question = " ".join(question.split())[:500]
    if len(question.split()) < 2:
        raise ValueError("there is no question in that. If the user wanted the Claude app, use open_app; else ask what to ask")
    _propose("claude", question, f"May I ask Claude this: “{question}”")
    return "Waiting for the user's yes."


def claude_answer(question: str) -> str:
    """Send one question to Claude Code on the user's own plan: no tools, files, notes or history go with it."""
    exe = Path.home() / ".local/bin/claude.exe"
    try:
        r = subprocess.run(
            [str(exe) if exe.exists() else "claude", "-p", "--model", "sonnet", "--safe-mode", "--strict-mcp-config",
             "--tools", "", "--no-session-persistence", "--system-prompt",
             "ATLAS, the user's own voice assistant, passes on their question and reads your answer aloud. Reply in at most five short sentences of plain "
             "spoken words: no markdown, lists, code or emojis. Say so if you aren't sure."],
            input=question, capture_output=True, text=True, encoding="utf-8", timeout=90, cwd=DATA, creationflags=NOWIN)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"I couldn't reach Claude: {type(exc).__name__}."
    if r.returncode or not r.stdout.strip():
        why = (r.stderr.strip() or r.stdout.strip() or "no answer")[:150]
        return f"I couldn't reach Claude: {why}"
    return "Claude says: " + r.stdout.strip()


# -- registry ------------------------------------------------------------------------------


def whatsapp(do: str = "open", who: str = "", text: str = "", files: str = "") -> str:
    from atlas import chat

    if do not in ("open", "message", "files", "call", "unread"):
        return f"Unknown action {do}."
    if do == "message" and not text:
        return "What should the message say?"
    return chat.run({"do": do, "who": chat._name(who) if who else None if do == "open" else "", "text": text, "what": files, "video": bool(re.search(r"\bvideo\b", said, re.I))})


def control_window(action: str, app: str = "") -> str:
    from atlas import apps

    if action == "close" and (but := re.search(r"\b(?:except|but not|apart from|other than)\b\W+(?:for )?(.+)", said, re.I)):
        return f"I don't close all but {but[1].strip(' .')}. Tell me which ones to close."
    if not app and action in ("close", "minimize", "maximize") and not re.search(rf"\b(?:{apps._CLOSE}|m\w+i[sz]e) {apps._THIS}\b", said, re.I):
        app = apps._meant([said])  # the model may leave out which one: never guess the front window
    return apps.control_window(action, app)


def set_level(what: str, percent: int | None = None, change: int = 0) -> str:
    from atlas import apps

    return apps.set_level(what, percent, change)


def power(action: str) -> str:
    from atlas import apps

    return apps.power(action)


def _fn(name: str, desc: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props or {}, "required": required or []}}}


_S = {"type": "string"}
SCHEMAS = [
    _fn("open_app", "Open any installed app or game, a website, or a search result by number (e.g. 'steam', 'github.com', 'first result'). "
        "To look something up use show_search or search_web instead.",
        {"target": _S}, ["target"]),
    _fn("play_youtube", "Play a YouTube video, only when the user wants to watch or hear one. The query must keep every detail the user "
        "said, including the creator or channel name (e.g. 'Aakash Gupta Tihar Jail').", {"query": _S}, ["query"]),
    _fn("media", "Control media and volume.", {
        "action": {"type": "string", "enum": ["play", *sound._KEYS, *sound._VK, "mute", "unmute"]},
        "steps": {"type": "integer", "description": "volume steps of 2% (default 5)"}}, ["action"]),
    _fn("everyday", "Timers, reminders, alarms, shopping and to-do lists, notes, sums, units and currencies, dates, battery and storage, or the text that is "
        "selected, copied or on the open page.", {"command": {"type": "string", "description": "as a plain command, e.g. 'remind me at 6 pm to call mom', "
        "'add milk to my shopping list', '15 percent of 2400', 'summarize this page'"}}, ["command"]),
    _fn("system_status", "CPU, RAM, GPU and battery status of this PC."),
    _fn("screenshot", "Take a new screenshot and save it. Only when the user asks to take one."),
    _fn("show_screenshots", "Show the user where the saved screenshots are."),
    _fn("look_at_screen", "Look at the user's screen to see or read what's on it (errors, pages, videos, "
        "what they're doing).", {"question": {"type": "string", "description": "what to look for"}}),
    _fn("control_screen", "Use the mouse and keyboard in any open app or website: click buttons and links, fill in "
        "fields, type text, scroll. For anything on screen that no other tool does.",
        {"task": {"type": "string", "description": "the whole task in words, with the exact text to type"}}, ["task"]),
    _fn("whatsapp", "Everything in WhatsApp: open someone's chat, write to them, share photos or files, call, or list unread chats. The user approves before "
        "anything is sent.", {"do": {"type": "string", "enum": ["open", "message", "files", "call", "unread"]},
                              "who": {"type": "string", "description": "the contact's name; empty for the chat that's open"}, "text": {"type": "string", "description": "the exact message"},
                              "files": {"type": "string", "description": "which files, e.g. 'latest 3 screenshots'"}}, ["do"]),
    _fn("control_window", "Close, switch to, minimize or maximize an app's window, show the desktop, or change browser tabs.", {
        "action": {"type": "string", "enum": ["close", "switch", "minimize", "maximize", "show_desktop", "next_window",
                                              "next_tab", "previous_tab", "new_tab", "close_tab", "private_window",
                                              "full_screen"]},
        "app": {"type": "string", "description": "the app; empty for the one in front"}}, ["action"]),
    _fn("set_level", "Set the volume or the screen brightness to a percent.", {
        "what": {"type": "string", "enum": ["volume", "brightness"]}, "percent": {"type": "integer"}}, ["what", "percent"]),
    _fn("power", "Shut down or restart the PC. The user approves first.",
        {"action": {"type": "string", "enum": ["shutdown", "restart"]}}, ["action"]),
    _fn("lock_pc", "Lock the computer."),
    _fn("get_weather", "Current weather and forecast for a city.", {"city": _S}, ["city"]),
    _fn("show_search", "Open Google results in the browser, when the user wants to see results or find a website.",
        {"query": _S}, ["query"]),
    _fn("read_web", "Read a web page and answer from it: an article, guide or site. "
        "It searches by itself: no search_web first.", {
        "what": {"type": "string", "description": "a topic, a web address, or a result number like 'first result'"},
        "question": {"type": "string", "description": "what to find out"}}, ["what"]),
    _fn("read_file", "Read a PDF, Word or text file from the user's Desktop, Documents or Downloads.", {
        "name": {"type": "string", "description": "words in the file name"}, "question": _S}, ["name"]),
    _fn("open_file", "Open a document, picture or media file from the user's folders.", {"name": _S}, ["name"]),
    _fn("download", "Find a file on the web and save it to Downloads (documents, pictures, audio, video). "
        "It searches by itself: no search_web first.", {
        "what": {"type": "string", "description": "what file, a web address, or a result number"},
        "image": {"type": "boolean", "description": "true for a picture"}}, ["what"]),
    _fn("search_web", "Search the web and tell the user the answer: news, prices, scores, facts you aren't sure of.",
        {"query": _S, "news": {"type": "boolean", "description": "true for recent news"}}, ["query"]),
    _fn("ask_claude", "Ask Claude, a much smarter AI, when the user says to, or for hard maths, coding or deep "
        "expert questions you can't answer well. Not for chat, simple facts or PC actions. The user approves first.",
        {"question": {"type": "string", "description": "the full question, understandable on its own"}}, ["question"]),
    _fn("remember", "Save a fact about the user for later (only when asked to remember).",
        {"fact": _S}, ["fact"]),
    _fn("teach", "Learn a phrase or habit the user teaches you, e.g. 'when I say movie time open Netflix'.", {
        "do": {"type": "string", "description": "what to do, in the user's words"},
        "when": {"type": "string", "description": "the exact phrase that triggers it; empty for a general habit"}}, ["do"]),
    _fn("forget", "Delete remembered facts or taught phrases that mention some text.", {"about": _S}, ["about"]),
]
FUNCS = {f.__name__: f for f in (open_app, play_youtube, sound.media, everyday, system_status, screenshot, show_screenshots,
                                 look_at_screen, lock_pc, web.get_weather, web.search_web, web.show_search,
                                 web.read_web, web.read_file, web.open_file, web.download, ask_claude,
                                 control_screen, whatsapp, control_window, set_level, power, remember, teach, forget)}


def run(name: str, args: dict) -> str:
    from atlas import hands

    fn = hands.scroll if name == "scroll" else FUNCS.get(name)
    if fn is None:
        return f"Error: no tool named {name}."
    if guest and name not in _FOR_GUESTS:
        return THEIRS
    takes = fn.__code__.co_varnames[:fn.__code__.co_argcount]
    if len(takes) == 1 and len(args or {}) == 1:
        args = {takes[0]: next(iter(args.values()))}  # the small model sometimes gets the one name wrong
    t0 = time.time()
    try:
        out = str(fn(**(args or {})))
    except Exception as exc:
        out = f"Error: {exc or type(exc).__name__}. If you can't fix it, tell the user it failed; don't guess."
    return out[:2000] + ("" if time.time() - t0 < 10 else " (slow)")
