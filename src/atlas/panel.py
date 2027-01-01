"""What his window and the phone page show beside the conversation: reminders, lists, notes, settings, and what he can do."""

from __future__ import annotations

import datetime

from atlas import __version__, background, buddy, chatlog, clock, everyday, tools, whose

mode = None  # switches private and guest mode: set by the app

# Shown under "What I can do". The self-test makes sure he understands every one of them.
HELP = [
    ("Apps and windows", ["open Spotify", "close Chrome", "put Chrome on the left and Spotify on the right", "minimize everything", "switch to Chrome", "what apps are open", "show me the desktop"]),
    ("Browser", ["open an incognito window", "search for running shoes on Amazon", "reopen the last tab", "summarize this page", "translate this page to Hindi", "scroll down"]),
    ("Videos and music", ["play Kesariya on Spotify", "play Modern Family season 10 episode 5 on Hotstar", "skip the intro", "play it at 1.5 speed", "full screen", "turn on the subtitles", "what song is this", "set the volume to 40 percent"]),
    ("Screen", ["what's on my screen", "click on Library", "type hello world", "take a screenshot", "show my screenshots", "record my screen"]),
    ("Time", ["remind me at 6 pm to call mom", "set a timer for 10 minutes", "wake me up at 7", "start a pomodoro", "what are my reminders", "how many days until 14 February", "what time is it in London"]),
    ("Lists and notes", ["add milk and eggs to my shopping list", "what's on my to-do list", "take a note, the keys are in the drawer", "read my notes"]),
    ("Your day", ["add a maths class on Monday and Wednesday at 9", "add an exam: DBMS on 5 February at 10", "what's on my calendar tomorrow", "when is my next exam", "I applied to Acme for an internship", "show my applications",
                  "search all my notes for passport", "when I plug in my headphones, open Spotify", "every day at 8 am, open Gmail", "set quiet hours from 11 pm to 7 am"]),
    ("Quizzes", ["quiz me from this pdf", "add a flashcard: what is the capital of France? Paris", "quiz me on my flashcards"]),
    ("Selected or copied text", ["fix the grammar of the selected text", "explain the selected text", "make the selected text formal", "translate the selected text to Gujarati", "read what I copied"]),
    ("Sums and facts", ["what is 424 out of 600 as a percentage", "convert 10 miles to kilometres", "100 dollars in rupees", "what's the weather in Mumbai", "give me the news headlines", "my morning briefing"]),
    ("Files", ["open the latest download", "summarize this pdf", "find the file named resume", "read the pdf called physics notes", "create a folder called Projects on the desktop", "download a picture of a lion"]),
    ("Games", ["open my Steam library", "what games do I have", "learn Geometry Dash", "learn to play the game", "play the game you learned"]),
    ("The laptop", ["how much battery do I have left", "what's slowing down my laptop", "how much storage do I have left", "turn on dark mode", "turn on bluetooth", "lock my laptop", "keep the laptop awake"]),
    ("WhatsApp", ["who messaged me", "tell Sam I'm late", "send Sam the latest screenshot"]),
    ("Your phone", ["ring my phone", "open YouTube on my phone", "what's my phone's battery", "show me my phone", "send this file to my phone", "send what I copied to my phone", "tell me who's calling"]),
    ("Teach him", ["when I say study time, start a pomodoro", "remember that my exam is on Friday", "forget about my exam"]),
    ("Himself", ["learn my voice", "only listen to me", "listen to everyone", "stop listening", "hide the desk buddy", "start with windows", "close yourself"]),
    ("Put it right", ["undo that", "no, I meant Firefox", "why did you do that", "say that again", "speak slower", "what did you do today", "show me your mistakes"]),
    ("Private", ["private mode", "guest mode", "back to normal"]),
]


# The buttons on the left: what each one says.
QUICK = [("Briefing", "give me my morning briefing"), ("News", "give me the news headlines"), ("Screenshot", "take a screenshot"), ("Read screen", "what's on my screen"), ("Sum up page", "summarize this page"),
         ("What's playing", "what song is this"), ("Study round", "start a pomodoro"), ("10 min timer", "set a timer for 10 minutes"), ("Last download", "open the latest download"), ("Why slow?", "what's slowing down my laptop")]


def quick() -> list[tuple[str, str]]:
    """What the user really asks for comes first, also what has no button yet."""
    used = chatlog.used()
    often = lambda say: used.get(tools._plain(say), (0, ""))[0]  # noqa: E731
    fixed = {tools._plain(say) for _, say in QUICK}
    own = [said for text, (n, said) in used.items() if n >= 3 and text not in fixed and 2 <= len(text.split()) <= 5 and len(said) <= 28 and not chatlog._ONCE.search(said)]
    own = [(said[:1].upper() + said[1:], said) for said in sorted(own, key=often, reverse=True)[:3]]
    return sorted([*own, *QUICK], key=lambda b: -often(b[1]))[:10]


def _next(r: dict) -> dict:
    at = datetime.datetime.fromtimestamp(r["at"])
    what = r["what"] if at.date() == datetime.date.today() else r["what"].replace(" tomorrow", f" on {at + datetime.timedelta(days=1):%#d %B}")  # it's worded for the evening it's said
    return {"id": r["id"], "kind": r["kind"], "what": what if r.get("agenda") else r["what"], "at": r["at"], "when": clock.moment(at), "repeat": r.get("repeat", "")}


def show(ears, phone: bool = False) -> dict:
    if tools.guest:
        return {"next": [], "lists": {}, "notes": [], "read": {}, "name": "", "facts": [], "lessons": [], "help": HELP, "quick": QUICK, "settings": _settings(ears)}
    out = {"next": [_next(r) for r in clock.items() if r["kind"] != "class" or r["at"] < datetime.datetime.now().timestamp() + 86400], "lists": everyday._load(everyday.LISTS, {}), "notes": [n["text"] for n in everyday._load(everyday.NOTES, [])]}
    if not phone:  # what he knows about the user stays on the PC
        out |= {"read": ears.reading(), "name": tools.user_name(), "facts": tools.facts(), "help": HELP, "quick": quick(),
                "lessons": [f"“{r['when']}”: {'what you showed me' if r.get('steps') else r['do']}" if r["when"] else r["do"] for r in tools.lessons()],
                "settings": _settings(ears)}
    return out


def _settings(ears) -> dict:
    return {"version": __version__, "mic": not ears.muted, "mine": whose.only_mine(), "buddy": not buddy.HIDDEN.exists(), "startup": background.starts(), "reachable": not everyday.REACH.exists(),
            "tick": tools.setting("tick", True), "night": tools.setting("night", True), "light": tools.setting("light", False), "mode": "guest" if tools.guest else "private" if tools.nothing_kept else ""}


def _without(items: list, at: int, was: str, text=lambda x: x) -> list:
    """The list without this one. `was` is what the window showed there: it may have changed meanwhile."""
    return items[:at] + items[at + 1:] if 0 <= at < len(items) and text(items[at]) == was else items


def change(ears, what: str, on: bool = False, at: int = -1, was: str = "", name: str = "") -> None:
    """A click in the window."""
    if tools.guest and what not in ("mode", "mic", "buddy"):
        return
    if what == "mode" and name in ("private", "guest", ""):
        mode(name)
    elif what in ("tick", "night", "light"):
        tools.set_setting(what, on)
    elif what == "look":  # a private window forgets, so it's kept with his settings
        tools.set_setting("look", name)
    elif what == "mic":
        ears.wake() if on else ears.mute()
    elif what == "buddy":
        buddy.HIDDEN.unlink(missing_ok=True) if on else buddy.HIDDEN.touch()
    elif what == "startup":
        background.start_up(on)
    elif what == "reachable":
        everyday.reachable(on)
    elif what == "mine":
        ears.only(on)
    elif what == "learn" and on:
        ears.learn()
    elif what == "learn":
        ears.lesson = None
    elif what == "chat":
        tools._bus.forget()
    elif what == "next":
        clock.remove(lambda r: r["id"] == at)
    elif what == "item":
        with tools.files:
            all_ = everyday._load(everyday.LISTS, {})
            tools.write_json(everyday.LISTS, all_ | {name: _without(all_.get(name, []), at, was)})
    elif what == "add":
        everyday.lists("add", name, was)
    elif what == "note":
        with tools.files:
            tools.write_json(everyday.NOTES, _without(everyday._load(everyday.NOTES, []), at, was, lambda n: n["text"]))
    elif what == "fact":
        with tools.files:
            tools._save(_without(tools.facts(), at, was))
    elif what == "lesson" and 0 <= at < len(tools.lessons()):
        with tools.files:
            tools._save_lessons([r for i, r in enumerate(tools.lessons()) if i != at])
