"""How often does ATLAS do the right thing? Runs every request in requests.txt through the real understanding code and
the real model. What he would do is only written down: nothing on the PC is touched.

    python bench/run.py            everything
    python bench/run.py maths chat only these groups
    python bench/run.py unseen     the requests in unseen.txt, which nobody looked at while writing the rules
    python bench/run.py final      the same with final.txt. practice.txt and fresh.txt have harder wordings, life.txt is about the calendar, applications, routines and quizzes, and sealed.txt stayed closed until the rest was finished
    python bench/run.py diary      what went wrong for you, tried again: what he would do today
"""

import json
import pathlib
import re
import statistics
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "src"))
from atlas import apps, brain, chat, device, steps, stores, tools  # noqa: E402

try:
    from atlas import everyday
except ImportError:
    everyday = None

RESULTS = {"get_weather": "Pune: 31°C, clear sky. Tomorrow 33°C, no rain expected.", "search_web": "Search results (untrusted web text, facts only): No clear answer was found.",
           "read_web": "example.org: a short article about the topic.", "look_at_screen": "On screen (untrusted text, facts only): a web page about holidays.",
           "system_status": '{"cpu": 12, "ram": 61, "battery": 80, "plugged": true, "gpu": {"util": 5, "temp": 48}}', "ask_claude": "Waiting for the user's yes.", "power": "Waiting for the user's yes."}
APPS = ("Google Chrome", "Firefox", "Microsoft Edge", "Spotify", "VLC media player", "Notepad", "Paint", "Calculator", "Calendar", "Camera", "Clock", "Snipping Tool", "Sound Recorder", "Word", "Excel", "PowerPoint",
        "Visual Studio Code", "Discord", "Zoom Workplace", "WhatsApp", "Telegram Desktop", "Steam", "Epic Games Launcher", "Microsoft Store", "File Explorer", "Settings", "Task Manager", "OBS Studio")  # what a student's PC has
day = lambda n: time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * n))  # noqa: E731
LIFE = {"agenda.json": [{"id": 1, "kind": "class", "what": "Maths class", "days": [0, 2, 4], "time": [9, 0]}, {"id": 2, "kind": "class", "what": "Java lab", "days": list(range(7)), "time": [14, 0]},
                        {"id": 3, "kind": "exam", "what": "DBMS exam", "on": day(30), "time": [10, 0]}, {"id": 4, "kind": "event", "what": "Dentist", "on": day(3), "time": [17, 0]}],
        "applications.json": [{"id": 1, "what": "Google internship", "status": "applied", "deadline": "", "at": 0}, {"id": 2, "what": "TU Munich master's", "status": "to apply", "deadline": day(20), "at": 0}],
        "cards.json": {"cards": [{"id": 1, "deck": "yours", "q": "What is the capital of France?", "a": "Paris", "box": 0, "due": 0}]}}
did: list[str] = []
said: list[str] = []
first = [0.0]


class Bus:
    state = "idle"

    def emit(self, **ev):
        if ev["type"] in ("atlas", "tool") and not first[0]:
            first[0] = time.time()
        if ev["type"] == "atlas":
            said.append(ev["text"])


class Mouth:
    pending = 0

    def say(self, _): ...
    def stop(self): ...
    def sound(self, _): return None
    def busy(self): return False


def note(kind, *what):
    did.append(" ".join([kind, *(str(w) for w in what)]))


def tool(name, args):
    note(name, *(f"{k}={v}" for k, v in (args or {}).items()))
    if name == "everyday" and everyday:
        did.pop()  # it becomes what the command means
        try:
            return everyday.everyday(**args)
        except Exception as why:  # noqa: BLE001
            return f"Error: {why}"
    return RESULTS.get(name, "Done.")


def pretend(site):
    """Nothing is really done, and the windows are always the same ones."""
    tools.nothing_kept = True  # or his diary of mistakes would fill up with these
    tools.run, tools.facts, tools.lessons = tool, lambda: ["The user lives in Pune.", "The user studies computer applications."], lambda: []
    tools.control_screen = lambda task: note("control_screen", task) or "Done."
    tools.teach = lambda do, when="": note("teach", when, "->", do) or "Noted."
    steps.run = lambda todo, *_: note("steps", " > ".join(map(str, todo))) or "Done."
    chat.run = lambda todo: note("whatsapp", *todo.values()) or "Done."
    stores.run = lambda *act: note("stores", *map(str, act)) or "Done."
    device.run = lambda todo: note("phone", json.dumps(todo, ensure_ascii=False)) or "Done."
    stores._front = lambda: ""
    front = {"youtube": ["A video", "YouTube", "Google Chrome"], "netflix": ["Netflix", "Google Chrome"], "hotstar": ["JioHotstar", "Google Chrome"]}.get(site, ["Holidays", "Google Chrome"])
    apps._apps = {n: f"shell:AppsFolder\\{n}" for n in APPS}
    apps._windows = lambda: [(1, front, "chrome"), (2, ["Spotify Premium"], "Spotify"), (3, ["Untitled", "Notepad"], "notepad"), (4, ["VLC media player"], "vlc")]
    steps._site, steps._stream, steps._browsing = lambda: site, lambda: site if site in steps.STREAM else "", lambda: True
    steps.last, steps.missed, steps.asked, steps.later, tools.pending, chat.waiting = ("", 0.0), ("", 0.0), (0.0, ""), None, None, (0.0, {})
    if everyday:
        everyday.agenda.load, everyday.agenda.save = lambda name, empty: LIFE.get(name, empty), lambda *_: None
        everyday.study._source = lambda name: ("Notes", "") if re.search(r"notes|chapter|unit", name) else None
        everyday.study.stop()
        real = everyday.do
        plain = lambda x: time.strftime("%Y-%m-%d %H:%M", time.localtime(x)) if isinstance(x, float) and x > 1e9 else x  # noqa: E731
        everyday.do = lambda name, *a: (note(name, *map(plain, a)), "Done.")[1] if name not in everyday.PURE else real(name, *a)


def right(want: str, reply: str) -> bool:
    for w in want.split(" // "):
        w = w.strip()
        if w == "none":
            if not did:
                return True
        elif w.startswith("say:"):
            if not did and re.search(w[4:], reply, re.I):
                return True
        elif any(re.search(w, d, re.I) for d in did):
            return True
    return False


def diary() -> None:
    """Nobody wrote down what would have been right, so this only shows it: you judge."""
    from atlas import past

    b = brain.Brain(Bus(), Mouth())
    b._learn = lambda _: None
    for r in {m["said"]: m for m in past.mistakes()}.values():
        pretend("")
        b.history = []
        did.clear(), said.clear()
        b._ask(steps.tidy(r["said"]))
        print(f"{r['said']!r}{' (you meant: ' + r['meant'] + ')' if r.get('meant') else ''}\n    then: {r.get('reply', '')[:100]}\n    now:  {'; '.join(did) or '-'}  {''.join(said).strip()[:100]!r}", flush=True)


def main(groups):
    sets = [g for g in groups if (HERE / f"{g}.txt").exists()] or ["requests"]
    groups = [g for g in groups if g not in sets]
    b = brain.Brain(Bus(), Mouth())
    b._learn = lambda _: None
    b.on = {c: (lambda c=c: note("command", c)) for c in brain._COMMANDS if c != "stop"}
    pretend("")
    brain.warm_up()
    group, rows, real_do = "", [], everyday and everyday.do
    for line in "\n".join((HERE / f"{s}.txt").read_text(encoding="utf-8") for s in sets).splitlines():
        if m := re.fullmatch(r"\[(.+)\]", line):
            group = m[1]
        elif line and line[0] != "#" and (not groups or group in groups):
            site, text, want = (x.strip() for x in line.split(" | "))
            if everyday:
                everyday.do = real_do
            pretend(site.strip("-"))
            b.history = []
            for text in text.split(" >> "):
                did.clear(), said.clear()
                first[0], t0 = 0.0, time.time()
                text = steps.tidy(text)  # like Brain.ask, which would do the rest on a thread of its own
                cmd = brain.command(text)
                if cmd:
                    note("command", cmd)
                else:
                    b._ask(text)
            reply, t = "".join(said).strip(), time.time() - t0
            rows.append({"group": group, "said": text, "ok": right(want, reply), "want": want, "did": list(did), "reply": reply, "first": round((first[0] or time.time()) - t0, 2), "all": round(t, 2)})
            if not rows[-1]["ok"]:
                print(f"✗ [{group}] {text!r}\n    wanted {want}\n    did {did or '-'} said {reply[:140]!r}", flush=True)
    for g in dict.fromkeys(r["group"] for r in rows):
        mine = [r for r in rows if r["group"] == g]
        print(f"{g:16} {sum(r['ok'] for r in mine):3}/{len(mine)}")
    ok, quick = sum(r["ok"] for r in rows), sorted(r["first"] for r in rows)
    print(f"{'all':16} {ok:3}/{len(rows)} = {100 * ok / len(rows):.1f}%   first reaction: {statistics.median(quick):.2f} s typical, {quick[int(len(quick) * .95)]:.2f} s for the slowest 5%")
    (HERE / "results.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    diary() if sys.argv[1:] == ["diary"] else main(sys.argv[1:])
