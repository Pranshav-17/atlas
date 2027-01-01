"""Applications for internships, jobs and master's: where he applied, how each one stands, and the next deadline."""

from __future__ import annotations

import re
import time
from datetime import date

from atlas import agenda, clock

_WHAT = r"(?:internships?|jobs?|roles?|positions?|master'?s?(?: (?:degree|program(?:me)?))?|msc|ms|mca|mba|scholarships?|placements?|fellowships?|trainee ?ships?|phd)"
_STATE = {"applied": r"applied|submitted|sent|sent (?:it|off)", "interview": r"(?:an? |the )?(?:interview(?:ing|ed)?|call ?back)(?: (?:round|stage|call))?", "test": r"(?:an? |the )?(?:online |coding |written )?(?:test|assessment)",
          "offer": r"(?:an? |the )?offer(?:ed)?|accepted|selected|admitted|in", "rejected": r"(?:a |the )?reject(?:ed|ion)|turned down|declined|a no", "withdrawn": r"withdrawn|dropped", "to apply": r"to apply|planned|to do|not applied(?: yet)?|interested"}
_STATES = "|".join(_STATE.values())
_BY = r"(?:,? (?:and )?(?:(?:with|the|its|by) )*(?:deadline|due|last date|closing|closes)?(?: date)?(?: is)?(?: on| by)? ?(.+))?"
_ADD = re.compile(rf"(?:add|track|save|note)(?: down)? (?:an? |my |the |new )*(?:(.*?) )?(?:application|{_WHAT})(?: application)?\b(?:[:,]| (?:to|for|at|with|in))*(?: (.+))?", re.I)
_APPLIED = re.compile(r"(?:(?:i(?:'ve| have)?(?: just)?|just) )?(?:applied|submitted (?:my|an|the) application|sent (?:my|an) application) (?:to|for|at|with) (?!be\b)(.+)", re.I)
_WILL = re.compile(r"(?:i (?:want|plan|need|have|'m going|am going|would like) to )?apply (?:to|for|at) (.+)", re.I)
_MARK = re.compile(rf"(?:mark|set|update|change|move)(?: (?:my|the))? (.+?)(?: application)?(?: status)? (?:as|to) ({_STATES})", re.I)
_GOT = re.compile(rf"(?:i )?(?:got|have|received|was given|was|were|'ve got|been|have been|got called for)?(?: been)? ?({_STATES}) (?:from|at|by|with|for|to)(?: the)? (.+)|(.+?) (?:(?:has |have )?(rejected|selected|accepted)|(?:gave|sent|offered) me ({_STATES}))(?: me| my(?: \w+)? application)?|i (?:didn't|did not) (?:get|make it)(?: (?:in|into|the|to|a|an|at|from))* (.+)", re.I)
_LIST = re.compile(rf"(?:show|list|read|what are|tell me|check|how are|what about)(?: me)?(?: all)?(?: (?:my|the))? (?:{_WHAT} )?applications(?: (?:doing|going|status|look like))*|(?:where|what|which (?:companies|places|internships|jobs|colleges|universities)) (?:all )?have i applied(?: (?:to|for|at))?(?: so far)?|(?:what(?:'s| is) )?(?:the )?(?:status|state) of my applications|how many applications (?:do i have|have i sent)|application tracker|(?:show|open)(?: me)? my application tracker", re.I)
_NEXT = re.compile(rf"(?:when|what)(?:'s| is)(?: (?:my|the))? next (?:application|{_WHAT})(?: application)? deadline|(?:what|which)(?: (?:application|{_WHAT}))? deadlines? (?:are|is) (?:next|coming up)(?: for my applications)?|what (?:should|do) i (?:have to )?apply (?:to|for) next", re.I)
_HOW = re.compile(r"(?:what|when)(?:'s| is) the (?:deadline|last date) (?:for|of) (?:my |the )?(.+?)(?: application)?|when is (?:my |the )?(.+?) application due|(?:what(?:'s| is)|how(?:'s| is))(?: the)?(?: (?:status|state) of)? (?:my |the )?(.+?) application(?: (?:status|doing|going))?|what happened (?:with|to) my (.+?) application", re.I)
_DROP = re.compile(r"(?:delete|remove|drop)(?: (?:my|the))? (.+?) application|(?:delete|remove|drop) (.+?) from my (?:applications|application tracker)", re.I)
_DUE = re.compile(r"(?:my |the )?(.+?) application(?:'s)? (?:deadline )?(?:is |closes |is due )(?:due )?(.+)|(?:the )?(?:application )?deadline (?:for|of) (?:my |the )?(.+?)(?: application)? is (.+)", re.I)


def items() -> list[dict]:
    return agenda.load("applications.json", [])


def _find(name: str) -> dict | None:
    words = agenda._words(re.sub(rf"\b(?:application|{_WHAT})\b", " ", name, flags=re.I))
    return next((x for x in reversed(items()) if words and words <= agenda._words(x["what"])), None)


def _due(x: dict) -> date | None:
    return date.fromisoformat(x["deadline"]) if x.get("deadline") and x["deadline"] >= date.today().isoformat() and x["status"] == "to apply" else None


def _day(d: date) -> str:
    n = (d - date.today()).days
    return "today" if n == 0 else "tomorrow" if n == 1 else f"on {d.day} {d:%B}"


def line(x: dict) -> str:
    """"Google internship: to apply, due on 20 January"."""
    return f"{x['what']}: {'still to apply' if x['status'] == 'to apply' else x['status']}{', due ' + _day(d) if (d := _due(x)) else ''}"


def _put(x: dict) -> None:
    """Keep it, with its deadline in the calendar as long as it isn't sent."""
    all_ = [o for o in items() if o["id"] != x["id"]]
    agenda.drop(lambda e: e.get("application") == x["id"])
    agenda.save("applications.json", [*all_, x])
    if d := _due(x):
        agenda.add("deadline", f"{x['what']} application", {"on": d.isoformat(), "time": None}, application=x["id"])


def _name(text: str) -> tuple[str, str]:
    """("Google internship", "2027-01-20") from "the Google internship, deadline 20 January"."""
    day, rest = clock.day_in(text)
    rest = re.sub(r"\b(?:with|and|the|its|a|by|on|is|,|(?:deadline|due|last date|closing date|closes)(?: date)?)(?=\W*$|(?:\W+(?:with|and|the|its|a|by|on|is|deadline|due|last date|closing date|closes|today))*\W*$)", "", rest, flags=re.I) if day else rest
    rest = re.sub(r"\b(?:deadline|due|last date|closes)\b.*$", "", rest, flags=re.I) if day else rest
    if m := re.fullmatch(rf"\W*(?:for )?(.*?\b{_WHAT})\b (?:at|in|with|to|from) (.+)", rest, re.I):  # "the summer internship at Microsoft"
        rest = f"{m[2]} {agenda._clean(m[1])}"
    what = agenda._clean(re.sub(rf"\b(?:for|as) (?:(?:an?|the|their|its) )*(?=(?:[\w-]+ ){{0,3}}{_WHAT}\b)", " ", rest, flags=re.I))
    return what[:1].upper() + what[1:80], day.isoformat() if day else ""


def _state(said: str) -> str:
    return next((k for k, rule in _STATE.items() if re.fullmatch(rule, said.strip(), re.I)), "applied")


def parts(t: str) -> tuple | None:
    if _LIST.fullmatch(t):
        return "tracker", "list"
    if _NEXT.fullmatch(t):
        return "tracker", "next"
    if (m := _APPLIED.fullmatch(t)) and re.search(rf"\b{_WHAT}\b|\b(?:to|at|with)\b", t, re.I) and len(m[1].split()) < 12:
        return "tracker", "add", *_name(re.sub(r" (?:today|yesterday|just now|this morning)$", "", m[1], flags=re.I)), "applied"
    if (m := _WILL.fullmatch(t)) and re.search(rf"\b{_WHAT}\b", t, re.I) and len(m[1].split()) < 12:
        return "tracker", "add", *_name(m[1]), "to apply"
    if (m := _MARK.fullmatch(t)) and _find(m[1]):
        return "tracker", "mark", m[1], _state(m[2])
    if m := _GOT.fullmatch(t):
        who, said = m[2] or m[3] or m[6], m[1] or m[4] or m[5] or "rejected"
        if _find(who):
            return "tracker", "mark", who, _state(said)
    if (m := _DUE.fullmatch(t)) and _find(m[1] or m[3]) and (day := clock.day_in(m[2] or m[4])[0]):
        return "tracker", "due", m[1] or m[3], day.isoformat()
    if (m := _HOW.fullmatch(t)) and _find(who := next(g for g in m.groups() if g)):
        return "tracker", "how", who
    if (m := _DROP.fullmatch(t)) and _find(m[1] or m[2]):
        return "tracker", "drop", m[1] or m[2]
    if (m := _ADD.fullmatch(t)) and (m[1] or m[2]) and re.search(r"\bapplication\b|\b(?:deadline|due)\b|^track\b", t, re.I):
        what, day = _name(re.sub(r"^(?:add|track|save|note)(?: down)? (?:an? |my |the |new )*|\bapplication\b[:,]?(?: (?:to|for|at|with)\b)?", "", t, flags=re.I))
        return ("tracker", "add", what, day, "to apply") if what else None
    return None


def do(what: str, *a) -> str:
    all_ = items()
    if what == "add":
        name, day, status = a
        old = _find(name)
        if not name:
            return "To whom?"
        x = {**(old or {"id": max((o["id"] for o in all_), default=0) + 1, "what": name}), "status": status, "deadline": day or (old or {}).get("deadline", ""), "at": time.time()}
        _put(x)
        return f"Noted. {line(x)}."
    if what == "list":
        if not all_:
            return "You have no applications yet. Say: I applied to Acme for an internship."
        last = sorted(all_, key=lambda x: (x["status"] in ("rejected", "withdrawn"), x["status"] != "to apply", x.get("deadline") or "9", -x["at"]))
        return f"{len(all_)} application{'s' * (len(all_) != 1)}. {'; '.join(map(line, last[:8]))}{f'; and {len(all_) - 8} more' if len(all_) > 8 else ''}."
    if what == "next":
        due = sorted((x for x in all_ if _due(x)), key=_due)
        return f"{due[0]['what']}, {_day(_due(due[0]))}." + (f" After that {due[1]['what']}, {_day(_due(due[1]))}." if due[1:] else "") if due else "No application deadline is coming up."
    x = _find(a[0])
    if not x:
        return f"I have no application called {a[0]}."
    if what == "how":
        return f"{line(x)}."
    if what == "drop":
        agenda.drop(lambda e: e.get("application") == x["id"])
        agenda.save("applications.json", [o for o in all_ if o["id"] != x["id"]])
        return f"Taken out: {x['what']}."
    _put({**x, **({"status": a[1]} if what == "mark" else {"deadline": a[1], "status": "to apply"}), "at": time.time()})
    return {"offer": "Congratulations. ", "rejected": "Their loss. "}.get(a[1], "") + f"{line(_find(a[0]))}."
