"""Things he does by himself: routines ("when I plug in my headphones, open Spotify"), warnings about the battery and rain, and the hours
in which he keeps quiet."""

from __future__ import annotations

import logging
import re
import time
import winreg
from datetime import datetime

import psutil

from atlas import agenda, clock, sums, tools, web

log = logging.getLogger("atlas")
_FILE = "routines.json"
_queue: list[tuple[float, str, str]] = []  # what's due: since when, why, and what to do
_warned: dict[str, object] = {}  # the battery and rain warnings that were given already

_EAR = r"(?:headphones?|earphones?|headset|ear ?buds|air ?pods|ear ?pods)"
_POWER = r"(?:charger|laptop|power(?: cable| cord)?|pc)"
_IN, _OUT = r"(?:plug(?:ged)? in|connect(?:ed)?|put(?: on| in)?|attach|wear)", r"(?:unplug(?:ged)?|disconnect(?:ed)?|take (?:off|out)|remove|detach|pull out)"
_ON = [(re.compile(p, re.I), what, on) for p, what, on in (
    (rf"i {_IN}(?: (?:my|the|in))* {_EAR}(?: in| on)?|i plug(?: (?:my|the))* {_EAR} in|(?:my |the )?{_EAR} (?:are|is|get|gets) (?:plugged in|connected)", "headphones", True),
    (rf"i {_OUT}(?: (?:my|the))* {_EAR}|(?:my |the )?{_EAR} (?:are|is|get|gets) (?:unplugged|disconnected)", "headphones", False),
    (rf"i {_IN}(?: (?:my|the|in))* {_POWER}|i plug(?: (?:my|the))* {_POWER} in|(?:my |the )?{_POWER} (?:is|gets) (?:plugged in|connected|charging)|(?:my |the )?{_POWER} starts charging", "charger", True),
    (rf"i {_OUT}(?: (?:my|the))* {_POWER}|(?:my |the )?{_POWER} (?:is|gets) (?:unplugged|disconnected)|(?:my |the )?{_POWER} stops charging", "charger", False),
    (r"i (?:open|start|launch)(?: up)? (?:the )?(.+?)(?: app)?", "app", True))]
_WHEN = r"(?:when(?:ever)?|every ?time|each time|as soon as|once|if)"
_DO = (r"(?:open|play|start|launch|close|quit|turn|set|switch|mute|unmute|pause|stop|lock|tell|read|show|give|search|go|quiz|check|put|run|take|resume|minimi[sz]e|maximi[sz]e|hide|increase|decrease|"
       r"raise|lower|brief|say|send|message|call|make|dim|enable|disable|delete|remove|empty|move|type|write|find|look|press|click|scroll|save|download|shut|restart|sleep)\b.+|(?:mute|unmute|pause|brief me)")
_FIRST, _LAST = re.compile(rf"(?:from now on,? )?{_WHEN} (\S+ .+?),? (?:then |please |you should |you |just |always )*({_DO})", re.I), re.compile(rf"({_DO}) {_WHEN} (i .+|(?:my |the )?(?:{_EAR}|{_POWER}) .+)", re.I)
_LIST = re.compile(r"(?:what(?:'s| are| is)|show|list|read|tell me|do i have)(?: me)?(?: (?:all|my|the|any|your|of))* routines?(?: (?:do i have|have i set|are there|set))?|(?:what|which) routines (?:do i have|have i set|are (?:there|set))", re.I)
_DROP = re.compile(r"(?:delete|remove|cancel|forget|stop)(?: (?:the|my|that))? (?:(.+?) )?routines?(?: (?:about|for|with|of|called|that opens?|to) (.+))?", re.I)
_HUSH = re.compile(r"(?:set|make|change|put|keep)?(?: (?:my|the))? ?quiet hours?(?: (?:to|from|are|is|between|for))* (.+?) (?:to|till|until|and|-) (.+)|(?:don'?t|do not) (?:disturb|warn|bother) me (?:from|between) (.+?) (?:to|till|until|and) (.+)", re.I)
_HUSHED = re.compile(r"(?:what|when)(?:'s| are| is)(?: (?:my|the|your))? quiet hours?(?: (?:set to|now))*|show(?: me)?(?: my)? quiet hours", re.I)
_HUSH_OFF = re.compile(r"(?:turn|switch) off(?: (?:my|the))? quiet hours?|(?:no|cancel|delete|remove|disable)(?: (?:my|the))? quiet hours?", re.I)
_WARN = re.compile(r"(?:(turn on|switch on|enable|start)|turn off|switch off|disable|stop|no more)(?: (?:the|my|giving me|giving))* (?:low )?(battery|rain|weather) (?:warnings?|alerts?)|(?:don'?t|stop) (?:warn|warning|tell|telling) me (?:about|of) (?:the )?(?:low )?(battery|rain)()", re.I)


def _all() -> dict:
    return {"routines": [], "quiet": [[23, 0], [7, 0]], "off": [], **agenda.load(_FILE, {})}


def quiet_now(now: datetime | None = None) -> bool:
    """Inside the quiet hours: what he'd say by himself is only written then."""
    if not (hours := _all()["quiet"]):
        return False
    at, (start, end) = [(now or datetime.now()).hour, (now or datetime.now()).minute], hours
    return start <= at < end if start < end else at >= start or at < end


# -- what goes on --------------------------------------------------------------------------


def headphones() -> bool:
    """Headphones or a headset are plugged in or connected. Windows keeps that in the registry, so nothing has to be asked of the sound system."""
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as all_:
        for i in range(winreg.QueryInfoKey(all_)[0]):
            try:
                with winreg.OpenKey(all_, winreg.EnumKey(all_, i)) as one, winreg.OpenKey(one, "Properties") as props:
                    if winreg.QueryValueEx(one, "DeviceState")[0] == 1 and winreg.QueryValueEx(props, "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},0")[0] in (3, 5):
                        return True
            except OSError:
                continue
    return False


def _look(routines: list[dict]) -> dict[str, bool]:
    """How things are now, and only those that a routine is about."""
    from atlas import apps

    b, now = psutil.sensors_battery(), {}
    for key in {_key(r) for r in routines}:
        now[key] = headphones() if key == "headphones" else bool(b and b.power_plugged) if key == "charger" else bool(apps._windows_of(key.removeprefix("app ")))
    return now


def _key(r: dict) -> str:
    return f"app {r['app']}" if r["on"] == "app" else r["on"]


def changed(before: dict, now: dict, routines: list[dict]) -> list[dict]:
    """The routines whose moment it is."""
    return [r for r in routines if (k := _key(r)) in before and before[k] != now[k] and now[k] == r["in"]]


def due(todo: str, why: str = "") -> None:
    """Do this as soon as he's free. Also called by the clock."""
    _queue.append((time.time(), why, todo))


def battery(percent: float, plugged: bool) -> str:
    """The warning to give now, or "". Once at 20 percent and once at 10, until it's charged."""
    level = 0 if plugged else 2 if percent <= 10 else 1 if percent <= 20 else 0
    last, _warned["battery"] = _warned.get("battery", 0), level if plugged or percent > 25 else max(level, _warned.get("battery", 0))
    return f"The battery is at {percent:.0f} percent. {'It needs the charger now' if level == 2 else 'Best plug in the charger'}." if level > last else ""


def rain() -> str:
    """The warning for today, or "". He needs to know the city for it."""
    from atlas import everyday

    if not (city := everyday.home()) or not (got := web.forecast(city)):
        return ""
    wet = got[2]["precipitation_probability_max"][0] or 0
    return f"Rain is likely in {got[0]['name']} today, {wet:.0f} percent. Take an umbrella." if wet >= 60 else ""


def _tell(bus, text: str) -> None:
    bus.emit(type="info", text="⚠ " + text)
    if tools._mouth and not quiet_now():
        tools._mouth.say(text)


def _start(brain, bus) -> None:
    """The first thing that's due goes in as if he had said it: paying, sending and deleting still wait for his own yes."""
    while _queue and time.time() - _queue[0][0] > 300:
        _queue.pop(0)
    if _queue and not brain.lock.locked() and not tools.pending and not (tools._mouth and tools._mouth.busy()):
        _, why, todo = _queue.pop(0)
        bus.emit(type="info", text=f"⚙ {why}: {todo}" if why else f"⚙ {todo}")
        brain.ask(todo, quiet=quiet_now())


def run(brain, bus) -> None:
    """Looks every five seconds, for as long as ATLAS runs. A game isn't disturbed: only an empty battery is worth that."""
    from atlas import background

    before: dict[str, bool] = {}
    wet_at = time.time() + 120
    while True:
        time.sleep(5)
        try:
            mine = _all()
            b = psutil.sensors_battery()
            if b and "battery" not in mine["off"] and (text := battery(b.percent, b.power_plugged)):
                _tell(bus, text)
            if background.game() or tools.guest:
                before = {}  # so nothing goes off for what changed meanwhile
                continue
            now = _look(mine["routines"])
            for r in changed(before, now, mine["routines"]):
                due(r["do"], f"When {r['said']}")
            before = now
            _start(brain, bus)
            if time.time() > wet_at and "rain" not in mine["off"] and not quiet_now() and datetime.now().hour < 18 and _warned.get("rain") != datetime.now().date():
                wet_at = time.time() + 3 * 3600
                if text := rain():
                    _warned["rain"] = datetime.now().date()
                    _tell(bus, text)
        except Exception:
            log.exception("routines")
            time.sleep(30)


# -- requests ------------------------------------------------------------------------------


def _trigger(said: str) -> dict | None:
    for rule, what, on in _ON:
        if m := rule.fullmatch(said.strip(" ,")):
            return {"on": what, "in": on, "said": re.sub(r"\bmy\b", "your", re.sub(r"\bi\b", "you", said.strip(" ,"), flags=re.I), flags=re.I), **({"app": m[1]} if what == "app" else {})}
    return None


def parts(t: str) -> tuple | None:
    if _LIST.fullmatch(t):
        return "routine", "list"
    if (m := _DROP.fullmatch(t)) and (m[1] or m[2] or re.search("routines$", t, re.I)):
        return "routine", "drop", re.sub(r"^(?:all|every|of|my|the| )+\b", "", m[1] or m[2] or "", flags=re.I)
    if m := _HUSH.fullmatch(t):
        start, end = m[1] or m[3], m[2] or m[4]
        a, b = clock._hour_in(f"at {start}")[0], clock._hour_in(f"at {end}")[0]
        return ("routine", "quiet", [_clock(a, True), _clock(b, False)]) if a and b else None
    if _HUSHED.fullmatch(t):
        return "routine", "quiet"
    if _HUSH_OFF.fullmatch(t):
        return "routine", "quiet", []
    if m := _WARN.fullmatch(t):
        return "routine", "warn", {"weather": "rain"}.get(w := (m[2] or m[3]).lower(), w), bool(m[1])
    if (m := _FIRST.fullmatch(t)) and (on := _trigger(m[1])):
        return "routine", "add", on, m[2]
    if (m := _LAST.fullmatch(t)) and (on := _trigger(m[2])) and (on["on"] != "app" or _app(on["app"])):
        return "routine", "add", on, m[1]
    if re.search(r"\b(?:every|each) ?(?:day|morning|evening|night|week ?day|working day|\w+day)s?\b|\bdaily\b", t, re.I) and re.search(r"\bat\b|\d", t):
        at, repeat, rest = clock.when(t, datetime.now().replace(hour=0, minute=0))  # "every day at 8" is the morning, also when it's set at noon
        at = at and (at.timestamp() if at > datetime.now() else (clock._next({"at": at.timestamp(), "repeat": repeat}) or {}).get("at"))
        rest = re.sub(r"\b(?:in the (?:morning|evening)|at night)\b", " ", rest, flags=re.I)
        rest = re.sub(r"^(?:at|on|then|please|and|\W)+\b|\W*\b(?:at|on)$", "", rest, flags=re.I).strip(" ,")
        if at and repeat and not repeat.isdigit() and re.fullmatch(_DO, rest, re.I):
            return "routine", "daily", at, repeat, " ".join(rest.split())
    return None


def _you(todo: str) -> str:
    return re.sub(r"\bme\b", "you", clock._mine(todo[:1].lower() + todo[1:]))


def _clock(t: tuple[int, int, str], evening: bool) -> list[int]:
    """Quiet hours start in the evening and end in the morning, unless he says otherwise."""
    h, m, half = t
    half = half or ("p" if evening and 6 <= h < 12 else "a" if h <= 12 else "")
    return [h % 12 + 12 * (half == "p") if half and h <= 12 else h, m]


def _hm(t: list[int]) -> str:
    return clock.hm(datetime(2000, 1, 1, *t))


def _app(name: str) -> bool:
    from atlas import apps

    return bool(apps.exact(name) or apps.partial(name))


def _only_he(todo: str) -> None:
    """Something that goes off by itself has to be in the user's own words: a web page must not be able to set it."""
    if any(w not in sums.digits(tools.said).lower() and w not in tools.said.lower() for w in re.findall(r"\w{3,}", todo.lower())):
        raise PermissionError("only you can set that, in your own words")


def do(what: str, *a) -> str:
    mine = _all()
    if what == "add":
        on, todo = a
        _only_he(todo)
        if on["on"] == "app" and not _app(on["app"]):
            return f"I only notice apps opening, and I know none called {on['app']}."
        old = [r for r in mine["routines"] if (_key(r), r["in"], r["do"].lower()) != (_key(on), on["in"], todo.lower())]
        agenda.save(_FILE, {**mine, "routines": [*old, {**on, "do": todo}]})
        return f"Very good. When {on['said']}, I'll {_you(todo)}."
    if what == "daily":
        at, repeat, todo = a
        _only_he(todo)
        clock.remove(lambda r: r["kind"] == "routine" and r["what"].lower() == todo.lower())
        clock.add("routine", at, todo, repeat)
        return f"Very good. {clock._every(repeat).replace('every', 'Every')} at {clock.hm(datetime.fromtimestamp(at))} I'll {_you(todo)}."
    timed = [r for r in clock.items() if r["kind"] == "routine"]
    if what == "list":
        said = [f"when {r['said']}: {_you(r['do'])}" for r in mine["routines"]] + [f"{clock._every(r['repeat'])} at {clock.hm(datetime.fromtimestamp(r['at']))}: {_you(r['what'])}" for r in timed]
        return f"{'; '.join(said)[:1].upper()}{'; '.join(said)[1:]}." if said else "You have no routines. Say for example: when I plug in my headphones, open Spotify."
    if what == "drop":
        words = agenda._words(a[0])
        keep = [r for r in mine["routines"] if not words <= agenda._words(f"{r['said']} {r['do']}")]
        gone = clock.remove(lambda r: r["kind"] == "routine" and words <= agenda._words(f"{r['what']} {clock._every(r['repeat'])}"))
        n = len(gone) + len(mine["routines"]) - len(keep)
        agenda.save(_FILE, {**mine, "routines": keep})
        return f"{'That routine is' if n == 1 else f'{n} routines are'} gone." if n else "I have no routine like that."
    if what == "warn":
        agenda.save(_FILE, {**mine, "off": [x for x in mine["off"] if x != a[0]] + [a[0]] * (not a[1])})
        return f"I'll warn you about {'rain' if a[0] == 'rain' else 'a low battery'} again." if a[1] else f"No more {a[0]} warnings."
    if a:
        mine["quiet"] = a[0]
        agenda.save(_FILE, mine)
    return f"Quiet hours are from {_hm(mine['quiet'][0])} to {_hm(mine['quiet'][1])}. I only write then, and don't speak up by myself." if mine["quiet"] else "There are no quiet hours."
