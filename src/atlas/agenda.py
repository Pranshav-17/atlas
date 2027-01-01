"""The calendar: classes every week, exams, deadlines and other days. Each one brings its own reminder, which clock.py rings."""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, time as at_time, timedelta, timezone
from pathlib import Path

from atlas import clock, sums, tools, web

_KINDS = {"class": "class|classes|lectures?|lab|labs|tutorials?|seminars?|lessons?|practicals?", "exam": "exams?|tests?|mid-?terms?|finals|viva|vivas|papers?",
          "deadline": "deadlines?|due dates?|submissions?|assignments?|projects?|homework", "event": "events?|appointments?|meetings?|interviews?|workshops?"}
_NOUN = "|".join(_KINDS.values())
_DAYS = rf"(?:{clock._DAY})s?"
_MINE = r"(?:(?:a|an|my|the|our|new|another|any) )*"
_PLACE = r"(?:calendar|schedule|timetable|time table|agenda|planner)"
_SPAN = rf"(today|tonight|tomorrow|this week|next week|(?:on |this |next )*(?:{clock._DAY}))"


def load(name: str, empty):
    """What's kept in this file, or `empty`. Also used by the tracker, the routines and the quiz."""
    try:
        got = json.loads((tools.DATA / name).read_text(encoding="utf-8"))
        return got if isinstance(got, type(empty)) else empty
    except (OSError, ValueError):
        return empty


def save(name: str, what) -> None:
    tools.write_json(tools.DATA / name, what)


def kind_of(noun: str) -> str:
    return next((k for k, words in _KINDS.items() if re.fullmatch(words, noun, re.I)), "event")


def _clean(what: str) -> str:
    what = re.sub(r"^(?:\W*\b(?:called|named|for|in|of|on|at|is|are|about|that|to|the|a|an|my|due|by|from|every|each|next|this|coming|scheduled|held|will be)\b)+|(?:\b(?:for|in|of|on|at|is|are|the|my|due|by|from|every|each|next|this|and|starting|starts|will be)\b\W*)+$", "", what.strip(" ,.:;-"), flags=re.I)
    return " ".join(what.strip(" ,.:;-").split())


def _time(text: str) -> tuple[tuple[int, int] | None, str]:
    """((9, 30), the rest) from "from 9:30 to 10:30 am". Nobody has a class at three in the night."""
    t = sums.digits(text)
    if m := re.search(r"\b(?:from |at |between )?(\d{1,2})(?:[:.](\d\d))?(?: ?([ap])\.?m\.?)? ?(?:to|till|until|and|-|–) ?(\d{1,2})(?:[:.]\d\d)?(?: ?([ap])\.?m\b\.?)?(?! ?(?:st|nd|rd|th)\b)", t, re.I):
        half = m[3] or (m[5] if m[5] and int(m[1]) % 12 <= int(m[4]) % 12 else "")
        t = f"{t[:m.start()]} at {m[1]}:{m[2] or '00'}{' ' + half + 'm' if half else ''} {t[m.end():]}"
    got, rest = clock._hour_in(t)
    if not got:
        return None, text
    h, m_, half = got
    return ((h % 12 + 12 * (half == "p")) if half and h <= 12 else h if h > 6 or not h else h + 12, m_), rest


def _days(text: str) -> tuple[list[int], str]:
    """([0, 2], the rest) from "every Monday and Wednesday"."""
    t = re.sub(r"\b(?:every |each |on )*(?:week ?days?|working days?|monday (?:to|till|through) friday)\b", " monday tuesday wednesday thursday friday ", text, flags=re.I)
    t = re.sub(r"\b(?:every ?day|daily|monday (?:to|till|through) saturday)\b", lambda m: " ".join(clock._DAYS[:6 if "sat" in m[0].lower() else 7]), t, flags=re.I)
    found = [clock._DAYS.index(d.lower()) for d in re.findall(rf"\b({clock._DAY})s?\b", t, re.I)]
    return sorted(set(found)), re.sub(rf"\b(?:(?:on|every|each|and) )*{_DAYS}\b(?:\s*(?:,|and|&)(?=\s))?", " ", t, flags=re.I)


def _moment(text: str, kind: str) -> tuple[dict, str] | None:
    """When it is, as {"days": [0]} or {"on": "2027-03-12"} with a "time", and the words that are left."""
    text = re.sub(r"\b(?:on |by )?the (\d{1,2}(?:st|nd|rd|th))\b(?! of)", r"on the \1", text, flags=re.I)
    weekly = kind == "class" and not re.search(r"\b(?:this|next|coming) ", text, re.I) or bool(re.search(r"\b(?:every|each|weekly)\b", text, re.I))
    days, rest = _days(text) if weekly else ([], text)
    if not days:
        day, rest = clock.day_in(text)
        if not day:
            return None
    t, rest = _time(rest)
    return {**({"days": days} if days else {"on": day.isoformat()}), "time": list(t) if t else None}, rest


# -- what's in it --------------------------------------------------------------------------


def items() -> list[dict]:
    return load("agenda.json", [])


def _start(e: dict, day: date) -> datetime:
    return datetime.combine(day, at_time(*(e["time"] or (0, 0))))


def on(day: date) -> list[dict]:
    """What there is on this day, earliest first."""
    return sorted((e for e in items() if (day.weekday() in e.get("days", ()) and day.isoformat() not in e.get("off", ())) or e.get("on") == day.isoformat()), key=lambda e: e["time"] or [0, 0])


def _next(e: dict) -> datetime | None:
    """When it comes up next. None = it's over."""
    now = datetime.now()
    if e.get("on"):
        day = date.fromisoformat(e["on"])
        return _start(e, day) if day > now.date() or day == now.date() and (not e["time"] or _start(e, day) > now) else None
    return next((_start(e, d) for n in range(15) if (d := now.date() + timedelta(days=n)).weekday() in e["days"] and d.isoformat() not in e.get("off", ()) and (not e["time"] or _start(e, d) > now)), None)


def _at(e: dict, when: datetime) -> str:
    """"tomorrow at 9 AM", or only the day when no time was said."""
    said = clock.moment(when)
    return said if e["time"] and " at " in said else f"today at {said}" if e["time"] else "today" if when.date() == date.today() else said.rsplit(" at ", 1)[0]


def _remind(e: dict) -> None:
    """Ten minutes before a class, an hour before an event, the evening before an exam or a deadline."""
    clock.remove(lambda r: r.get("agenda") == e["id"])
    now = datetime.now()
    for d in e.get("days", ()) if e["time"] else ():
        first = next(x for n in range(15) if (x := _start(e, now.date() + timedelta(days=n)) - timedelta(minutes=10)) > now and (x + timedelta(minutes=10)).weekday() == d)
        clock.add(e["kind"], first.timestamp(), f"{e['what']} at {clock.hm(_start(e, first.date()))}", clock._DAYS[d], agenda=e["id"])
    if e.get("on"):
        at = _start(e, date.fromisoformat(e["on"]))
        ahead = {"class": timedelta(minutes=10), "event": timedelta(hours=1)}.get(e["kind"])
        rings = at - ahead if ahead and e["time"] else datetime.combine(at.date() - timedelta(days=1), at_time(19))
        if rings <= now and e["time"]:  # added too late for the evening before
            rings = at - timedelta(hours=1)
        if rings > now:
            clock.add(e["kind"], rings.timestamp(), f"{e['what']}{' tomorrow' if rings.date() < at.date() else ''}{' at ' + clock.hm(at) if e['time'] else '' if rings.date() < at.date() else ' today'}", agenda=e["id"])


def add(kind: str, what: str, when: dict, **more) -> dict:
    """Put it in, in place of one with the same name and day."""
    old = [e for e in items() if (date.fromisoformat(e["on"]) > date.today() - timedelta(days=60) if e.get("on") else True)]
    same = [e for e in old if e["what"].lower() == what.lower() and (e.get("on"), e.get("days")) == (when.get("on"), when.get("days"))]
    e = {"id": max((x["id"] for x in old), default=0) + 1, "kind": kind, "what": what[:100], **when, **more}
    save("agenda.json", [*(x for x in old if x not in same), e])
    for x in same:
        clock.remove(lambda r, x=x: r.get("agenda") == x["id"])
    _remind(e)
    return e


def drop(which) -> list[dict]:
    gone = [e for e in items() if which(e)]
    if gone:
        save("agenda.json", [e for e in items() if e not in gone])
        clock.remove(lambda r: r.get("agenda") in {e["id"] for e in gone})
    return gone


def _words(text: str) -> set[str]:
    return {re.sub(r"(?<=\w\w)e?s$", "", w)[:5] for w in re.findall(r"\w+", text.lower())} - {"the", "my", "a", "an", "next", "first", "of", "for", "our"}


def find(name: str) -> list[dict]:
    """What's still to come with these words in its name, soonest first. "Physics exam" isn't the physics practical exam if there are both."""
    words = _words(name)
    found = [(len(_words(e["what"]) - words), e) for e in items() if words and words <= _words(e["what"] + " " + e["kind"]) and _next(e)]
    return sorted((e for n, e in found if n == min(found, key=lambda x: x[0])[0]), key=_next)


# -- requests ------------------------------------------------------------------------------


def _new(pre: str, noun: str, rest: str) -> tuple | None:
    """("add", kind, what, when) when a day is in it."""
    kind = kind_of(noun)
    got = _moment(rest, kind) or _moment(f"{pre} {rest}", kind)
    if not got or re.search(r"\b(?:what|who|how|why|where|no|not|cancell?ed)\b", f"{pre} {rest}", re.I):
        return None
    if _moment(pre, kind):  # "a Monday maths class"
        pre = _days(pre)[1]
    name, left = _clean(pre), _clean(got[1])
    if len(left.split()) > 6 or re.search(r"\b(?:me|you|i|i'm|so|but|because|can|could|please|help|should|open|play|set|wake|and)\b", left, re.I):  # he wants something else as well
        return None
    noun = re.sub(r"^(?:classes|(?!viva|homework|finals)(.+?)s)$", lambda m: m[1] or "class", noun.lower()) if not noun.lower().endswith("ss") else noun.lower()
    what = f"{name} {noun}" if name else f"{noun} {left}" if left.lower().startswith("with ") else (left if kind in ("deadline", "event") else f"{left} {noun}") if left else noun
    return "add", kind, what[:1].upper() + what[1:], got[0]


_ADD = [re.compile(p, re.I) for p in (
    rf"(?:add|put|create|set|schedule|save|note)(?: down)? {_MINE}((?:[\w&+#'.-]+ ){{0,4}}?)({_NOUN})\b(?: (?:to|in|on) my {_PLACE})?[:,]?\s*(.+)",
    rf"(?:i have|i've got|i got|i've|we have|there(?:'s| is)) {_MINE}((?:[\w&+#'.-]+ ){{0,4}}?)({_NOUN})\b(?! ?(?:was|were|went))[:,]?\s*(.+)",
    rf"(?:my|the|our) ((?:[\w&+#'.-]+ ){{0,4}}?)({_NOUN}) (?:is|are|will be|starts?|begins?|happens)(?: (?:due|held|scheduled))?\b(?! now\b)\s*(.+)",
    rf"(?:my |the |our )?((?:[\w&+#'.-]+ ){{0,4}}?)({_NOUN})(?: \d+)?(?:'s| is| are)? due (.+)")]
_ADD_TO = re.compile(rf"(?:add|put|schedule|save|write) (.+?) (?:to|in|on|into) (?:my |the )?{_PLACE}(.*)", re.I)
_SHOW = re.compile(rf"(?:what(?:'s| is| do i have)(?: there)?(?: (?:on|in))?|show(?: me)?|read(?: me| out)?|tell me|check|(?:is there|do i have) anything (?:on|in)) (?:my |the )?{_PLACE}(?: (?:for|of|look like|say))*(?: {_SPAN})?|"
                   rf"(?:what(?:'s| is) )?my {_PLACE}(?: for)? {_SPAN}|what(?:'s| is) coming up(?: (?:on|in) my {_PLACE})?(?: {_SPAN})?(?: (?:on|in) my {_PLACE})?|what(?: all)? do i have (?:on |for |planned (?:for )?|scheduled (?:for )?)?{_SPAN}|(?:what(?:'s| is)|is there) (?:happening|anything) {_SPAN}|am i (?:free|busy) {_SPAN}", re.I)
_ANY = re.compile(rf"(?:do i have|have i got|are there|is there|(?:what|which)|show(?: me)?|list|tell me|how many|when are|what are|(?=any )) ?{_MINE}(?:(?:upcoming|next|coming|other) )?({_NOUN}|college|school)(?: (?:do i have|have i got|are there|is there|i have|are coming(?: up)?|coming up|soon|left|scheduled|planned))*(?: (?:for )?{_SPAN})?(?: (?:do i have|are there))?", re.I)
_WHEN_IS = re.compile(rf"(?:when(?:'s| is| are| does)|what time(?:'s| is)|(?:what|which) (?:day|date) is|what(?:'s| is)) {_MINE}(next |first )?((?:[\w&+#'.-]+ ){{0,4}}?(?:{_NOUN}))(?: (?:start|begin|due))?|"
                      rf"how (?:many days|long|many weeks|far)(?: (?:is|are|left|there|do i have|away))*(?: (?:until|till|to|before|for)) (?:my |the )?(next )?((?:[\w&+#'.-]+ ){{0,4}}?(?:{_NOUN}))", re.I)
_DROP = re.compile(rf"(?:delete|remove|cancel|drop|take off|scrap) (?:my |the |all my )?(?:(today|tomorrow|{clock._DAY})(?:'s)? )?(.+?)(?: (?:from|off|on|in) (?:my |the )?{_PLACE})?(?: (?:for |on )?(today|tomorrow|{clock._DAY}))?", re.I)
_OFF = re.compile(rf"(?:there(?:'s| is) )?no ((?:[\w&+#'.-]+ ){{0,4}}?(?:{_KINDS['class']})) (?:on )?(today|tomorrow|{clock._DAY})|(?:my |the )?((?:[\w&+#'.-]+ ){{0,4}}?(?:{_KINDS['class']})) (?:is|got|has been|was) (?:cancelled|canceled|off)(?: (?:on )?(today|tomorrow|{clock._DAY}))?|(today|tomorrow|{clock._DAY})(?:'s)? ((?:[\w&+#'.-]+ ){{0,4}}?(?:{_KINDS['class']})) (?:is|got|has been) (?:cancelled|canceled|off)", re.I)
_ASK = re.compile(rf"(?:add|put|note|schedule)(?: down)? {_MINE}((?:[\w&+#'.-]+ ){{0,4}}?(?:{_KINDS['exam']}|deadlines?))(?: (?:to|in|on) my {_PLACE})?", re.I)
_MOVE = re.compile(r"(?:move|change|shift|reschedule|postpone|push)(?: the (?:date|time|day) of)? (?:my |the )?(.+?) (?:to|for|till|until) (.+)|(?:my |the )?(.+?) (?:is now|has (?:been )?moved to|(?:(?:was|is|got|has been) )?(?:moved|postponed|shifted|rescheduled|changed) to) (.+)", re.I)
_FIND = re.compile(r"where did i (?:write|save|note|put)(?: down)? (.+)|(?:search|look)(?: for)? (.+) in (?:all )?my (?:notes|lists|calendar)(?:(?:,| and)+ (?:my )?(?:notes|lists|calendar|memory|applications))*|(?:(?:search|look|check|go)(?: through| in)?(?: (?:all|everything|my|the|of|saved|notes?|lists?|memory|calendar|stuff|and|,))+ (?:for|about) |(?:find|show me|tell me|give me) (?:everything|anything|all)(?: (?:i have|i've got|i saved|i wrote|you have|you know))? (?:about|on|for) |(?:what|do i|have i)(?: (?:all|do|have|i|got|anything|everything|did|write|written|save|saved|note|noted))+(?: down)? (?:about|regarding|related to) )(.+)|what (?:do|have) (?:my|i) notes(?:,? (?:lists|and|calendar))* (?:say|have|got) (?:about|on) (.+)", re.I)
_ICS = re.compile(rf"(?:import|load|add) (?:my |the |a )?(?:{_PLACE} )?(?:from )?(?:the |my )?(?:file )?(?:called |named )?(.*?)(?:\.| dot )?(?:ics|calendar file)(?: file)?", re.I)


def parts(t: str) -> tuple | None:
    """What this asks of the calendar: ("agenda", what to do, …)."""
    if m := _FIND.fullmatch(t):
        return "agenda", "search", next(g for g in m.groups() if g)
    if m := _ICS.fullmatch(t):
        got = "load", m[1] or ""
    elif m := _SHOW.fullmatch(t):
        span = next((g for g in m.groups() if g), "today" if re.search("anything", t, re.I) else "the next week")
        got = ("day", span.lower()) if items() or not re.match("show|check", t, re.I) else None  # an empty calendar: it may be a file with that name
    elif m := _ANY.fullmatch(t):
        got = "kind", "class" if m[1].lower() in ("college", "school") else kind_of(m[1]), (m[2] or "").lower()
    elif m := _WHEN_IS.fullmatch(t):
        name = m[2] or m[4]
        noun = re.fullmatch(_NOUN, name.strip(), re.I)
        got = ("kind", kind_of(name.strip()), "next") if noun and (m[1] or m[3] or kind_of(name.strip()) != "event" and re.search(r"\bmy\b", t, re.I)) else ("when", name) if (not noun or kind_of(name.strip()) == "event") and (find(name) or re.search(r"\bmy\b", t, re.I)) else None
    elif (m := _OFF.fullmatch(t)) and find(m[1] or m[3] or m[6]):
        got = "off", m[1] or m[3] or m[6], (m[2] or m[4] or m[5] or "").lower()
    elif (m := _DROP.fullmatch(t)) and find(m[2]):
        got = ("off", m[2], (m[1] or m[3]).lower()) if (m[1] or m[3]) and find(m[2])[0].get("days") else ("drop", m[2])
    elif (m := _MOVE.fullmatch(t)) and find(m[1] or m[3]) and (when := _moment(m[2] or m[4], find(m[1] or m[3])[0]["kind"]) or (c := _time(f"at {m[2] or m[4]}")[0]) and ({"time": list(c)}, "")):
        got = "move", m[1] or m[3], when[0]
    elif (m := _ADD_TO.fullmatch(t)) and (when := _moment(f"{m[1]} {m[2]}", "event")) and _clean(when[1]):
        noun = re.search(rf"\b({_NOUN})\b", m[1], re.I)
        got = "add", kind_of(noun[1]) if noun else "event", (w := _clean(when[1]))[:1].upper() + w[1:], when[0]
    elif m := _ASK.fullmatch(t):
        got = "ask", m[1]
    else:
        t = re.sub(rf"^((?:my|the|our) (?:[\w&+#'.-]+ ){{0,4}}?(?:{_NOUN})) ((?:with|for|on|in) .+?) (is|will be|starts) ", r"\1 \3 \2 ", t, flags=re.I)  # "my interview with Acme is on Friday"
        t = re.sub(rf"^(?:my |the )?({_NOUN}) (?:of|for) (?:my |the )?((?:[\w&+#'.-]+ ){{1,4}}?)(is|are|will be) ", r"the \2\1 \3 ", t, flags=re.I)  # "submission of the java file is on Friday"
        t = re.sub(rf"^((?:i have|i've got) (?:(?!an?\b|to\b|been\b)[\w&+#-]+ ){{1,3}}?)(?=(?:every|on) {_DAYS}\b.*\d)(?<!class )(?<!lab )", r"\1class ", t, flags=re.I)  # "I have physics every Tuesday at 10"
        got = next((n for rule in _ADD if (m := rule.fullmatch(t)) and (n := _new(*m.groups()))), None)
    return got and ("agenda", *got)


def _list(all_: list[dict], when: bool = True) -> str:
    """"Maths class at 9 AM; Physics exam, Friday at 10 AM"."""
    return "; ".join(f"{e['what']}, {_at(e, _next(e))}" if when else e["what"] + (f" at {clock.hm(_start(e, date.today()))}" if e["time"] else "") for e in all_[:6]) + (f"; and {len(all_) - 6} more" if len(all_) > 6 else "") + "."


def _day(span: str) -> date | None:
    return None if "week" in span else clock.day_in(span.removeprefix("this ").removeprefix("next ") if re.search(clock._DAY, span, re.I) else span)[0]


def today() -> str:
    """For the briefing: today's plan, and an exam or deadline tomorrow."""
    now, soon = on(date.today()), [e for e in on(date.today() + timedelta(days=1)) if e["kind"] in ("exam", "deadline")]
    return " ".join(([f"Today: {_list(now, False)}"] if now else []) + ([f"Tomorrow: {_list(soon, False)}"] if soon else []))


def _again(e: dict) -> str:
    if len(e["days"]) in (5, 7) and e["days"][-1] - e["days"][0] + 1 == len(e["days"]):
        return "day" if len(e["days"]) == 7 else "weekday" if e["days"][0] == 0 else "day from Tuesday to Saturday" if e["days"][0] == 1 else "day from Wednesday to Sunday"
    return " and ".join([", ".join(clock._DAYS[d].title() for d in e["days"][:-1]), clock._DAYS[e["days"][-1]].title()]) if len(e["days"]) > 1 else clock._DAYS[e["days"][0]].title()


def _on(day: str) -> str:
    return day if day in ("today", "tomorrow") else f"on {day.title()}"


def search(question: str) -> str:
    """Everything he wrote down that has these words. shortcut: the words themselves, so "doctor" doesn't find "dentist"."""
    from atlas import everyday, tracker

    words = _words(re.sub(r"\b(?:and|with|any|anything|that|this|is|are|was|to|on|in)\b", " ", question, flags=re.I))
    rows = [("your notes", n["text"]) for n in reversed(everyday._load(everyday.NOTES, []))] + [(f"your {name} list", x) for name, all_ in everyday._load(everyday.LISTS, {}).items() for x in all_]
    rows += [("what I know about you", f) for f in tools.facts()] + [("your calendar", f"{e['what']}, {'every ' + _again(e) if e.get('days') else _at(e, at)}") for e in items() if (at := _next(e)) and "application" not in e]
    rows += [("your applications", tracker.line(x)) for x in tracker.items()] + [("your reminders", f"{r['what']}, {clock.moment(datetime.fromtimestamp(r['at']))}") for r in clock.items() if r["kind"] == "reminder"]
    found = [(where, " ".join(x.split())[:200].rstrip(". ")) for where, x in rows if words and words <= _words(x)]
    if not found:
        return f"You have nothing about {question}: not in your notes, lists, calendar or applications."
    return " ".join(f"{'From' if where.startswith('what') else 'On' if where.endswith('list') else 'In'} {where}: {'; '.join(x for w, x in found[:8] if w == where)}." for where in dict.fromkeys(w for w, _ in found[:8])) + (f" And {len(found) - 8} more." if len(found) > 8 else "")


def do(what: str, *a) -> str:
    if what == "add":
        kind, name, when = a
        e = add(kind, clock._mine(name), when)
        if not (at := _next(e)):
            drop(lambda x: x["id"] == e["id"])
            return "That moment has passed already."
        return f"{e['what']}, {'every ' + _again(e) + (' at ' + clock.hm(at) if e['time'] else '') if e.get('days') else _at(e, at)}. It's in your calendar."
    if what == "search":
        return search(a[0])
    if what == "ask":
        return f"When is it? Say it in one go: add the {a[0]} on 5 February at 10."
    if what == "day":
        if day := _day(a[0]):
            word = "Today" if day == date.today() else "Tomorrow" if day == date.today() + timedelta(days=1) else f"{day:%A}"
            return f"{word}: {_list(found, False)}" if (found := on(day)) else f"Nothing {word.lower() if word in ('Today', 'Tomorrow') else 'on ' + word}."
        first = date.today() + timedelta(days=7 - date.today().weekday() if a[0] == "next week" else 0)
        week = [(d, found) for n in range(7 if a[0] != "this week" else 7 - first.weekday()) if (found := on(d := first + timedelta(days=n)))]
        return " ".join(f"{d:%A}: {_list(found, False)}" for d, found in week) or f"Nothing {a[0].replace('the next', 'in the next')}."
    if what == "kind":
        kind, span = a
        word = {"class": "classes"}.get(kind, kind + "s")
        if span and span != "next":
            days = [d for d in [_day(span)] if d] or [date.today() + timedelta(days=n + (7 - date.today().weekday() if "next" in span else 0)) for n in range(7 if "next" in span else 7 - date.today().weekday())]
            found = [(d, e) for d in days for e in on(d) if e["kind"] == kind]
            return ("; ".join(f"{e['what']}{'' if len(days) == 1 else f' on {d:%A}'}{' at ' + clock.hm(_start(e, d)) if e['time'] else ''}" for d, e in found[:8]) + ".") if found else f"No {word} {span if re.match('to|this w|next w', span) else 'on ' + span.split()[-1].title()}."
        mine = sorted((e for e in items() if e["kind"] == kind and _next(e)), key=_next)
        return (_list(mine[:1] if span else mine)) if mine else f"You have no {word} in your calendar."
    if what == "when":
        return _list(found[:3]) if (found := find(a[0])) else f"I don't have {'an' if a[0][0].lower() in 'aeiou' else 'a'} {a[0].strip()} in your calendar."
    if not (found := find(a[0]) if what != "load" else [{}]):
        return "I don't see that in your calendar."
    e = found[0]
    if what == "drop":
        every = [x for x in found if x["what"] == e["what"]]
        drop(lambda x: x in every)
        return f"Taken out: {e['what']}."
    if what == "off":  # one class only: the others of that name stay
        day = _day(a[1]) if a[1] else _next(e).date()  # "my maths class is cancelled": the next one
        a = a[0], a[1] or ("today" if day == date.today() else "tomorrow" if day == date.today() + timedelta(days=1) else f"{day:%A}")
        e = next((x for x in found if day.weekday() in x.get("days", ())), None)
        if not e:
            return f"You have no {a[0]} {_on(a[1])}."
        save("agenda.json", [{**x, "off": [*(o for o in x.get("off", ()) if o >= date.today().isoformat()), day.isoformat()]} if x["id"] == e["id"] else x for x in items()])
        for r in clock.remove(lambda r: r.get("agenda") == e["id"] and datetime.fromtimestamp(r["at"]).date() == day and r["repeat"]):
            clock.add(r["kind"], (datetime.fromtimestamp(r["at"]) + timedelta(days=7)).timestamp(), r["what"], r["repeat"], agenda=e["id"])
        return f"No {e['what'][:1].lower() + e['what'][1:]} {_on(a[1])}, then. The next one is {_at(e, _next(next(x for x in items() if x['id'] == e['id'])))}."
    if what == "move":
        new = {**{k: v for k, v in e.items() if k not in ("on", "days")}, **({k: e[k] for k in ("on", "days") if k in e} if "on" not in a[1] and "days" not in a[1] else {}), **a[1]}
        new["time"] = a[1]["time"] or e["time"]
        if not _next(new):
            return "That moment has passed already."
        save("agenda.json", [new if x["id"] == e["id"] else x for x in items()])
        _remind(new)
        return f"Moved. {new['what']}, {'every ' + _again(new) + (' at ' + clock.hm(_next(new)) if new['time'] else '') if new.get('days') else _at(new, _next(new))}."
    return _import(a[0])


def _import(name: str) -> str:
    """Everything in an .ics file, which is what Google Calendar and most colleges hand out."""
    words, files = _words(name), []
    for root in (web.DOWNLOADS, *(Path.home() / d for d in ("Desktop", "Documents", "OneDrive/Desktop", "OneDrive/Documents"))):
        for at, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith((".", "node_modules"))]
            files += [Path(at, n) for n in names if n.lower().endswith(".ics") and words <= _words(n[:-4].replace("_", " "))]
    if not files:
        return "I don't see a calendar file like that in Downloads, Desktop or Documents."
    n = 0
    for e in read_ics(max(files, key=lambda p: p.stat().st_mtime).read_text(encoding="utf-8", errors="replace")):
        add(**e)
        n += 1
    return f"{n} thing{'s' * (n != 1)} added to your calendar." if n else "There's nothing in that file that's still to come."


def read_ics(text: str) -> list[dict]:
    """What's still to come. shortcut: times are taken as written unless they end in Z, and only "every week on these days" repeats."""
    out = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", re.sub(r"\r?\n[ \t]", "", text), re.S)[:500]:
        has = {m[1].upper(): m[2].strip() for m in re.finditer(r"^(SUMMARY|DTSTART|RRULE)(?:;[^:\n]*)?:(.*)$", block, re.M | re.I)}
        m = re.match(r"(\d{4})(\d\d)(\d\d)(?:T(\d\d)(\d\d)\d\d(Z?))?", has.get("DTSTART", ""))
        if not m:
            continue
        at = datetime(*(int(x or 0) for x in m.groups()[:5]))
        at = at.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None) if m[6] else at
        what = " ".join(re.sub(r"\\n|\\", " ", has.get("SUMMARY", "")).split())[:80] or "Something"
        weekly = "FREQ=WEEKLY" in has.get("RRULE", "").upper()
        until = re.search(r"UNTIL=(\d{8})", has.get("RRULE", ""), re.I)
        days = [i for i, d in enumerate(("MO", "TU", "WE", "TH", "FR", "SA", "SU")) if re.search(rf"BYDAY=[A-Z,]*\b{d}\b", has.get("RRULE", "").upper())] or [at.weekday()]
        if (until[1] < f"{date.today():%Y%m%d}" if until else False) or not weekly and at < datetime.now():
            continue
        noun = re.search(rf"\b(?:{_NOUN})\b", what, re.I)
        out.append({"kind": kind_of(noun[0]) if noun else "class" if weekly else "event", "what": what, "when": {**({"days": days} if weekly else {"on": at.date().isoformat()}), "time": [at.hour, at.minute] if m[4] else None}})
    return out
