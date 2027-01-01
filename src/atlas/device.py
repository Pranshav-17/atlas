"""The user's Android phone, operated by ATLAS: what was meant, and the line to his app on it (android/).

The app calls the PC and waits for something to do, so nothing on the phone can be called. Passwords, banking apps and
Android's own permission questions are refused by the app itself; calls, messages, payments and deleting wait for a yes here."""

from __future__ import annotations

import base64
import difflib
import io
import json
import logging
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import quote, quote_plus

from atlas import apps, chat, hands, phone, tools
from atlas import clock as times
from atlas import steps as video

log = logging.getLogger("atlas.device")

# -- the line ------------------------------------------------------------------------------

_turn = threading.Condition()
_todo: list[dict] = []
_asked: set[int] = set()
_done: dict[int, dict] = {}
_newest, _seen = 0, 0.0
_off = False  # switched off on the phone, by the user or by himself: his app said so
_given: dict | None = None  # what the phone was handed last, until it says how that went
size = (1080, 2340)  # of its screen, from the last look at it


class Trouble(RuntimeError):
    """Said to the user as it is."""


_WHY = {"locked": "I can't do that while your phone is locked. Unlock it, then ask me again.",
        "barred": "I don't touch that app, for safety. Payments, passwords, Secure Folder and permissions stay with you.",
        "secret": "I don't type passwords or codes; please fill that in yourself.",
        "ended": "Your phone wasn't used with me for 30 days, so its pairing ended. Press Phone in my window to pair it again."}


def wait(result: dict, secs: float = 25) -> dict | None:
    """The phone's side: it hands in how the last thing went, and stays until there's a next one. Only its newest call counts."""
    global _newest, _seen, _given, _off
    if isinstance(stay := result.get("wait"), int):  # it calls more often while its screen is on, to notice a dead line sooner
        secs = min(secs, max(1, stay))
    with _turn:
        if _off := result.get("off") is True:
            _newest, _seen = _newest + 1, 0.0
            _turn.notify_all()
            return None
        away = time.time() - _seen
        if _seen and away > 15:
            log.info("the phone's app is back after %d s", away)
        if _given and _given["id"] != result.get("id") and (_given["id"] in _asked or _given["do"] == "say"):
            log.info("the line to the phone broke: it gets %r once more", _given["do"])
            _todo.insert(0, _given)
        _given = None
        if away > 30:  # nobody waits for those words any more
            _todo[:] = [c for c in _todo if c["do"] != "say"]
        if result.get("id") in _asked:
            _done[result["id"]] = result
        _newest += 1
        me, _seen = _newest, time.time()
        _turn.notify_all()
        _turn.wait_for(lambda: me != _newest or _todo, secs)
        if me != _newest:
            return None
        _seen = time.time()
        _given = _todo.pop(0) if _todo else None
        return _given


def online() -> bool:
    return time.time() - _seen < 30


def state() -> str:
    return "on" if online() else "off" if _off else "away"


def call(do: str, secs: float = 20, **args) -> dict:
    cmd = {"id": secrets.randbits(48), "do": do, **args}
    with _turn:
        if not _turn.wait_for(online, min(4, secs)):  # it may be calling again right now
            if phone.ended():
                raise Trouble(_WHY["ended"])
            if _off:
                raise Trouble("I'm switched off on your phone. Press Side and Volume up together on it to bring me back.")
            raise Trouble("I can't reach your phone. I switch off there when you open something private, such as a payment app: press Side and Volume up together to bring me back. Otherwise, check Tailscale.")
        _asked.add(cmd["id"])
        _todo.append(cmd)
        _turn.notify_all()
        there = _turn.wait_for(lambda: cmd["id"] in _done, secs)
        _asked.discard(cmd["id"])
        if cmd in _todo:
            _todo.remove(cmd)  # never later, when nobody expects it any more
        if not there:
            raise Trouble("I couldn't get an answer from your phone.")
        out = _done.pop(cmd["id"])
    if why := out.get("error"):
        raise Trouble(_WHY.get(why, f"I couldn't do that on your phone: {why}."))
    return out


def tell(text: str, sound: bytes = b"") -> None:
    """Say it out loud on the phone, and listen for the answer after a question. sound: the same in his voice, at 24 kHz.
    shortcut: 48 KB a second, uncompressed; pack it as Opus if he starts late on a slow connection."""
    with _turn:
        if online():
            _todo.append({"id": 0, "do": "say", "text": text, "sound": base64.b64encode(sound).decode(), "ask": text.rstrip().endswith("?")})
            _turn.notify_all()


def over() -> None:
    """What was said to the phone is done, and nothing more will be said: its listening screen can close."""
    with _turn:
        if online():
            _todo.append({"id": 0, "do": "over"})
            _turn.notify_all()


def drop() -> None:
    """The phone was removed: whatever it was still waiting for never comes."""
    global _newest, _seen, _given, _off
    with _turn:
        _newest, _seen, _given, _off = _newest + 1, 0.0, None, False
        _todo.clear()
        _cache.clear()
        _turn.notify_all()


# -- understanding -------------------------------------------------------------------------

_ME = r"(?:my (?:(?:smart|cell|mobile|android|samsung|galaxy) ?)?(?:phone|mobile|samsung|galaxy|cell)|the (?:(?:smart|cell|mobile|android|samsung) ?)?phone)\b"
_ON = re.compile(rf"[\s,]*\b(?:on|in|from|using|with|via|through) {_ME}(?!['’ ]*(?:s\b|number|case|bill|call))", re.I)
_OWN = re.compile(rf"\b{_ME}(?:['’]?s)? (?=\w)", re.I)
_LAPTOP = re.compile(r"\b(?:on|in|from) (?:(?:my|the|this) )?(?:pc|laptop|computer)\b", re.I)
_VERB = (r"(?:open|launch|start|go (?:back|home|to)|click|tap|press|hit|hold|long ?press|select|choose|pick|type|write|enter|search|google|look up|find|scroll|swipe|"
         r"play|watch|pause|resume|turn|switch|set|take|read|call|text|send|message|lock|close|mute|navigate)\b")
_DOING = re.compile(rf"(?:{_VERB}|(?:delete|remove|change|add|create|make|show|install|uninstall|download|update|share|like|follow|subscribe|reply|check|join|clear|connect|disconnect|edit|move|rename|"
                    r"save|record|post|block|order|book|move|empty|enable|disable|increase|decrease|refresh|sign|log|skip|unmute|archive|mark)\b)", re.I)
_NEXT = re.compile(rf"\s*(?:[,.;]\s*(?:(?:and|then|after that|also)\b[\s,]*)*|\b(?:and|then|after that)\b[\s,]*(?:then\b[\s,]*)?)(?={_VERB})", re.I)
_SCREEN = re.compile(r"(?:click|tap|press|select|choose|pick|scroll|swipe|type|write|hold|long ?press|go (?:back|home)|back|home)\b", re.I)
_NUM = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())} | {
    "a": 1, "an": 1, "half an": 0.5, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "sixty": 60}
_HOURS = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
_MANY = "|".join(sorted((w for w in _NUM if w != "zero"), key=len, reverse=True))
_MEDIA = {"play": 126, "resume": 126, "pause": 127, "stop": 127, "next": 87, "skip": 87, "previous": 88}
_TILES = r"wi-?fi|bluetooth|mobile data|data|hotspot|location|gps|(?:aero|air)plane mode|flight mode|do not disturb|dnd|dark mode|power saving|battery saver|nfc|auto.?rotate"
_PAGES = {"wifi": "WIFI", "bluetooth": "BLUETOOTH", "display": "DISPLAY", "sound": "SOUND", "location": "LOCATION_SOURCE", "storage": "INTERNAL_STORAGE", "app": "APPLICATION",
          "apps": "APPLICATION", "accessibility": "ACCESSIBILITY", "date": "DATE", "language": "LOCALE", "privacy": "PRIVACY", "security": "SECURITY", "nfc": "NFC", "": ""}

_COPIED = r"(?:what|whatever|the (?:text|thing|stuff)|everything)(?: that)? i(?:['’]ve| have)?(?: just)? copied|(?:my |the )?clipboard|(?:my |the )?copied (?:text|files?)"
_WHO = rf"(?:who(?:['’]s| is| it is| is it)?(?: (?:that is|that's))? (?:calling|ringing)(?: me)?(?: (?:on )?{_ME})?|(?:my |the )?caller(?:['’]s)? names?)"

SEEN = {"press", "scroll", "type", "key", "enter", "view", "volume", "media", "torch", "ring"}  # no need to say these worked
SEEN_THERE = {"open", "go", "listen", "find", "photo", "tile"}  # nor these, to someone holding the phone
_last = 0.0  # when something was last done on the phone: "click on the second one" is then about the phone too
waiting: tuple[float, dict] = (0.0, {})  # what was asked for, while he waits to hear which contact


def viewing() -> bool:
    """The phone's screen is what's in front on the PC."""
    return hands._title(hands.front()) == VIEW


def clock(said: str, now: datetime | None = None) -> datetime | None:
    """The next time it's "7 a.m.", "6:30" or "nine in the evening"."""
    at, repeat, _ = times.when(said if re.search(r"\b(?:at|in|on|by)\b", said, re.I) else f"at {said}", now, alarm=True)
    return None if repeat else at  # shortcut: only once, not every day; add EXTRA_DAYS when it's asked for


def _whole(t: str) -> dict | None:
    """Things said about the phone itself."""
    if re.fullmatch(rf"(?:show|open|mirror|see|view|cast|access|control|remote(?:ly)? (?:control|access)|connect to)(?: me)? {_ME}(?:['’]?s)?(?: (?:screen|display))?(?: (?:here|remotely|on (?:my |the |this )?(?:laptop|pc|computer|screen)))?", t, re.I):
        return {"do": "view"}
    if re.fullmatch(rf"(?:ring|find|locate|buzz) {_ME}|(?:where(?:['’]s| is)|where did i (?:put|leave)|i (?:can['’]?t|cannot) find|i(?:['’]ve)? lost) {_ME}|make {_ME} ring", t, re.I):
        return {"do": "ring", "on": True}
    if m := re.fullmatch(rf"(pause|resume|play) {_ME}(?:['’]?s)?(?: (?:music|song|video|media))?", t, re.I):
        return {"do": "media", "code": _MEDIA[m[1].lower()]}
    if re.fullmatch(rf"stop (?:the )?ringing(?: {_ME})?|stop {_ME}(?: ringing)?", t, re.I):
        return {"do": "ring", "on": False}
    if m := re.fullmatch(rf"(lock|unlock|wake(?: up)?|turn on) {_ME}(?:['’]?s)?(?: screen)?", t, re.I):
        return {"do": "key", "key": "lock"} if m[1].lower() == "lock" else {"do": "wake", "unlock": m[1].lower() == "unlock"}
    if m := re.fullmatch(rf"(?:(?:put|set|switch|turn) {_ME} (?:on |to |in )*(silent|vibrate|vibration|normal|loud|ring)(?: mode)?|(silence|mute|unmute) {_ME})", t, re.I):
        word = (m[1] or m[2]).lower()
        return {"do": "ringer", "mode": "silent" if word in ("silent", "silence", "mute") else "vibrate" if word.startswith("vib") else "normal"}
    if re.fullmatch(rf"(?:are you|is atlas)(?: (?:still|now|connected|linked|on|to|in|running|working))+ {_ME}(?: (?:right )?now)?", t, re.I):
        return {"do": "status", "link": True}
    if (m := re.fullmatch(rf"(?:send|share|transfer|copy|put) (.+?) (?:over )?(?:to|onto|on|into) {_ME}", t, re.I)) and not re.match(r"(?:an? |the |my |some )?(?:\w+ )?(?:messages?|texts?|sms|e?mails?|calls?|reminders?|alarms?|notifications?|signals?|sounds?|songs?)\b", m[1], re.I):
        if re.fullmatch(_COPIED, m[1], re.I):
            return {"do": "send", "what": ""}
        if re.match("send|share|transfer", t, re.I) or chat._FILE.search(m[1]) or re.fullmatch("this|that|it", m[1], re.I):
            return {"do": "send", "what": m[1]}
    if re.fullmatch(r"(?:send|share|transfer|copy|bring) .+ to (?:my |the |this )?(?:laptop|pc|computer)", t, re.I):
        return {"do": "send", "back": True}
    if m := re.fullmatch(rf"(?P<no>(?:stop|quit) |(?:don['’]?t|do not|never) )?(?:(?:tell(?:ing)? me|say(?:ing)?|(?:let(?:ting)? me )?know|read(?:ing)? out)(?: out loud| aloud)? {_WHO}|announc(?:e|ing) (?:{_WHO}|(?:my |the |incoming |phone )*(?:calls|callers)))(?: (?:when|whenever|if) {_ME} (?:rings|is ringing))?(?: (?:from now on|any ?more|again))*", t, re.I):
        return {"do": "calls", "on": not m["no"]}
    if re.search(_ME, t, re.I):
        if re.search(r"\b(?:battery|charg(?:e|ed|ing))\b", t, re.I) and not re.match(r"(?:how (?:do|can|to|should)|why|what(?:'s| is) the best)\b", t, re.I) and re.match(r"what|how|is|check|tell|show|does|much|my|the", t, re.I) or re.fullmatch(rf"is {_ME} (?:connected|online|reachable|locked|on)", t, re.I):
            return {"do": "status"}
        if re.match(rf"(?:what(?:['’]s| is)|tell me what(?:['’]s| is)|describe|look at|read)(?: (?:open|showing|there))? (?:on )?{_ME}(?:['’]?s)?(?: (?:screen|display))?$", t, re.I):
            return {"do": "look", "question": "What is on it?"}
    return None


def _one(t: str) -> dict | None:
    """One thing to do on the phone. The words "on my phone" are gone already."""
    f = lambda rule: re.fullmatch(rule, t, re.I)  # noqa: E731
    name = r"(?P<who>[\w'’+][\w'’+ .-]*?)"
    if f(r"(?:cancel|delete|turn off|switch off|remove|stop|clear)(?: (?:the|my|all|that))* (?:.+ )?alarms?"):
        return {"do": "go", "action": "android.intent.action.SHOW_ALARMS", "say": "Here are your alarms. Please switch it off here."}
    messaging = re.search(r"\bwhats ?app\b|\btelegram\b|\binstagram\b", t, re.I) and not re.match(r"open|launch|start|go to", t, re.I)
    if not messaging:
        if (m := f(rf"(?:(?:make|place) (?:a |an )?(?:phone )?call to|call|dial|ring)(?: up)? {name}")) and not chat.NO_CALL.match(m["who"]):
            return {"do": "call", "who": m["who"]}
        say = r"(?:\s*[,:]|\s+(?:saying(?: that)?|to say(?: that)?|that(?: says)?))\s+"
        for rule in (rf"(?:text|sms|message|send (?:an? )?(?:text|sms|message)(?: message)? to) {name}{say}(?P<text>.+)", r"(?:text|sms|message) (?P<who>(?:my )?(?!(?:to|the|a|an|my)\b)[\w'’]+) (?P<text>.+)",
                     r"send (?P<text>.+?) to (?P<who>[\w'’ ]+?)(?: (?:by|as|via|in) (?:an? )?(?:sms|text)(?: message)?)?"):
            if (m := f(rule)) and not re.fullmatch(r"it|this|that|(?:a |an |the )?(?:message|text|sms)", m["text"], re.I) and not chat._FILE.search(m["text"]):
                return {"do": "text", "who": m["who"], "text": m["text"].strip(" \"“”")}
    if (m := f(r"(?:(?:set|create|add|put|make)(?: up)?(?: an?| the| my)? )?alarm(?: (?:for|at|to))? (.+)") or f(r"wake me(?: up)?( (?:tomorrow )?(?:at|by) .+)")) and (at := clock(m[1] if not re.match("wake", t, re.I) or re.search(r"[ap]\.?\s?m\b|evening|afternoon|night", m[1], re.I) else m[1] + " in the morning")):
        return {"do": "alarm", "at": at.isoformat()}
    if f(r"(?:show|check|open)(?: me)?(?: my| the)? alarms?"):
        return {"do": "go", "action": "android.intent.action.SHOW_ALARMS", "say": "Here are your alarms."}
    if (m := f(rf"(?:(?:set|start|put)(?: on)?(?: an?| the)? )?(?:(?P<n>\d+|{_MANY})[ -](?P<unit>sec|min|hour)\w* )?timer(?: (?:for|of) (?P<n2>\d+|{_MANY}) (?P<unit2>sec|min|hour)\w*)?")) and (m["n"] or m["n2"]):
        n, unit = m["n"] or m["n2"], (m["unit"] or m["unit2"]).lower()
        return {"do": "timer", "secs": int((float(n) if n.isdigit() else _NUM[n.lower()]) * {"sec": 1, "min": 60, "hour": 3600}[unit])}
    if m := f(r"(?:turn|switch|put) (on|off)(?: the| my)? (?:torch|flash ?light|flash)") or f(r"(?:(?:turn|switch|put) )?(?:the |my )?(?:torch|flash ?light) (on|off)"):
        return {"do": "torch", "on": m[1].lower() == "on"}
    if m := f(rf"(?:turn|switch) (?P<a>on|off)(?: the| my)? (?P<b>{_TILES})") or f(rf"(?:turn|switch)(?: the| my)? (?P<b>{_TILES}) (?P<a>on|off)") or f(rf"(?P<a>enable|disable)(?: the| my)? (?P<b>{_TILES})"):
        return {"do": "tile", "what": m["b"].lower(), "on": m["a"].lower() in ("on", "enable")}
    if f(r"(?:what (?:are|is)|read(?: out)?|check|show|tell|list|any|do i have|are there)?(?: me)?(?: any| my| the)*(?: new| unread)?(?: phone)? notifications?(?: do i have| are there)?"):
        return {"do": "notes"}
    if m := f(r"(?:(?:turn|set|put|change|make|increase|decrease|raise|lower) (?:up |down )?(?:the |my )?)?(?:media |music )?volume (?:to |at )?(?:(\d+)(?: ?%| percent)?|(max|full|maximum))"):
        return {"do": "volume", "to": min(100, int(m[1])) if m[1] else 100}
    if m := f(r"(?:turn )?(?:the |my )?volume (up|down)|(?:turn (up|down)|(increase|raise|decrease|lower|reduce|mute))(?: the| my)? volume|(?:make it )?(louder|quieter)"):
        way = next(x for x in m.groups() if x).lower()
        return {"do": "volume", "to": 0} if way == "mute" else {"do": "volume", "by": 15 if way in ("up", "increase", "raise", "louder") else -15}
    if m := f(r"(play|resume|pause|stop|next|skip|previous)(?: the| this| my)?(?: (?:next|last))?(?: (?:music|song|video|track|one|it|playback))?") or f(r"(?:play|go to)(?: the)? (next|previous)(?: (?:song|track|video|one))?"):
        way = "next" if re.search(r"\bnext\b", t, re.I) else "previous" if re.search(r"\b(?:last|previous)\b", t, re.I) else m[1].lower()
        return {"do": "media", "code": _MEDIA[way]}
    if f(r"(?:take |capture |grab )?(?:a |the )?screen ?-?shot(?: of (?:it|this|the screen))?"):
        return {"do": "screenshot"}
    if f(r"(?:take|click|capture) (?:a |another )?(?:photo|picture|pic)"):
        return {"do": "photo"}
    if m := f(r"(?:go |press |hit |tap )?(?:the )?(back|home)(?: screen| button| page)?"):
        return {"do": "key", "key": m[1].lower()}
    if f(r"(?:show |open )?(?:me )?(?:the |my )?(?:recents|recent apps|open apps)") or f(r"switch apps?"):
        return {"do": "key", "key": "recents"}
    if m := f(r"(?:show|open|pull down)(?: the)? (notification|quick)(?: settings?)?(?: (?:panel|shade|bar|settings))?"):
        return {"do": "key", "key": "notifications" if m[1].lower() == "notification" else "quick"}
    if f(r"lock(?: it| the screen)?"):
        return {"do": "key", "key": "lock"}
    if f(r"(?:close|exit|quit|leave)(?! all\b| every)(?: (?:the|this|that))?(?: [\w ]+)?"):
        return {"do": "key", "key": "home"}
    if m := f(r"(?:navigate|(?:give me |show me |get )?directions?|take me|drive)(?: me)? to (.+)"):
        return {"do": "go", "action": "android.intent.action.VIEW", "data": f"google.navigation:q={quote(m[1])}", "say": f"Navigating to {m[1]}."}
    if m := f(r"(?:play|watch|put on|open|search(?: for)?|find)(?P<q> .+?) (?:on|in|from) (?P<site>youtube|spotify)"):
        return {"do": "listen", "q": m["q"].strip(), "app": m["site"].lower(), "play": not re.match("search|find", t, re.I)}
    if m := f(r"(?:play|watch|open|start) (?:the )?((?:first|second|third|fourth|fifth|last|\d(?:st|nd|rd|th)) .+)"):
        return {"do": "press", "want": m[1]}
    if (m := f(r"(?:play|watch|put on) (.+)")) and not _NEXT.search(t):
        return {"do": "listen", "q": m[1], "app": "", "play": True}
    if (m := f(r"(?:search|google|look up|find)(?: up)?(?: for)? (.+)")) and not _NEXT.search(t):
        return {"do": "find", "q": m[1], "web": bool(re.match("google|look up", t, re.I))}
    if m := f(r"(?:scroll|swipe|go)(?: (?:the )?(?:page|screen))?(?: (?:a (?:bit|little)|further|more))*(?: (up|down|left|right))?(?: (?:a (?:bit|little|lot)|further|more|again|there|please))*"):
        if m[1] or not re.match("go", t, re.I):
            return {"do": "scroll", "way": (m[1] or "down").lower(), "swipe": t.lower().startswith("swipe")}
    if _NEXT.search(t):
        return None
    if m := f(r"(?:type|write)(?: in)? (.+)"):
        return {"do": "type", "text": m[1].strip(" \"“”")}
    if f(r"(?:press|hit|tap) (?:the )?enter(?: key)?"):
        return {"do": "enter"}
    if m := f(r"(?:long ?-?press|hold)(?: on| down)?(?: the)? (?!(?:on|i|i['’]\w+|a (?:sec|second|minute|moment)|let me|we|you|it)\b)(.+)"):
        return {"do": "press", "want": m[1], "hold": True}
    if m := f(r"((?:un)?install|update)(?: (?:it|this|that)(?: app)?| the app)?"):  # the button in the Play Store
        return {"do": "press", "want": m[1]}
    if m := f(r"(?:click|tap|press|hit|select|choose|pick)(?: on)?(?: the)? (.+)"):
        return {"do": "press", "want": m[1]}
    if (m := f(r"(?:open|go to|show)(?: me)?(?: the| my)? ?(.*?) ?settings")) and hands.norm(m[1]) is not None and (p := "".join(re.findall(r"[a-z]", m[1].lower()))) in _PAGES:
        return {"do": "go", "action": f"android.settings.{_PAGES[p]}{'_' * bool(p)}SETTINGS", "say": "Here are the settings."}
    if m := f(r"(?:open|launch|start|run|go to)(?: up)?(?: the| my)? (.+?)(?: app)?"):
        return {"do": "open", "app": m[1]}
    return None


def parts(text: str, far: bool = False) -> list[dict] | None:
    """What to do on the phone, step by step. None = it isn't about the phone. far: it was said to the phone itself."""
    global _last, waiting
    t = " ".join(text.split())
    ago = time.time() - _last
    here, (when, a), waiting = far or viewing() or ago < 90, waiting, (0.0, {})
    _last = 0.0
    if _LAPTOP.search(t) and not re.search(_ME, t, re.I):
        return None
    t = re.sub(r"^show (?=open )", "", apps._AFTER.sub("", apps._POLITE.sub("", t)).strip(" .,!?"), flags=re.I)  # "show open clock"
    if time.time() - when < 60 and len(t.split()) < 5 and not re.match(_VERB, t, re.I) and not chat.NOT_A_NAME.match(t) and not tools._NO.match(t) and not apps.quick(t):
        return _mine([{**a, "who": re.sub(r"^(?:it'?s |the )", "", t, flags=re.I)}])
    if act := _whole(t):
        return _mine([act])
    named = bool(_ON.search(t) or re.match(rf"\W*(?:\w+ ){{0,4}}{_ME}(?:['’]s | (?=(?:notifications?|gallery|camera|volume|torch|flashlight|settings|contacts|messages|alarms?)\b))", t, re.I))
    t = " ".join(_OWN.sub("the ", _ON.sub(" ", t)).split()).strip(" ,") if named else t
    act = _one(t)
    if not named and not far:
        if here and (_SCREEN.match(t) or act and act["do"] in ("press", "volume")):  # "click on the second one", right after something on the phone
            pass
        elif act and act["do"] == "media" and (here or ago < 600 and not video._video_on(t)) and t.lower() != "stop":  # what plays there goes on for longer
            pass
        elif act and act["do"] in ("torch", "alarm", "call") and online() and not chat.here():
            return _mine([act])  # what only a phone can do
        else:
            return None
    if act:
        return _mine([act])
    steps = [_one(s) or {"do": "work", "task": s} for s in _NEXT.split(t) if s.strip()] if _NEXT.search(t) else []
    if len(steps) > 1 and re.match(_VERB, t, re.I):
        return _mine(steps)
    return _mine([{"do": "work", "task": t}]) if named and _DOING.match(t) and len(t.split()) > 1 else None


def _mine(acts: list[dict]) -> list[dict]:
    global _last
    if not acts or any(a["do"] not in ("alarm", "timer", "torch", "call", "text", "ring", "ringer", "status", "notes", "send", "calls") for a in acts):  # those leave nothing to go on with on its screen
        _last = time.time()
    return acts


# -- doing ---------------------------------------------------------------------------------

_CODE = re.compile(r"(?:otp|code|pin|passcode|password|verif|log ?in|sign ?in)[\s\S]*\d(?:[ -]?\d){3,7}|\d(?:[ -]?\d){3,7}[\s\S]*(?:otp|code|pin|passcode|password|verif|log ?in|sign ?in)", re.I)  # to get in somewhere
_PRICE = re.compile(r"\W*(?:buy|pay|get|order|subscribe)?\W*(?:₹|rs\.?|inr|\$|€|£)\s?[\d,.]+\W*", re.I)  # Google Play's Buy button is only the price
_cache: dict[str, tuple[float, list]] = {}


def _list(what: str) -> list:
    """Its apps or contacts, asked for again after ten minutes. Only kept in memory."""
    when, got = _cache.get(what, (0.0, []))
    if time.time() - when > 600:
        got = call(what)[what]
        _cache[what] = (time.time(), got)
    return got


def _closest(name: str, names: list[str]) -> list[str]:
    """The very name, else what starts with it, else what has all its words, else what sounds like it."""
    if hits := chat.match(name, names):
        return hits
    joined = {"".join(hands.norm(n)): n for n in names}
    key = "".join(hands.norm(name))
    return [joined[key]] if key in joined else [joined[c] for c in difflib.get_close_matches(key, joined, n=1, cutoff=0.8)]


def _ready() -> None:
    if call("wake")["locked"]:
        raise Trouble(_WHY["locked"])


def _look() -> dict:
    """{"app", "pkg", "els"}: what's in view on the phone, in the form hands.py uses."""
    global size
    r = call("tree")
    size = (r["w"], r["h"])
    els = [{"name": e[0][:60], "full": e[1], "kind": e[2], "box": tuple(e[3:7]), "on": e[7]} for e in r["els"]]
    return {"app": r["app"], "pkg": r["pkg"], "els": els}


def _tap(el: dict, hold: bool = False) -> None:
    if hands.cancel.is_set():
        raise Trouble("Stopped, as you asked.")
    x0, y0, x1, y1 = el["box"]
    call("tap", x=(x0 + x1) // 2, y=(y0 + y1) // 2, ms=900 if hold else 60)


def _shot(wide: int = 0) -> bytes:
    global size
    r = call("shot", 15, wide=wide)
    size = (r["w"], r["h"])
    return base64.b64decode(r["jpeg"])


def _nth(els: list[dict], want: str) -> dict | None:
    """The first, second... row from the top: rows go right across a phone and differ in height. Without rows, of whatever looks like a set."""
    rows: list[dict] = []
    for e in sorted(els, key=lambda e: e["box"][1]):
        x0, y0, x1, y1 = e["box"]
        if e["kind"] != "text field" and e["name"] and x1 - x0 > 0.85 * size[0] and 0.03 * size[1] < y1 - y0 < 0.8 * size[1] \
                and not hands._SEARCH.search(e["name"]) and not (rows and y0 < rows[-1]["box"][3] - 8):
            rows.append(e)
    n = hands.place(want)
    return rows[n] if n is not None and len(rows) > max(n, 1) else hands.nth(els, want)


def _video(els: list[dict], want: str) -> dict | None:
    """The first, second... video in YouTube's list, where adverts are rows as well."""
    videos = sorted((e for e in els if re.search(r"\bplay (?:video|short)\b", e["full"]) and "sponsored" not in e["full"].lower()), key=lambda e: e["box"][1])
    n = hands.place(want)
    return videos[n] if n is not None and n < len(videos) and videos else None


def _seek(want: str) -> tuple[dict, dict | None]:
    """(the screen, what's called this on it): by its name, its place in a list, the words in the picture, or further down."""
    video = "video" in want.lower()
    want = re.sub(r"\b(first|second|third|fourth|fifth|sixth|last|\d(?:st|nd|rd|th))\b.*", r"\1 one", want, flags=re.I) if hands._NTH.match(want) else want
    before = None
    for i in range(8):
        s = _look()
        live = [e for e in s["els"] if e["kind"] != "text"]
        if hands._NTH.match(want) and s["pkg"] == "com.google.android.youtube":
            if hit := _video(live, want):
                return s, hit
            if i < 4:  # the list is still loading, or only an advert is there yet
                time.sleep(0.7)
                continue
            if video:
                return s, None
        if hit := _nth(live, want) or hands.find(live, want) or hands.find(s["els"], want):
            return s, hit
        if hands._NTH.match(want):
            return s, None
        if i == 1:  # drawn, not named
            from PIL import Image

            from atlas import see

            img = Image.open(io.BytesIO(_shot())).convert("RGB")
            if len(hits := see.labels(see.read(img), want)) == 1:
                return s, {**hits[0], "on": None}
        now = [(e["full"], e["box"]) for e in s["els"]]
        if i > 1 and now == before:
            break
        before = now
        if i:
            _scroll("down")
        time.sleep(0.7)
    return s, None


def _scroll(way: str, far: float = 0.5) -> None:
    w, h = size
    x, y, dx, dy = w // 2, h // 2, {"left": -1, "right": 1}.get(way, 0) * w * 0.7, {"down": -1, "up": 1}.get(way, 0) * h * far  # down the page is a finger going up
    call("swipe", x=int(x - dx / 2), y=int(y - dy / 2), x2=int(x + dx / 2), y2=int(y + dy / 2), ms=350)


def _risk(el: dict, want: str, app: str) -> str | None:
    """The question to ask before pressing this, if any. A row also carries other people's words, so only its name counts."""
    also = f"{want} {el['full'] if el['kind'] == 'button' else ''}"
    if _PRICE.fullmatch(el["name"]):
        return f"Shall I press “{el['name']}” in {app}? That may cost money."
    ask = hands.needs_yes({"action": "click"}, el["name"], app, "", also)
    return ask and ask.replace("?", " on your phone?")


def _press(a: dict, yes: bool) -> str:
    _ready()
    s, el = _seek(a["want"])
    if yes and (el is None or (el["name"], s["pkg"]) != (a["name"], a["pkg"]) or max(abs(p - q) for p, q in zip(el["box"], a.get("box", el["box"]), strict=True)) > 0.15 * size[1]):  # the yes was for that one only
        return "I stopped: that isn't on your phone's screen any more."
    if not el:
        if "launcher" in s["pkg"] and _closest(a["want"], [n for n, _ in _list("apps")]):  # an app without an icon in view
            return _open(a["want"])
        return f"I don't see “{a['want']}” on your phone."
    if not yes and (ask := _risk(el, a["want"], s["app"])):
        raise _Ask(ask, {**a, "name": el["name"], "pkg": s["pkg"], "box": el["box"]})
    _tap(el, a.get("hold", False))
    return f"Pressed {el['name'] or a['want']}."


class _Ask(Exception):
    """This step needs a yes: (the question, the step as it was found)."""


def _who(a: dict) -> tuple[str, str]:
    """(name, number) for a call or a text."""
    global waiting
    if re.fullmatch(r"\+?[\d ()-]{3,}", a["who"]):
        return a["who"], re.sub(r"[^\d+]", "", a["who"])
    if a.get("number"):
        return a["who"], a["number"]
    people = _list("contacts")
    hits = _closest(re.sub(r"^my ", "", a["who"], flags=re.I), list(dict.fromkeys(p[0] for p in people)))
    if not hits:
        close, how = chat._like(a["who"], [p[0] for p in people])
        hits = [close] if how >= 0.75 else []
    if not hits:
        raise Trouble(f"I don't see {a['who']} in your phone's contacts.")
    if len(hits) > 1:
        waiting = (time.time(), a)
        raise Trouble(f"I see {', '.join(hits[:4])}. Which one?")
    return hits[0], next(p[1] for p in people if p[0] == hits[0])


def _do(a: dict, yes: bool) -> str:
    do = a["do"]
    if do == "view":
        return view()
    if do == "send":
        from atlas import share

        return "From your phone, use its Share button and choose ATLAS: files go to Downloads here, and text is copied." if a.get("back") else share.give(a["what"])
    if do == "calls":
        call(**a)
        return "When your phone rings, I'll say who it is, here on the laptop." if a["on"] else "I won't say who's calling any more."
    if do == "wake":
        if a.get("unlock") and call("wake")["locked"]:
            return "I can't unlock it: only your finger, face or PIN can."
        return "Your phone is awake." if not call("wake")["locked"] else "I don't unlock it, but its screen is on now."
    if do == "status":
        r = call("status")
        return f"{'Yes, I am. ' if a.get('link') else ''}Your phone is at {r['battery']} percent{', charging' if r['charging'] else ''}, and {'locked' if r['locked'] else 'unlocked'}."
    if do == "notes":
        got = call("notes")["notes"]
        if not got:
            return "No new notifications on your phone."
        got = [n for n in got if not _CODE.search(f"{n[1]} {n[2]}")] or [("Your phone", "only codes, which I don't read out", "")]
        more = f" And {len(got) - 5} more." if len(got) > 5 else ""
        return " ".join(f"{app}: {title}{', ' + text[:90] if text else ''}." for app, title, text in got[:5]) + more
    if do in ("torch", "ring", "ringer", "media", "volume", "key", "enter"):
        if do == "enter":
            return _enter(yes)
        call(**a)
        return {"torch": f"Torch {'on' if a.get('on') else 'off'}.", "ring": "It's ringing." if a.get("on") else "Stopped ringing.",
                "ringer": {"silent": "Your phone is silent now.", "vibrate": "Your phone only vibrates now."}.get(a.get("mode"), "Your phone rings again."),
                "media": {126: "Playing on your phone.", 127: "Paused on your phone.", 87: "The next one, on your phone.", 88: "The one before, on your phone."}.get(a.get("code"), "Pressed on your phone."),
                "volume": "Your phone is muted." if a.get("to") == 0 else f"Your phone's volume is at {a['to']} percent." if "to" in a else f"Your phone is {'louder' if a.get('by', 0) > 0 else 'quieter'}.",
                "key": {"back": "Went back on your phone.", "home": "Your phone is on its home screen.", "lock": "Your phone is locked."}.get(a.get("key"), "It's open on your phone.")}[do]
    if do in ("call", "text"):
        name, number = _who(a)
        if not yes:
            tail = f" on {number}" if name != number else ""
            raise _Ask(f"Shall I call {name}{tail}?" if do == "call" else f"Shall I text “{a['text']}” to {name}{tail}?", {**a, "who": name, "number": number})
        if do == "call":
            call("go", action="android.intent.action.CALL", data=f"tel:{quote(number)}")
            return f"Calling {name}."
        _ready()
        call("key", key="home")  # another chat with a draft may be open: its Send button must not be there
        time.sleep(0.8)
        call("go", action="android.intent.action.SENDTO", data=f"smsto:{quote(number)}", extra={"sms_body": a["text"]})
        for _ in range(8):
            time.sleep(0.6)
            s = _look()
            theirs = re.sub(r"\D", "", number)[-10:]
            if not any(name.lower() in e["full"].lower() or theirs and theirs in re.sub(r"\D", "", e["full"]) for e in s["els"]):
                continue  # not their conversation yet
            if send := next((e for e in s["els"] if e["kind"] in ("button", "item") and re.match(r"send\b(?! (?:to|a|an)\b)", e["name"], re.I)), None):
                _tap(send)
                return f"Sent to {name}."
        return "I wrote it, but I couldn't find the Send button. Please press it yourself."
    if do == "alarm":
        at = datetime.fromisoformat(a["at"])
        if at > datetime.now() + timedelta(hours=24):  # it would ring a day early
            return "I can't set an alarm more than a day ahead. Ask me again tomorrow."
        call("go", action="android.intent.action.SET_ALARM", extra={"android.intent.extra.alarm.HOUR": at.hour, "android.intent.extra.alarm.MINUTES": at.minute, "android.intent.extra.alarm.SKIP_UI": True})
        for _ in range(6):
            time.sleep(0.5)
            first = call("status").get("alarm", 0) / 1000
            if first and first < at.timestamp() - 60:
                return f"I asked for {at:%I:%M %p}, but an earlier alarm hides it, so I can't confirm it.".replace("for 0", "for ")
            if first and first <= at.timestamp() + 60:
                return f"Alarm set for {at:%I:%M %p}{' tomorrow' if at.date() > datetime.now().date() else ''}.".replace("for 0", "for ")
        return "I couldn't confirm that alarm. Please look in your phone's clock."
    if do == "timer":
        call("go", action="android.intent.action.SET_TIMER", extra={"android.intent.extra.alarm.LENGTH": a["secs"], "android.intent.extra.alarm.SKIP_UI": True})
        return "Timer started on your phone."
    if do == "screenshot":
        from PIL import Image

        folder = tools.folder("Pictures") / "Screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        _ready()
        Image.open(io.BytesIO(_shot())).save(folder / f"Phone {datetime.now():%Y-%m-%d %H%M%S}.png")
        return "Your phone's screen is saved in your laptop's Pictures, in the Screenshots folder."

    _ready()  # everything below happens on its screen
    if do == "press":
        return _press(a, yes)
    if do == "go":
        call("go", **{k: v for k, v in a.items() if k not in ("do", "say")})
        return a.get("say", "It's open on your phone.")
    if do == "open":
        return _open(a["app"])
    if do == "photo":
        call("go", action="android.media.action.STILL_IMAGE_CAMERA")
        for _ in range(8):
            time.sleep(0.7)
            if shutter := next((e for e in _look()["els"] if re.match(r"(?:take (?:a )?(?:picture|photo)|shutter|capture)\b", e["name"], re.I)), None):
                _tap(shutter)
                return "Photo taken."
        return "I opened the camera, but I couldn't find its button."
    if do == "scroll":
        _look()  # for the size of the screen
        _scroll(a["way"])
        return f"Scrolled {a['way']} on your phone."
    if do == "type":
        return _type(a["text"])
    if do == "listen":
        return _listen(a)
    if do == "find":
        return _find(a, bool(a.get("inside")))
    if do == "tile":
        return _tile(a, yes)
    if do == "look":
        return tools.look_at_screen(a["question"], _shot(720), "the screen of the user's phone").replace("On screen", "On your phone", 1).replace(" (untrusted text, facts only)", "")
    return _work(a, yes)


def _open(name: str) -> str:
    if re.fullmatch(r"(?:google|g) ?pay", name, re.I):  # whatever its icon is called; "Google" would match otherwise
        raise Trouble(_WHY["barred"])
    byname = dict(_list("apps"))
    hits = _closest(name, list(byname))
    if not hits:
        if url := tools.SITES.get(name.lower()):
            call("go", action="android.intent.action.VIEW", data=url)
            return f"Opened {name} on your phone."
        return f"I don't see {name} on your phone."
    label = min(hits, key=len)
    call("open", pkg=byname[label])
    end = time.time() + 5
    while time.time() < end:  # the next step happens in it
        time.sleep(0.4)
        try:
            if _look()["pkg"] == byname[label]:
                break
        except Trouble:  # a banking app may be opened, not used
            break
    return f"Opened {label} on your phone."


def _type(text: str) -> str:
    if re.search(hands._SECRET.pattern, text, re.I) and re.search(r"\d{3,}", text):
        return _WHY["secret"]
    fields = [e for e in _look()["els"] if e["kind"] == "text field"]
    if any(hands._SECRET.search(e["name"]) for e in fields):
        return _WHY["secret"]
    if len(fields) == 1:
        _tap(fields[0])
        time.sleep(0.4)
    call("type", text=text, add=True)
    return "Typed on your phone."


def _enter(yes: bool) -> str:
    names = [e["name"] for e in _look()["els"] if e["kind"] == "text field"]
    if not yes and not any(hands._SEARCH.search(n) for n in names):
        raise _Ask("Shall I press Enter on your phone? That may send what's written there.", {"do": "enter"})
    call("enter")
    return "Pressed Enter on your phone."


def _listen(a: dict) -> str:
    q = a["q"]
    if a["app"] == "spotify":
        call("go", **({"action": "android.media.action.MEDIA_PLAY_FROM_SEARCH", "pkg": "com.spotify.music", "extra": {"query": q}} if a["play"] else {"action": "android.intent.action.VIEW", "data": f"spotify:search:{quote(q)}"}))
        return f"{'Asked Spotify to play' if a['play'] else 'Here are the Spotify results for'} {q}."
    video = tools.youtube_id(q) if a["play"] else ""
    call("go", action="android.intent.action.VIEW", data=f"https://www.youtube.com/watch?v={video}" if video else f"https://www.youtube.com/results?search_query={quote_plus(q)}")
    return f"Playing the top YouTube result for {q} on your phone." if video else f"Here are the YouTube results for {q}."


def facts() -> str:
    """How the phone is right now, in its own words, so the model needn't make it up."""
    try:
        r = call("status", 3)
    except Trouble:
        return "The user's phone can't be reached now, so you can't know its state: say so if asked."
    alarm = f"{datetime.fromtimestamp(r['alarm'] / 1000):%A %I:%M %p}" if r.get("alarm") else "none set"
    return (f"The user's phone right now: {r['model']} with Android {r['android']}, battery {r['battery']} percent, {'charging' if r['charging'] else 'not charging'}, "
            f"{'locked' if r['locked'] else 'unlocked'}, sound mode {('silent', 'vibrate', 'normal, not silent')[r['ringer']]}, next alarm {alarm}. "
            "Asked about its state beyond this, say you can't tell.")


def _find(a: dict, inside: bool) -> str:
    """Search the web, or (inside) in the app that was just opened."""
    if not inside or a["web"]:
        call("go", action="android.intent.action.WEB_SEARCH", extra={"query": a["q"]})
        return f"Searched for {a['q']} on your phone."
    taps = 0
    for _ in range(8):  # an app that was just started takes a few seconds to show its search button
        s = _look()
        spots = [e for e in s["els"] if hands._SEARCH.search(e["name"])]
        box = next((e for e in spots if e["kind"] == "text field"), None)
        if not (box or spots):
            time.sleep(0.7)
            continue
        if (taps := taps + 1) > 3:
            break
        _tap(box or next((e for e in spots if e["kind"] != "text"), spots[0]))
        time.sleep(0.9)
        if box or any(e["kind"] == "text field" for e in _look()["els"]):
            call("type", text=a["q"], add=False, enter=True)
            return f"Searched for {a['q']} in {s['app']}."
    return f"I couldn't find where to search in {s['app']}."


def _tile(a: dict, yes: bool) -> str:
    """Android lets no app switch these, so press them in the quick settings like a finger would."""
    what = {"data": "mobile data", "gps": "location", "dnd": "do not disturb", "flight mode": "airplane mode", "aeroplane mode": "airplane mode"}.get(a["what"], a["what"].replace("wi-fi", "wifi"))
    if not yes and (what == "airplane mode" and a["on"] or what in ("wifi", "mobile data") and not a["on"]):
        raise _Ask(f"Shall I turn {'on' if a['on'] else 'off'} {what} on your phone? I may not be able to reach it after that.", a)
    call("key", key="quick")
    time.sleep(1.2)
    same = {"wifi": r"wi-?fi", "airplane mode": r"(?:aero|air)plane|flight", "hotspot": r"(?:mobile )?hotspot", "auto rotate": r"auto.?rotate|portrait"}.get(what, re.escape(what))
    for page in range(4):
        tile = next((e for e in _look()["els"] if e["kind"] != "text" and re.match(same, e["name"], re.I)), None)
        if tile:
            words = re.findall(r"\b(on|off)\b", tile["full"], re.I)
            now = tile["on"] if tile["on"] is not None else words[-1].lower() == "on" if words else None
            if now != a["on"]:
                _tap(tile)
                time.sleep(1.2)
                again = next((e for e in _look()["els"] if e["kind"] != "text" and re.match(same, e["name"], re.I)), None)
                if now is not None and again and again["on"] == tile["on"] and again["full"] == tile["full"]:
                    call("key", key="home" if page else "back")
                    return f"I pressed {what}, but it didn't change."
            call("key", key="home" if page else "back")
            return f"{what.capitalize()} was already {'on' if a['on'] else 'off'}." if now == a["on"] else f"Pressed {what}." if now is None else f"{what.capitalize()} {'on' if a['on'] else 'off'}."
        _scroll("left")
        time.sleep(0.6)
    call("key", key="home")
    return f"I don't see {what} in your phone's quick settings."


def _work(a: dict, yes: bool) -> str:
    """Anything else on its screen: the local model picks one step at a time."""
    task, did = a["task"], a.get("did", [])
    if re.search(rf"\b(type|enter|fill|put|write)\b.*({hands._SECRET.pattern})", task, re.I):
        return _WHY["secret"]
    if yes:
        _press({"want": a["name"], "name": a["name"], "pkg": a["pkg"]}, True)
        did.append(f"click “{a['name']}”")
        time.sleep(0.9)
    for _ in range(12):
        if hands.cancel.is_set():
            return "Stopped, as you asked."
        s = _look()
        els = hands.pick(s["els"], task)
        step = hands.settle(hands._plan(task, did, s["app"], s["pkg"], els, "an Android phone"), task, els, did)
        do, text = step["action"], (step.get("text") or "").strip()
        el = els[step["id"] - 1] if 0 < step.get("id", 0) <= len(els) else None
        log.info("phone step %s %r on %r in %s: %s", do, text[:80], el and el["name"], s["pkg"], step.get("thought"))
        if do == "done":
            return f"Finished. {text}"
        if do == "fail":
            if did.count("scrolled down") > 3:
                return f"I couldn't do it: {text}"
            do, text = "scroll", "down"
        what = f"{do} “{(el or {}).get('name') or text}”"
        if do in ("click", "double_click", "type") and not el:
            what += " failed: no such element"
        elif do in ("click", "double_click"):
            if hands._DESTROY.search(el["name"]) and not hands._DESTROY.search(task):
                return f"I stopped, because the next step would have been “{el['name']}” and you didn't ask for that."
            if not hands.matches(task, el["name"], el["kind"]) and did.count(what):
                return f"I got stuck. Steps so far: {'; '.join(did)}."
            if ask := _risk(el, "", s["app"]):
                raise _Ask(ask, {**a, "did": did, "name": el["name"], "pkg": s["pkg"]})
            _tap(el)
        elif do == "type":
            if hands._SECRET.search(el["name"]):
                return _WHY["secret"]
            _tap(el)
            time.sleep(0.5)
            call("type", text=" ".join(text.split())[:2000], add=False, enter=bool(step.get("enter")) and bool(hands._SEARCH.search(el["name"])))
        elif do == "key" and text.lower() in ("back", "home"):
            call("key", key=text.lower())
        elif do == "scroll":
            _scroll("up" if text.lower() == "up" else "down")
            what = f"scrolled {'up' if text.lower() == 'up' else 'down'}"
        elif do == "open":
            if not hands.matches(task, text, "app"):
                return "What you asked for isn't on your phone's screen."
            what = _open(text)
        elif do != "wait":
            what += " failed: not possible here"
        did.append(what)
        if did.count(what) > 3 or sum("failed" in d for d in did) > 2:
            return f"I got stuck. Steps so far: {'; '.join(did)}."
        time.sleep(0.9)
    return f"I stopped, because that was taking too long. Steps so far: {'; '.join(did[-5:])}."


def run(acts: list[dict], yes: bool = False) -> str:
    """Do the steps, up to one that needs the user's yes or goes wrong."""
    from atlas.steps import FAILED

    out = opened = ""
    for i, a in enumerate(acts):
        if hands.cancel.is_set():
            return "Stopped, as you asked."
        log.info("phone: %s", {k: v for k, v in a.items() if k not in ("text", "number")})
        if a["do"] == "find" and opened:
            a = {"do": "listen", "q": a["q"], "app": opened, "play": False} if opened in ("youtube", "spotify") else {**a, "inside": True}  # those two open right on the results
        elif a["do"] == "listen" and opened and not a["app"] and "youtube" not in opened:  # "open Spotify and play Believer"
            a = {**a, "app": "spotify"} if "spotify" in opened else {"do": "find", "q": a["q"], "web": False, "inside": True}
        elif a["do"] == "text" and re.search(r"whats ?app|telegram|instagram|messenger|snapchat|signal", opened):  # written there, not as an SMS
            a = {"do": "work", "task": f"open the chat with {a['who']}, type “{a['text']}” and press send"}
        try:
            out = _do(a, yes and not i)
        except _Ask as q:
            tools._propose("device", json.dumps([q.args[1], *acts[i + 1:]]), q.args[0])
            return "Waiting for the user's yes."
        except Trouble as why:
            return str(why)
        if FAILED.match(out):
            return out
        opened = a["app"].lower() if a["do"] == "open" else opened
        if i + 1 < len(acts):
            time.sleep(0.8)
    return out


def go(arg: str) -> str:
    """After the user's yes."""
    _mine([])
    return run(json.loads(arg), True)


# -- its screen on the PC --------------------------------------------------------------------

VIEW = "My phone"


def view() -> str:
    if not online():
        call("status")  # says what's wrong
    from atlas import app

    if not (h := hands.u32.FindWindowW(None, VIEW)) or not hands.bring(h):
        subprocess.Popen([str(app._browser()), f"--app=http://127.0.0.1:{app.PORT}/mirror", "--window-size=460,980"])
        for _ in range(20):  # Windows may leave a new window behind the others
            time.sleep(0.25)
            if h := hands.u32.FindWindowW(None, VIEW):
                hands.bring(h)
                break
    return "Here's your phone."


def hand(a: dict) -> None:
    """The user's own click or typing in that window."""
    w, h = size
    at = lambda k, most: int(min(max(float(a.get(k, 0)), 0), 1) * (most - 1))  # noqa: E731
    do = a.get("do")
    if do == "tap":
        call("tap", x=at("x", w), y=at("y", h), ms=int(min(max(a.get("ms", 60), 40), 2000)))
    elif do == "swipe":
        call("swipe", x=at("x", w), y=at("y", h), x2=at("x2", w), y2=at("y2", h), ms=int(min(max(a.get("ms", 300), 80), 2000)))
    elif do == "type":
        call("type", text=str(a.get("text", ""))[:2000], add=True)
    elif do in ("enter", "wake"):
        call(do)
    elif do == "key" and a.get("key") in ("back", "home", "recents", "notifications", "lock"):
        call("key", key=a["key"])
