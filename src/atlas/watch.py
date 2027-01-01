"""Learning by watching: the user does something once, and he can do it again when it's asked for by name.

Kept are the names of the buttons that were pressed and what was in a text field afterwards, on this PC only. No keys are
recorded, and nothing from password or card fields. Doing it again goes through the same checks as any other request:
sending, buying and deleting still need a yes."""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
from urllib.parse import urlsplit

from atlas import apps, hands, tools

log = logging.getLogger("atlas.watch")
_START = re.compile(r"(?:ok(?:ay)? |now |so )*(?:watch me(?! before)|watch carefully how i|let me (?:show|teach) you how(?: to| i)?|let me teach you|i(?:'ll| will)? (?:show|teach) you how (?:to|i)|"
                    r"learn from me how (?:to|i))(?: (?:do|doing) (?=\w+ ))? ?(.*)", re.I)
_END = re.compile(r"(?:(?:ok(?:ay)?|and|now)[ ,]+)*(?:(?:i'?m |all |we'?re )?(?:done|finished)|that'?s (?:it|all|how(?: (?:you|to|i) do (?:it|that))?)|(?:stop|finish|end) (?:watching|recording|learning)|save (?:it|that))(?: now)?", re.I)
MOST = 300  # seconds

now: Watcher | None = None


class Watcher(threading.Thread):
    def __init__(self, name: str):
        super().__init__(daemon=True)
        self.name_, self.steps, self.missed, self.secret, self.at, self.over = name, [], 0, False, (0, 0), threading.Event()

    def run(self) -> None:
        try:
            hands.u32.SetThreadDpiAwarenessContext(hands.ctypes.c_void_p(-4))
            self._watch()
        except Exception:
            log.exception("watching stopped")

    def _watch(self) -> None:
        down, looked, start = True, 0.0, time.time()
        hands.u32.GetAsyncKeyState(1)
        while not self.over.is_set() and time.time() - start < MOST:
            state = hands.u32.GetAsyncKeyState(1)  # its lowest bit is a click that was over before we looked
            pressed = bool(state & 0x8000)
            if (pressed or state & 1) and not down:
                self._read()
                self._pressed()
            elif self.steps and self.steps[-1][0] == "type":
                if hands.u32.GetAsyncKeyState(13) & 0x8000:
                    if not self.steps[-1][3]:
                        self._read()  # the last letters
                    self.steps[-1][3] = True
                elif time.time() - looked > 0.3 and not self.steps[-1][3]:
                    looked = time.time()
                    self._read()
            down = pressed
            time.sleep(0.012)

    def _read(self) -> None:
        """What's in the text field that was pressed last. Only in that one: Tab may have led to a card number."""
        if self.steps and self.steps[-1][0] == "type" and not self.steps[-1][3]:
            _, uia = hands._uia()
            with contextlib.suppress(hands.COMError, ValueError):
                e = uia.GetFocusedElement()
                b, (x, y) = e.CurrentBoundingRectangle, self.at
                if e.CurrentIsPassword or hands._SECRET.search(e.CurrentName or "") or hands.barred(hands.front()):
                    self.secret = True
                elif e.CurrentControlType in (50003, 50004) and b.left <= x <= b.right and b.top <= y <= b.bottom and (text := hands.typed().strip()):
                    if re.fullmatch(r"(?:\d[ -]?){12,}", text):  # a card, an account or an ID
                        self.secret, text = True, ""
                    self.steps[-1][2] = (text.split("?")[0] if re.match(r"(?:https?://|[\w-]+\.)\S+$", text) else text)[:500]

    def _pressed(self) -> None:
        h = hands.host(hands.u32.GetAncestor(hands.u32.WindowFromPoint(hands.w.POINT(*hands._cursor())), 2))
        exe = hands._exe(h)
        if not h or hands._own(h) or hands.barred(h):
            return
        spot = hands._cursor()
        el = hands.under()
        where = _place(h, exe)
        if where and where != next((s[1] for s in reversed(self.steps) if s[0] == "open"), ""):
            self.steps.append(["open", where])
        if el and hands._SECRET.search(el["name"]):
            self.secret = True
        elif not el or not el["name"] or hands._THIS.fullmatch(el["name"]):
            self.missed += 1
            self.at = (-1, -1)  # what's typed now isn't the text of the field before
        elif el["kind"] == "text field":
            self.at = spot
            self.steps.append(["type", el["name"], "", False])
        else:
            self.steps.append(["press", el["name"]])
        if tools._bus and self.steps:
            tools._bus.emit(type="info", text=f"👀 {say(self.steps[-1])}")


def _place(h: int, exe: str) -> str:
    """The app or the page, as open() takes it."""
    if exe in hands.BROWSERS:
        url = hands.address(h, "")
        at = urlsplit(url if "://" in url else f"https://{url}") if url else None
        return f"{at.scheme}://{at.netloc}{at.path}" if at else ""  # what's after the "?" can be private, and is often old
    title = next((t for x, t, _ in apps._windows() if x == h), [""])
    return apps.exact(title[-1]) or apps.exact(exe.removesuffix(".exe")) or ""


def say(step: list) -> str:
    return {"open": "open {1}", "press": "press “{1}”", "type": "fill in “{1}”"}[step[0]].format(*step)


def tidy(steps: list[list]) -> list[list]:
    """Without the fields that were only passed through, and pages that were only passed on the way to the next one."""
    kept = [["press", s[1]] if s[0] == "type" and not s[2] else s for s in steps]
    out = []
    for s in kept:
        if s[0] == "open" and s[1].startswith("http") and out and out[-1][0] != "open" and any(x[0] == "open" and x[1].startswith("http") for x in out):
            continue  # the button that was pressed leads there
        out.append(s)
    return out


def heard(text: str) -> str | None:
    """The reply when this is about being shown something, else None."""
    global now
    text = text.strip(" .!?")
    if now and _END.fullmatch(text):
        done, now = now, None
        late = "I stopped watching after five minutes, so this is only what I saw until then. " if not done.is_alive() else ""
        done.over.set()
        done.join(3)
        done._read() if done.steps else None
        steps = tidy(done.steps)
        if not any(s[0] != "open" for s in steps):
            return "I saw nothing I could repeat, so I learned nothing." + (" What you pressed has no names I can read." if done.missed else "")
        with tools.files:
            known = [r for r in tools.lessons() if tools._plain(r["when"]) != tools._plain(done.name_)]
            tools._save_lessons([*known, {"when": done.name_, "do": "the steps they showed you", "steps": steps}][-40:])
        gaps = f" {done.missed} of your clicks had no name, so I can't repeat those." if done.missed else ""
        return (f"{late}Learned “{done.name_}”: {len(steps)} step{'s' * (len(steps) > 1)}.{gaps}" + (" I left out the password." if done.secret else ""))
    if m := _START.fullmatch(text):
        name = apps._AFTER.sub("", m[1]).strip(" .,")
        if not name or re.fullmatch(r"(?:this|that|it|something|do (?:this|that|it|something))", name, re.I):
            return "What shall I call it? Say “watch me”, and then its name."
        if now:
            now.over.set()
        now = Watcher(name[:80])
        now.start()
        return "I'm watching. Say “done” when you've finished."
    return None


def routine(text: str) -> list[list] | None:
    """The steps the user showed for this request."""
    said = tools._plain(re.sub(r"^(?:do|run|repeat) (?=.)", "", apps._AFTER.sub("", apps._POLITE.sub("", text)).strip(" .!?"), flags=re.I))
    return next((r["steps"] for r in tools.lessons() if r.get("steps") and said in (tools._plain(r["when"]), tools._plain("the " + r["when"]))), None)


def do(step: list) -> str:
    """One step again. The checks before pressing are the usual ones."""
    if step[0] == "open":
        return tools.open_page(step[1], "", "the page") if step[1].startswith("http") else tools.open_app(step[1])
    if step[0] == "press":
        return hands.control(f"Click {step[1]}", rest=[])
    return hands.control(f"Fill in {step[1]}", rest=[], first={"action": "type", "id": 0, "text": step[2], "enter": step[3], "name": step[1][:60],
                                                             "kind": "text field", "box": [0, 0, 0, 0], "thought": "as shown"})
