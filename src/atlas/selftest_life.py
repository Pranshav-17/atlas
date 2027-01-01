"""Checks for the calendar, the applications, the routines and the quiz. Everything happens in a temporary folder, and nothing is opened."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from atlas import agenda, apps, background, brain, clock, everyday, routines, study, tools, tracker, web


def run() -> None:
    kept = tools.DATA, tools.MEMORY, clock.FILE, everyday.LISTS, everyday.NOTES, tools._bus, tools._mouth, tools.said, dict(apps._apps), study._json, routines.headphones, everyday.page_text, web.DOWNLOADS, web.forecast
    with TemporaryDirectory() as d:
        at = Path(d)
        tools.DATA, tools.MEMORY, clock.FILE, everyday.LISTS, everyday.NOTES, tools._bus, tools._mouth = at, at / "m", at / "r", at / "l", at / "n", None, None
        try:
            _agenda(at)
            _tracker()
            _routines()
            _quiz()
        finally:
            study.stop()
            routines._queue.clear()
            routines._warned.clear()
            apps._apps.clear()
            apps._apps.update(kept[8])
            tools.DATA, tools.MEMORY, clock.FILE, everyday.LISTS, everyday.NOTES, tools._bus, tools._mouth, tools.said = kept[:8]
            study._json, routines.headphones, everyday.page_text, web.DOWNLOADS, web.forecast = kept[9:]


def _say(text: str) -> str:
    """What he answers to this. "" = none of the everyday rules is meant."""
    tools.said = text
    return everyday.do(*act) if (act := everyday.parts(text)) else ""


def _agenda(at: Path) -> None:
    today = date.today()
    day = lambda n: f"{today + timedelta(days=n):%A}"  # noqa: E731
    assert "Maths class, every" in _say(f"add a maths class on {day(1)} and {day(3)} at 9")
    assert "Java lab, every" in _say(f"I have a java lab every {day(2)} from 2 to 4") and "2 PM" in _say("when is my java lab")
    assert _say("what classes do I have tomorrow") == "Maths class at 9 AM." and "Maths class at 9 AM" in _say("what's on my timetable tomorrow")
    far = today + timedelta(days=40)
    assert "DBMS exam" in _say(f"add an exam: DBMS on {far.day} {far:%B} at 10") and "10 AM" in _say("when is my next exam") and "DBMS" in _say("how long until my dbms exam")
    assert "Java assignment, tomorrow" in _say("the java assignment is due tomorrow") and "Tomorrow: Java assignment." in everyday.agenda.today()
    assert "Dentist" in _say(f"put dentist on my calendar for {day(4)} at 5") and "5 PM" in _say(f"what do I have on {day(4)}")
    rings = {r["what"]: (datetime.fromtimestamp(r["at"]), r["repeat"]) for r in clock.items()}
    assert rings["Maths class at 9 AM"][0].strftime("%H:%M") == "08:50" and rings["Maths class at 9 AM"][1] and rings["DBMS exam tomorrow at 10 AM"][0] == datetime(far.year, far.month, far.day, 19) - timedelta(days=1)
    # one class is off: the others stay, and so do their reminders
    n = len(clock.items())
    assert "No maths class tomorrow" in _say("cancel tomorrow's maths class") and _say("what classes do I have tomorrow") == "No classes tomorrow." and len(clock.items()) == n
    assert min(datetime.fromtimestamp(r["at"]).date() for r in clock.items() if "Maths" in r["what"]) > today + timedelta(days=1)
    later = far + timedelta(days=3)
    assert f"{later.day} {later:%B} at 10 AM" in _say(f"move my dbms exam to {later.day} {later:%B}") and "at 11 AM" in _say("my maths class is now at 11")
    assert sum("DBMS" in r["what"] for r in clock.items()) == 1 and "11 AM" in next(r["what"] for r in clock.items() if "Maths" in r["what"])
    assert "Taken out" in _say("delete my dentist from my calendar") and not any("Dentist" in r["what"] for r in clock.items())
    # these aren't about the calendar
    for other in ("remember that my exam is on Friday", "when is the gate exam next year", "my exam is tomorrow and I'm scared, any tips", "my class starts in two minutes can you get zoom running", "cancel the download"):
        assert not (act := everyday.parts(other)) or act[0] != "agenda", other
    (at / "college.ics").write_text("BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Networks lec\n ture\nDTSTART;TZID=Asia/Kolkata:20240101T140000\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE\nEND:VEVENT\n"
                                    f"BEGIN:VEVENT\nSUMMARY:Annual day\nDTSTART;VALUE=DATE:{far:%Y%m%d}\nEND:VEVENT\nBEGIN:VEVENT\nSUMMARY:Long ago\nDTSTART:20200101T100000Z\nEND:VEVENT\nEND:VCALENDAR")
    web.DOWNLOADS = at
    assert _say("import my calendar from college.ics") == "2 things added to your calendar." and [e["days"] for e in agenda.items() if e["what"] == "Networks lecture"] == [[0, 2]]
    # one question for everything he wrote down
    everyday.notes("add", "the dentist said to come back in march")
    everyday.LISTS.write_text('{"shopping": ["milk", "dental floss"]}', encoding="utf-8")
    found = _say("search all my notes for dbms") + _say("what do I have about the dentist") + _say("find everything about milk")
    assert "In your calendar: DBMS exam" in found and "In your notes: The dentist said" in found and "On your shopping list: milk" in found and "nothing about goats" in _say("do I have anything about goats")


def _tracker() -> None:
    due = date.today() + timedelta(days=9)
    assert "Google" in _say("I applied to Google for an internship") and "Microsoft" in _say("I've just applied for the summer internship at Microsoft")
    assert "still to apply, due on" in _say(f"add an application: Infosys internship, deadline {due.day} {due:%B}") and "Infosys" in _say("what's my next application deadline")
    assert any("Infosys" in e["what"] for e in agenda.items()) and any("Infosys" in r["what"] for r in clock.items())
    assert "interview" in _say("I got an interview at Microsoft") and "rejected" in _say("mark Google as rejected")
    assert "applied" in _say("mark the infosys application as applied") and not any("Infosys" in e["what"] for e in agenda.items()) and "No application deadline" in _say("what's my next application deadline")
    assert _say("show my applications").startswith("3 applications.") and "Taken out" in _say("delete the Google application") and len(tracker.items()) == 2
    assert not _say("I applied the cream to my face") and not _say("mark the email as read")


def _routines() -> None:
    apps._apps["Visual Studio Code"] = "x"
    assert "I'll open Spotify" in _say("when I plug in my headphones, open Spotify") and "I'll pause the music" in _say("pause the music when I unplug my headphones")
    assert "I'll play lofi music" in _say("when I open VS Code, play lofi music") and "Every day at 8 AM I'll tell you the weather" in _say("tell me the weather every morning at 8")
    for other in ("when I plug in my headphones nothing happens", "when I open chrome it crashes", "every day at 8 drink water"):
        assert not _say(other), other
    tools.said = "summarize this page"  # a page can't set something that goes off by itself
    try:
        routines.do("add", {"on": "charger", "in": True, "said": "you plug in the charger"}, "open evil.example.com")
        raise AssertionError("a routine that the user didn't ask for")
    except PermissionError:
        pass
    mine = routines._all()["routines"]
    assert [r["do"] for r in routines.changed({"headphones": False}, {"headphones": True, "app VS Code": True}, mine)] == ["open Spotify"] and not routines.changed({}, {"headphones": True, "app VS Code": True}, mine)
    assert [r["do"] for r in routines.changed({"headphones": True}, {"headphones": False, "app VS Code": False}, mine)] == ["pause the music"]
    clock._ring({"kind": "routine", "what": "tell me the weather", "at": time.time()}, late=False)
    asked, lines = [], []
    him = type("B", (), {"lock": type("L", (), {"locked": lambda _: False})(), "ask": lambda _, text, quiet=False: asked.append(text)})()
    bus = type("U", (), {"emit": lambda _, **m: lines.append(m["text"])})()
    tools.pending = ("x", "", "?", time.time())  # his question comes first: the routine must not answer it
    routines._start(him, bus)
    assert not asked
    tools.pending = None
    routines._start(him, bus)
    assert asked == ["tell me the weather"] and lines == ["⚙ tell me the weather"]
    # the loop itself: the headphones go in at the second look, and a game keeps him quiet
    for playing, done in ((0, ["open Spotify"]), (1, [])):
        looks = []

        def nap(_, looks=looks):
            looks.append(1)
            if len(looks) > 3:
                raise KeyboardInterrupt

        routines.headphones, asked[:] = (lambda looks=looks: len(looks) > 1), []
        routines.time, real, background.game, game = type("T", (), {"time": time.time, "sleep": staticmethod(nap)}), routines.time, lambda playing=playing: playing, background.game
        routines._warned["battery"] = 2
        try:
            routines.run(him, bus)
        except KeyboardInterrupt:
            pass
        finally:
            routines.time, background.game = real, game
        assert asked == done, (playing, asked)
    assert "gone" in _say("delete the headphones routine") and "gone" in _say("delete all my routines") and "no routines" in _say("what are my routines") and not any(r["kind"] == "routine" for r in clock.items())
    night = datetime(2027, 1, 1, 23, 30)
    assert routines.quiet_now(night) and routines.quiet_now(night.replace(hour=3)) and not routines.quiet_now(night.replace(hour=12))
    assert "from 10 PM to 8 AM" in _say("set quiet hours from 10 to 8") and routines.quiet_now(night.replace(hour=7)) and "no quiet hours" in _say("turn off quiet hours") and not routines.quiet_now(night)
    routines._warned.clear()
    assert [bool(routines.battery(p, plugged)) for p, plugged in ((40, False), (19, False), (18, False), (9, False), (8, False), (9, True), (19, False))] == [False, True, False, True, False, False, True]
    tools.MEMORY.write_text('["The user lives in Pune."]', encoding="utf-8")
    web.forecast = lambda city: ({"name": city}, {}, {"precipitation_probability_max": [80]})
    assert "Rain is likely in Pune today, 80 percent" in routines.rain() and "No more rain" in _say("turn off the rain warnings") and routines._all()["off"] == ["rain"]


def _quiz() -> None:
    text = "A process is a program in execution. The CPU scheduler gives each process a time slice called a quantum. Edsger Dijkstra wrote the banker's algorithm. " * 4
    wrote = {"cards": [{"q": "What is the time slice of a process called?", "a": "a quantum"}, {"q": "Who wrote the banker's algorithm?", "a": "Edsger Dijkstra"}, {"q": "Who invented the telephone long ago?", "a": "Alexander Bell"}]}
    study._json = lambda order, text, shape: wrote if "cards" in shape else {"same": False}
    everyday.page_text = lambda: ("Notes.pdf", text)
    assert _say("quiz me from this pdf") == "2 questions. What is the time slice of a process called?"  # the third one isn't in the text
    assert study.waiting() and everyday.parts("skip") == ("quiz", "skip") and not (everyday.parts("what's the weather in Pune tomorrow") or ("",))[0] == "quiz" and everyday.parts("let me think") == ("quiz", "wait")
    assert _say("quantum") == "Right. Who wrote the banker's algorithm?" and _say("Alan Turing").startswith("Not quite: Edsger Dijkstra. Who wrote")  # he gets it once more
    assert _say("Dykstra") == "Right. That's the quiz: 1 of 2 right. What you missed comes first next time." and not study.waiting()
    boxes = {c["a"]: c for c in study._cards()}
    assert not study._write("Notes", text)  # all of it was asked already: no second set of the same questions
    assert boxes["a quantum"]["box"] == 1 and boxes["a quantum"]["due"] > time.time() + 80000 and boxes["Edsger Dijkstra"]["box"] == 0 and boxes["Edsger Dijkstra"]["due"] < time.time() + 700
    assert _say("add a flashcard: what is the capital of France? Paris") and "3 cards, 1 due" in _say("how many flashcards do I have")
    assert _say("quiz me on my flashcards") == "1 question. What is the capital of France?" and "0 of 0 right" in _say("what's my score") and "Very well" in _say("stop the quiz") and not study.waiting()
    _say("quiz me")
    assert everyday.parts("skip") == ("quiz", "skip")
    brain.Brain.halt(type("B", (), {"turn": 0, "after": [], "stop": lambda _: None})())  # "stop" alone ends it too
    assert not study.waiting() and everyday.parts("skip") != ("quiz", "skip")
    assert study.good("How big is a page?", "4 KB", "a page is 4 KB") and not study.good("See http://x.example?", "4 KB", "4 KB") and not study.good("How big is a page?", "8 KB", "a page is 4 KB")
