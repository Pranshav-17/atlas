"""What ATLAS keeps about the last thing he did: so he can undo it, say why he did it, be corrected, and write down his mistakes."""

from __future__ import annotations

import contextlib
import difflib
import json
import logging
import re
import time
from pathlib import Path

from atlas import steps, tools

log = logging.getLogger("atlas.past")
KEEP = 300  # mistakes
_NOT = {"phone.json", "browsers.json", "game.json", "dash.json", "settings.json"}  # these change by themselves
last: dict = {}  # the last request: said, at, took, how, used, reply, back (what undoes it), files (what it changed)
_now: dict = {}


def _files() -> dict[Path, bytes]:
    with tools.files:
        return {p: tools._patient(p.read_bytes) for p in tools.DATA.glob("*.json") if p.name not in _NOT}


def begin(said: str) -> None:
    global _now
    tools.back = []
    _now = {"said": said, "at": time.time(), "before": _files()}


def end(took: str, how: str, used: set[str], reply: str) -> None:
    """Keep what's needed to undo or explain it, and note it when it went wrong."""
    global last
    before, after = _now.pop("before"), _files()
    failed = bool(steps.FAILED.match(reply))
    now = {**_now, "took": took, "how": how, "used": used, "reply": reply, "back": [] if failed else tools.back,
           "files": {p: (before.get(p), after.get(p)) for p in before.keys() | after.keys() if before.get(p) != after.get(p)}}
    if failed:
        note("failed", now["said"], reply)
    elif last and now["at"] - last["at"] < 90 and not _OFTEN.search(now["said"]) and _same(now["said"], last["said"]):
        note("asked again", now["said"], last["reply"])
    last = now


# Said twice on purpose: "next", "louder".
_OFTEN = re.compile(r"\b(?:next|previous|skip|louder|quieter|up|down|scroll|back|forward|again|another|more|undo|redo|zoom|mute|unmute|pause|stop|flip|roll|joke|refresh)\b", re.I)


def _same(a: str, b: str) -> bool:
    a, b = tools._plain(a), tools._plain(b)
    return len(a) > 3 and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.85


# -- the diary -----------------------------------------------------------------------------


def _diary() -> Path:
    return tools.DATA / "mistakes.jsonl"  # the user's own words, like the chat: "Clear chat" empties it, and it's in no backup


def mistakes() -> list[dict]:
    try:
        lines = tools.read_text(_diary()).split("\n")  # not splitlines(): what was said may have other line breaks in it
    except FileNotFoundError:
        return []
    rows = []
    for x in lines:
        with contextlib.suppress(ValueError):  # a line that was cut off by a crash
            rows.append(json.loads(x))
    return rows


def note(what: str, said: str, reply: str = "", meant: str = "") -> None:
    if tools.nothing_kept:
        return
    with tools.files, contextlib.suppress(OSError):  # when it can't be read, it isn't written over either
        rows = [*mistakes(), {"at": round(time.time()), "what": what, "said": tools.private(said), "reply": reply[:200], "meant": tools.private(meant)}]
        tools.write(_diary(), "\n".join(json.dumps(r, ensure_ascii=False) for r in rows[-KEEP:]) + "\n")


def _told() -> str:
    week = [r for r in mistakes() if r["at"] > time.time() - 7 * 86400]
    if not week:
        return "None that I noticed this week."
    words = [tools._plain(r["said"]) for r in week]
    top = max(words, key=words.count)
    if tools._bus:
        tools._bus.emit(type="info", text="📓 This week: " + "; ".join(f"“{r['said']}” ({r['what']}{', meant “' + r['meant'] + '”' if r['meant'] else ''})" for r in week[-12:]))
    return f"{len(week)} this week.{f' Most often: “{top}”, {words.count(top)} times.' if words.count(top) > 1 else ''} They're in my window."


# -- "no, I meant …" -----------------------------------------------------------------------

_MEANT = re.compile(r"\W*(?:(?:(?:no|nope|wrong|not (?:that|this|it)(?: one)?|that'?s (?:wrong|not (?:it|right|what i (?:said|meant|asked(?: for)?))))\b\W+)+i (?:meant|mean|said|wanted|asked (?:for|you to)|was (?:asking for|talking about))|i meant)\b\W+(?:to (?:say )?|you to )?(?!(?:it|so|that|this|what|yes|no)\W*$)(.+)", re.I | re.S)
_WRONG = re.compile(r"\W*(?:no\W+)?(?:that(?:'?s| is| was)? (?:wrong|not (?:right|it|what i (?:said|meant|asked(?: for)?|wanted)))|that did(?:n'?t| not) work|you did(?:n'?t| not) do (?:it|that|anything)|wrong(?: one| app| song)?)\W*", re.I)
_END = re.compile(r"\s(?:on|in|from) \S+(?: \S+)?\W*$", re.I)
_wrong = 0.0  # when he was told it was wrong, and asked what was wanted


def meant(text: str) -> str | None:
    """The whole request the user meant, from "no, I meant Firefox" right after "open Chrome"."""
    global _wrong
    m, fresh, told = _MEANT.fullmatch(text), last and time.time() - last["at"] < 180, time.time() - _wrong < 60
    _wrong = 0.0
    if not fresh or not m and not (told and not tools._NO.match(text) and re.match(steps._VERB, text, re.I)):
        return None
    new, old = (m[1] if m else text).strip(" .!?"), last["said"]
    if not re.match(rf"(?:{steps._VERB}|(?:remind|set|turn|tell|message|call|what|how|who|when|where|is|show|send|add|take|find|make|put|read|give)\b)", new, re.I) and (verb := re.match(rf"\W*(?:please |can you )*({steps._VERB}(?: (?:for|up|on|to))?) ", old, re.I)):
        new = f"{verb[1]} {new}" + (end[0].rstrip(" .!?") if (end := _END.search(old)) and not _END.search(f" {new}") and len(old.split()) > 3 else "")
    note("corrected", old, last["reply"], new)
    _learn(old, new)
    return new


@tools.alone
def _learn(old: str, new: str) -> None:
    """The same correction twice is a lesson. Once could be a slip of the tongue."""
    if tools.nothing_kept:
        return
    rules = tools.lessons()
    if any(r.get("auto") and tools._plain(r["when"]) == tools._plain(old) for r in rules):  # the lesson itself was wrong
        rules = [r for r in rules if not (r.get("auto") and tools._plain(r["when"]) == tools._plain(old))]
        tools._save_lessons(rules)
    alike = [r for r in mistakes() if r["what"] == "corrected" and tools._plain(r["said"]) == tools._plain(old) and tools._plain(r["meant"]) == tools._plain(new)]
    if len(alike) >= 2 and tools.private(old) == old and not tools.taught(old):
        tools._save_lessons([*rules, {"when": old.strip(" .!?")[:80], "do": new[:300], "auto": True}][-40:])
        if tools._bus:
            tools._bus.emit(type="info", text=f"🎓 From now on “{old.strip(' .!?')}” means “{new}”. Say “forget {old.strip(' .!?')}” to drop that.")


# -- undo and why --------------------------------------------------------------------------

_UNDO = re.compile(r"(?:undo|reverse|revert) (?:that|it|this|(?:what you|the last thing you) (?:just )?did|(?:the|your) last (?:thing|action|one|change))|(?:put|change|turn) (?:it|that) back(?: (?:how|the way|to (?:how|the way|what)) it was)?|take (?:that|it) back", re.I)
_WHY = re.compile(r"why did you (?:just )?(?:do|say|open|close|play|pause|search|stop|click|press|type|send|turn|go|switch|mute|ask)\b.*|what did you (?:just )?do|why(?: that| did that happen)?|what made you do (?:that|it|this)", re.I)
_DIARY = re.compile(r"(?:show|read|tell|open|what(?:'s| is| are|s)?)(?: me)?(?: in)? (?:your|the|my) (?:mistakes?(?: diary)?|diary)(?: (?:this week|today))?|what (?:mistakes did you make|did you get wrong)(?: (?:this week|today))?", re.I)


_TODAY = re.compile(r"(?:what|show me what|tell me what) (?:have you|did you|you|did we|have we) (?:get )?(?:do|done|did)(?: for me)?(?: so far)? today(?: so far)?|(?:show|open)(?: me)? (?:today'?s? (?:page|log|summary)|what you did today)", re.I)


def _day() -> str:
    from atlas import chatlog

    rows = chatlog.today()[:-1]  # without this question
    if not rows:
        return "Nothing yet today."
    if tools._bus:
        tools._bus.emit(type="today")
    wrong = sum(r["wrong"] for r in rows)
    return f"{len(rows)} thing{'s' * (len(rows) > 1)} today{f', and {wrong} went wrong' if wrong else ', and nothing went wrong'}. The list is in my window."


def undo() -> str | None:
    """Put back what the last request changed. None = there was nothing of his to undo."""
    if not last or time.time() - last["at"] > 600 or not last["used"]:
        return None
    if not last["back"] and not last["files"]:
        return None if last["used"] <= {"everyday", "control_screen", "keys"} else "I can't undo that one."
    if any((p.read_bytes() if p.exists() else None) != after for p, (_, after) in last["files"].items()):
        return "I can't undo that: it has changed since."
    said = [text for text, do in reversed(last["back"]) if (do() or True)]
    for p, (before, _) in last["files"].items():
        if before is None:
            p.unlink()
        else:
            tools.write_json(p, json.loads(before))
    if last["files"]:
        from atlas import clock

        with clock._lock:
            clock._lock.notify_all()  # a reminder that came back, or went
        if tools._bus:
            tools._bus.emit(type="reminders")
        said.append("It's as it was before.")
    last["back"], last["files"] = [], {}
    return " ".join(said)


def why() -> str:
    if not last:
        return "I haven't done anything yet."
    took = f", and took it as “{last['took']}”" if tools._plain(last["took"]) != tools._plain(last["said"]) else ""
    return f"I heard “{last['said'].strip(' .')}”{took}. {last['how']} {'It ended with' if last['used'] else 'I answered'}: {last['reply'][:160] or 'nothing'}"


def answer(text: str) -> str | None:
    """A request about what he did before. None = it's about something else."""
    global _wrong
    t = re.sub(r"^\W*(?:(?:please|can you|could you|atlas|now|ok(?:ay)?)\W+)*|\W*(?:please)?\W*$", "", text, flags=re.I)
    if _UNDO.fullmatch(t):
        return undo()
    if _WHY.fullmatch(t) and last:
        return why()
    if _TODAY.fullmatch(t):
        return _day()
    if _DIARY.fullmatch(t):
        return _told()
    if _WRONG.fullmatch(text) and last and time.time() - last["at"] < 180:
        note("wrong", last["said"], last["reply"])
        _wrong = time.time()
        return "I'm sorry. What did you want?"
    return None
