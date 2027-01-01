"""Inside Steam, Epic, the Microsoft Store, Spotify and Windows Settings: start games, open pages, search.

It all goes through links those apps answer to. The links are fixed here: what the user says only ever goes in as
an encoded search, and none of them buys, installs or changes anything."""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import threading
import time
import winreg
from pathlib import Path
from urllib.parse import quote

from atlas import apps, hands, tools

log = logging.getLogger("atlas.stores")

SEARCH = {
    "steam": "steam://openurl/https://store.steampowered.com/search/?term={}",
    "epic": "https://store.epicgames.com/browse?q={}",  # the website, for when the launcher's own search can't be reached
    "microsoft store": "ms-windows-store://search/?query={}",
    "spotify": "spotify:search:{}",
    "file explorer": "search-ms:query={}&crumb=location:{}&",  # only in the user's own folder
}
PAGES = {
    "steam": {"library": "steam://open/library", "downloads": "steam://open/downloads", "friends": "steam://open/friends", "store": "steam://store",
              "settings": "steam://open/settings", "screenshots": "steam://open/screenshots", "inventory": "steam://open/inventory"},
    "epic": {"library": "com.epicgames.launcher://library", "store": "com.epicgames.launcher://store"},
    "microsoft store": {"library": "ms-windows-store://mylibrary", "downloads": "ms-windows-store://downloadsandupdates",
                        "updates": "ms-windows-store://downloadsandupdates", "settings": "ms-windows-store://settings", "home": "ms-windows-store://home"},
    "windows": {n: "ms-settings:" + p for n, p in {
        "Wi-Fi": "network-wifi", "Bluetooth": "bluetooth", "network": "network-status", "VPN": "network-vpn", "proxy": "network-proxy", "ethernet": "network-ethernet",
        "hotspot": "network-mobilehotspot", "airplane mode": "network-airplanemode", "display": "display", "night light": "nightlight", "sound": "sound",
        "volume mixer": "apps-volume", "microphone": "privacy-microphone", "camera": "camera", "battery": "powersleep", "storage": "storagesense",
        "notifications": "notifications", "focus": "quiethours", "clipboard": "clipboard", "multitasking": "multitasking", "apps": "appsfeatures",
        "default apps": "defaultapps", "startup apps": "startupapps", "updates": "windowsupdate", "security": "windowsdefender", "recovery": "recovery",
        "troubleshoot": "troubleshoot", "about": "about", "mouse": "mousetouchpad", "touchpad": "devices-touchpad", "keyboard": "typing", "printers": "printers",
        "USB": "usb", "pen": "pen", "personalisation": "personalization", "background": "personalization-background", "colours": "personalization-colors",
        "themes": "themes", "fonts": "fonts", "lock screen": "lockscreen", "taskbar": "taskbar", "start menu": "personalization-start",
        "date and time": "dateandtime", "language": "regionlanguage", "region": "regionformatting", "account": "yourinfo", "sign-in": "signinoptions",
        "privacy": "privacy", "game mode": "gaming-gamemode"}.items()},
}
_GAME = "steam://store/{}"
_EPIC = "com.epicgames.launcher://apps/{}%3A{}%3A{}?action=launch&silent=true"
_EXE = {"steam": "steamwebhelper.exe", "epic": "epicgameslauncher.exe"}  # already open: there's no new window to find
_SAY = {"steam": "Steam", "epic": "Epic", "microsoft store": "the Microsoft Store", "spotify": "Spotify", "file explorer": "File Explorer"}
_SAME = {"games": "library", "installed games": "library", "game library": "library", "games library": "library", "collection": "library", "chat": "friends",
         "shop": "store", "home page": "store", "front page": "store", "update": "downloads", "preferences": "settings", "options": "settings",
         "internet": "network", "wireless": "Wi-Fi", "screen": "display", "monitor": "display", "resolution": "display", "brightness": "display",
         "audio": "sound", "volume": "sound", "speaker": "sound", "mic": "microphone", "power": "battery", "sleep": "battery", "disk": "storage",
         "programs": "apps", "installed apps": "apps", "wallpaper": "background", "time": "date and time", "date": "date and time", "clock": "date and time",
         "time and date": "date and time", "time zone": "date and time", "scanner": "printers", "do not disturb": "focus", "colors": "colours"}


def _k(name: str) -> str:
    """"The friends list" and "friend" are one page."""
    return "".join(w.rstrip("s") for w in apps._words(name) if w not in {"the", "my", "all", "and", "windows", "pc", "computer", "laptop", "list", "page", "section", "tab", "menu", "queue"})


_KEYS = {app: {_k(n): n for n in pages} for app, pages in PAGES.items()}
_SAME = {_k(a): _k(b) for a, b in _SAME.items()}


def _page(app: str, said: str) -> tuple[str, dict] | None:
    known, k = _KEYS.get(app, {}), _k(said)
    close = difflib.get_close_matches(k, known, 1, 0.85) if app == "windows" and len(k) > 5 else []
    page = known.get(k) or known.get(_SAME.get(k, "")) or (known[close[0]] if close else "")
    return ("page", {"app": app, "page": page}) if page else None


# -- installed games -----------------------------------------------------------------------

_NOT_GAMES = re.compile(r"^steamworks|^steam ?vr$|^wallpaper engine$|\b(?:soundtrack|dedicated server|sdk)\b", re.I)
_cache: tuple[float, dict[str, str]] = (-1e9, {})


def _steam(root: Path) -> list[tuple[str, str]]:
    out, libs = [], (root / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
    for lib in {root, *(Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"(.+?)"', libs))}:
        for f in (lib / "steamapps").glob("appmanifest_*.acf"):  # none on a drive that's unplugged
            app = dict(re.findall(r'"(appid|name|StateFlags)"\s+"(.*?)"', f.read_text(encoding="utf-8", errors="replace")))
            if app.get("name") and app.get("appid", "").isdigit() and int(app.get("StateFlags") or 0) & 4:  # 4 = all there, so not still downloading
                out.append((app["name"], f"steam://rungameid/{app['appid']}"))
    return out


def _json(text: str) -> dict:
    try:
        return got if isinstance(got := json.loads(text), dict) else {}
    except ValueError:  # one that's being written right now
        return {}


def _epic(old: Path, new: Path) -> list[tuple[str, str]]:
    """old: a file for each game. new: the launcher rewritten in 2026 keeps one log, where the last line about a game counts."""
    found = []
    for m in (_json(f.read_text(encoding="utf-8")) for f in old.glob("*.item") if ".pending" not in f.name):
        if "games" in m.get("AppCategories", []) and not m.get("bIsIncompleteInstall") and m.get("MainGameAppName") in (None, "", m.get("AppName")):
            found.append((m.get("DisplayName"), m.get("InstallLocation"), m.get("CatalogNamespace"), m.get("CatalogItemId"), m.get("AppName")))
    if (log_file := new / "installations.jsonl").exists():
        last = {r.get("installationId"): r for r in map(_json, log_file.read_text(encoding="utf-8").splitlines())}
        if live := [r for r in last.values() if r.get("complete") and not r.get("deleted") and not r.get("parentInstallationId")]:
            names = new / "cache/prod/catalog-cache.json"
            items = _json(names.read_text(encoding="utf-8")).get("items", {}) if names.exists() else {}
            for r in live:
                item = items.get(r.get("itemId"), {}).get("item", {})
                if not item or any(c.get("path") == "games" for c in item.get("categories") or []):  # not Unreal Engine
                    found.append((item.get("title") or Path(r.get("dir", "")).name, r.get("dir"), r.get("namespace"), r.get("itemId"), r.get("artifactId")))
    return [(name, _link(_EPIC, *ids)) for name, where, *ids in found if name and where and Path(where).is_dir() and all(ids)]


def games() -> dict[str, str]:
    """Every installed game -> the link that starts it."""
    global _cache
    if time.monotonic() - _cache[0] < 60:  # shortcut: a game installed this minute shows up a little later
        return _cache[1]
    found = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            found |= dict(_steam(Path(winreg.QueryValueEx(key, "SteamPath")[0])))
    except (OSError, ValueError, KeyError) as exc:
        log.info("no Steam games: %s", exc)
    try:
        found = dict(_epic(Path(os.environ.get("PROGRAMDATA", "C:/ProgramData"), "Epic/EpicGamesLauncher/Data/Manifests"),
                           Path(os.environ.get("LOCALAPPDATA", ""), "com.epicgames.eglv2"))) | found
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        log.info("no Epic games: %s", exc)
    _cache = (time.monotonic(), {re.sub("[®™©]", "", n).strip(): link for n, link in found.items() if not _NOT_GAMES.search(n)})
    return _cache[1]


_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_COUNT = {w: i for i, w in enumerate(_ONES)} | {f"{t} {one}".strip(): 10 * i + j for i, t in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)
                                                for j, one in enumerate(["", *_ONES[1:10]])}
_SPELT = re.compile(rf"\b(?:{'|'.join(sorted(_COUNT, key=len, reverse=True))})\b")
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
_NICK = {"gta": "grand theft auto", "cod": "call of duty", "rdr": "red dead redemption", "overwatch 2": "overwatch"}  # Steam calls Overwatch 2 just Overwatch
_PLAIN = set("it this that them one last next first new old game games song songs music video videos movie show episode world life star call dead war".split())
_MEDIA = set("trailer trailers song songs music soundtrack ost video videos gameplay walkthrough theme movie film show series episode playlist podcast".split())


def _title(name: str) -> list[str]:
    """["f1", "25"] from "F1® 25", "F1 2025" and "f1 twenty five"."""
    text = _SPELT.sub(lambda m: str(_COUNT[m[0]]), name.lower().replace("-", " "))
    text = " ".join(_ROMAN.get(w, w) for w in apps._words(re.sub(r"\b20 ?(?=\d\d\b)", "", text)) if w not in ("the", "and"))
    return re.sub(rf"\b(?:{'|'.join(_NICK)})\b", lambda m: _NICK[m[0]], text).split()


def find_game(name: str) -> str | None:
    """The installed game that's meant, however it was heard. None when it could be anything else."""
    said, titles = _title(name), {n: _title(n) for n in games()}
    key, number = "".join(said), lambda k: re.sub(r"\D", "", k)
    if hit := next((n for n, t in titles.items() if key and "".join(t) == key), None):
        return hit
    if not key or key.isdigit() or len(said) == 1 and (key in _PLAIN or len(key) < 4 and not number(key)):
        return None
    # how it begins ("forza"), or some words of it ("horizon six"); with two of a series, the newest
    if hits := [n for n, t in titles.items() if key in {"".join(t[:i]) for i in range(1, len(t))} or len(said) > 1 and set(said) <= set(t)]:
        return min(hits, key=lambda n: (len(titles[n]), -int(number("".join(titles[n])) or 0)))
    if len(key) < 5 or _MEDIA & set(said):
        return None
    near = {"".join(t) if number(key) else re.sub(r"\d", "", "".join(t)): n for n, t in titles.items() if number(key) in ("", number("".join(t)))}  # never Forza 5 for Forza 6
    close = difflib.get_close_matches(key, near, 1, 0.87)
    return near[close[0]] if close else None


# -- understanding -------------------------------------------------------------------------

_ON = r"(?:on|in|inside|within|at|from|using|with|through)"
_APP = r"(?:the |my )?(steam|epic(?: games?)?+|(?:microsoft|windows|ms|app) store|spotify|(?:file )?explorer|files)(?:'s)?(?: (?:app|launcher|client|store|shop))*"
_GO = r"(?:(?:open|launch|show|see|view|check|find|pull|bring|load|go|take|get|switch|jump|start)(?: (?:up|me|to|back|over|into))* )"
_FIND = re.compile(r"(?:search(?: up)?(?: for)?|look (?:up for|up|for)|find(?: me)?|browse(?: for)?) (?!out |(?:the )?(?:web|internet|online)\b)(.+)", re.I)
_GET = re.compile(r"(?:install|download|buy|purchase|(?:pre-?)?order|get)(?: me)? (?!rid )(.+)", re.I)
_PLAY = re.compile(r"(?:play|start|launch|run|boot|fire up|load|resume|continue|put on)(?: up)?(?: playing)? (?:the game |some )?(.+?)(?: game)?", re.I)
_VAGUE = re.compile(r"(?:(?:my|the|some|any|a|an|next|previous|last) )*(?:it|that|this|them|one|something|anything|music|songs?|tracks?|playlists?|liked songs|library|queue|podcasts?|playing|listening)", re.I)
_NEXT = re.compile(r"\b(?:and|then) (?:then )?(?:open|click|press|play|start|buy|install|download|add|select|choose|scroll|type|close)\b", re.I)
_SCREEN = re.compile(r"^(?:how|why|what|where|when|who|if|my)\b|\b(?:tab|button|window|link|page|menu|folder|cart|wishlist|profile|account|it|that|this)\b", re.I)  # something in the window, not a title


def _app(said: str) -> str:
    return next(app for word, app in (("steam", "steam"), ("epic", "epic"), ("spotify", "spotify"), ("store", "microsoft store"), ("", "file explorer")) if word in said.lower())


def _search(app: str, what: str, verb: str = "") -> tuple[str, dict] | None:
    q = re.sub(r"^(?:an? |some )(?=.* (?:games?|apps?|songs?)$)|^(?:(?:the |an? |my )?(?:game|app|song|album|artist|file) (?:called|named)|(?:something|(?:some )?(?:music|songs?)|a song) (?:by|from)) ", "", what.strip(" .,!?\"'“”"), flags=re.I)
    return None if not q or _VAGUE.fullmatch(q) or _NEXT.search(q) else ("search", {"app": app, "query": q, "verb": verb})


def _own_page(what: str, app: str) -> tuple[str, dict] | None:
    """A game's own page on Steam, or the search for it where only the store knows the address."""
    game = find_game(what)
    if game and app in ("", "steam") and games()[game].startswith("steam:"):
        return "game", {"name": game}
    return _search(app, what) if app else None


def _inside(app: str, rest: str) -> tuple[str, dict] | None:
    """What's asked of an app that was named: "search for Hades", "my library", "play Forza"."""
    if act := _page(app, re.sub(f"^{_GO}", "", rest, flags=re.I)):
        return act
    if m := _FIND.fullmatch(rest):
        return _search(app, m[1])
    shop = app in ("steam", "epic", "microsoft store")
    if shop and (m := _GET.fullmatch(rest)):
        return _search(app, m[1], "get")
    if m := _PLAY.fullmatch(rest) or shop and re.fullmatch(r"open (.+)", rest, re.I):
        if app != "spotify" and (game := find_game(m[1])):
            return "play", {"name": game}
        if app in ("steam", "epic", "spotify") and not (rest.lower().startswith("open ") and _SCREEN.search(m[1])):
            return _search(app, m[1], "" if rest.lower().startswith("open ") else "play")
    if (shop or app == "spotify") and (m := re.fullmatch(r"(?:open|show(?: me)?|go to|take me to|(?:pull|bring) up) (.+)", rest, re.I)) and not _SCREEN.search(m[1]):
        return _own_page(m[1], app)
    return None


def _started(said: str, what: str) -> tuple[str, dict] | None:
    game, app = find_game(what), apps.exact(what)
    if not game or not said.lower().startswith("play") and (app and _title(app) != _title(game) or what.lower() in {*tools.SITES, *tools.APPS}):
        return None  # "open Paint" is the app, not Paint the Town Red
    return "play", {"name": game}


_RULES = [(re.compile(p, re.I), f) for p, f in [
    (rf"(?:search|look|browse)(?: {_ON}| through)? {_APP} for (.+)", lambda m: _search(_app(m[1]), m[2])),
    (rf"{_GO}?(?:the |a |its )?(?:{_APP} )?(?:store )?page (?:for|of) (.+)", lambda m: _own_page(m[2], _app(m[1]) if m[1] else "")),
    (rf"{_GO}?(?:the )?(.+?)(?:'s)? (?:store |steam )?page(?: {_ON} {_APP})?", lambda m: _own_page(m[1], "")),
    (rf"(?:open|launch|start|go (?:to|on)|on|in)(?: up)? {_APP},? (?:(?:and|then) )*(.+)", lambda m: _inside(_app(m[1]), m[2])),
    (rf"(.+) {_ON} {_APP}", lambda m: _inside(_app(m[2]), m[1])),
    (rf"(?:is|are) (?!there\b)(.+?) (?:available |sold |out )?{_ON} {_APP}", lambda m: _search(_app(m[2]), m[1]) if _app(m[2]) in ("steam", "epic", "microsoft store") else None),
    (rf"{_GO}?{_APP} (.+)", lambda m: _page(_app(m[1]), m[2])),
    (rf"(?:what|which|how many) (?:pc |computer |video )?games (?:(?:do|have) (?:i|we)(?: got| have)?(?: installed| downloaded)?|are(?: installed| downloaded| there)?|can (?:i|we) play)(?: {_ON} {_APP}(?: library)?)?",
     lambda m: ("games", {"app": _app(m[1]) if m[1] else ""})),
    (r"(?:list|show(?: me)?|tell me|read(?: out)?|what are) (?:(?:all|the|my|installed) )+games(?: (?:i|we) have)?(?: installed)?", lambda m: ("games", {"app": ""})),
    (rf"(?:{_GO}|change )?(?:(?:the|my|windows) )*settings? (?:page )?(?:(?:for|of)|,? ?(?:and|then) {_GO}) ?(.+)", lambda m: _page("windows", m[1])),
    (rf"(?:{_GO}|change )?(.+?) settings?(?: page| menu)?", lambda m: _page("windows", m[1])),
    (rf"(?:(?:can|shall) (?:i|we) )?(?:{_PLAY.pattern}|open(?: up)? (.+)|get (.+) (?:running|started|going))", lambda m: _started(m[0], m[1] or m[2] or m[3])),
]]


def _front() -> str:
    if time.time() < apps.opening[1] + 5 and (just := next((a for a in _EXE if apps.opening[0].startswith(a)), "")):
        return just  # asked for a moment ago and still starting
    exe = hands._exe(next((h for h in hands._tops() if not hands._own(h)), 0))
    return next((app for app, e in _EXE.items() if e == exe), "")


def _here(said: str) -> tuple[str, dict] | None:
    """No store was named, so the one in front is meant: "back to my library", "search for Hades"."""
    page, find = re.sub(f"^{_GO}", "", said, flags=re.I), _FIND.fullmatch(said)
    if not find and _SAME.get(_k(page), _k(page)) not in ("library", "store", "friend") or not (app := _front()):
        return None
    return _search(app, find[1]) if find else _page(app, page)


def parts(text: str) -> tuple[str, dict] | None:
    """(what to do, arguments for run) when this is something to do in a store, a game or the settings, else None."""
    t = apps._AFTER.sub("", apps._POLITE.sub("", " ".join(text.split()))).strip(" .,!?\"'“”")
    if m := re.fullmatch(r"(.+?),? (?:and |then )+(install|buy|purchase|download|get|play|start) (?:it|that)", t, re.I):  # "find Hades on Steam and buy it"
        if (act := parts(m[1])) and act[0] == "search":
            play = m[2].lower() in ("play", "start")
            return _started("play", act[1]["query"]) if play and find_game(act[1]["query"]) else (act[0], act[1] | {"verb": "play" if play else "get"})
        return None
    return next((act for rule, make in _RULES if (m := rule.fullmatch(t)) and (act := make(m))), None) or _here(t)


# -- doing ---------------------------------------------------------------------------------


def _link(form: str, *what: str) -> str:
    return form.format(*(quote(w, safe="") for w in what))  # so nothing that was said can add to the link, or change where it goes


def _start(link: str, app: str = "") -> None:
    before = hands._tops()
    os.startfile(link)
    threading.Thread(target=hands.follow, args=(before, _EXE.get(app, "")), daemon=True).start()


def _in_epic(q: str) -> bool:
    """Search in the launcher itself: it has no link for that."""
    _start(PAGES["epic"]["store"], "epic")
    end = time.time() + 20  # a cold start takes a while
    while time.time() < end and not hands.cancel.is_set():
        time.sleep(0.7)
        if hands._exe(h := hands.front()) == _EXE["epic"]:
            hands.recent = (h, time.time())  # it may have been open already, and another window used last
            if hands.search_in(q, keys=False).startswith("Searched"):
                return True
    return False


def run(action: str, args: dict) -> str:
    """Do what parts() understood."""
    app, name, verb = args.get("app", ""), args.get("name", ""), args.get("verb", "")
    say = _SAY.get(app, app)
    try:
        if action == "games":
            mine = sorted(n for n, link in games().items() if link.startswith({"steam": "steam:", "epic": "com.epic"}.get(app, "")))
            where = f" from {say}" if app else ""
            more = f", and {len(mine) - 8} more" if len(mine) > 8 else ""
            return f"You have {len(mine)} game{'s' * (len(mine) != 1)}{where}: {', '.join(mine[:8])}{more}." if mine else f"I don't see any installed games{where}."
        if action in ("play", "game") and name not in games():
            return f"I don't see {name} installed."
        if action == "play":
            _start(games()[name])
            return f"Starting {name}."
        if action == "game":
            _start(_link(_GAME, games()[name].rsplit("/", 1)[1]), "steam")
            return f"Opened {name} on Steam."
        if action == "page":
            _start(PAGES[app][args["page"]], app)
            return f"Opened the {args['page']} settings." if app == "windows" else f"Opened {say}'s {args['page']}."
        q = " ".join(args["query"].split())[:100]
        if app == "file explorer":  # there a colon or a backslash would be search language, and could name another folder
            q = " ".join(re.sub(r"[^\w .-]|^(?:my|the) ", " ", q).split())
        if not q:
            return "What should I search for?"
        link, there = _link(SEARCH[app], q, str(Path.home())), ""
        if app == "epic" and not _in_epic(q):
            if hands.cancel.is_set():
                return "Stopped, as you asked."
            there = " in your browser"
        if app != "epic" or there:
            tools.open_page(link, "", say) if link.startswith("https:") else _start(link, app)
        if verb == "play" and app != "spotify":
            return f"I don't see {q} installed, so here's {say}'s results for it{there}."
        return f"Here's {say}'s results for {q}{there}." + {"get": " I don't buy or install things, so that button is yours.",
                                                             "play": " I can't start the song myself, so press play on the one you want."}.get(verb, "")
    except OSError:
        return f"I couldn't open {say or name} on this PC."


def check() -> None:
    """Quick checks with made-up games. Opens nothing."""
    import tempfile

    global _cache
    global _in_epic, _front
    was, opened = (_cache, apps._apps, os.startfile, hands.follow, hands._tops, _in_epic, _front), []
    _front = lambda: ""  # noqa: E731 (not what happens to be open now)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root, old, new = Path(tmp, "steam"), Path(tmp, "old"), Path(tmp, "new")
            for d in (root / "steamapps", root / "lib/steamapps", old, new / "cache/prod"):
                d.mkdir(parents=True)
            (root / "steamapps/libraryfolders.vdf").write_text('"0" { "path"\t\t"Q:\\\\Gone" }\n"1" { "path"\t\t"%s" }' % str(root / "lib").replace("\\", "\\\\"), encoding="utf-8")
            for i, (n, flags) in enumerate([("F1® 25", 4), ("Half Loaded", 1026), ("Overcooked! 2", 6)], 1):
                (root / f"lib/steamapps/appmanifest_{i}.acf").write_text(f'"AppState"\n{{\n\t"appid"\t\t"{i}"\n\t"name"\t\t"{n}"\n\t"StateFlags"\t\t"{flags}"\n}}', encoding="utf-8")
            assert sorted(_steam(root)) == [("F1® 25", "steam://rungameid/1"), ("Overcooked! 2", "steam://rungameid/3")], _steam(root)
            item = {"DisplayName": "Old One", "InstallLocation": tmp, "CatalogNamespace": "n", "CatalogItemId": "i", "AppName": "a", "AppCategories": ["games"]}
            (old / "1.item").write_text(json.dumps(item), encoding="utf-8")
            (old / "2.item").write_text(json.dumps(item | {"MainGameAppName": "b"}), encoding="utf-8")
            (old / "3.item").write_text("{half", encoding="utf-8")
            rec = {"complete": True, "dir": tmp, "namespace": "n s", "itemId": "x", "artifactId": "A&b"}
            lines = [{"version": 1}, rec | {"installationId": "1"}, rec | {"installationId": "2"}, {"installationId": "2", "deleted": True}, rec | {"installationId": "3", "complete": False}]
            (new / "installations.jsonl").write_text("\n".join(map(json.dumps, lines)) + '\n{"inst', encoding="utf-8")
            (new / "cache/prod/catalog-cache.json").write_text(json.dumps({"items": {"x": {"item": {"title": "New One", "categories": [{"path": "games"}]}}}}), encoding="utf-8")
            assert _epic(old, new) == [("Old One", "com.epicgames.launcher://apps/n%3Ai%3Aa?action=launch&silent=true"),
                                       ("New One", "com.epicgames.launcher://apps/n%20s%3Ax%3AA%26b?action=launch&silent=true")], _epic(old, new)
            assert _epic(Path("Q:/no"), Path("Q:/no")) == []

        names = ["F1 25", "Overcooked! 2", "Forza Horizon 5", "Forza Horizon 6", "Overwatch", "Fishing Planet", "It Takes Two", "Grand Theft Auto V", "The Last of Us Part I", "Paint the Town Red"]
        _cache = (time.monotonic() + 1e6, {n: f"steam://rungameid/{i}" for i, n in enumerate(names, 1)} | {"Fortnite": _link(_EPIC, "fn", "1", "Fortnite")})
        apps._apps = {n: n for n in ("Steam", "Epic Games Launcher", "Paint", "Settings", "Spotify", "Fishing Planet")}
        for said, want in {"overcooked two": 1, "over cooked": 1, "f one twenty five": 0, "F1 2025": 0, "f1": 0, "forza": 3, "forza horizon five": 2, "horizon 6": 3, "over watch": 4, "overwatch 2": 4,
                           "fishin planet": 5, "it takes two": 6, "gta five": 7, "the last of us": 8}.items():
            assert find_game(said) == names[want], (said, find_game(said))
        for said in ("it", "the last", "forza horizon 7", "planet", "word", "believer", "forza trailer", "forza horizon song", "overcooked 2 gameplay", "two", "", "steam", "something fun"):
            assert find_game(said) is None, (said, find_game(said))

        def act(app: str, query: str, verb: str = "") -> tuple[str, dict]:
            return "search", {"app": app, "query": query, "verb": verb}

        def page(app: str, name: str) -> tuple[str, dict]:
            return "page", {"app": app, "page": name}

        play = {n: ("play", {"name": n}) for n in (*names, "Fortnite")}
        for said, want in {
            "Search for Hades on Steam.": act("steam", "Hades"), "search steam for hades": act("steam", "hades"), "find gta six in epic games": act("epic", "gta six"),
            "look up Spotify in the Microsoft Store": act("microsoft store", "Spotify"), "open epic games and search for fortnite": act("epic", "fortnite"),
            "open steam, then find me hades": act("steam", "hades"), "please search for life on mars on the steam store": act("steam", "life on mars"),
            "show me hades on steam": act("steam", "hades"), "search for invoices in file explorer": act("file explorer", "invoices"), "search my files for invoices": act("file explorer", "invoices"),
            "search for believer on spotify": act("spotify", "believer"), "play believer on spotify": act("spotify", "believer", "play"), "open spotify and play believer": act("spotify", "believer", "play"),
            "buy hades on steam": act("steam", "hades", "get"), "install hades from steam": act("steam", "hades", "get"), "is hades on steam": act("steam", "hades"), "find hades on steam and buy it": act("steam", "hades", "get"),
            "play hades on steam": act("steam", "hades", "play"), "open my steam library": page("steam", "library"), "go to steam downloads": page("steam", "downloads"),
            "show my friends on steam": page("steam", "friends"), "open steam and go to downloads": page("steam", "downloads"), "open the steam friends list": page("steam", "friends"),
            "open steam settings": page("steam", "settings"), "open the epic games store": page("epic", "store"), "take me to my library in epic games": page("epic", "library"),
            "open microsoft store updates": page("microsoft store", "updates"), "steam library": page("steam", "library"), "show my games on steam": page("steam", "library"),
            "open bluetooth settings": page("windows", "Bluetooth"), "open wi-fi settings": page("windows", "Wi-Fi"), "open the settings for my printer": page("windows", "printers"),
            "open settings and go to display": page("windows", "display"), "open date & time settings": page("windows", "date and time"), "personalization settings": page("windows", "personalisation"),
            "open notification settings": page("windows", "notifications"), "open windows update settings": page("windows", "updates"),
            "start fishing planet": play["Fishing Planet"], "Play Overcooked 2": play["Overcooked! 2"], "launch forza": play["Forza Horizon 6"], "can we play f one twenty five": play["F1 25"],
            "I want to play Fortnite": play["Fortnite"], "play forza on steam": play["Forza Horizon 6"], "open steam and play forza": play["Forza Horizon 6"], "get overwatch running": play["Overwatch"],
            "what games do I have": ("games", {"app": ""}), "which games are installed on my PC?": ("games", {"app": ""}), "what games do I have on steam": ("games", {"app": "steam"}),
            "open the steam page for F1 25": ("game", {"name": "F1 25"}), "show me the Forza page on steam": ("game", {"name": "Forza Horizon 6"}), "open the steam page for hades": act("steam", "hades"),
            "show me forza in the microsoft store": act("microsoft store", "forza"), "play something by Drake on Spotify": act("spotify", "Drake", "play"),
        }.items():
            assert parts(said) == want, (said, parts(said))
        for said in ("open steam", "open epic games", "open the epic games launcher", "open the microsoft store", "open spotify", "open settings", "open paint", "open steam and discord", "play it", "play the music",
                     "play believer", "play dark on netflix", "play forza trailer on youtube", "play forza horizon music", "play some music on spotify", "close steam", "start a timer for five minutes",
                     "open the second tab on steam", "click the library button on steam", "show me how to use steam", "what games are coming out this year", "open discord settings",
                     "turn on bluetooth", "uninstall forza from steam", "take a screenshot on steam", "open my wishlist on steam", "play the next song on spotify", "resume playing on spotify", "open steam in chrome", "search for hades", "search for cats on youtube", "open my downloads", "buy hades", "get rid of steam"):
            assert parts(said) is None, (said, parts(said))

        _in_epic = lambda q: False  # noqa: E731
        os.startfile, hands.follow, hands._tops = lambda link, *a, **k: opened.append(link), lambda *a: None, lambda: []
        nasty = "a\"b' & c=d ? #e %2F \n x://y \\\\pc\\share folder:c:\\ $(x) `é`"
        for app in SEARCH:
            opened.clear()
            assert "results for" in run("search", {"app": app, "query": nasty})
            before, after = SEARCH[app].split("{}")[:2]
            sent = opened[0].removeprefix(before).split(after)[0] if after else opened[0].removeprefix(before)
            assert len(opened) == 1 and opened[0].startswith(before) and re.fullmatch(r"[\w.~%-]+", sent, re.A), opened
            assert opened[0] == before + sent + SEARCH[app].split("{}", 1)[1].replace("{}", quote(str(Path.home()), safe="")), opened
        assert not re.search(r"%5C|%3A", sent), sent  # the last was File Explorer: no other folder, and not one on the network
        opened.clear()
        for said, want in {"play overcooked": "Starting Overcooked! 2.", "open the steam page for F1 25": "Opened F1 25 on Steam.", "open steam library": "Opened Steam's library.",
                           "open wifi settings": "Opened the Wi-Fi settings.", "search for Hades on Steam": "Here's Steam's results for Hades."}.items():
            assert run(*parts(said)) == want, (said, run(*parts(said)))
        assert opened == ["steam://rungameid/2", "steam://store/1", "steam://open/library", "ms-settings:network-wifi", "steam://openurl/https://store.steampowered.com/search/?term=Hades"], opened
        assert "button is yours" in run(*parts("buy hades on steam")) and "can't start the song" in run(*parts("play believer on spotify")) and "installed, so" in run(*parts("play hades on steam"))
        assert run("games", {"app": "epic"}) == "You have 1 game from Epic: Fortnite." and "I don't see" in run("play", {"name": "Hades"})
        _front = lambda: "steam"  # noqa: E731
        assert parts("go back to my library") == ("page", {"app": "steam", "page": "library"}) and parts("search for hades")[0] == "search" and parts("open my downloads") is None
        links = [*SEARCH.values(), *(p for a in PAGES.values() for p in a.values()), _GAME, _EPIC]
        assert not [x for x in links if re.search(r"install|uninstall|checkout|launch(?:face|finger|pin)|-action", x)]
    finally:
        _cache, apps._apps, os.startfile, hands.follow, hands._tops, _in_epic, _front = was
