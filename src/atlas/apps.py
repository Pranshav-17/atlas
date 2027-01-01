"""Opening, closing and switching apps by their spoken names, plus volume, brightness and power.

Plain requests ("open Steam", "close Chrome", "next tab") are recognised here and done at once: the small model
sometimes picks the wrong tool, and a list of real app names doesn't."""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from atlas import hands, sound, tools

log = logging.getLogger("atlas.apps")
_apps: dict[str, str] = {}  # name as Windows shows it -> what to start
_JUNK = re.compile(r"\b(uninstall|reset preferences|error reporter|atlas)\b", re.I)
_DOC = re.compile(r"^https?:|\.(url|txt|html?|pdf|rtf|chm|md)$", re.I)  # manuals and web links, not apps
_FILL = {"the", "my", "app", "application", "program", "game", "browser", "software", "window", "windows", "all"}
_MAKER = {"microsoft", "google", "oracle", "logitech", "windows"}  # people say "To Do", not "Microsoft To Do"
_ALIAS = {"vscode": "visualstudiocode", "calc": "calculator", "explorer": "fileexplorer", "files": "fileexplorer",
          "cmd": "commandprompt", "ppt": "powerpoint", "voicerecorder": "soundrecorder", "audiorecorder": "soundrecorder", "browser": "googlechrome",
          "clawed": "claude", "clawd": "claude", "claud": "claude", "cloud": "claude"}  # how Whisper hears "Claude"


def load() -> None:
    """Every app in the Start menu and on the desktop."""
    global _apps
    found = {}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                           capture_output=True, text=True, encoding="utf-8", timeout=30, creationflags=tools.NOWIN)
        for a in json.loads(r.stdout):
            if not _DOC.search(a["AppID"]):
                found[a["Name"]] = "shell:AppsFolder\\" + a["AppID"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        log.warning("couldn't list the Start menu: %s", exc)
    for desk in (Path.home() / "Desktop", Path.home() / "OneDrive/Desktop", Path(os.environ.get("PUBLIC", "")) / "Desktop"):
        for p in desk.glob("*"):
            if p.suffix.lower() in (".lnk", ".url"):
                found.setdefault(p.stem, str(p))
    if found:
        _apps = {n: a for n, a in found.items() if not _JUNK.search(n)}
        log.info("%d apps known", len(_apps))


def _words(name: str) -> list[str]:
    return [hands._NUMBERS.get(x, x) for x in re.findall(r"[^\W_]+", re.sub(r"['’®™]", "", name.lower()))]


def _wanted(name: str) -> list[str]:
    w = _words(name)
    return [x for x in w if x not in _FILL] or w


def exact(name: str) -> str | None:
    """The installed app with this very name ("whats app" is "WhatsApp")."""
    for w in (_words(name), _wanted(name)):
        key = "".join(w)
        key = _ALIAS.get(key, key)
        for skip in (set(), _MAKER):
            for n in _apps:
                if key and "".join(x for x in _words(n) if x not in skip) == key:
                    return n
    return None


def partial(name: str) -> str | None:
    """The app whose name contains all these words ("epic games" is "Epic Games Launcher"); the shortest wins."""
    w = set(_wanted(name)) - {"link", "file", "desktop", "live", "screen"}  # too plain to name an app on their own
    hits = [n for n in _apps if w and not w <= _FILL and w <= set(_words(n))]  # "the game" names none
    return min(hits, key=lambda n: (len(_words(n)), len(n), n), default=None)


def similar(name: str) -> str | None:
    """For misheard names ("armory crate" is "Armoury Crate")."""
    number = lambda n: re.findall(r"\d+", n)  # noqa: E731
    names = {"".join(_words(n)): n for n in _apps if number(n) == number(name) or not number(name)}  # never Forza 6 for Forza 5
    close = difflib.get_close_matches("".join(_wanted(name)), names, n=1, cutoff=0.82)
    return names[close[0]] if close else None


def path(name: str) -> str:
    return _apps[name]


# -- windows -------------------------------------------------------------------------------


def _windows() -> list[tuple[int, list[str], str]]:
    """(window, title split at the dashes, program) of everything open, front first, without ATLAS himself."""
    return [(h, re.split(r"\s+[-–—|]\s+", hands._title(h)), hands._exe(h).removesuffix(".exe")) for h in hands._tops() if not hands._own(h)]


opening = ("", 0.0)  # the app that was started last, and when


def windows_of(name: str) -> list[int]:
    """The open windows of an app. One that was only just started gets a few seconds to show its window."""
    while True:
        if (found := _windows_of(name)) or "".join(_wanted(name)) != opening[0] or time.time() > opening[1] + 5:
            return found
        time.sleep(0.15)


def _windows_of(name: str) -> list[int]:
    """Only the app's own name counts, not the document or page it shows."""
    want = set(_wanted(name))
    full = exact(name) or partial(name)
    names = ["".join(_wanted(name)), "".join(_words(full or name))]
    wins = [(h, "".join(_words(title[-1])), set(_words(title[-1])), "".join(_words(exe))) for h, title, exe in _windows()]
    if found := [h for h, label, words, exe in wins if want and (want <= words or label in names or exe in names)]:
        return found
    close = difflib.get_close_matches(names[0], [label for _, label, _, _ in wins], n=1, cutoff=0.82)  # "team" for "Steam"
    return [h for h, label, _, _ in wins if label in close]


def _meant(before: list[str]) -> str:
    """The open app the user last talked about: what "close it" means. "" = none, so the window in front."""
    for text in reversed(before):
        words = set(_words(text))
        for _, title, exe in _windows():
            name = {x for x in _words(title[-1]) if x not in _MAKER | _FILL}
            if name and name <= words or "".join(_words(exe)) in words:
                return title[-1]
    return ""


def _tab_of(name: str) -> int | None:
    """A browser window that is showing this site right now."""
    want = "".join(_wanted(name))
    pages = [(h, ["".join(_words(t)) for t in title[:-1]]) for h, title, exe in _windows() if f"{exe}.exe" in hands.BROWSERS and want]
    return next((h for h, page in pages if want in page), None) or next((h for h, page in pages if any(want in t for t in page)), None)


def _to_tab(name: str) -> bool:
    """Turn to the open browser tab with this in its title."""
    c, uia = hands._uia()
    from comtypes.gen import UIAutomationClient as U

    want = "".join(_wanted(name))
    for h in [h for h, _, exe in _windows() if f"{exe}.exe" in hands.BROWSERS and want]:
        found = uia.ElementFromHandle(h).FindAll(4, uia.CreatePropertyCondition(30003, 50019))
        for tab in map(found.GetElement, range(found.Length)):
            if want in "".join(_words(tab.CurrentName or "")):
                tab.GetCurrentPattern(10010).QueryInterface(U.IUIAutomationSelectionItemPattern).Select()
                return _front(h)
    return False


def _front(h: int) -> bool:
    if hands.bring(h):
        hands.recent = (h, time.time())
        return True
    return False


ACTIONS = ("close", "switch", "minimize", "maximize", "show_desktop", "next_window", "next_tab", "previous_tab",
           "new_tab", "close_tab", "switch_tab", "private_window", "full_screen", "refresh", "reopen_tab", "back", "forward", "zoom_in", "zoom_out", "keys")
_KEYS = {"show_desktop": (91, 68), "next_window": (18, 9), "next_tab": (17, 9), "previous_tab": (17, 16, 9),
         "new_tab": (17, 84), "close_tab": (17, 87), "full_screen": (122,),
         "refresh": (116,), "reopen_tab": (17, 16, 84), "back": (18, 37), "forward": (18, 39), "zoom_in": (17, 0xBB), "zoom_out": (17, 0xBD)}
_DID = {"next_tab": "Next tab.", "previous_tab": "Previous tab.", "new_tab": "New tab.", "close_tab": "Closed that tab.", "full_screen": "Full screen, on or off.", "refresh": "Refreshed.",
        "reopen_tab": "The last tab is back.", "back": "One page back.", "forward": "One page forward.", "zoom_in": "Bigger.", "zoom_out": "Smaller."}
_BACK = {"next_tab": "previous_tab", "previous_tab": "next_tab", "new_tab": "close_tab", "close_tab": "reopen_tab", "full_screen": "full_screen", "reopen_tab": "close_tab", "back": "forward", "forward": "back", "zoom_in": "zoom_out", "zoom_out": "zoom_in"}
_KEY = {"space": 32, "spacebar": 32, "enter": 13, "return": 13, "tab": 9, "escape": 27, "esc": 27, "backspace": 8, "ctrl": 17, "control": 17, "shift": 16, "alt": 18,
        "windows": 91, **{f"f{n}": 111 + n for n in range(1, 13)}, **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}}
_FAR = {"up": 38, "down": 40, "left": 37, "right": 39, "home": 36, "end": 35, "delete": 46}  # buttons have these names too, so only as "the down arrow", "the home key"


def _keys(said: str) -> tuple[int, ...]:
    """(17, 86) from "control v". () = not keys but the name of something to press."""
    key = re.search(r" (?:key|arrow)\b", said, re.I)
    w = [x for x in re.split(r"[\s+-]+", re.sub(r"\b(?:the|key|arrow|bar|button|plus)\b", " ", said.lower())) if x]
    got = tuple({**_KEY, **(_FAR if key or len(w) > 1 else {})}.get(x, 0) for x in w)
    return got if got and all(got) and (len(w) > 1 and got[0] in (16, 17, 18, 91) or len(w) == 1 and (len(w[0]) > 1 or key)) else ()


def _weighty(keys: tuple[int, ...]) -> str:
    """The question to ask before these keys: Enter can send what's written, Delete deletes. "" = just press them."""
    comtypes, uia = hands._uia()
    try:
        e = uia.GetFocusedElement()
        kind, name = e.CurrentControlType, e.CurrentName or ""
    except (comtypes.COMError, ValueError, AttributeError):
        kind, name = 0, ""  # it can't be read, so it could be anything
    typing = kind in (50003, 50004, 50030)
    if 13 in keys and (not kind or typing and (kind != 50030 or len(keys) > 1)) and not hands._SEARCH.search(name):
        return f"Shall I press Enter? That may send what's written in “{name or 'that field'}”."
    if (13 in keys or 32 in keys) and not typing and hands._RISKY.search(name):
        return f"Shall I press “{name[:60]}”?"
    if keys == (18, 83):
        return "Shall I press Alt S? In a mail that sends it."
    return "Shall I press Delete?" if (46 in keys or keys == (17, 68) and hands._exe(hands.front()) == "explorer.exe") and not typing else ""


def keys_now(arg: str) -> str:
    """After the user's yes, in that same window only."""
    said, h, ask = json.loads(arg)
    if hands.front() != h or _weighty(_keys(said)) != ask:  # another chat, or another tab
        return "I stopped: something else is in front now."
    hands._chord(*_keys(said))
    return f"Pressed {said}."


def control_window(action: str, app: str = "") -> str:
    if action not in ACTIONS:
        return f"Unknown action {action}. Use one of {', '.join(ACTIONS)}."
    if action == "private_window":
        b = next((b for b in (app, "chrome", "edge") if tools.in_browser(b)), None)
        return f"Opened a private window in {b}." if b else "I couldn't find a browser on this PC."
    if action == "keys":
        h = hands._window()
        if not h or hands.barred(h):
            return "I don't press keys in that window, for safety." if h else "There's no open window to do that in."
        if ask := _weighty(_keys(app)):
            tools._propose("keys", json.dumps([app, h, ask]), ask)
            return "Waiting for the user's yes."
        hands._chord(*_keys(app))
        return f"Pressed {app}."
    if action in ("show_desktop", "next_window"):
        hands._chord(*_KEYS[action])
        tools.back.append(("All right.", lambda: hands._chord(*_KEYS[action])))  # the same keys bring it all back
        return "Here's the desktop." if action == "show_desktop" else "Next window."
    if action == "switch_tab" or action == "close_tab" and app and not windows_of(app):
        if not _to_tab(app):
            return f"I don't see a tab called {app}."
        if action == "switch_tab":
            return f"Here's {app}."
        app = ""
    if action in _KEYS:
        if app and action != "full_screen":  # "a new tab in Firefox"
            if not (named := windows_of(app)):
                return tools.open_app(app) if action == "new_tab" else f"I don't see {app} open."
            _front(named[0])
        if action == "full_screen":  # a video, not the browser around it
            from atlas import steps

            leave = re.search(r"\b(?:exit|leave|out of|close|stop|off)\b", tools.said, re.I)
            if (on := steps._site()) and (got := steps.player(on, "exit full screen" if leave else "full screen")):
                return got
        h = hands._window()
        if not h:
            return "There's no open window to do that in."
        if action.endswith("_tab") and hands._exe(h) not in hands.BROWSERS:
            if action in ("next_tab", "previous_tab"):  # "switch tabs" outside a browser means the windows
                hands._chord(*_KEYS["next_window"])
                return "Switched windows."
            h = next((x for x, _, exe in _windows() if f"{exe}.exe" in hands.BROWSERS), None)
            if not h or not _front(h):
                return "I don't see a browser open."
        hands._chord(*_KEYS[action])
        if other := _BACK.get(action):
            tools.back.append(("All right.", lambda: _front(h) and hands._chord(*_KEYS[other])))
        return _DID[action]

    if app == "everything":
        found = [h for h, _, exe in _windows() if "overlay" not in exe]
    else:
        found = windows_of(app) if app else [h for h in [hands._window()] if h]
    if not found and app and action == "close" and (h := _tab_of(app)) and _front(h):
        hands._chord(*_KEYS["close_tab"])
        tools.back.append((f"The {app} tab is back.", lambda: _front(h) and hands._chord(*_KEYS["reopen_tab"])))
        return f"Closed the {app} tab."
    if not found and app and action == "switch" and (h := _tab_of(app)):
        found = [h]
    if not found and app and action == "switch":
        return tools.open_app(app)
    if not found:
        return f"I don't see {app or 'any window'} open."
    name = app or hands._title(found[0])[:40]
    if action == "switch":
        return f"Here's {name}." if _front(found[0]) else f"Windows wouldn't let me bring {name} to the front."
    if action in ("minimize", "maximize"):
        hands.u32.ShowWindowAsync(found[0], 6 if action == "minimize" else 3)
        tools.back.append((f"{name} is back.", lambda: hands.u32.ShowWindowAsync(found[0], 9)))
        return f"{action.title()}d {name}."
    for h in found:  # like pressing the X: the app can still ask about unsaved work
        hands.u32.PostMessageW(h, 0x10, 0, 0)
    for _ in range(30):
        time.sleep(0.1)
        if not any(hands.u32.IsWindowVisible(h) for h in found):
            if app and app != "everything" and exact(app):
                tools.back.append((f"Opened {name} again.", lambda: tools.open_app(app)))
            return f"Closed {name}."
    left = ", ".join(hands._title(h)[:40] for h in found if hands.u32.IsWindowVisible(h))
    return f"I asked, but this is still open: {left}. It may want an answer about unsaved work."


# -- levels and power ----------------------------------------------------------------------


def _brightness(percent: int | None = None) -> int:
    """Read it, or set it first. RuntimeError on screens that can't be set."""
    cim = "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness"
    do = "" if percent is None else (f"{cim}Methods | Invoke-CimMethod -MethodName WmiSetBrightness "
                                     f"-Arguments @{{Timeout=[uint32]0;Brightness=[byte]{percent}}} | Out-Null; ")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", f"({cim}).CurrentBrightness; {do}({cim}).CurrentBrightness"],
                       capture_output=True, text=True, timeout=15, creationflags=tools.NOWIN)
    if not r.stdout.split() or not "".join(r.stdout.split()).isdigit():
        raise RuntimeError("this screen's brightness can't be changed from here")
    was, now = map(int, r.stdout.split())
    if percent is not None:
        tools.back.append((f"Brightness back at {was} percent.", lambda: _brightness(was)))
    return now


def set_level(what: str, percent: int | None = None, change: int = 0) -> str:
    if what not in ("volume", "brightness") or (percent is None and not change):
        return "Say volume or brightness, and a percent."
    if what == "brightness":
        level = max(5, min(100, int(_brightness() + change if percent is None else percent)))  # never a black screen
        return f"Brightness is at {_brightness(level)} percent."
    was = sound.volume()
    tools.back.append((f"Volume back at {was} percent.", lambda: sound.volume(was)))
    return f"Volume is at {sound.volume(max(0, min(100, int(sound.volume() + change if percent is None else percent))))} percent."


def power(action: str) -> str:
    """Only asks. The user's yes does it."""
    if action not in ("shutdown", "restart"):
        return "I can't do that one. I can lock the PC, restart it or shut it down."
    tools._propose("power", action, f"Shall I {'shut down' if action == 'shutdown' else 'restart'} the PC now?")
    return "Waiting for the user's yes."


def power_now(action: str) -> str:
    # No time limit on purpose: with one, Windows closes apps by force and unsaved work is lost.
    subprocess.Popen(["shutdown", "/s" if action == "shutdown" else "/r", "/t", "0"], creationflags=tools.NOWIN)
    return "Very good. Goodbye."


# -- plain requests, without the model -----------------------------------------------------

_POLITE = re.compile(r"^(?:(?:yes|yeah|no|hey|ok|okay|please|kindly|can you|could you|would you|will you|now|just|then|also|and|"
                     r"i want you to|i want to|i wanna|i'?d like to|let me|could we|go ahead and|let'?s)\b\W*)+", re.I)
_AFTER = re.compile(r"(?:\W+(?:for me|please|right now|now|again|quickly|completely|(?:on|in) (?:my|the|this) (?:pc|laptop|computer)|"
                    r"in front of me|as an? (?:app|application)))+\W*$", re.I)
_PC = r"(?:(?:the|my|this) )?(?:pc|computer|laptop|system|machine)"
_THIS = r"(?:this|(?:(?:this|the|current) )?(?:window|app|application|program))"
_IT = r"(?:it|that|that (?:window|app|application|program|one)|this one)"
_CLOSE = r"(?:closed?|clothes|clues|exit|quit|kill|get rid of|shut)(?: down)?"
_TAB = r"(?:(?:this|the|that) )?(?:(?:current|browser|open) )?(?:tab|page)"
_HERE = r"(?:it|(?:this|the|that|current)(?: current)?(?: (?:web ?)?(?:page|tab|site|website|article|link))?)"
_LEVELS = {"low": 20, "min": 0, "minimum": 0, "half": 50, "medium": 50, "high": 80, "max": 100, "maximum": 100, "full": 100}
_RULES = [(re.compile(p, re.I), f) for p, f in [
    (rf"(?:shut ?down|turn off|power off|switch off) {_PC}", lambda m: ("power", {"action": "shutdown"})),
    (rf"(?:put|send) {_PC} (?:in)?to (?:sleep|hibernate)(?: mode)?|(?:sleep|hibernate) {_PC}|(?:log|sign) (?:me )?(?:out|off)(?: (?:of|from) (?:windows|{_PC}))?",
     lambda m: ("power", {"action": "sleep"})),  # said plainly, or the small model offers to shut down instead
    (rf"(?:restart|reboot)(?: {_PC})?", lambda m: ("power", {"action": "restart"})),
    (r"(?:(?:set|turn|change|put|make|keep|increase|raise|decrease|reduce|lower) )?(?:up |down )?(?:the |my )?(?:screen )?(volume|brightness)(?: up| down)? (?:to |at |on |by )?(\d{1,3}) ?(?:%|percent)?",
     lambda m: ("set_level", {"what": m[1].lower(), **({"change": int(m[2]) * (-1 if re.search(r"\b(?:down|decrease|reduce|lower)\b", m[0], re.I) else 1)}
                                                      if re.search(r"\b(?:up|down|increase|raise|decrease|reduce|lower)\b", m[0], re.I) and not re.search(r"\b(?:to|at)\b", m[0], re.I) else {"percent": int(m[2])})})),
    (rf"(?:(?:set|turn|change|put|make) )?(?:the |my )?(?:screen )?(volume|brightness) (?:to |at )?(?:the )?({'|'.join(_LEVELS)})",
     lambda m: ("set_level", {"what": m[1].lower(), "percent": _LEVELS[m[2].lower()]})),
    (r"(?:increase|raise|turn up) (?:the |my )?(?:screen )?brightness|(?:turn )?(?:the |my )?(?:screen )?brightness up|"
     r"(?:make )?(?:the |my )?screen brighter", lambda m: ("set_level", {"what": "brightness", "change": 20})),
    (r"(?:decrease|reduce|lower|turn down|dim) (?:the |my )?(?:screen(?: brightness)?|brightness)|(?:turn )?(?:the |my )?(?:screen )?brightness down|"
     r"(?:make )?(?:the |my )?screen (?:dimmer|darker)", lambda m: ("set_level", {"what": "brightness", "change": -20})),
    (r"(?:show|go to|show me) (?:the |my )?desktop|minimi[sz]e (?:everything|all(?: (?:the |my )?(?:windows|apps))?)|(?:send|put|move) (?:everything|all(?: (?:the |my )?(?:windows|apps))?) (?:down )?(?:to|on|in|into) the task ?bar", lambda m: ("show_desktop", "")),
    (r"(?:(?:press|hit|do) )?alt ?(?:\+ ?)?f ?(?:4|four)", lambda m: ("close", "")),
    (r"(?:switch|change|next|cycle|flip|go)(?: the| to the next| to another| to the other| between| through)? (?:(?:the|my) )?(?:windows?|apps?)|(?:(?:go|switch) (?:back )?to )?(?:the |my )?(?:other|next|previous|last) window|alt ?tab", lambda m: ("next_window", "")),
    (r"(?:switch|change|next)(?: the| to the next| to another| my)? tabs?|go to the next tab", lambda m: ("next_tab", "")),
    (r"(?:go (?:back )?to )?(?:the )?(?:previous|last) tab", lambda m: ("previous_tab", "")),
    (r"(?:(?:open )?(?:a |an |new |another )*(?:incognito|(?:in)?private)(?: (?:mode|tab|window|browser))+|open incognito)(?: (?:in|on) " + tools._BROWSER + ")?",
     lambda m: ("private_window", m[1] or "")),
    (r"(?:open )?(?:a |another )?new tab(?: (?:in|on) " + tools._BROWSER + ")?", lambda m: ("new_tab", m[1] or "")),
    (r"(?:search|look)(?: up)?(?: for)? (.+?) on google|google (?:for )?(?!(?:chrome|maps|drive|docs|photos|meet|classroom|translate|play)\b)(.+)", lambda m: ("show_search", {"query": m[1] or m[2]})),
    (r"(?:play|put on)(?: me)? (.+?) (?:on|from) youtube", lambda m: ("play_youtube", {"query": m[1]})),
    (rf"lock (?:(?:{_PC})|(?:the |my )?(?:screen|windows|desktop))", lambda m: ("lock_pc", {})),
    (r"open(?: up)? (?:the |my )?(?:file|document|pdf|presentation) (?:called|named) (.+)", lambda m: ("open_file", {"name": m[1]})),
    (r"read(?: me| out)? (?:the |my )?(?:file|document|pdf|notes) (?:called|named) (.+)", lambda m: ("read_file", {"name": m[1]})),
    (r"(?:search|google|look up)(?: for)? (?!(?:for|how|what|why|where|when|who|is|can)\b)(.+?) (?:in|on|using|with) " + tools._BROWSER,
     lambda m: ("show_search", {"query": m[1], "browser": m[2]})),
    (r"(?:open|launch|go to|show(?: me)?) (?!(?:it|this|that|them)\b)((?:(?! and ).)+? (?:in|on|using|with) " + tools._BROWSER + ")", lambda m: ("open_app", {"target": m[1]})),
    (rf"closed? {_TAB}", lambda m: ("close_tab", "")),
    (r"(?:take|grab|capture|get|click|make)(?: me)? (?:a |an |another |one more |the )?(?:new )?(?:screen ?-?shots?|screen ?-?grab|picture of (?:my|the|this) screen)(?: (?:of|from) (?:this|it|that|the screen|my screen|the page|this page))?(?: and save (?:it|that))?|"
     r"(?:capture|screen ?shot) (?:this|the screen|my screen|it)", lambda m: ("screenshot", {})),
    (r"(?:(?:where|which folder) .*|(?:open|show|find|go to|take me to)(?: me)?(?: (?:the|my|all|your|last|latest|recent|saved))* )(?:screen ?-?shots?)(?: folder)?\b(?!.*\b(?:and|then)\b).*", lambda m: ("show_screenshots", {}) if not re.search(r"\b(?:to|with|on whats ?app)\b", m[0], re.I) or m[0].lower().startswith("where") else None),
    (r"(?:download|save)(?: me)? (?:an? |the |some )?((?:\w+ )?(?:picture|photo|image|wallpaper)s? of .+)", lambda m: ("download", {"what": m[1], "image": True})),
    (r"(close|switch(?: back)? to|go(?: back)? to|open|show(?: me)?) (?:the |my )(?!(?:new|next|last|previous|other|first|second|third|closed|all)\b)((?:(?! and ).)+) tab",
     lambda m: ("close_tab" if m[1].lower() == "close" else "switch_tab", m[2])),
    (r"(?:the |this |my )?(?:video|movie|film|player) (?:is|looks) (?:too |so |very )?(?:small|tiny)|make (?:the |this )?(?:video|movie|film|player) (?:bigger|larger)", lambda m: ("full_screen", "")),
    (r"(?:go (?:to )?(?:the )?|make it |enter |exit )?full[ -]?screen", lambda m: ("full_screen", "")),
    (r"(?:go to|click(?: on| in)?|select|use) the (?:address|url|search) bar(?: at the top)?", lambda m: ("keys", "ctrl l")),
    (r"(?:(?:hit|press|click|tap|do)(?: on)?(?: the| a)? )?(?:refresh|reload)(?: button)?(?: (?:it|(?:(?:the|this) )?(?:page|tab|site|website)))?", lambda m: ("refresh", "")),
    (r"(?:re-?open|bring back|restore) (?:the |my )?(?:last |closed |last closed )?tab", lambda m: ("reopen_tab", "")),
    (r"(?:go |take me |navigate )?back(?: (?:a|one) page| to the (?:previous|last) page)?|(?:(?:go|take me) to )?the previous page", lambda m: ("back", "")),
    (r"go forward(?: (?:a|one) page)?", lambda m: ("forward", "")),
    (r"zoom (in|out)(?: (?:a )?(?:bit|little|lot))?(?: more)?|make (?:the |this )?(?:text|page|font|words|letters|everything|website|site)(?: (?:on (?:this|the) page))?(?: (?:a )?(?:bit|little|lot))? (bigger|larger|smaller)",
     lambda m: ("zoom_" + (m[1] or ("out" if m[2].lower() == "smaller" else "in")).lower(), "")),
    (r"(?:reset|undo) (?:the )?(?:page )?zoom|(?:set |put )?(?:the )?zoom (?:back )?(?:to )?(?:normal|100(?: ?%| percent)?|default)|normal zoom", lambda m: ("keys", "ctrl 0")),
    (rf"bookmark(?: {_HERE})?|(?:add|save) {_HERE} (?:to|in|as an?) (?:my |the )?(?:bookmarks?|favou?rites?)", lambda m: ("keys", "ctrl d")),
    (rf"print(?: out)?(?: {_HERE}| (?:this|the) (?:document|file|pdf))?|(?:open )?(?:the )?print (?:dialog|window|menu)", lambda m: ("keys", "ctrl p")),
    (r"(?:open |get me |make )?(?:a |another )?new (?:browser |chrome |firefox )?window", lambda m: ("keys", "ctrl n")),
    (r"(?:my |the )?(?:screen|display|laptop)(?: brightness)?(?:'s| is|s)?(?: (?:way|a bit|a little|much))? too (?:(bright)|dark|dim)(?: (?:for me|now|for my eyes))?|(?:it'?s |it is )?(?:way |a bit |a little )?too (?:(bright)|dark|dim)(?: (?:for me|now))?",
     lambda m: ("set_level", {"what": "brightness", "change": -20 if m[1] or m[2] else 20})),
    (r"(?:press|hit) (.+)", lambda m: ("keys", m[1]) if _keys(m[1]) else None),
    (r"(paste|copy|cut|select all|select everything|undo|redo)(?: (?:it|that|this|here))*", lambda m: ("keys", {"paste": "ctrl v", "copy": "ctrl c", "cut": "ctrl x", "undo": "ctrl z", "redo": "ctrl y"}.get(m[1].lower(), "ctrl a"))),
    (r"save(?: (?:it|this|(?:the |this )?(?:file|document)))?", lambda m: ("keys", "ctrl s")),
    (rf"i(?:'?m| am) (?:done|finished) with (.+?),? (?:so |and |now |please )*{_CLOSE} (?:it|that|them)", lambda m: ("close", m[1]) if _closable(m[1]) else None),
    (rf"(minimi[sz]e|maximi[sz]e) {_THIS}", lambda m: (m[1].lower().replace("ise", "ize"), "")),
    (rf"(minimi[sz]e|maximi[sz]e) {_IT}", lambda m: (m[1].lower().replace("ise", "ize"), "<it>")),
    (rf"{_CLOSE} (?:everything|all(?: (?:of )?(?:the |my |open )*(?:apps|windows|applications|programs))?)", lambda m: ("close", "everything")),
    (rf"{_CLOSE} {_THIS}", lambda m: ("close", "")),
    (rf"{_CLOSE} {_IT}|closet", lambda m: ("close", "<it>")),
    (r"(minimi[sz]e|maximi[sz]e) (.+)", lambda m: (m[1].lower().replace("ise", "ize"), m[2]) if windows_of(m[2]) else None),
    (r"paused?(?: (?:it|this|that|(?:(?:the|this|my) )?(?:music|song|video|movie|show|series|episode|film)))?|stop (?:playing|(?:(?:the|this|my) )?(?:music|song|video|movie|show|series|episode|film))|(?:play|start|resume|unpause|continue|keep)(?: (?:it|this|playing|watching|(?:(?:the|this|my) )?(?:music|song|video|movie|show|series|episode|film)))?",
     lambda m: ("media", {"action": "pause" if re.match("pause|stop", m[0], re.I) else "play"})),
    (r"(?:play |skip to )?(?:the )?next (?:song|track|video)|skip(?: this| it)?(?: song| track)?", lambda m: ("media", {"action": "next"})),
    (r"(?:play |go back to )?(?:the )?(?:previous|last) (?:song|track)", lambda m: ("media", {"action": "previous"})),
    (r"(un-?)?mute(?: (?:it|this|that|netflix|youtube|hotstar|(?:the |my |this )?(?:volume|sound|audio|speakers?|music|video|movie|show|laptop|pc|computer)))?", lambda m: ("media", {"action": "unmute" if m[1] else "mute"})),
    (r"(?:(?:turn|put) )?(?:it|the volume|the music|volume|the sound) up(?: a (?:bit|little))?|turn up (?:the )?(?:volume|music|sound)|(?:increase|raise) (?:the )?volume|"
     r"(?:make it |a bit |a little )?louder|(?:it'?s|that'?s) too (?:quiet|low)", lambda m: ("media", {"action": "volume_up"})),
    (r"(?:(?:turn|put) )?(?:it|the volume|the music|volume|the sound) down(?: a (?:bit|little))?|turn down (?:the )?(?:volume|music|sound)|(?:decrease|reduce|lower) (?:the )?volume|"
     r"(?:make it |a bit |a little )?quieter|(?:it'?s|that'?s) too loud", lambda m: ("media", {"action": "volume_down"})),
    (r"forget (?!(?:about )?(?:it|this|that)$)(?:about |that |everything about )*(.+)", lambda m: ("forget", {"about": m[1]})),
    (hands._SCROLL.pattern, lambda m: ("scroll", {"said": m[0]})),
    (r"(?:where(?:'s| is| do you see)|what(?:'s| is| am i| do you see)|(?:can|do) you see|tell me) .*\b(?:(?:my|the) (?:mouse|cursor|pointer)|pointing|hovering)\b.*", lambda m: ("look_at_screen", {"question": m[0]})),
    (r"(?:see|look at|check) .*\b(?:screen|(?:this|the|my|that) (?:window|tab))\b.*|what .*\bdo you see\b.*", lambda m: ("look_at_screen", {"question": m[0]})),
    (rf"{_CLOSE} (.+?)(?: tab)?", lambda m: ("close", m[1]) if _closable(m[1]) else None),
    (rf"{_CLOSE} (?:the |my )?((?!(?:other|current|active|next|last|front|first|second|open|new)\b)[\w+.]+(?: [\w+.]+)?) (?:window|app|application|program)", lambda m: ("close", m[1])),
    (r"go to (.+)", lambda m: ("switch", m[1]) if exact(m[1]) and windows_of(m[1]) else None),
    (r"(?:switch|go|bring me|take me|jump|move)(?: (?:back|over|across))? to (?:the |my )?(?!(?:the|my|other|another|current|active|next|last|previous|front|first|second|open|new|main)\b)([\w+.]+(?: [\w+.]+)?) window", lambda m: ("switch", m[1])),
    (r"(?:switch(?:ed)?|change|go back|bring me|take me|jump|move)(?: (?:back|over|across))? to (.+)|bring (?:up )?(.+) to (?:the )?front",
     lambda m: ("switch", m[1] or m[2]) if windows_of(m[1] or m[2]) or tools.known_target(m[1] or m[2]) else None),
    (r"(?:opens?|launch|start|run|bring up|pull up|fire up|load|go to)(?: up)? (.+)|get (.+) (?:running|open|started)",
     lambda m: ("open_app", {"target": m[1] or m[2]}) if tools.known_target(m[1] or m[2]) or similar(m[1] or m[2]) else None),
    (r"(?:open|launch|start|bring up|pull up)(?: up)? (?:the |my )?(.+?) (?:app|application|program)", lambda m: ("open_app", {"target": exact(m[1]) or partial(m[1])}) if exact(m[1]) or partial(m[1]) else None),
    (r"i(?:'ll)? need (?:an? )?(.+)", lambda m: ("open_app", {"target": m[1]}) if exact(m[1]) and not re.search("weather|news", m[1], re.I) else None),
    (r"i (?:don'?t|do not) need (.+?)(?: any ?more)?", lambda m: ("close", m[1]) if _closable(m[1]) else None),
    (r"play (.+)", lambda m: ("open_app", {"target": m[1]}) if exact(m[1]) or partial(m[1]) else None),  # a game
]]


def _closable(name: str) -> bool:
    return bool(exact(name) or partial(name) or windows_of(name) or re.sub(r"^(?:the|my) ", "", name.lower().strip()) in tools.SITES)


def _one(text: str) -> tuple[str, dict] | None:
    t = _AFTER.sub("", _POLITE.sub("", " ".join(text.split()))).strip(" .,!?\"'“”")
    for rule, make in _RULES:
        if (m := rule.fullmatch(t)) and (act := make(m)):
            return act if isinstance(act[1], dict) else ("control_window", {"action": act[0], "app": act[1]})
    return None


def quick(text: str, before: list[str] = ()) -> list[tuple[str, dict]] | None:
    """[(tool, arguments)] when the whole request is plain things like "open Steam and Discord", else None.

    before: what the user said just before, to know what "it" is."""
    acts = _quick(text)
    for _, args in acts or []:
        if args.get("app") == "<it>":
            args["app"] = _meant(before)
    return acts


def _quick(text: str) -> list[tuple[str, dict]] | None:
    if act := _one(text):
        return [act]
    acts, verb = [], ""
    for part in re.split(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\band then\b|\band\b|\bthen\b)\s*", text):
        act = _one(part) or (_one(f"{verb} {part}") if verb else None)
        if not act or act[0] == "show_search":  # "open YouTube and search for cats": there, not on Google
            return None
        acts.append(act)
        verb = {"open_app": "open", "control_window": "close" if act[1].get("action") == "close" else ""}.get(act[0], "")
    return acts
