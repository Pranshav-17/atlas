"""The conversation, kept on this PC, so it's already there when his window opens."""

from __future__ import annotations

import contextlib
import json
import re
import time
from datetime import datetime

from atlas import tools

FILE = tools.DATA / "chat.jsonl"
KEEP = 2000  # messages, about 300 KB
_lock = tools.files  # "Clear chat" takes the diary of mistakes with it
_hide = False  # the request was about notifications: other people's words, sometimes with codes in them


def load(most: int) -> list[dict]:
    """The latest messages, oldest first."""
    try:
        with _lock:
            lines = tools.read_text(FILE).rstrip("\n").split("\n")  # not splitlines(): a message may have other line breaks in it
            if len(lines) > KEEP + 200:
                lines = lines[-KEEP:]
                tools.write(FILE, "\n".join(lines) + "\n")
    except OSError:
        return []
    out = []
    for line in lines[-most:]:
        with contextlib.suppress(ValueError, TypeError, KeyError):  # a line that was cut off by a crash
            m = json.loads(line)
            out.append({"type": {"user": "user", "atlas": "atlas"}[m["type"]], "text": str(m["text"]), "at": float(m["at"])})
    return out


def save(ev: dict) -> None:
    global _hide
    if ev["type"] == "user":
        _hide = bool(re.search(r"\bnotif", ev["text"], re.I))
    elif _hide:
        ev = ev | {"text": "(What was in your notifications isn't saved.) "}
    with _lock, contextlib.suppress(OSError), FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def find(words: str) -> list[dict]:
    """The messages with all these words in them, oldest first."""
    want = words.lower().split()
    return [] if tools.guest or not want else [m for m in load(KEEP) if all(w in m["text"].lower() for w in want)][-100:]


def _pairs(since: float) -> list[dict]:
    """Each request with its whole answer. He answers in sentences, and each is a message."""
    rows = []
    for m in load(KEEP):
        if m["type"] == "user":
            rows.append({"at": m["at"], "said": m["text"], "reply": ""})
        elif rows:
            rows[-1]["reply"] += m["text"]
    return [{**r, "reply": r["reply"].strip()} for r in rows if r["at"] >= since]


def today() -> list[dict]:
    """What was asked since midnight, what came of it, and whether that went wrong."""
    from atlas import past, steps

    if tools.guest:
        return []
    start = datetime.now().replace(hour=0, minute=0, second=0).timestamp()
    bad = {r["said"] for r in past.mistakes() if r["at"] >= start}
    return [{**r, "wrong": bool(steps.FAILED.match(r["reply"])) or tools.private(r["said"]) in bad} for r in _pairs(start)]


# Not for a button: what goes to someone, what's put away, deleted or switched off, and what only made sense at that moment.
_ONCE = re.compile(r"\b(?:tell|messag\w*|text|whats ?app|send|share|call|reply|write|type|note|remember|remind|say|list|delete|remove|forget|buy|pay|download|shut|restart|quit|off|it|this|that|yes|no|again|undo|first|second|next|last)\b", re.I)
_used: tuple[float, dict] = (0.0, {})


def used() -> dict[str, tuple[int, str]]:
    """What worked in the last month, and how often: plain words -> (times, as it was said)."""
    from atlas import steps

    global _used
    try:
        changed = FILE.stat().st_mtime
    except OSError:
        return {}
    if changed != _used[0]:
        out: dict[str, tuple[int, str]] = {}
        for r in _pairs(time.time() - 30 * 86400):
            if not steps.FAILED.match(r["reply"]):
                key = tools._plain(r["said"])
                out[key] = out.get(key, (0, ""))[0] + 1, r["said"].strip(" .!?")
        _used = changed, out
    return _used[1]


def clear() -> None:
    with _lock:
        FILE.unlink(missing_ok=True)
        FILE.with_name("mistakes.jsonl").unlink(missing_ok=True)
