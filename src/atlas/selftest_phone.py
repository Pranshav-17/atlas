"""The checks for what the phone and the laptop do together. Part of `atlas selftest`; everything happens in temporary folders."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from atlas import chatlog, device, phone, share, tools, voice, web


def run() -> None:
    keep = phone.FILE, web.DOWNLOADS, chatlog.FILE
    try:
        with tempfile.TemporaryDirectory() as d:
            phone.FILE, web.DOWNLOADS, chatlog.FILE = Path(d) / "phone.json", Path(d) / "Downloads", Path(d) / "chat.jsonl"
            web.DOWNLOADS.mkdir()
            _ends()
            _meant()
            _names()
            _routes(Path(d))
            _gives(Path(d))
            _alone(Path(d))
    finally:
        phone.FILE, web.DOWNLOADS, chatlog.FILE = keep
        device.drop()


def _ends() -> None:
    """A pairing ends after 30 days without use, and never while the phone is used."""
    key = phone.pair(phone.new_code())
    d = json.loads(phone.FILE.read_text())
    ago = lambda days: phone.FILE.write_text(json.dumps({**d, "seen": time.time() - days * 86400}))  # noqa: E731
    for days in (1.5, 29):  # every visit counts
        ago(days)
        assert phone.paired() and phone._known(key) and not phone.ended()
        assert time.time() - json.loads(phone.FILE.read_text())["seen"] < 5
    ago(.5)
    before = phone.FILE.read_text()
    assert phone._known(key) and phone.FILE.read_text() == before  # not written at every request
    ago(29)
    assert not phone._known("another") and phone._read()["seen"] < time.time() - 28 * 86400  # a stranger's knock isn't use
    ago(31)
    assert not phone._known(key) and not phone.paired() and phone.ended() and phone.ended(key) and not phone.ended("another")
    assert not phone._known(key)  # and it doesn't come back by trying
    try:
        device.call("status", .1)
        raise AssertionError("it had ended")
    except device.Trouble as why:
        assert "30 days" in str(why)
    for first in (phone.begin, lambda: phone._known(key)):  # paired before this was kept: it counts from the next start or visit
        phone.FILE.write_text(json.dumps({"key": d["key"]}))
        assert phone.paired() and not phone.ended() and "seen" not in json.loads(phone.FILE.read_text())  # asking changes nothing
        first()
        assert phone.paired() and "seen" in json.loads(phone.FILE.read_text())
    assert phone._known(phone.pair(phone.new_code())) and not phone._known(key)
    phone.forget()
    assert not phone.paired() and not phone.ended()

    # only what he opened himself in Tailscale is closed again; the real one is never called here
    ours, theirs, ran = f"http://127.0.0.1:{phone.PHONE_PORT}", "http://127.0.0.1:3000", []
    for page, closed in ((ours, 2), (theirs, 1), (None, 1)):
        served = {"TCP": {str(phone.PHONE_PORT): {"TCPForward": ours[7:]}, **({"443": {"HTTPS": True}} if page else {})}, "Web": {"pc.ts.net:443": {"Handlers": {"/": {"Proxy": page}}}} if page else {}}
        with patch.object(phone, "_run", lambda *a, served=served: ran.append(a) or type("R", (), {"stdout": json.dumps(served)})):
            assert phone._leads(443) == ({page[7:]} if page else set())
            ran.clear()
            phone.shut()
        assert sum(a[-1] == "off" for a in ran) == closed, (page, ran)

    # Enter goes without a question only when everything that can be written in is a search box
    for names, asks in ((["Search"], False), (["Search", "Message"], True), ([], True)):
        with patch.object(device, "_look", lambda names=names: {"els": [{"name": n, "kind": "text field"} for n in names]}), patch.object(device, "call", lambda *a, **k: {}):
            try:
                assert device._enter(False) and not asks, names
            except device._Ask:
                assert asks, names


def _meant() -> None:
    for said, want in (
        ("send this file to my phone", {"do": "send", "what": "this file"}), ("send this to my phone", {"do": "send", "what": "this"}), ("send my resume to my phone", {"do": "send", "what": "my resume"}),
        ("send the latest screenshot to my phone", {"do": "send", "what": "the latest screenshot"}), ("copy the latest photo to my phone", {"do": "send", "what": "the latest photo"}),
        ("send what I copied to my phone", {"do": "send", "what": ""}), ("send the clipboard to my phone", {"do": "send", "what": ""}), ("send this photo from my phone to my laptop", {"do": "send", "back": True}),
        ("tell me who's calling", {"do": "calls", "on": True}), ("say who's calling when my phone rings", {"do": "calls", "on": True}), ("let me know who's calling me", {"do": "calls", "on": True}), ("announce my calls", {"do": "calls", "on": True}),
        ("stop telling me who's calling", {"do": "calls", "on": False}), ("don't tell me who is calling", {"do": "calls", "on": False}),
        ("send a message to my phone", None), ("put this song on my phone", None), ("who's calling", None), ("tell me my calls", None), ("send hi to Sam", None),
    ):
        device._last = 0.0
        assert device.parts(said) == (want and [want]), (said, device.parts(said))


def _names() -> None:
    for raw, want in (
        ("a.jpg", "a.jpg"), ("../../x/evil.pdf", "evil.pdf"), ("..\\..\\a.pdf", "a.pdf"), ("C:\\Windows\\a.txt", "a.txt"), ("a:b.pdf", "a_b.pdf"), ("CON.txt", "_CON.txt"), ("com1.pdf", "_com1.pdf"), ("a\0b.txt", "ab.txt"),
        ("हिन्दी नोट.pdf", "हिन्दी नोट.pdf"), ("photo.jpg.exe", None), ("x\u202egpj.exe", None), ("a.html", None), ("a.lnk", None), ("a.apk", None), (".pdf", None), ("", None), ("..", None), ("x" * 300 + ".png", "x" * 100 + ".png"),
    ):
        assert share.name(raw) == want, (raw, share.name(raw))
    assert [share.caller(x) for x in ("Mum", "O'Brien\n\x07", "+91 98765 43210", "")] == ["Mum is calling.", "O'Brien is calling."] + ["Someone who isn't in your contacts is calling."] * 2


def _routes(d: Path) -> None:
    """Through the real door, as the phone: what comes in, what goes out, and who may."""
    from starlette.testclient import TestClient

    was = voice.Mouth._synth_loop, voice.Mouth._play_loop, tools.init
    voice.Mouth._synth_loop = voice.Mouth._play_loop = lambda _: None  # no voice is loaded for this, and nothing is heard
    tools.init = lambda *_: None  # nor does anything start that waits for the user's own reminders
    try:
        from atlas import app, everyday, panel
    finally:
        voice.Mouth._synth_loop, voice.Mouth._play_loop, tools.init = was
    said, copied = [], []
    was, most = (app.mouth, everyday.copy, list(app.bus.recent)), share.MOST
    app.mouth, everyday.copy = type("Quiet", (), {"say": lambda _, t: said.append(t)})(), copied.append
    try:
        me = TestClient(app.app, base_url=f"http://127.0.0.1:{phone.PHONE_PORT}")
        for path, body in (("/file", {"content": b"x"}), ("/copied", {"json": {"text": "x"}}), ("/calling", {"json": {"name": "x"}})):
            assert me.post(path, **body).status_code == 403  # not paired
        assert me.post("/pair", json={"code": phone.new_code()}).status_code == 200
        put = lambda name, data=b"hello": me.post("/file", content=data, headers={"x-name": name}).status_code  # noqa: E731
        assert [put("note.txt"), put("note.txt", b"two"), put("..%2F..%2Fup.pdf"), put("run.exe"), put("")] == [200, 200, 200, 415, 415]
        assert sorted(p.name for p in web.DOWNLOADS.iterdir()) == ["note (2).txt", "note.txt", "up.pdf"] and (web.DOWNLOADS / "note.txt").read_bytes() == b"hello"  # never over another file, and no half ones
        assert not (d / "up.pdf").exists() and "ZoneId=3" in open(f"{web.DOWNLOADS / 'note.txt'}:Zone.Identifier").read()
        share.MOST = 10
        assert put("big.txt", b"x" * 11) == 413 and len(list(web.DOWNLOADS.iterdir())) == 3
        share.MOST = most
        assert me.post("/copied", json={"text": "a link"}).status_code == 204 and copied == ["a link"]
        assert me.post("/copied", json={"text": "x" * (share.LONG + 1)}).status_code == 422
        assert me.post("/calling", json={"name": "Zelda Q"}).status_code == 204 and said == ["Zelda Q is calling."]
        with patch.object(tools, "guest", True):
            assert me.post("/calling", json={"name": "Zelda Q"}).status_code == 204 and len(said) == 1, "a guest doesn't hear who calls"
        assert not any("Zelda" in str(ev) or "a link" in str(ev) for ev in app.bus.recent) and not chatlog.FILE.exists()  # only said
        out = d / "out.pdf"
        out.write_bytes(b"%PDF")
        t = share.ticket(out)
        assert me.get(f"/file/{t}").content == b"%PDF" and me.get(f"/file/{t}").status_code == me.get("/file/x").status_code == 404  # once
        assert me.get("/mirror").status_code == me.get("/filet").status_code == 403  # the rest stays the window's
        evil = {"origin": "https://evil.com"}
        assert me.post("/file", content=b"x", headers={"x-name": "a.txt", **evil}).status_code == me.post("/copied", json={"text": "x"}, headers=evil).status_code == 403
        phone.FILE.write_text(json.dumps({**json.loads(phone.FILE.read_text()), "seen": 1}))
        r = me.get("/status")
        assert (r.status_code, r.text) == (403, "ended") and put("late.txt") == 403
        assert TestClient(app.app, base_url=f"http://127.0.0.1:{phone.PHONE_PORT}").get("/status").text == ""  # a stranger isn't told
        home = TestClient(app.app, base_url=f"http://127.0.0.1:{phone.PORT}")
        for name, worn in (("canyon", '"canyon"'), ("</script>", '""'), ("", '""')):  # the look is kept, and only a real one gets into the page
            panel.change(None, "look", name=name)
            assert f"wear({worn});" in home.get("/").text
    finally:
        app.mouth, everyday.copy, share.MOST = was[0], was[1], most
        app.bus.recent.clear()
        app.bus.recent.extend(was[2])
        phone.forget()

    async def broken():
        yield b"half"
        raise OSError

    assert asyncio.run(share.take("half.txt", broken()))[0] == 507 and not [p for p in web.DOWNLOADS.iterdir() if "half" in p.name or p.suffix == ".part"]


def _gives(d: Path) -> None:
    """To the phone: which file, how many, and what it says when it didn't work."""
    good, bad, asked = d / "plan.pdf", d / "tool.exe", []
    good.write_bytes(b"1234")
    bad.write_bytes(b"MZ")
    call, files, here, copied = device.call, share.chat.files, share._here, share._copied

    def there(do, secs=20, **a):
        asked.append((do, a.get("name"), a.get("size")))
        assert do != "file" or share.fetched(a["ticket"]) == good
        return {"saved": True}

    device.call, share.chat.files = there, lambda _: ([good], "")
    try:
        assert device.run([{"do": "send", "what": "my plan"}]) == "plan.pdf is in your phone's Downloads." and asked == [("file", "plan.pdf", 4)]
        share._here, share._copied = lambda: [good, good], lambda: [bad]
        assert share.give("these files") == "2 files are in your phone's Downloads."
        assert "don't send tool.exe" in share.give("")
        share._here = list
        assert "don't see which file" in share.give("this")
        assert "Share button" in device.run([{"do": "send", "back": True}]) and len(asked) == 3
        assert device.run([{"do": "calls", "on": False}]) == "I won't say who's calling any more." and asked[-1][0] == "calls"
    finally:
        device.call, share.chat.files, share._here, share._copied = call, files, here, copied
    share._tickets["old"] = (good, time.time() - 1)
    assert share.fetched("old") is None


def _alone(d: Path) -> None:
    """What the phone understands by itself. Its rules are Java: tried only where Android Studio is."""
    java = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Android/Android Studio/jbr/bin"
    code = Path(__file__).parents[2] / "android/src/atlas/phone/Plain.java"
    if not (java / "javac.exe").exists() or not code.exists():
        return
    asks = {"Turn on the torch.": "torch on", "flashlight off": "torch off", "volume up": "volume by 15", "make it quieter": "volume by -15", "set the volume to 40%": "volume to 40", "what's my battery?": "battery", "What time is it?": "time",
            "what day is it today": "date", "set a timer for 10 minutes": "timer 600", "timer for 1 hour 30 minutes": "timer 5400", "set a timer for half an hour": "timer 1800", "set a timer for 999999 hours": "-", "set an alarm for 7": "alarm 7 0 ",
            "alarm at 7 30 in the evening": "alarm 19 30 ", "wake me up at half past six tomorrow": "alarm 6 30 tomorrow", "alarm for 12 am": "alarm 0 0 ", "alarm for 2 at night": "alarm 2 0 ", "alarm for 25": "-", "alarm for 7 on Monday": "-",
            "hey atlas, open YouTube please": "open youtube", "open YouTube and play music": "-", "open chrome on my laptop": "-", "call Sam": "-", "what's on my screen": "-", "search for cats": "-", "": "-"}
    (d / "Try.java").write_text("""package atlas.phone;
class Try { public static void main(String[] a) {
    for (String s : a) { String[] r = Plain.read(s); System.out.println(r == null ? "-" : String.join(" ", r)); }
    java.util.List<String> apps = java.util.List.of("YouTube Music", "YouTube", "Google Maps", "Google");
    System.out.println(Plain.pick(apps, "you tube") + " " + Plain.pick(apps, "maps") + " " + Plain.pick(apps, "google pay"));
    System.out.println(Plain.caller("", "Incoming call", "Mum") + "," + Plain.caller("Sam", "x", "") + "," + Plain.caller("", "Ring Road Cab", "Calling") + "," + Plain.caller("", "Incoming video call", ""));
} }""")
    quiet = {"check": True, "creationflags": tools.NOWIN, "timeout": 60}
    subprocess.run([java / "javac.exe", "-encoding", "UTF-8", "-d", d, code, d / "Try.java"], **quiet)
    got = subprocess.run([java / "java.exe", "-cp", d, "atlas.phone.Try", *asks], capture_output=True, text=True, **quiet).stdout.split("\n")
    for said, want, is_ in zip(asks, asks.values(), got, strict=False):
        assert is_ == want, (said, is_)
    assert got[len(asks):len(asks) + 2] == ["1 2 -1", "Mum,Sam,Ring Road Cab,"], got[len(asks):]
