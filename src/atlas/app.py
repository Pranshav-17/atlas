"""Start ATLAS: brain + ears + mouth + the HUD (served here, opened as an app window)."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Literal
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from urllib.parse import unquote

import uvicorn
from fastapi import Body, FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.requests import ClientDisconnect

from atlas import brain as brain_mod
from atlas import background, backup, buddy, chatlog, device, everyday, hands, panel, phone, play, routines, share, tools, whose
from atlas.phone import PORT
from atlas.voice import Ears, Mouth, decode, parse_wake

HUD = Path(__file__).with_name("hud.html")
log = logging.getLogger("atlas")


class Bus:
    """Sends events from the worker threads to every open HUD and the phone."""

    def __init__(self):
        self.clients: dict[WebSocket, str] = {}  # -> "window" or "phone"
        self.recent: collections.deque = collections.deque(maxlen=400)  # what a window shows when it opens
        self.aside: list = []  # the chat from before private or guest mode
        self.loop: asyncio.AbstractEventLoop | None = None
        self.state = "booting"

    def emit(self, **ev) -> None:
        if ev.get("type") == "state":
            self.state = ev["state"]
        elif ev.get("type") in ("user", "atlas", "info", "confirm"):
            ev["at"] = time.time()
            self.recent.append(ev)
            if ev["type"] in ("user", "atlas") and not tools.nothing_kept:
                chatlog.save(ev)
        if self.loop:
            for ws, kind in list(self.clients.items()):
                if kind == "phone" and ev.get("type") == "level":  # the mic meter would eat mobile data
                    continue
                asyncio.run_coroutine_threadsafe(self._send(ws, ev), self.loop)

    async def _send(self, ws: WebSocket, ev: dict) -> None:
        with contextlib.suppress(Exception):
            await ws.send_json(ev)

    def forget(self) -> None:
        """Clear the conversation, here and in every window."""
        self.recent.clear()
        self.aside = []
        chatlog.clear()
        self.emit(type="replay", events=[])

    async def drop_phones(self) -> None:
        for ws in [w for w, kind in self.clients.items() if kind == "phone"]:
            with contextlib.suppress(Exception):
                await ws.close()


bus = Bus()
mouth = Mouth(bus)
brain = brain_mod.Brain(bus, mouth)
ears = Ears(bus, mouth, brain.ask, brain.stop)
tools.init(mouth, bus)


def _listen() -> None:
    """Listen now, without the wake word (HUD button, Space, or a click on the buddy)."""
    brain.stop()
    ears.wake()


def _mode(to: str) -> None:
    """"private": nothing is kept from here on. "guest": the same, and what's the user's stays hidden. "": as always, and what was said meanwhile is gone."""
    was = panel.show(ears)["settings"]["mode"]
    if to == was:
        return
    if not was:
        bus.aside = list(bus.recent)
    tools.nothing_kept, tools.guest = bool(to), to == "guest"
    tools.pending = None
    brain.forget()
    if was or tools.guest:
        bus.recent.clear()
        bus.recent.extend([] if tools.guest else bus.aside)
        bus.emit(type="replay", events=list(bus.recent))
    bus.emit(type="reminders")


def _menu() -> list[tuple]:
    """What a right click on the buddy, or on the face next to the clock, offers."""
    return [("Desk buddy\tCtrl+Alt+B", not buddy.HIDDEN.exists(), buddy.toggle),
            ("Listen for “Atlas”", not ears.muted, ears.wake if ears.muted else ears.mute),
            ("Talk now\tCtrl+Alt+A", False, _listen),
            ("Private mode", tools.nothing_kept and not tools.guest, lambda: _mode("" if tools.nothing_kept and not tools.guest else "private")),
            ("Guest mode", tools.guest, lambda: _mode("" if tools.guest else "guest")),
            ("Open ATLAS", False, lambda: threading.Thread(target=_open_window, daemon=True).start()),
            ("Turn ATLAS off", False, lambda: threading.Thread(target=_quit, daemon=True).start())]


def _boot() -> None:
    bus.emit(type="info", text=f"Loading {brain_mod.MODEL} onto the GPU…")
    if not brain_mod.ensure_ollama():
        bus.emit(type="info", text="My brain can't start: Ollama isn't installed, or it doesn't answer. Get it from ollama.com. What needs no thinking still works.")
        bus.emit(type="state", state="idle")
        return
    try:
        brain_mod.warm_up()
        bus.emit(type="info", text="Brain online.")
        bus.emit(type="state", state="idle")
    except Exception as exc:
        why = f"it isn't downloaded yet. In a terminal: ollama pull {brain_mod.MODEL}" if "404" in str(exc) else exc
        bus.emit(type="info", text=f"I couldn't load my brain, {brain_mod.MODEL}: {why}")
        bus.emit(type="state", state="idle")


@contextlib.asynccontextmanager
async def lifespan(_app):
    bus.recent.extend(chatlog.load(300))
    phone.begin()
    bus.loop = asyncio.get_running_loop()
    threading.Thread(target=_boot, daemon=True).start()
    threading.Thread(target=ears.run, daemon=True).start()
    if "--background" not in sys.argv:  # started by Windows: only the buddy, no window
        threading.Thread(target=_open_window, daemon=True).start()
    threading.Thread(target=background.make_room, args=(brain, bus), daemon=True).start()
    threading.Thread(target=backup.run, args=(bus,), daemon=True).start()
    threading.Thread(target=routines.run, args=(brain, bus), daemon=True).start()
    threading.Thread(target=buddy.run, args=(bus, ears, _listen), daemon=True).start()
    threading.Thread(target=buddy.tray, args=(_menu, _listen), daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def _guard(request: Request, call_next):
    """Only ATLAS's own window and the paired phone get in; anyone else on the phone's port may only try to pair."""
    path, kind = request.url.path, phone.who(request)
    if (kind == "window" or (kind == "phone" and (path in ("/status", "/screen", "/tap", "/hear", "/device", "/ask", "/panel", "/file", "/copied", "/calling") or path.startswith("/file/")))
            or (phone.at_door(request) and path in ("/", "/pair", "/atlas.apk"))):
        r = await call_next(request)
    else:
        r = Response("ended" if phone.at_door(request) and phone.ended(request.cookies.get("atlas", "")) else "", status_code=403)
    r.headers["X-Frame-Options"] = "DENY"
    return r


@app.get("/")
def hud(request: Request) -> HTMLResponse:
    page = HUD.with_name("phone.html") if phone.at_door(request) else HUD
    # the looks to choose from, and the map they colour: the phone app is built with the same two files
    kinds = json.loads(HUD.with_name("looks.json").read_text(encoding="utf-8"))
    css = "".join(f":root[data-look={k['id']}]{{{''.join(f'--{n}:{v};' for n, v in k.items() if v[0] == '#')}}}" for k in kinds)
    return HTMLResponse(page.read_text(encoding="utf-8").replace("/*looks*/", css).replace("@looks@", json.dumps(kinds)).replace("@map@", HUD.with_name("map.glsl").read_text(encoding="utf-8")))


@app.post("/pair")
async def pair(response: Response, code: str = Body(embed=True, max_length=20)) -> dict:  # async: one try at a time
    key = phone.pair(code)
    if not key:
        response.status_code = 401
        return {}
    await bus.drop_phones()
    device.drop()
    log.info("A phone was paired")
    bus.emit(type="info", text="📱 A phone was just paired.")
    response.set_cookie("atlas", key, max_age=400 * 86400, httponly=True, samesite="strict")
    return {}


@app.get("/screen")
def screen() -> Response:
    try:
        return Response(tools.screen_jpeg(1600), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except OSError:  # Windows doesn't allow it while the PC is locked
        return Response(status_code=503)


@app.post("/tap")
def tap(x: float = Body(ge=0, le=1), y: float = Body(ge=0, le=1)) -> Response:
    """A tap on that picture: click there, then show what it did."""
    log.info("tap from the phone")
    hands.tap(x, y)
    time.sleep(0.6)
    return screen()


@app.get("/status")
def status() -> dict:
    return {**tools.status(), "phone": device.state() if phone.paired() else "ended" if phone.ended() else "", "state": bus.state, "model": brain_mod.MODEL, "stt": ears.device}


@app.get("/game")
def game_page() -> HTMLResponse:
    return HTMLResponse(HUD.with_name("game.html").read_text(encoding="utf-8"))


@app.get("/game/state")
def game_state(game: Literal["jump", "dash"] = "jump") -> dict:
    return play.state(game)


@app.get("/game/run")
def game_run(seed: int = Query(ge=0, lt=10**9), game: Literal["jump", "dash"] = "jump", crowd: bool = False) -> Response:
    try:
        return JSONResponse(play.show(seed, game, crowd))
    except (OSError, ValueError, KeyError):  # nothing learned yet
        return Response(status_code=404)


@app.post("/game/{what}")
def game_do(what: str, game: Literal["jump", "dash"] = "jump") -> dict:
    if what in ("learn", "over"):
        play.learn(game, over=what == "over")
    elif what == "stop":
        play.stop()
    return play.state(game)


@app.get("/chat")
def chat_find(find: str = Query(max_length=100)) -> list[dict]:
    return chatlog.find(find)


@app.get("/today")
def chat_today() -> list[dict]:
    return chatlog.today()


@app.get("/panel")
def show_panel(request: Request) -> dict:
    return panel.show(ears, phone.who(request) == "phone")


@app.post("/panel")
def change_panel(request: Request, what: str = Body(), on: bool = Body(False), at: int = Body(-1), was: str = Body("", max_length=2000), name: str = Body("", max_length=80)) -> dict:
    who = phone.who(request)
    if who == "window" or what in ("next", "item", "add", "note"):  # settings and what he knows only change at the PC
        panel.change(ears, what, on, at, was, name)
    return panel.show(ears, who == "phone")


@app.post("/hear")
async def hear(request: Request) -> Response:
    """A recording from the phone's mic button. It's understood here on the PC, then treated like typed text."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > 5_000_000:
            return Response(status_code=413)
    if ears.model is None:
        return Response(status_code=503)

    try:
        heard = await asyncio.to_thread(lambda: ears.transcribe(decode(bytes(data))))
    except Exception as exc:  # not a recording
        log.warning("couldn't read the phone's recording: %s", exc)
        return Response(status_code=400)
    text = parse_wake(heard, awake=True) or ""
    if text:
        brain.ask(text[:500], quiet=True)
    return JSONResponse({"text": text})


@app.get("/atlas.apk")
def apk() -> Response:
    """The phone app, made by android/build.py. There's nothing private in it: it still has to be paired."""
    p = tools.DATA / "atlas.apk"
    return FileResponse(p, media_type="application/vnd.android.package-archive", filename="atlas.apk") if p.exists() else Response(status_code=404)


@app.post("/ask")
def ask(request: Request, text: str = Body(embed=True, max_length=2000)) -> dict:
    """Said to the phone's assistant button."""
    if text.strip() and phone.who(request) == "phone":
        brain.ask(text.strip()[:500], quiet=True, far=True)
    return {}


@app.post("/device")
async def device_turn(request: Request) -> Response:
    """The app on the phone hands in how the last thing went, and waits here for the next."""
    if phone.who(request) != "phone":
        return Response(status_code=403)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > 12_000_000:
            return Response(status_code=413)
    try:
        result = json.loads(data)
    except ValueError:
        return Response(status_code=400)
    todo = await asyncio.to_thread(device.wait, result if isinstance(result, dict) else {})
    return JSONResponse(todo) if todo and phone.who(request) == "phone" else Response(status_code=204)  # it may have been removed meanwhile


@app.get("/file/{ticket}")
def file_out(ticket: str) -> Response:
    """A file the user just sent to the phone, once."""
    p = share.fetched(ticket)
    return FileResponse(p, media_type="application/octet-stream") if p else Response(status_code=404)


@app.post("/file")
async def file_in(request: Request) -> Response:
    """A file that was shared with ATLAS on the phone: into Downloads, and never opened."""
    try:
        status, name = await share.take(unquote(request.headers.get("x-name", "")), request.stream())
    except ClientDisconnect:  # the line broke, and half a file isn't kept
        return Response(status_code=400)
    if name:
        bus.emit(type="info", text=f"📱 From your phone, in Downloads: {name}")
    return Response(status_code=status)


@app.post("/copied")
def copied(text: str = Body(embed=True, max_length=share.LONG)) -> Response:
    """Text that was shared with ATLAS on the phone: as if it had been copied here."""
    try:
        everyday.copy(text)
    except RuntimeError:  # another program holds the clipboard
        return Response(status_code=503)
    bus.emit(type="info", text="📱 Text from your phone is copied. Ctrl+V pastes it.")
    return Response(status_code=204)


@app.post("/calling")
def calling(name: str = Body(embed=True, max_length=300)) -> Response:
    """The phone rings. Only said: who it is isn't shown, kept or logged."""
    if not tools.guest:  # who calls the user is none of a guest's business
        mouth.say(share.caller(name))
    return Response(status_code=204)


@app.get("/mirror")
def mirror() -> HTMLResponse:
    return HTMLResponse(HUD.with_name("mirror.html").read_text(encoding="utf-8"))


@app.post("/mirror/shot")
def mirror_shot() -> Response:
    try:
        return Response(device._shot(720), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except device.Trouble as why:
        return Response(str(why), status_code=503, media_type="text/plain")


@app.post("/mirror/do")
def mirror_do(what: dict = Body()) -> Response:
    try:
        device.hand(what)
    except (device.Trouble, TypeError, ValueError) as why:
        return Response(str(why) if isinstance(why, device.Trouble) else "That didn't work.", status_code=503, media_type="text/plain")
    return Response(status_code=204)


@app.websocket("/ws")
async def ws(sock: WebSocket) -> None:
    who = phone.who(sock)
    if not who:
        await sock.close(1008)
        return
    await sock.accept()
    bus.clients[sock] = who
    try:
        if who == "phone":
            log.info("The phone is connected")
        await sock.send_json({"type": "replay", "events": list(bus.recent)[-40 if who == "phone" else 0:]})
        await sock.send_json({"type": "state", "state": bus.state})
        while True:
            msg = await sock.receive_json()
            if phone.who(sock) != who:  # the phone was removed meanwhile
                await sock.close()
                break
            kind = msg.get("type")
            if kind == "ask" and str(msg.get("text", "")).strip():
                if who == "phone":
                    log.info("asked from the phone")
                brain.ask(str(msg["text"]).strip()[:500], quiet=who == "phone" or msg.get("quiet") is True)
            elif kind == "stop":
                brain.halt()
            elif who != "window":
                continue
            elif kind == "listen":
                _listen()
            elif kind == "pair":
                url, problem = await asyncio.to_thread(phone.address)
                await sock.send_json({"type": "pair", "url": url, "problem": problem,
                                      "code": phone.new_code() if url else "", "paired": phone.paired(), "ended": phone.ended(), "app": device.online()})
            elif kind == "off":
                brain.on["quit"]()
            elif kind == "view":
                try:
                    await asyncio.to_thread(device.view)
                except device.Trouble as why:
                    bus.emit(type="info", text=f"📱 {why}")
            elif kind == "unpair":
                phone.forget()
                device.drop()
                await bus.drop_phones()
                bus.emit(type="info", text="📱 Phone removed.")
    except WebSocketDisconnect:
        pass
    finally:
        bus.clients.pop(sock, None)
        if who == "window" and "window" not in bus.clients.values():
            threading.Thread(target=_quit_if_closed, daemon=True).start()


def _quit() -> None:
    """"Close yourself": close the window, free the GPU, and be gone at once."""
    log.info("Asked to close; shutting down")
    ears.mute()
    if h := hands.u32.FindWindowW("Chrome_WidgetWin_1", "ATLAS"):
        hands.u32.PostMessageW(h, 0x10, 0, 0)
    with contextlib.suppress(Exception):
        brain_mod.unload()
    buddy.leave()
    os._exit(0)


def _learn_voice() -> None:
    ears.learn()
    threading.Thread(target=_open_window, daemon=True).start()  # it shows what to read


def _only_mine() -> None:
    if whose.MINE.exists():
        ears.only(True)
        ears.tell("I only listen to you now.")
    else:
        _learn_voice()


everyday.window, panel.mode = lambda *page: _open_window(*page), _mode
brain.on = {"mute": ears.mute, "unmute": ears.wake, "hide": buddy.HIDDEN.touch, "show": lambda: buddy.HIDDEN.unlink(missing_ok=True),
            "quit": lambda: threading.Thread(target=_quit, daemon=True).start(), "learn": _learn_voice, "mine": _only_mine,
            "everyone": lambda: ears.only(False), "unlearn": lambda: whose.MINE.unlink(missing_ok=True),
            "private": lambda: _mode("private"), "guest": lambda: _mode("guest"), "normal": lambda: _mode("")}


def _quit_if_closed() -> None:
    """The window is the app: once it's closed (and not just reloading), quit and free the GPU. Someone who has him start
    with Windows wants him there for the phone too, so then he stays, and "close yourself" or the Off button ends him."""
    if background.starts():
        return
    for i in range(16):
        time.sleep(0.5)
        if "window" in bus.clients.values():
            return
        if i and _browser() and not hands.u32.FindWindowW("Chrome_WidgetWin_1", "ATLAS"):
            break  # closed for sure
    log.info("Window closed; shutting down")
    brain.stop()
    ears.mute()
    with contextlib.suppress(Exception):
        brain_mod.unload()
    buddy.leave()
    os._exit(0)


def _browser() -> Path | None:
    """Chrome if installed (the user's choice), else Edge: both can open a page as an app window."""
    roots = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for rel in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for root in roots:
            if root and (p := Path(root) / rel).is_file():
                return p
    return None


def _open_window(path: str = "/", title: str = "ATLAS") -> None:
    if h := hands.u32.FindWindowW("Chrome_WidgetWin_1", title):  # it's there already
        hands.bring(h)
        return
    # Open only once the server answers, so the window never loads a blank page.
    for _ in range(100):
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", PORT), 0.3).close()
            break
        time.sleep(0.1)
    url = f"http://127.0.0.1:{PORT}{path}"
    exe = _browser()
    if exe:
        subprocess.Popen([str(exe), f"--app={url}", "--window-size=1240,800"] + (["--window-position=90,70"] if path != "/" else []))
    else:
        webbrowser.open(url)


def main() -> None:
    hands.u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # screen positions in real pixels
    tools.DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[TimedRotatingFileHandler(tools.DATA / "atlas.log", when="midnight", backupCount=2, encoding="utf-8")]
        + ([logging.StreamHandler()] if sys.stderr else []),  # pythonw has no console
    )
    for h in logging.getLogger().handlers:  # in private mode only trouble is written down, never what was said
        h.addFilter(lambda r: not tools.nothing_kept or r.levelno >= logging.WARNING)
    socks = [socket.socket(), socket.socket()]
    try:
        for s, port in zip(socks, (PORT, phone.PHONE_PORT), strict=True):
            s.bind(("127.0.0.1", port))  # never the network: Tailscale brings the phone to this address
    except OSError:
        log.info("Already running: showing his window")
        _open_window()
        return
    uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None)).run(sockets=socks)


if __name__ == "__main__":
    main()
