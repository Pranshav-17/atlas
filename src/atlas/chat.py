"""WhatsApp: find a chat, write, call, and share files.

Who a chat is with is read from the window itself, before he asks and again right before sending. Nothing is sent and
nobody is called without the user's yes. What's in the chats is never given to the model."""

from __future__ import annotations

import contextlib
import difflib
import json
import logging
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from atlas import apps, hands, stores, tools, web

log = logging.getLogger("atlas.chat")
EXE = "whatsapp.root.exe"
_ON = re.compile(r"\s*\b(?:on|in|inside|using|through|via|over|from) (?:my |the )?whats ?app\b", re.I)
_ELSE = re.compile(r"\b(?:on|in|from|with|using|to) (?:my |the |a )?(?:printer|(?:google |one ?)?drive|google|chrome|firefox|edge|youtube|netflix|hotstar|steam|epic|spotify|discord|the web|the internet|instagram|telegram|gmail|e?mail|teams)\b|\bby e?mail\b|\bto (?:the )?(?:\d+|start|end|beginning)\b", re.I)
_HIM = r"(?:him|her|them|this (?:contact|person|chat|guy|number|group)|(?:the )?(?:contact|person|chat) (?:in front of me|on (?:the |my )?screen|here|that'?s open)|(?:the )?(?:current|open) chat|here|it)"
_KINDS = {"screenshot": r"screen ?-?shots?", "photo": r"photos?|pictures?|pics?|images?|selfies?", "video": r"videos?|clips?|recordings?",
          "document": r"documents?|docs?|pdfs?|files?|presentations?|spreadsheets?|resumes?|cv"}
_FILE = re.compile(rf"\b(?:{'|'.join(_KINDS.values())})\b", re.I)
_WORK = r"(?:an?|the|my|some) (?:\w+ )?(?:essay|e?mail|letter|poem|story|code|program|script|report|paragraph|summary|note|list|question)s?\b"  # to write, not to send
NO_CALL = re.compile(r"(?:of|off|me|for|in|out|back)\b|it (?:a|off|quits)\b|(?:an? |the |my )?(?!contact|friend|person)(?:\w+ )?(?:taxi|cab|uber|ambulance|police|alarm|bell|meeting)\b", re.I)
_LATEST = re.compile(r"\b(?:latest|last|newest|recent|new)\b", re.I)
_LOCKED = "That chat is locked. Enter your code yourself, then ask me again."
_LOST = "I couldn't find the message box in WhatsApp, so I sent nothing."

# Said right after "which one?", these are something else.
NOT_A_NAME = re.compile(r"(?:what|how|why|when|who|where|which|is|are|do|does|can|could|will|open|close|play|pause|stop|click|scroll|type|take|tell|set|remind|forget|leave|read|show|wait|sorry|nobody|no ?one|nothing|"
                        r"never ?mind|thanks?|volume|turn|mute|unmute|go|louder|quieter)\b|i (?:don|do not|can|want|need|have|am)|i['’]", re.I)
waiting: tuple[float, dict] = (0.0, {})  # what was asked for, while he waits to hear who or which file


# -- understanding -------------------------------------------------------------------------


def here() -> bool:
    return next((exe for _, _, exe in apps._windows() if "overlay" not in exe), "") + ".exe" == EXE


def _name(who: str) -> str:
    """"" for whoever's chat is open."""
    who = re.sub(r"^(?:a |the |my )?(?:(?:contact|chat|person|friend|group|conversation)\s+)?(?:(?:called|named|with|of|for)\s+)?(?=\w)|(?:['’]s)?(?: (?:chat|conversation|messages|contact))?$", "", who.strip(" .,!?"), flags=re.I)
    if re.fullmatch(r"me|myself|my ?self|my own (?:chat|number)", who, re.I):
        return "(You)"  # what WhatsApp calls the chat with yourself
    return "" if re.fullmatch(rf"{_HIM}|(?:the )?(?:contact|person|chat|guy|group)", who, re.I) else who


def parts(text: str, front: bool | None = None) -> dict | None:
    """What to do in WhatsApp: {"do": open, message, files, call, press or unread, ...}. None = it's about something else."""
    text = apps._AFTER.sub("", apps._POLITE.sub("", " ".join(text.split()))).strip(" .!?")
    front = here() if front is None else front
    if m := re.fullmatch(r"(?:open|launch|go to|start) (?:the |my )?whats ?app(?: app)?(?:\s*,\s*|\s+)(?:and |then )*(.+)", text, re.I):
        return parts(m[1], True) or parts(m[1] + " on whatsapp", True)
    named = bool(_ON.search(text))
    on = front or named
    text = " ".join(_ON.sub(" ", text).split()).strip(" ,")
    if not text or _ELSE.search(text) or not named and (stores.parts(text) or hands._SCROLL.fullmatch(text) or re.fullmatch(rf"(?:write|type|create|make)(?: me)? {_WORK}.*", text, re.I)):
        return None

    if m := re.fullmatch(r"(?:take|capture|grab) (?:a |the )?(?:new )?screen ?-?shot(?: of (?:this|that|it|my screen|the screen))?,? (?:and |then )+((?:send|share|forward) .+)", text, re.I):
        act = parts(re.sub(r"\b(?:it|that|this)\b", "the latest screenshot", m[1], count=1, flags=re.I), on)
        return {**act, "shoot": True} if act and act["do"] == "files" else None
    if on and (m := re.fullmatch(r"(?:send|share|forward) (?:it|that|this) (?:to|with) (.+)", text, re.I)) and _name(m[1]):
        return {"do": "files", "who": _name(m[1]), "what": "the latest screenshot"}  # the question names it

    # "search for Sam and send him the latest screenshots"
    if m := re.fullmatch(r"((?:search|look|find|open|go to)\b.+?),? (?:and |then )+((?:send|share|call|video call|message|text|tell|write|say)\b.+)", text, re.I):
        first, second = parts(m[1], on), parts(m[2], on)
        return {**second, "who": second.get("who") or first["who"]} if first and second and first["do"] == "open" and first["who"] else None

    if m := re.fullmatch(r"(?:(?:make|start|place|do) (?:a |an )?)?(?:(video|voice|audio|phone) )?(?:call|ring|dial)(?: up)?(?: (?:to |with )?(.+))?", text, re.I):
        if (on or m[1] and m[2]) and not NO_CALL.match(m[2] or ""):
            return {"do": "call", "who": _name(m[2] or "it"), "video": (m[1] or "").lower() == "video"}
        return None
    if on and (m := re.fullmatch(r"(?:click|press|tap|hit)(?: on)? (?:the )?(?:(video|voice|audio|phone) )?(?:call|phone)(?: button| icon)?", text, re.I)):
        return {"do": "call", "who": "", "video": (m[1] or "").lower() == "video"}
    if on and re.fullmatch(r"who (?:has |have )?(?:just )?(?:messaged|texted|written|wrote)(?: to)? me|(?:do i have |are there |check |show (?:me )?|read )?(?:any |my |the )?(?:new|unread) (?:messages|chats|texts)", text, re.I):
        return {"do": "unread"}

    # files: "share the latest screenshots with Sam", "send him my resume"
    if m := re.fullmatch(r"(?:share|send|forward|attach|give)(?: me)?(?: (?P<him>him|her|them)\b)? (?P<what>.+?)(?: (?:with|to) (?P<who>.+?))?", text, re.I):
        what, who = m["what"], _name(m["who"] or "it")
        if m["him"] is None and not m["who"] and (n := re.fullmatch(r"(?P<who>[\w'’]+(?: (?!(?:the|my|a|an|some|these|those|that|this|all|\d+|latest|last|newest|recent)\b)[\w'’]+)?) (?P<what>.*)", what)) \
                and _FILE.search(n["what"]) and not _FILE.search(n["who"]) and not re.match(r"(?:the|my|a|an|some|these|those|that|this|all|\d+|latest|last|newest|recent)\b", n["who"], re.I):
            what, who = n["what"], n["who"]  # "send Sam the photos"
        if _FILE.search(what) and not re.match(r"(?:a )?(?:message|text)\b", what, re.I) and (on or who or m["him"]):
            return {"do": "files", "who": who, "what": what}

    # words: "tell Sam I'm late", "send hi to Sam", "message Sam saying hello"
    say = r"(?:\s*[,:]|\s+(?:saying(?: that)?|to say(?: that)?|that(?: says)?|and (?:say|tell (?:him|her|them)(?: that)?)|with))\s+"
    for rule, sure in ((rf"(?:text|message|msg|whats ?app|write to|send (?:a )?(?:whats ?app )?(?:message|text|msg) to|(?:send|write) (?=(?:him|her|them)\b)) ?(?P<who>.+?){say}(?P<text>.+)", True),
                       (r"(?:send|write|type)(?: a| the)? (?:message|text|msg)(?: saying| that says)? (?P<text>.+) to (?P<who>[\w'’ ]+)", True),
                       (r"(?:text|message|msg|whats ?app) (?P<who>(?:my )?(?!(?:my|books?|boards?|messages?|to|size|file|editor|box|colou?r|font|the|a|an|on|in|is|was|from|of|and|or|with|about)\b)[\w'’]+) (?P<text>.+)", True),
                       (r"(?:send|say|write) (?P<text>.+) to (?P<who>[\w'’ ]+)", False),
                       (r"tell (?P<who>(?:my |the )?(?!(?:my|the)\b)[\w'’]+) (?:that )?(?P<text>.+)", False),
                       (rf"(?:reply|respond) to (?P<who>[\w'’ ]+?){say}(?P<text>.+)", False),
                       (r"(?:send|write) (?P<who>him|her|them) (?P<text>.+)", False),
                       (r"(?:reply|respond|answer)(?: (?:to )?(?P<who>him|her|them))?(?: with| saying)? (?P<text>.+)", False),
                       (r"(?:send|write)(?: a| the)?(?: (?:message|text|msg)(?: saying| that says)?)? (?P<text>.+)", False)):
        if (m := re.fullmatch(rule, text, re.I)) and (sure or on):
            who = _name(m.groupdict().get("who") or "it")
            if who.lower() in ("us", "you", "yourself", "atlas") or who == "(You)" and not re.search(r"\bto (?:me|my)", text, re.I) or re.match(rf"(?:it|this|that|a message|message)$|{_WORK}", m["text"], re.I) or re.match(r"(?:reply|respond|answer)\b(?! with| saying) (?:in|my|the)\b", text, re.I):
                return None
            return {"do": "message", "who": who, "text": m["text"].strip(" \"“”")}
    if m := re.fullmatch(r"(?:text|message|msg|send (?:a )?(?:message|text|msg) to) (?P<who>[\w'’ ]+)", text, re.I):
        return {"do": "open", "who": _name(m["who"])} if on else None

    if on and re.fullmatch(r"(?:(?:open|go to|show(?: me)?|click|press)(?: on)?(?: the| my)? )(chats|calls|status|channels|communities|archived|settings|new chat|starred messages)(?: tab| page| button)?", text, re.I):
        return {"do": "press", "what": re.sub(r"^.*?\b(chats|calls|status|channels|communities|archived|settings|new chat|starred messages)\b.*$", r"\1", text, flags=re.I)}
    if on and (m := re.fullmatch(r"(?:search(?: for| up)?|look (?:for|up)|find)(?: (.*))?|(?:open|go to|show(?: me)?|start|click(?: on)?|select)(?: up)? (.+)", text, re.I)):
        who = re.sub(r" (?:here|in here)$", "", m[1] or m[2] or "", flags=re.I)
        if not named and re.match(r"look up|start (?!.*\bchat with\b)", text, re.I) or re.match(r"(?:the |my )?(?:first|second|third|fourth|fifth|last|top|next|\d+(?:st|nd|rd|th))\b", who, re.I):
            return None
        if not named and re.search(r"\b(?:page|library)\b|\b(?:photo|picture|image|video)s? of\b", who, re.I):
            return None
        if m[2] and (apps.exact(who) or tools.known_target(who) or not named and not re.search(r"\b(?:chat|contact|conversation|messages)\b|['’]s$", who, re.I) and (apps.similar(who) or len(who.split()) > 3) or re.search(r"\b(?:tab|window|folder|file|button|icon|menu|bar|box|field|app|it|this|that|screenshots?|photos?)$", who, re.I)):
            return None
        if m[2] and front and re.match(r"(?:click|select)", text, re.I) and not re.search(r"\b(?:chat|contact)\b", text, re.I):
            return None  # by its name on the screen, like any other button
        if re.fullmatch(r"(?:for )?(?:a |an |the |some |my )?(?:contacts?|chats?|persons?|someone|somebody|people|friends?)?", who, re.I):
            return {"do": "open", "who": None}
        return {"do": "open", "who": _name(who)} if _name(who) else None
    return None


def answer(heard: str) -> dict | None:
    """What was said right after "which contact?" or "which file?", as the whole request."""
    global waiting
    (when, a), waiting = waiting, (0.0, {})
    if time.time() - when > 60 or tools._NO.match(heard):
        return None
    heard = apps._POLITE.sub("", heard).strip(" .!?")
    if new := parts(heard):
        return {**a, "who": new["who"]} if new["do"] == "open" and new.get("who") else new
    if apps.quick(heard) or NOT_A_NAME.match(heard) or len(heard.split()) > 8:
        return None
    if a.get("who") is None:
        return {**a, "who": _name(re.sub(r"^(?:it'?s |to |with |for |search(?: for)? |the name is |his name is |her name is )", "", heard, flags=re.I))}
    return {**a, "what": heard}


# -- files ---------------------------------------------------------------------------------


def files(what: str) -> tuple[list[Path], str]:
    """The files that were meant, and how to say them. Only from the user's own folders. ([], "") = not clear which."""
    kind = next((k for k, p in _KINDS.items() if re.search(rf"\b(?:{p})\b", what, re.I)), "")
    pics, shots = tools.folder("Pictures"), []
    if kind == "screenshot":
        shots = [*(pics / "Screenshots").glob("*.png")]
    elif _LATEST.search(what) and kind:
        ends = {"photo": web.PICTURES, "video": {".mp4", ".mov", ".webm", ".mkv"}, "document": {".pdf", ".docx", ".pptx", ".xlsx", ".txt"}}[kind]
        ends = {".pdf"} if re.search(r"\bpdfs?\b", what, re.I) else ends
        for d in {pics, pics / "Camera Roll", web.DOWNLOADS, tools.folder("Desktop"), tools.folder("Documents"), tools.folder("Videos")}:
            with contextlib.suppress(OSError):
                shots += [p for p in d.iterdir() if p.suffix.lower() in ends]
    if shots:
        shots.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        word = next((w for w in re.findall(r"\w+", what.lower()) if w.isdigit() or w in _COUNT), "")
        n = int(word) if word.isdigit() else _COUNT.get(word, 0)
        many = re.search(r"\b(?:shots|photos|pictures|pics|images|videos|files|documents|pdfs|clips|selfies|recordings)\b|screen ?-?shots\b", what, re.I)
        newest = shots[0].stat().st_mtime
        got = shots[:min(n, 30)] if n else [p for p in shots if newest - p.stat().st_mtime < 1800][:10] if many else shots[:1]  # "the screenshots we took": the ones taken together
        at = [datetime.fromtimestamp(p.stat().st_mtime) for p in (got[-1], got[0])]
        day = "today" if at[0].date() == datetime.now().date() else f"{at[0]:%d %B}"
        span = " to ".join(dict.fromkeys(f"{t:%I:%M %p}".lstrip("0") for t in at)) if at[0].date() == at[1].date() else f"{at[1]:%d %B}"
        return got, f"{len(got)} {kind}{'s' if len(got) > 1 else ''} from {day}, {span}" if len(got) > 1 else f"the {kind} {got[0].name}, from {day}, {span}"
    name = re.sub(r"\b(?:the|my|a|an|some|this|that|these|those|named|called|file|photo|picture|image|video|document|pdf|please)s?\b", " ", what, flags=re.I)
    found = web._find(name) if name.split() else None
    return ([found], f"the file {found.name}") if found else ([], "")


_COUNT = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def _copy(paths: list[Path]) -> None:
    """Files on the clipboard, as if they were copied in Explorer. The names travel in the environment, so they can't run as code."""
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "Set-Clipboard -LiteralPath ($env:ATLAS_FILES -split '\\|')"],
                   env={**os.environ, "ATLAS_FILES": "|".join(map(str, paths))}, creationflags=tools.NOWIN, timeout=20, check=True)


# -- the window ----------------------------------------------------------------------------


def _window() -> int:
    """WhatsApp in front, started if needed. 0 = it isn't there, or not signed in."""
    find = lambda: next((h for h, title, exe in apps._windows() if exe + ".exe" == EXE and "WhatsApp" in title[-1]), 0)  # noqa: E731
    h = find()
    if not h:
        os.startfile("whatsapp:")
    for _ in range(40):
        if (h := h or find()) and _field(h) and hands.bring(h):
            hands.recent = (h, time.time())
            hands.u32.SetThreadDpiAwarenessContext(hands.ctypes.c_void_p(-4))
            return h
        time.sleep(0.5)
    return 0


def _field(h: int):
    """The search box, which has no name any more once something is in it."""
    comtypes, uia = hands._uia()
    with contextlib.suppress(comtypes.COMError, ValueError):
        found = hands.page(uia, h).FindAll(4, uia.CreatePropertyCondition(30003, 50004))
        for e in map(found.GetElement, range(found.Length)):
            if re.match(r"search|$", e.CurrentName or "", re.I) and e.CurrentBoundingRectangle.right - e.CurrentBoundingRectangle.left > 50:
                return e
    return None


def _locked(h: int) -> bool:
    """It asks for the secret code of a locked chat. That's for the user only."""
    _, uia = hands._uia()
    return bool(hands.page(uia, h).FindFirst(4, uia.CreatePropertyCondition(30005, "Secret code")))


def _into(h: int, box) -> None:
    """The typing goes into this box, or nowhere."""
    _, uia = hands._uia()
    for _ in range(4):  # a box that just closed can still take the focus away once
        box.SetFocus()
        time.sleep(0.25)
        if hands.front() != h:
            raise RuntimeError("another window came to the front")
        now = uia.GetFocusedElement()
        if now and uia.CompareElements(now, box) and not _locked(h):  # what the box says about itself isn't always true
            break
    else:
        raise RuntimeError("WhatsApp is asking for your secret code" if _locked(h) else "WhatsApp has something open in front of that box")


def _person(name: str) -> str:
    """Who the message box says it writes to. A group is called one, so the user hears it in the question."""
    m = re.match(r"(?:type|write) (?:a )?message to (group )?(.+)", " ".join(name.split()), re.I)
    return ("the group " if m[1] else "") + m[2].strip() if m else ""


def _is(open_now: str, name: str) -> bool:
    """The open chat is the very one from the list: "Sam" isn't "Sam Lee"."""
    a, b = " ".join(open_now.split()), " ".join(name.split())
    return a == b or a == f"the group {b}" or a.lower() == f"the {b.lower()}" and b.lower().startswith("group ")  # a contact called "Group Study"


def _box(h: int):
    """(the message box of the open chat, who that chat is with), or (None, "")."""
    comtypes, uia = hands._uia()
    with contextlib.suppress(comtypes.COMError, ValueError):
        e = uia.GetFocusedElement()
        if e and (who := _person(e.CurrentName or "")):
            return e, who
        found = hands.page(uia, h).FindAll(4, uia.CreatePropertyCondition(30003, 50004))
        for i in range(found.Length):
            if who := _person(found.GetElement(i).CurrentName or ""):
                return found.GetElement(i), who
    return None, ""


def _written(box) -> str:
    """What's in the message box already."""
    from comtypes.gen import UIAutomationClient as U

    with contextlib.suppress(Exception):
        return box.GetCurrentPattern(10014).QueryInterface(U.IUIAutomationTextPattern).DocumentRange.GetText(5000).strip("\n\r\u200b\ufeff ")
    return str(box.GetCurrentPropertyValue(30045) or "").strip()


_WHEN = re.compile(r"\s+(?:\d{1,2}[:.]\d\d(?:\s?[ap]\.?m\.?)?|yesterday|today|(?:mon|tues|wednes|thurs|fri|satur|sun)day|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})$", re.I)
_UNREAD = re.compile(r"^(\d+) unread messages?\s+", re.I)


def _chats(h: int) -> list[dict]:
    """The chats and contacts in the list on the left, from the top: {"name", "unread", "box"}. The messages themselves are left out."""
    rows, out = [e for e in hands._elements(h) if e["kind"] == "row"], {}
    for e in sorted(rows, key=lambda e: e["box"][1]):  # each is a row, and the first row inside that is the name with the time
        outer = [x["box"] for x in rows if x["box"] != e["box"] and _inside(e["box"], x["box"])]
        if outer and not any(x["box"] != e["box"] and _inside(x["box"], e["box"]) for x in rows):
            row = min(outer, key=lambda b: b[3] - b[1])
            if e["box"][0] - row[0] < 0.7 * (row[3] - row[1]):
                continue  # no picture in front: a message that was found, not a chat
            new = _UNREAD.match(e["full"])
            out.setdefault(row, {"name": _WHEN.sub("", _UNREAD.sub("", e["full"])).strip(), "unread": int(new[1]) if new else 0, "box": e["box"]})
    return list(out.values())


def _inside(a, b) -> bool:
    return a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]


def match(who: str, names: list[str]) -> list[str]:
    """The names that could be meant, the best only: the very name, else one that has all the words, else one that sounds like it."""
    w = hands.norm(who)
    for ok in (lambda n: n == w, lambda n: n[:len(w)] == w, lambda n: set(w) <= set(n)):
        if hits := list(dict.fromkeys(n for n in names if w and ok(hands.norm(n)))):
            return hits
    return []


def _sound(name: str) -> str:
    """Spelled as it sounds, roughly: "Reece" and "Rhys" come out alike."""
    for a, b in (("ph", "f"), ("ck|q|c(?![hiey])", "k"), ("c(?=[iey])|z", "s"), ("w", "v"), ("(?<=[a-z])h", ""), ("e[ae]+|[iy]e?|e(?=.)", "i"), ("oo|ou|u", "o"), (r"(.)\1+", r"\1"), ("e$", "")):
        name = re.sub(a, b, name.lower())
    return name


def _like(who: str, names: list[str]) -> tuple[str, float]:
    """The closest name to a misheard one, and how close it is."""
    alike = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio()  # noqa: E731
    near = lambda n: max(alike(f(who.lower()), f(x)) for x in (n.lower(), *n.lower().split()[:1]) for f in (str, _sound))  # noqa: E731
    best = max((n for n in names if n[:1].lower() == who[:1].lower()), key=near, default="")
    return best, near(best) if best else 0.0


def _search(h: int, text: str) -> None:
    box = _field(h)
    if not box:
        raise RuntimeError("I couldn't find WhatsApp's search box")
    _into(h, box)
    hands._press("ctrl+a")
    hands._press("backspace")
    if text:
        hands._type(text, h)


def _open_chat(h: int, who: str, sure: bool = False) -> tuple[str, str]:
    """Search for someone and open the chat: (their name as WhatsApp has it, "") or ("", what to tell the user, or a name to ask about)."""
    if who == "(You)":  # its search doesn't open this one
        for want in (r"New chat$", r".*\(You\) Message yourself"):
            hit = hands.look_for(h, lambda els, want=want: next((e for e in els if e["kind"] == "button" and re.match(want, e["full"])), None), 5)[0]
            if not hit:
                return "", "I couldn't find your own chat."
            hands._click(hit, h)
        for _ in range(12):
            time.sleep(0.25)
            if "(You)" in (now := _box(h)[1]):
                return now, ""
        return "", _LOCKED if _locked(h) else "I couldn't open your own chat."
    if (now := _box(h)[1]) and hands.norm(now) == hands.norm(who):
        return now, ""  # open already: the one the user chose, if two have that name
    _search(h, who)
    names, still, start = [], 0, time.time()
    while time.time() - start < 6 and still < (2 if match(who, [c["name"] for c in names]) else 10):  # until the results stay the same
        time.sleep(0.25)
        old, names = names, _chats(h)
        still = still + 1 if [c["name"] for c in names] == [c["name"] for c in old] else 0
    hits = match(who, [c["name"] for c in names])
    if not hits:
        _search(h, who[:2])  # misheard, perhaps: look at who starts like that
        time.sleep(1.2)
        close, how = _like(who, [c["name"] for c in _chats(h)])
        if how >= 0.75 and not sure:
            return _open_chat(h, close, True)
        _search(h, "")
        return "", close if how >= 0.6 else f"I don't see {who} in WhatsApp. Spell the name for me?"
    if len(hits) > 1:
        return "", f"I see {', '.join(hits[:4])}. Which one?"
    if sum(c["name"] == hits[0] for c in names) > 1:
        return "", f"I see more than one chat called {hits[0]}. Open the right one yourself, then ask me again."
    if why := hands.halted(hands._cursor()):
        raise RuntimeError(why)
    for _ in range(2):  # the list can still move under the pointer
        if pick := next((c for c in _chats(h) if c["name"] == hits[0]), None):
            hands.target = pick["box"]
            time.sleep(0.4)
            hands.target = None
            hands._click(pick, h)
        for _ in range(10):
            time.sleep(0.25)
            box, now = _box(h)
            if box and _is(now, hits[0]):
                return now, ""
        if _locked(h):
            return "", _LOCKED
    return "", f"I found {hits[0]}, but the chat didn't open."


# -- doing ---------------------------------------------------------------------------------


def run(a: dict) -> str:
    """Do it up to the point where something would be sent or someone called: that waits for the user's yes."""
    global waiting
    do, who = a["do"], a.get("who", "")
    if a.pop("shoot", False):  # first, while the screen still shows what was meant
        tools.run("screenshot", {})
    if do == "files":
        got, called = files(a.get("what", ""))
        if not got:
            waiting = (time.time(), a)
            return "Which ones? Say “the latest three photos”, or the file's name."
        a = {**a, "paths": [str(p) for p in got]}
    if who is None:
        waiting = (time.time(), a)
        return "Which contact?"
    h = _window()
    if not h:
        return "I couldn't open WhatsApp. If it shows a code to scan, link it with your phone first."
    try:
        if do == "press":
            return hands.control(f"click {a['what']}")
        if do == "unread":
            _search(h, "")
            new = [c for c in _chats(h) if c["unread"]]
            return f"{len(new)} chat{'s' if len(new) > 1 else ''} with new messages: {', '.join(c['name'] for c in new[:6])}." if new else "I see no unread chats at the top of your list."
        if who:
            name, problem = _open_chat(h, who)
            if problem and not problem.endswith((".", "?")):  # a close name
                tools._propose("chat", json.dumps({**a, "who": problem, "again": True}), f"I don't see {who}. Do you mean {problem}?")
                return "Waiting for the user's yes."
            if problem:
                waiting = (time.time(), {**a, "who": None}) if problem.endswith("?") else (0.0, {})
                return problem
        else:
            name = _box(h)[1]
            if not name:
                waiting = (time.time(), {**a, "who": None})
                return "No chat is open. Which contact?"
        if do == "open":
            return f"Here's {name}."
        ask = {"message": f"Shall I send “{a.get('text')}” to {name}?", "call": f"Shall I {'video ' if a.get('video') else ''}call {name}?",
               "files": f"Shall I send {called if do == 'files' else ''} to {name}?"}[do]
        tools._propose("chat", json.dumps({**a, "who": name}), ask)
        return "Waiting for the user's yes."
    except (RuntimeError, OSError, hands.COMError) as exc:
        return f"I stopped: {exc if isinstance(exc, RuntimeError) else 'WhatsApp changed while I was reading it'}."


def go(arg: str) -> str:
    """After the user's yes: only if that same chat is still open."""
    a = json.loads(arg)
    if a.pop("again", False):  # the yes was only about the name
        return run(a)
    h = _window()
    if not h:
        return "I couldn't get back to WhatsApp, so I sent nothing."
    try:
        box, now = _box(h)
        if not box:
            return _LOST
        if now != a["who"]:
            return f"I stopped: the chat with {a['who']} isn't open any more."
        if a["do"] == "call":
            want = "Video call" if a.get("video") else "Voice call"
            hit = hands.look_for(h, lambda els: next((e for e in els if e["kind"] == "button" and e["full"].lower() == want.lower()), None), 6)[0]
            if not hit:
                return "I couldn't find the call button."
            hands._click(hit, h)
            return f"Calling {now}."
        if _written(box):
            return "I stopped: something is already written in that chat, and I didn't want to send that too."
        _into(h, box)
        if a["do"] == "message":
            text = " ".join(a["text"].split())[:2000]
            hands._type(text, h)
            time.sleep(0.3)
            box, again = _box(h)
            if again != now or not box or " ".join(_written(box).split()) != text:
                return "I stopped: the text didn't arrive as it should, so I didn't send it."
            hands._press("enter")
            time.sleep(0.6)
            box, _ = _box(h)
            return f"Sent to {now}." if box and not _written(box) else "I pressed Enter, but I can't tell whether it was sent."
        _copy([Path(p) for p in a["paths"]])
        if hands.front() != h or _box(h)[1] != now:  # copying takes a second
            return "I stopped: something else was opened meanwhile, so I sent nothing."
        hands._chord(17, 86)
        send = hands.look_for(h, lambda els: next((e for e in els if e["kind"] == "button" and re.fullmatch(r"send(?: \d+ selected)?", e["full"], re.I)), None), 15)[0]
        if not send:
            return "I couldn't add the files, so I sent nothing."
        hands._click(send, h)
        for _ in range(20):
            time.sleep(0.5)
            if _box(h)[1] == now:
                return f"Sent to {now}."
        return "I pressed Send, but I can't tell whether it was sent."
    except (RuntimeError, OSError, subprocess.SubprocessError, hands.COMError) as exc:
        return f"I stopped: {exc if isinstance(exc, RuntimeError) else 'WhatsApp changed while I was working in it'}."
