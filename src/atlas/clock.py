"""Time: dates, timers, reminders, alarms, a stopwatch and study rounds. They're kept in a file, so they survive a restart."""

from __future__ import annotations

import calendar
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from atlas import sound, sums, tools

log = logging.getLogger("atlas.clock")
FILE = tools.DATA / "reminders.json"
_MONTHS = "january february march april may june july august september october november december".split()
_DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_MONTH = "|".join(f"{m[:3]}(?:{m[3:]})?" if m != "may" else "may" for m in _MONTHS).replace("sep(?:tember)?", "sept?(?:ember)?")
_DAY = "|".join(_DAYS)
_FEASTS = {r"new year(?:'?s)?(?: day| eve)?": (1, 1), r"christmas(?: day)?": (12, 25), r"valentine'?s(?: day)?": (2, 14), r"independence day": (8, 15), r"republic day": (1, 26), r"halloween": (10, 31), r"gandhi jayanti": (10, 2)}
_MOVING = {r"diwali|deepavali": ("2027-10-29", "2028-10-17", "2029-11-05"), r"holi": ("2027-03-22", "2028-03-11", "2029-03-01")}  # shortcut: known until 2029, add years after that
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}

_lock = threading.Condition(tools.files)  # the same lock as for the other files: with two, each could wait for the other
_heard = threading.Event()  # an alarm keeps going until someone says something
_ringing = 0  # how many are
_watch: list[float] = []  # the stopwatch: when it was started, and what it showed when stopped
waiting = ("", 0.0)  # what to remind of, when he asked "when?"


# -- understanding times -------------------------------------------------------------------


def _secs(text: str) -> tuple[float, str]:
    """(1500, what's left of the text) from "25 minutes" or "an hour and a half"."""
    t = re.sub(r"\bhalf an? (hour|minute)\b", r"0.5 \1", sums.digits(text), flags=re.I)
    t = re.sub(r"\b(?:quarter of an|a quarter) hour\b", "15 minutes", t, flags=re.I)
    t = re.sub(r"\ban? (?=(?:second|sec|minute|min|hour|hr|day|week)\b)", "1 ", t, flags=re.I)
    t = re.sub(r"\b(\d+) and a half (second|minute|hour|day|week)", r"\1.5 \2", re.sub(r"\b(\d+) (second|minute|hour|day|week)s? and a half\b", r"\1.5 \2", t, flags=re.I), flags=re.I)
    total = 0.0

    def count(m):
        nonlocal total
        total += float(m[1]) * _UNIT[m[2][0].lower()]
        return " "

    rest = re.sub(r"(?:\band )?\b(\d+(?:\.\d+)?)[ -]?(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b", count, t, flags=re.I)
    return total, " ".join(rest.split())


def day_in(text: str, today: date | None = None) -> tuple[date | None, str]:
    """(the day that's named, the text without it)."""
    now, t = today or date.today(), text
    if m := re.search(r"\b(?:the )?day after tomorrow\b", t, re.I):
        return now + timedelta(days=2), t[:m.start()] + t[m.end():]
    if m := re.search(r"\b(today|tonight|this (?:evening|afternoon|morning)|tomorrow|yesterday)\b", t, re.I):
        w = m[1].lower()
        keep = {"tonight": " at night", "this evening": " in the evening", "this afternoon": " in the afternoon", "this morning": " in the morning"}.get(w, "")
        return now + timedelta(days={"tomorrow": 1, "yesterday": -1}.get(w, 0)), t[:m.start()] + keep + t[m.end():]
    if m := re.search(rf"\b(?:on )?(?:the )?(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({_MONTH})\b(?:,? (\d{{4}}))?|\b(?:on )?({_MONTH}) (?:the )?(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,? (\d{{4}}))?", t, re.I):
        day, month, year = (m[1], m[2], m[3]) if m[1] else (m[5], m[4], m[6])
        month = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(month[:3].lower()))
        try:
            at = date(int(year or now.year), month, int(day))
            return (at if year or at >= now else at.replace(year=at.year + 1)), t[:m.start()] + t[m.end():]
        except ValueError:
            return None, text
    for name, (month, day) in _FEASTS.items():
        if m := re.search(rf"\b(?:on )?{name}\b", t, re.I):
            at = date(now.year, month, day) if "eve" not in m[0].lower().split() else date(now.year, 12, 31)
            return at if at >= now else at.replace(year=now.year + 1), t[:m.start()] + t[m.end():]
    if m := re.search(rf"\b(?:on |this |next |coming )*({_DAY})\b", t, re.I):
        ahead = (_DAYS.index(m[1].lower()) - now.weekday()) % 7 or 7
        return now + timedelta(days=ahead), t[:m.start()] + t[m.end():]
    if m := re.search(r"\bon the (\d{1,2})(?:st|nd|rd|th)\b", t, re.I):
        at = now
        for _ in range(62):
            if at.day == int(m[1]) and at >= now:
                return at, t[:m.start()] + t[m.end():]
            at += timedelta(days=1)
    return None, text


def _named(text: str) -> date | None:
    """Like day_in, and it knows the festivals that move. Only for questions: "buy Diwali lights at 5" isn't about that day."""
    for name, days in _MOVING.items():
        if re.fullmatch(rf"(?:the )?(?:next |coming |this )?(?:{name})(?: festival)?", text.strip(), re.I):
            return next((date.fromisoformat(d) for d in days if d >= date.today().isoformat()), None)
    return day_in(text)[0]


def _hour_in(text: str) -> tuple[tuple[int, int, str] | None, str]:
    """((6, 30, "p"), the rest) from "at half past six in the evening". "" = morning or evening wasn't said."""
    t = sums.digits(text)
    t = re.sub(r"\b(?:half past|half) (\d{1,2})\b", r"\1:30", t, flags=re.I)
    t = re.sub(r"\b(?:a )?quarter past (\d{1,2})\b", r"\1:15", t, flags=re.I)
    t = re.sub(r"\b(?:(?:a )?quarter|(\d{1,2})(?: minutes)?) (to) (\d{1,2})\b(?! (?:people|friends))", lambda m: f"{(int(m[3]) - 2) % 12 + 1}:{60 - int(m[1] or 15):02}", t, flags=re.I) if re.search(r"quarter to|\bat \d+ (?:minutes )?to \d", t, re.I) else t
    if m := re.search(r"\b(?:at )?(noon|midday|midnight)\b", t, re.I):
        return ((0, 0, "a") if m[1].lower() == "midnight" else (12, 0, "p")), t[:m.start()] + t[m.end():]
    part = r"(?:\s*(?:([ap])\.?\s?m\b\.?|(?:in the |at )?(morning|afternoon|evening|night)\b))"
    m = re.search(rf"\b(?:(?:at|by|for|around) )?(\d{{1,2}})(?:[:.](\d\d)| (\d\d))?(?: ?o'?clock)?{part}", t, re.I) or \
        re.search(r"\b(?:at|by|for|around) (\d{1,2})(?:[:.](\d\d)| ([0-5]\d))?(?: ?o'?clock)?\b(?! ?(?:minutes?|hours?|seconds?|people|percent|%))()()", t, re.I) or \
        re.search(r"\b(\d{1,2})[:.](\d\d)\b()()()", t) or re.search(r"\b(\d{1,2})()() ?o'?clock\b()()", t, re.I) or re.fullmatch(r"\W*(\d{1,2})()()()()\W*", t)
    if m and int(m[1]) < 24 and int(m[2] or m[3] or 0) < 60:
        half = (m[4] or "").lower() or {"morning": "a", "afternoon": "p", "evening": "p", "night": "p"}.get((m[5] or "").lower(), "")
        rest = t[:m.start()] + t[m.end():]
        if not half and (w := re.search(r"\b(?:in the |at )?(morning|afternoon|evening|night)\b", rest, re.I)):
            half, rest = "a" if w[1].lower() == "morning" else "p", rest[:w.start()] + rest[w.end():]
        return (int(m[1]), int(m[2] or m[3] or 0), half), rest
    if m := re.search(r"\b(?:in the |at )(morning|afternoon|evening|night)\b", t, re.I):
        return {"morning": (9, 0, "a"), "afternoon": (3, 0, "p"), "evening": (6, 0, "p"), "night": (9, 0, "p")}[m[1].lower()], t[:m.start()] + t[m.end():]
    return None, text


def when(text: str, now: datetime | None = None, alarm: bool = False) -> tuple[datetime | None, str, str]:
    """(the moment, how often it repeats, the text without all that)."""
    now, repeat = now or datetime.now(), ""
    if m := re.search(r"\b(?:every|each) (half(?: an)? hour|(?:\w+ )?(?:minute|hour)s?)\b", text, re.I):
        secs = max(300, int(1800 if m[1].lower().startswith("half") else _secs(m[1] if " " in m[1] else f"1 {m[1]}")[0] or 7200))  # "every other hour"
        return now + timedelta(seconds=secs), str(secs), text[:m.start()] + text[m.end():]
    if m := re.search(rf"\b(?:every ?day|daily|each day|every (weekday|working day|{_DAY}|morning|evening|night))\b", text, re.I):
        w = (m[1] or "day").lower()
        repeat = "weekdays" if w in ("weekday", "working day") else w if w in _DAYS else "day"
        text = text[:m.start()] + (f" in the {w}" if w in ("morning", "evening") else " at night" if w == "night" else f" {w}" if w in _DAYS else "") + text[m.end():]
    text = re.sub(r"\b((?:\w+ ){1,5}?(?:second|minute|hour|day|week)s?) from now\b", r"in \1", text, flags=re.I)
    text = re.sub(r"\b(?:at|for|on|by) in ", "in ", text, flags=re.I)
    if m := re.search(r"\b(?:in|after) (?=(?:(?:\w+ ){1,5})?(?:second|sec|minute|min|hour|hr|day|week)s?\b)", text, re.I):
        secs, rest = _secs(text[m.end():])
        if secs:
            return now + timedelta(seconds=secs), repeat, (text[:m.start()] + rest).strip()
    day, rest = day_in(text, now.date())
    hour_said = re.search(r"\d", rest)
    hour, rest = _hour_in(rest)
    if not day and not hour:
        return None, repeat, text
    h, m_, half = hour or (9, 0, "a")
    if half and h <= 12:
        h = h % 12 + 12 * (half == "p")
    choices = [h] if half or h > 12 or h == 0 else [h % 12, h % 12 + 12]
    if len(choices) == 2 and not alarm:  # "at 5": nobody means five in the night
        choices = [c for c in choices if 7 <= c <= 22] or choices
    elif len(choices) == 2:
        choices = choices[:1] if h >= 4 or h == 12 else choices
    start = day or now.date()
    times = sorted(datetime(start.year, start.month, start.day, c, m_) for c in choices)
    at = next((x for x in times if x > now), None)
    if not at and re.search(r"\btonight\b", text, re.I) and not hour_said:
        at = now + timedelta(minutes=30)
    if not at:
        at = times[0] + timedelta(days=1) if not day or day == now.date() else times[0]
    while repeat == "weekdays" and at.weekday() > 4:
        at += timedelta(days=1)
    return at, repeat, " ".join(rest.split())


def hm(at: datetime) -> str:
    return f"{at.hour % 12 or 12}{f':{at.minute:02}' if at.minute else ''} {'PM' if at.hour > 11 else 'AM'}"


def moment(at: datetime, now: datetime | None = None) -> str:
    """"6 PM", "tomorrow at 9 AM", "Friday at 5 PM"."""
    ahead = (at.date() - (now or datetime.now()).date()).days
    return hm(at) if ahead == 0 else f"{'tomorrow' if ahead == 1 else at.strftime('%A') if 1 < ahead < 7 else f'{at.day} {at:%B}'} at {hm(at)}"


def span(secs: float) -> str:
    secs = int(round(secs))
    parts = [(secs // 3600, "hour"), (secs % 3600 // 60, "minute"), (secs % 60 if secs < 600 else 0, "second")]
    said = [f"{n} {name}{'s' * (n != 1)}" for n, name in parts if n] or ["0 seconds"]
    return " and ".join(said)


# -- what's been set -----------------------------------------------------------------------


def items() -> list[dict]:
    """Everything that's still to ring, soonest first."""
    try:
        return sorted(tools.read_json(FILE, []), key=lambda r: r["at"])
    except (KeyError, TypeError):
        return []


def _keep(all_: list[dict]) -> None:
    tools.write_json(FILE, all_)
    _lock.notify_all()
    if tools._bus:
        tools._bus.emit(type="reminders", items=sorted(all_, key=lambda r: r["at"]))


def add(kind: str, at: float, what: str = "", repeat: str = "", **more) -> dict:
    with _lock:
        all_ = items()
        new = {"id": max((r.get("id", 0) for r in all_), default=0) + 1, "kind": kind, "at": at, "what": what, "repeat": repeat, **more}
        _keep([*all_, new])
    return new


def remove(which) -> list[dict]:
    """Take out what `which` picks; returns those."""
    with _lock:
        all_ = items()
        gone = [r for r in all_ if which(r)]
        if gone:
            _keep([r for r in all_ if r not in gone])
    return gone


def _next(r: dict) -> dict | None:
    """The same one again, for something that repeats."""
    if not r.get("repeat"):
        return None
    at = datetime.fromtimestamp(r["at"])
    if r["repeat"].isdigit():  # "every 2 hours": from now, so a laptop that slept doesn't ring for all it missed
        return {**r, "at": time.time() + int(r["repeat"])}
    while at.timestamp() <= time.time() or r["repeat"] == "weekdays" and at.weekday() > 4:
        at += timedelta(days=7 if r["repeat"] in _DAYS else 1)
    return {**r, "at": at.timestamp()}


def _every(repeat: str) -> str:
    n = int(repeat) if repeat.isdigit() else 0
    return "every weekday" if repeat == "weekdays" else f"every {repeat if repeat == 'day' else repeat.title()}" if not n else \
        f"every {'' if n == 3600 else f'{n // 3600} '}hour{'s' * (n > 3600)}" if n % 3600 == 0 else f"every {n // 60} minutes"


def _words(r: dict) -> str:
    what = r["what"]
    if r["kind"] == "alarm":
        return f"It's {hm(datetime.now())}. {what[:1].upper() + what[1:] or 'Time to get up'}."
    if r["kind"] == "study":
        return what
    return f"Time's up{': ' + what if what else ''}." if r["kind"] == "timer" else f"A reminder: {what or 'you asked me to remind you now'}."


def _ring(r: dict, late: bool) -> None:
    log.info("ringing: a %s", r["kind"])
    if r["kind"] == "routine":
        from atlas import routines

        return None if late else routines.due(r["what"])
    text = _words(r) if not late else f"While I was away, at {moment(datetime.fromtimestamp(r['at']))}, there was {'an' if r['kind'][0] in 'ae' else 'a'} {r['kind']}{': ' + r['what'] if r['what'] else ''}."
    if tools.guest and r["kind"] not in ("timer", "study"):
        text = f"Your {r['kind']} is due."  # what it is, is nobody else's business
    if tools._bus:
        tools._bus.emit(type="info", text="⏰ " + text)
        tools._bus.emit(type="ring", text=text)
    if r["kind"] == "study" and not late and (n := r.get("left", 0)):
        rest = r.get("rest")
        add("study", time.time() + 60 * (25 if rest else 5), "Break is over. Back to work." if not rest else "Well done. Take five minutes off." if n > 1 else "That was the last round. Well done.",
            rest=not rest, left=n - (1 if not rest else 0))
    if not tools._mouth:
        return
    if late or r["kind"] not in ("timer", "alarm"):
        return tools._mouth.say(text)

    def again():
        global _ringing
        _ringing += 1
        try:
            for _ in range(12 if r["kind"] == "alarm" else 3):  # until someone says something
                if r["kind"] == "alarm":
                    sound.pc_sound(True)
                tools._mouth.chime()
                tools._mouth.say(text)
                if _heard.wait(15):
                    return
        finally:
            _ringing -= 1

    _heard.clear()
    threading.Thread(target=again, daemon=True).start()


def quiet() -> None:
    """The user spoke or pressed something: what rings may stop."""
    _heard.set()


def run() -> None:
    """Waits for the next one, for as long as ATLAS runs."""
    while True:
        try:
            with _lock:
                all_, now = items(), time.time()
                due = [r for r in all_ if r["at"] <= now]
                if due:
                    _keep([r for r in all_ if r not in due] + [n for r in due if (n := _next(r))])
                else:
                    _lock.wait(min(20, max(0.05, all_[0]["at"] - now)) if all_ else 60)  # 20: the PC may have slept meanwhile
            for r in due:
                _ring(r, late=now - r["at"] > 180)
        except Exception:
            log.exception("reminders")
            time.sleep(5)


# -- requests ------------------------------------------------------------------------------

_KIND = r"(?:timers?|alarms?|reminders?|study (?:session|round)s?|pomodoros?)"
_ASK_LIST = re.compile(rf"(?:what(?:'s| is| are)|show(?: me)?|list|read(?: me)?|tell me|check|do i have|are there|have i got)(?: (?:all|any|my|the|of|set|there|running|active))* {_KIND}(?: (?:do i have|have i set|are (?:set|running)|today|tomorrow|this week|set|running|left|for (?:today|tomorrow)))*|(?:my|any) {_KIND}|(?:what|which) {_KIND} (?:do i have|are (?:set|running|on|there))", re.I)
_LEFT = re.compile(r"how (?:much|long|many minutes)(?: more)?(?: time)?(?: is| are)?(?: there)?(?: left| remaining)?(?: (?:on|in|for|until|till|is left on))*(?: (?:the |my )?(?:timer|alarm))(?: (?:has )?left| ends| goes off| rings| is up)?|how (?:much|long)(?: time)?(?: is)? left", re.I)
_CANCEL = re.compile(rf"(?:cancel|stop|delete|remove|clear|turn off|switch off|dismiss|forget)(?: (?:all|the|my|every|of|that|this|last))*(?: (.+?))? ({_KIND})(?: (?:about|for|to|at|called|named|saying) (.+))?", re.I)
_TIMER = re.compile(r"(?:(?:set|start|make|create|put|run|begin|give me)(?: me)?(?: (?:a|an|the|another|new|on))* )?(?:(.+?) )?(?:timer|countdown)(?: (?:for|of|to|at|on))?(?: (.+))?|(?:time|count down) (.+)", re.I)
_WAKE = re.compile(r"(?:(?:set|create|add|put|make)(?: up)?(?: (?:an?|the|my|another))*(?: (.+?))? alarm(?: (?:for|at|to|on))?(?: (.+))?|(?:wake|get) me(?: up)(?: (.+))?|wake me(?: (.+))?|(?:an? )?alarm (?:for |at |(?=\d|(?:half|quarter|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b))(.+))", re.I)
_REMIND = re.compile(r"(?:(?:please|can you|could you) )*(?:(.+?),? )?(?:remind me|(?:set|create|add|make|put)(?: (?:a|an|the|another))? reminder(?: for me)?|don'?t let me forget)(?:\W+(.+))?", re.I)
_DATE = re.compile(r"(?:what(?:'s| is)|tell me|do you know)?\s*(?:the |today'?s )?(?:date|day)(?: (?:is it|is today|today|of today|is it today|today is))*(?: today)?|what day(?: of the week)? is (?:it(?: today)?|today)|what(?:'?s| is) today(?:'s date)?", re.I)
_TIME = re.compile(r"(?:what(?:'s| is)?|tell me|do you know|check|watch|say)?\s*(?:the )?(?:current )?time(?: is it| now| right now| please| is it now| is it right now)*|what time do you have|what time it is", re.I)
_THERE = re.compile(r"(?:what(?:'s| is)?|tell me)\s*(?:the )?(?:current |local )?time(?: is it| now| right now)* (?:in|at|over in) (?!the (?:morning|evening)\b|\d)(.+?)(?: (?:right )?now| at the moment)?", re.I)
_UNTIL = re.compile(r"(?:how (?:many (?:more )?(days?|weeks?|months?)|long|far)(?: (?:are|is|left|there|away|do i have|it))*(?: (?:until|till|to|before|for|is|left))+) (.+?)(?: (?:from now|away|left))?", re.I)
_WHICH = re.compile(r"(?:what|which) (?:day|date)(?: of the week)? (?:is|was|will|does|did|will be)(?: (?:it|be|on))* (.+?)(?: (?:fall|be)(?: on)?)?|what(?:'s| is) the (?:date|day) (?:on |for |of )?(.+)", re.I)


def parts(text: str) -> tuple | None:
    """What this asks of the clock: (name, arguments…)."""
    global waiting
    t = " ".join(re.sub(r"[.!?]+\s*$", "", text.strip()).split())
    asked, waiting = waiting, ("", 0.0)
    if asked[0] == "timer" and time.time() - asked[1] < 60 and (secs := _secs(t))[0] and len(secs[1].split()) < 3:
        return "timer", round(secs[0] / 60, 3), ""
    if asked[0] and time.time() - asked[1] < 60:
        at, repeat, rest = when(t if re.search(r"\b(?:at|in|on|by|tomorrow|today|tonight|every)\b", t, re.I) else f"at {t}")
        if at and len(rest.split()) < 4:
            return "remind", at.timestamp(), asked[0], repeat
    if _TIME.fullmatch(t) and "time" in t.lower():
        return ("now",)
    if _DATE.fullmatch(t) and re.search(r"date|day", t, re.I):
        return ("today",)
    if m := _THERE.fullmatch(t):
        return "time_in", m[1]
    if (m := _UNTIL.fullmatch(t)) and (day := _named(m[2])):
        return "until", day.isoformat(), m[2], (m[1] or "days").lower()
    if (m := _WHICH.fullmatch(t)) and (day := _named(m[1] or m[2])):
        return "which_day", day.isoformat()
    if (m := re.fullmatch(rf"when(?:'?s| is) ((?:the |next |coming )*(?:{'|'.join([*_FEASTS, *_MOVING])})(?: festival)?)", t, re.I)) and (day := _named(m[1])):
        return "which_day", day.isoformat()
    if re.fullmatch(r"(?:start|begin|run|open|reset|restart)(?: (?:a|the|my))? stop ?watch(?: again)?", t, re.I):
        return "stopwatch", "start"
    if re.fullmatch(r"(?:stop|pause|end)(?: the| my)? stop ?watch", t, re.I):
        return "stopwatch", "stop"
    if re.fullmatch(r"(?:check|what(?:'s| is| does)(?: on)?|how long (?:is|has)|read|show)(?: me)?(?: the| my)? stop ?watch(?: (?:say|at|been running|now))?", t, re.I):
        return "stopwatch", "read"
    if m := re.fullmatch(r"(?:(?:start|begin|do|run|let'?s (?:start|do))(?: (?:a|an|the|my))? )?(?:pomodoro|study (?:session|rounds?)|focus session)(?: (?:timer|session))?(?: (?:with|of|for) (\w+) rounds?)?", t, re.I):
        return "pomodoro", int(n) if (n := sums.digits(m[1] or "4")).isdigit() and 0 < int(n) < 13 else 4
    if m := re.fullmatch(r"snooze(?: (?:it|that|the alarm|this))?(?: for (.+))?", t, re.I):
        return "snooze", _secs(m[1])[0] if m[1] else 600.0
    if _LEFT.fullmatch(t):
        return "timer", "left"
    if re.fullmatch(r"how much (?:more |longer )?(?:time )?(?:is left )?(?:for|on|until|till) (?:the |my )?[\w ]+", t, re.I) and any(r["kind"] == "timer" for r in items()):
        return "timer", "left"
    if m := re.fullmatch(r"(?:if|when) it(?:'s| is) (.+?)(?: (?:here|in india))?,? (?:then )?what(?:'s| is|s)?(?: the)? time(?: is it| will it be)? in (.+)", t, re.I):
        if (at := when(m[1] if re.match("at ", m[1], re.I) else f"at {m[1]}", alarm=True)[0]):
            return "time_in", m[2], at.timestamp()
    if m := re.fullmatch(rf"how many days(?: (?:are|does|is|do))?(?: there)?(?: in)? ({'|'.join(calendar.month_name[1:])})(?: (?:in )?(\d{{4}}))?(?: have)?", t, re.I):
        year = int(m[2] or datetime.now().year)
        return "answer", f"{calendar.monthrange(year, [x.lower() for x in calendar.month_name].index(m[1].lower()))[1]} days{f' in {year}' if m[2] else ''}."
    if re.fullmatch(r"what(?: all)?(?: (?:things?|stuff))?(?: (?:did|do|have))? i (?:ask(?:ed)?|tell|told|say|said|have)(?: you)? to remind me(?: (?:about|of))?|what (?:all )?(?:do|did) i (?:have|need) to remember", t, re.I):
        return "reminders", "reminder"
    if (m := re.fullmatch(r"(.+?),? (?:for |on )?(today|tomorrow)", t, re.I)) and _ASK_LIST.fullmatch(m[1]) and "timer" not in t.lower():
        return "reminders", "alarm" if "alarm" in t.lower() else "reminder", m[2].lower()
    if _ASK_LIST.fullmatch(t):
        return "reminders", next((k for k in ("timer", "alarm", "study") if k in t.lower()), "reminder" if "reminder" in t.lower() else "study")
    if m := _CANCEL.fullmatch(t):
        kind = "study" if m[2].lower().startswith(("study", "pomo")) else m[2].lower().rstrip("s")
        return ("timer", "cancel") if kind == "timer" and not (m[1] or m[3]) else (f"remind_{'delete'}", kind, (m[1] or m[3] or "").strip())
    if (m := _TIMER.fullmatch(t)) and (secs := _secs(" ".join(x for x in m.groups() if x)))[0]:
        what = re.sub(r"^(?:for|to|called|named|of|that says|and)\s+|\b(?:from now|please|called|named|long)\b", "", secs[1], flags=re.I).strip(" ,")
        what = re.sub(r"^(?:for|to|the|a|my)\s+(?=\w)", "", what, flags=re.I)
        if len(what.split()) < 9:
            return "timer", round(secs[0] / 60, 3), what if re.search(r"\w{3}", what) else ""
    if re.fullmatch(r"(?:set|start|make)(?: (?:a|the|me a))? timer", t, re.I):
        return "ask_when", "timer"
    if m := _WAKE.fullmatch(t):
        said = " ".join(x for x in m.groups() if x)
        at, repeat, rest = when(said if re.search(r"\b(?:at|in|on|by|every)\b", said, re.I) or re.search(r"\d ?[ap]\.?m|:\d\d", said, re.I) else f"at {said}", alarm=True)
        if at:
            what = re.sub(r"^(?:for|to|and|so)\b\W*", "", rest, flags=re.I)
            return "remind", at.timestamp(), what if re.search(r"\w{3}", what) else "", repeat, "alarm"
        return ("ask_when", "") if not said else None
    if m := _REMIND.fullmatch(t):
        said = " ".join(x for x in m.groups() if x)
        at, repeat, what = when(said)
        what = re.sub(r"^(?:(?:please|to|that|about|of|for|and)\b\W*)+|\W*\b(?:to|and|at|on|in|that|please)$", "", what.strip(" ,"), flags=re.I).strip(" ,")
        what = re.sub(r"^(?:ping|nudge|alert|notify|remind|poke|buzz) (?:me|you)$", "", what, flags=re.I)
        return ("remind", at.timestamp(), what, repeat) if at else ("ask_when", what)
    return None


def _zone(place: str) -> tuple[str, int] | None:
    """(its name, seconds ahead of UTC)."""
    geo = httpx.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": place, "count": 1}, timeout=8).json()
    if not geo.get("results"):
        return None
    p = geo["results"][0]
    w = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=8, params={"latitude": p["latitude"], "longitude": p["longitude"], "timezone": "auto", "forecast_days": 1}).json()
    return p["name"], int(w["utc_offset_seconds"])


def do(name: str, *a) -> str:
    global waiting
    now = datetime.now()
    if name == "now":
        return f"It's {hm(now)}."
    if name == "today":
        return f"It's {now:%A}, {now.day} {now:%B %Y}."
    if name == "time_in":
        try:
            got = _zone(re.sub(r"^the\s+|\W+$", "", a[0], flags=re.I))
        except (httpx.HTTPError, KeyError, ValueError):
            return "I couldn't look that up just now."
        if not got:
            return f"I don't know a place called {a[0]}."
        at = a[1] if len(a) > 1 else time.time()  # "if it's 5 here, …"
        there = datetime.fromtimestamp(at + got[1], timezone.utc)
        ahead = (there.date() - datetime.fromtimestamp(at).date()).days
        return f"{'Then it' if len(a) > 1 else 'It'}'s {hm(there)}{' tomorrow' if ahead > 0 else ' yesterday' if ahead < 0 else ''} in {got[0]}."
    if name == "until":
        day = date.fromisoformat(a[0])
        n = (day - now.date()).days
        if a[2].startswith("week") and n >= 7:
            return f"{n // 7} week{'s' * (n // 7 != 1)}{f' and {n % 7} day' + 's' * (n % 7 != 1) if n % 7 else ''}."
        return "That's today." if n == 0 else f"{n} day{'s' * (n != 1)}, on {day:%A}." if n > 0 else f"That was {-n} day{'s' * (n != -1)} ago."
    if name == "which_day":
        day = date.fromisoformat(a[0])
        return f"{day.day} {day:%B %Y} {'was' if day < now.date() else 'is'} a {day:%A}."
    if name == "stopwatch":
        shown = (time.time() - _watch[0]) if len(_watch) == 1 else _watch[1] if _watch else 0
        if a[0] == "start":
            _watch[:] = [time.time()]
            return "Started."
        if not _watch:
            return "The stopwatch isn't running."
        if a[0] == "stop":
            _watch[:] = [_watch[0], shown]
        return f"{span(shown)}."
    if name == "timer":
        if a[0] == "left":
            mine = [r for r in items() if r["kind"] in ("timer", "study")] or items()
            return f"{span(mine[0]['at'] - time.time())} left{' for ' + mine[0]['what'] if mine[0]['what'] and mine[0]['kind'] != 'study' else ''}." if mine else "There's no timer running."
        if a[0] == "cancel":
            quiet()
            return "Timer cancelled." if remove(lambda r: r["kind"] in ("timer", "study")) else "There's no timer running."
        minutes, what = a
        add("timer", time.time() + max(1, minutes * 60), what)
        return f"Timer set for {span(minutes * 60)}."
    if name == "pomodoro":
        remove(lambda r: r["kind"] == "study")
        add("study", time.time() + 25 * 60, "Well done. Take five minutes off." if a[0] > 1 else "That was the last round. Well done.", rest=True, left=a[0] - 1)
        return f"{a[0]} round{'s' * (a[0] != 1)} of 25 minutes, with breaks of five. Off you go."
    if name == "remind":
        at, what, repeat, kind = datetime.fromtimestamp(a[0]), a[1], a[2] if len(a) > 2 else "", a[3] if len(a) > 3 else "reminder"
        if a[0] < time.time() - 1:
            return "That moment has passed already."
        add(kind, a[0], _mine(what), repeat)
        often = moment(at) if not repeat else _every(repeat) + (f" at {hm(at)}" if not repeat.isdigit() else "")
        return f"Alarm set for {often}." if kind == "alarm" else f"I'll remind you {often if repeat or not often[0].isdigit() or 'at' in often.split() else 'at ' + often}{': ' + _mine(what) if what else ''}."
    if name == "ask_when":
        waiting = (a[0] or "that", time.time())
        return "For how long?" if a[0] == "timer" else "When?"
    if name == "snooze":
        quiet()
        add("alarm", time.time() + a[0])
        return f"I'll be back in {span(a[0])}."
    if name == "reminders":
        mine = [r for r in items() if r["kind"] == a[0] or a[0] == "reminder" and r["kind"] == "alarm"]
        if a[1:]:
            day = datetime.now().date() + timedelta(days=a[1] == "tomorrow")
            mine = [r for r in mine if datetime.fromtimestamp(r["at"]).date() == day]
        if not mine:
            return f"You have no {'study rounds' if a[0] == 'study' else a[0] + 's'}{' for ' + a[1] if a[1:] else ''}."
        said = [f"{(r['what'] or r['kind']) if r['kind'] != 'study' else 'a study round'}, {moment(datetime.fromtimestamp(r['at']))}{' and ' + _every(r['repeat']) if r['repeat'] else ''}" for r in mine[:6]]
        return "; ".join(said) + (f"; and {len(mine) - 6} more" if len(mine) > 6 else "") + "."
    if name == "remind_delete":
        kind, about = a
        if _ringing and not about:  # this one, not tomorrow's
            quiet()
            return "Off."
        at = when(f"at {about}")[0] if about else None
        words = set(re.findall(r"\w{3,}", about.lower())) - {"the", "about", "for"}

        def meant(r):
            if r["kind"] != kind and not (kind == "reminder" and r["kind"] == "alarm" and about):
                return False
            there = datetime.fromtimestamp(r["at"])
            return not about or bool(words and words <= set(re.findall(r"\w{3,}", r["what"].lower()))) or bool(at and (there.hour % 12, there.minute) == (at.hour % 12, at.minute))
        quiet()
        gone = remove(meant)
        return f"Removed{f' {len(gone)}' if len(gone) > 1 else ''}." if gone else f"I don't have {'a ' + kind if kind != 'alarm' else 'an alarm'} like that."
    raise LookupError(name)


def _mine(what: str) -> str:
    """"call my mom" -> "call your mom": it's said back to the user."""
    return re.sub(r"\b(my|me|i am|i'm|i)\b", lambda m: {"my": "your", "me": "you", "i am": "you are", "i'm": "you're", "i": "you"}[m[0].lower()], what, flags=re.I)
