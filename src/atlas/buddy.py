"""The desk buddy: a tiny always-on-top face that shows whether ATLAS can hear you."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import math
import time

from atlas import hands, tools

log = logging.getLogger("atlas.buddy")
HIDDEN = tools.DATA / "no-buddy"  # this file exists while the user wants no face on the screen
W, H = 216, 46
CLEAR = "#010203"  # this exact colour is see-through
CYAN, GREEN, AMBER, RED, GREY = "#3fd9ff", "#5dffa0", "#ffb347", "#ff5a5a", "#6b8796"


def look(state: str, ready: bool, awake: bool, ignored: bool, muted: bool = False, stranger: bool = False) -> tuple[str, str, str]:
    """What the buddy shows: (mood, words, colour)."""
    if state == "error":
        return "error", "I can't hear the mic", RED
    if state == "booting" or not ready:
        return "asleep", "Waking up…", GREY
    if state == "listening":
        return "listening", "I hear you", GREEN
    if state == "thinking":
        return "thinking", "Thinking…", AMBER
    if state == "speaking":
        return "speaking", "Speaking", CYAN
    if muted:
        return "asleep", "Not listening", GREY
    if stranger:
        return "idle", "Was that you?", AMBER
    if ignored:
        return "idle", "Say “Atlas” first", AMBER
    if awake:
        return "idle", "Go on…", GREEN
    return "idle", "Say “Atlas”", CYAN


def meter(rms: float) -> float:
    """Mic loudness as 0..1 on a log scale, so quiet speech still shows."""
    return min(1.0, max(0.0, math.log10(max(rms, 1) / 60) / 1.7))


def toggle() -> None:
    """Show him, or hide him."""
    HIDDEN.unlink(missing_ok=True) if HIDDEN.exists() else HIDDEN.touch()


# -- the face next to the clock: there to click also when the buddy is hidden ---------------

_tray = 0  # its (invisible) window
_CLICK = 0x8001  # WM_APP + 1: what Windows sends that window when the icon is clicked


def tray(menu, talk) -> None:
    """A click shows or hides the buddy, and so does Ctrl+Alt+B. Ctrl+Alt+A makes him listen, in any program. A right click opens the menu: menu() gives (words, ticked?, what to do)."""
    try:
        _icon(menu, talk)
    except Exception:
        log.exception("No icon next to the clock; ATLAS carries on without it")


def _face(colour: str) -> str:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 61, 61), fill="#0d2a3d", outline=colour, width=6)
    for x in (22, 42):
        d.ellipse((x - 5, 21, x + 5, 31), fill=colour)
    d.arc((20, 28, 44, 48), 20, 160, fill=colour, width=5)
    path = tools.DATA / f"face-{colour[1:]}.ico"
    img.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])
    return str(path)


def _icon(menu, talk) -> None:
    global _tray, _sync
    import win32con
    import win32gui

    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # so the menu opens where the pointer is
    icons = [win32gui.LoadImage(0, _face(c), win32con.IMAGE_ICON, 0, 0, win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE) for c in (CYAN, GREY)]
    taskbar = win32gui.RegisterWindowMessage("TaskbarCreated")  # Explorer restarted, and forgot the icon

    def put(how=win32gui.NIM_MODIFY):
        away = HIDDEN.exists()
        win32gui.Shell_NotifyIcon(how, (_tray, 0, win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP, _CLICK, icons[away], f"ATLAS: click to {'show' if away else 'hide'} the desk buddy"))

    def choose():
        items, m = menu(), win32gui.CreatePopupMenu()
        for i, (words, ticked, _) in enumerate(items, 1):
            win32gui.AppendMenu(m, win32con.MF_STRING | (win32con.MF_CHECKED if ticked else 0), i, words)
        ctypes.windll.user32.SetForegroundWindow(_tray)  # or a click elsewhere wouldn't close the menu
        n = win32gui.TrackPopupMenu(m, win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY, *win32gui.GetCursorPos(), 0, _tray, None)
        win32gui.DestroyMenu(m)
        if n:
            items[n - 1][2]()

    def on(h, msg, w, what):
        try:
            if msg == taskbar:
                put(win32gui.NIM_ADD)
            elif msg == win32con.WM_HOTKEY and w == 2:
                talk()
            elif msg == win32con.WM_HOTKEY or msg == _CLICK and what == win32con.WM_LBUTTONUP:
                toggle()
                put()
            elif msg == _CLICK and what == win32con.WM_RBUTTONUP:
                choose()
            else:
                return win32gui.DefWindowProc(h, msg, w, what)
        except Exception:
            log.exception("The icon next to the clock")
        return 0

    wc = win32gui.WNDCLASS()
    wc.lpszClassName, wc.lpfnWndProc = "AtlasTray", on
    _tray = win32gui.CreateWindow(win32gui.RegisterClass(wc), "", 0, 0, 0, 0, 0, 0, 0, 0, None)
    put(win32gui.NIM_ADD)
    _sync = put
    for n, key in enumerate("BA", 1):
        if not ctypes.windll.user32.RegisterHotKey(_tray, n, win32con.MOD_CONTROL | win32con.MOD_ALT | 0x4000, ord(key)):  # 0x4000: once, however long it's held
            log.info("Ctrl+Alt+%s belongs to another program", key)
    win32gui.PumpMessages()


def _sync() -> None:
    """The icon's colour, after he was hidden or shown some other way."""


def leave() -> None:
    """Takes the icon away. Without this it would stay there until the pointer touches it."""
    if _tray:
        import win32gui

        with contextlib.suppress(Exception):
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (_tray, 0))


def run(bus, ears, on_click) -> None:
    """Runs the window. Every tkinter call must stay in this one thread."""
    try:
        _window(bus, ears, on_click)
    except Exception:
        log.exception("Desk buddy failed; ATLAS carries on without it")


def _window(bus, ears, on_click) -> None:
    import tkinter as tk

    u32 = ctypes.windll.user32
    u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # sharp text on scaled displays
    s = u32.GetDpiForSystem() / 96
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True, "-transparentcolor", CLEAR)
    # Top right, but left of a maximized window's minimize/close buttons.
    root.geometry(f"{int(W * s)}x{int(H * s)}+{root.winfo_screenwidth() - int((W + 150) * s)}+{int(4 * s)}")
    c = tk.Canvas(root, bg=CLEAR, highlightthickness=0, cursor="hand2")
    c.pack(fill="both", expand=True)

    grab = {}

    def press(e):
        grab.update(x=e.x, y=e.y, moved=False)

    def drag(e):
        if grab["moved"] or abs(e.x - grab["x"]) + abs(e.y - grab["y"]) > 6:
            grab["moved"] = True
            root.geometry(f"+{e.x_root - grab['x']}+{e.y_root - grab['y']}")

    c.bind("<Button-1>", press)
    c.bind("<B1-Motion>", drag)
    c.bind("<ButtonRelease-1>", lambda e: grab["moved"] or on_click())
    c.bind("<ButtonRelease-3>", lambda e: u32.PostMessageW(_tray, _CLICK, 0, 0x205))  # the menu of the face next to the clock

    def oval(x, y, rx, ry, **kw):
        c.create_oval((x - rx) * s, (y - ry) * s, (x + rx) * s, (y + ry) * s, **kw)

    def line(*pts, **kw):
        c.create_line(*(p * s for p in pts), capstyle="round", **{"width": 2 * s, **kw})

    # A thin outline around what ATLAS is about to press. Four small solid strips, never a window over
    # the whole screen: a big see-through one flashes white every time it changes.
    strips = []
    for _ in range(4):
        t = tk.Toplevel(root, bg=GREEN)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.geometry("1x1+-50+-50")
        strips.append(t)
    shown = None

    def outline():
        nonlocal shown
        if hands.target == shown:
            return
        shown = hands.target
        if not shown:
            for t in strips:
                t.geometry("1x1+-50+-50")
            return
        x0, y0, x1, y1 = shown
        w = max(2, int(3 * s))
        for t, (x, y, wide, high) in zip(strips, ((x0 - w, y0 - w, x1 - x0 + 2 * w, w), (x0 - w, y1, x1 - x0 + 2 * w, w),
                                                  (x0 - w, y0, w, y1 - y0), (x1, y0, w, y1 - y0)), strict=True):
            # one call to move and raise it, without taking focus (0x10): Tk drops the move if they are separate
            u32.SetWindowPos(u32.GetAncestor(t.winfo_id(), 2), ctypes.c_void_p(-1), x, y, wide, high, 0x10)

    vol = 0.0

    def frame():
        nonlocal vol
        outline()
        away = HIDDEN.exists()
        if away != (root.state() == "withdrawn"):
            (root.withdraw if away else root.deiconify)()
            _sync()
        if away:
            root.after(40, frame)
            return
        now = time.time()
        mood, words, col = look(bus.state, ears.device != "loading", now < ears.awake_until,
                                now - ears.ignored_at < 3, ears.muted, now - ears.stranger_at < 3)
        if tools.nothing_kept and words == "Say “Atlas”":
            words = "Guest mode" if tools.guest else "Private mode"
        vol += (meter(ears.level) - vol) * 0.4
        c.delete("all")

        # body
        line(H / 2, H / 2, W - H / 2, H / 2, width=(H - 2) * s, fill=col)
        line(H / 2, H / 2, W - H / 2, H / 2, width=(H - 5) * s, fill="#07131d")

        # face, gently bobbing
        x, y = 25, H / 2 + math.sin(now * 2) * 1.2
        oval(x, y, 16, 16, fill="#0d2a3d", outline=col, width=2 * s)
        look_x = math.sin(now * 3) * 3 if mood == "thinking" else 0
        look_y = -2 if mood == "thinking" else 0
        for ex in (x - 6, x + 6):
            if mood == "asleep" or (mood != "listening" and now % 4 < 0.14):  # asleep, or a blink
                line(ex - 2.5, y - 3, ex + 2.5, y - 3, fill=col)
            else:
                r = 3.6 + vol if mood == "listening" else 2.8
                oval(ex + look_x, y - 3 + look_y, r, r, fill=col, outline="")
        if mood == "speaking":
            oval(x, y + 7, 4, 1 + 3 * abs(math.sin(now * 11)), fill=col, outline="")
        elif mood == "error":
            line(x - 4, y + 9, x, y + 6, x + 4, y + 9, smooth=True, fill=col)
        else:
            line(x - 4, y + 6, x, y + 9, x + 4, y + 6, smooth=True, fill=col)

        c.create_text(50 * s, H / 2 * s, text=words, anchor="w", fill="#cdefff",
                      font=("Segoe UI Semibold", -int(13 * s)))

        # live mic bars: they move whenever the mic picks anything up
        for i in range(5):
            h = 2 + 11 * vol * (0.6 + 0.4 * math.sin(now * 12 + i * 1.7))
            line(W - 38 + i * 5, H / 2 - h, W - 38 + i * 5, H / 2 + h, width=3 * s, fill=col)
        root.after(40, frame)

    frame()
    root.mainloop()
