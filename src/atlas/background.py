"""What ATLAS does without being asked: he starts with Windows, stays on without a window, and makes room for games."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path

import httpx
import psutil

from atlas import brain as brain_mod
from atlas import hands, tools

log = logging.getLogger("atlas.background")
ROOT = Path(__file__).parents[2]
LINK = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/ATLAS.lnk"  # what Task Manager lists under Startup apps
_GAMES = re.compile(r"\\steamapps\\common\\(?!wallpaper_engine|steamvr)|\\epic games\\(?!launcher|directx)|\\overwatch|\\riot games\\(?!riot client)|\\xboxgames\\|\\ea games\\|\\ubisoft game launcher\\games\\|"
                    r"\\rockstar games\\(?!launcher|social club)|\\gog galaxy\\games\\|\\gog games\\", re.I)


# -- starting with Windows -----------------------------------------------------------------


def starts() -> bool:
    return LINK.exists()


def start_up(on: bool | None = None) -> str:
    if on is None:
        return "Yes, I start with Windows." if starts() else "No. Say “start with Windows” if you want that."
    if not on:
        LINK.unlink(missing_ok=True)
        return "I won't start with Windows any more."
    import comtypes.client

    comtypes.CoInitialize()
    s = comtypes.client.CreateObject("WScript.Shell", dynamic=True).CreateShortcut(str(LINK))
    s.TargetPath, s.Arguments, s.WorkingDirectory = str(Path(sys.prefix) / "Scripts/pythonw.exe"), "-m atlas.app --background", str(ROOT)
    s.Save()
    return "I'll start with Windows from now on, quietly in the background."


# -- room for games ------------------------------------------------------------------------


def is_game(path: str, full: bool, d3d: bool) -> bool:
    """Its folder says so, or it has the whole screen to itself the way only games take it."""
    return bool(_GAMES.search(path)) or full and d3d and Path(path).name.lower() not in hands.BROWSERS


def game() -> int:
    """The process of the game in front. 0 = none."""
    h, pid = hands.u32.GetForegroundWindow(), wintypes.DWORD()
    hands.u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    try:
        path = psutil.Process(pid.value).exe()
    except (psutil.Error, OSError):
        return 0
    r, state = wintypes.RECT(), ctypes.c_int()
    hands.u32.GetWindowRect(h, ctypes.byref(r))
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))  # 3 = a full-screen Direct3D program
    full = r.right - r.left >= hands.u32.GetSystemMetrics(0) and r.bottom - r.top >= hands.u32.GetSystemMetrics(1)
    return pid.value if is_game(path, full, state.value == 3) else 0


def bloated() -> bool:
    """An Ollama that ATLAS didn't start keeps every prompt it has seen in memory, up to 8 GB."""
    return any(p.info["name"] == "llama-server.exe" and p.info["memory_info"] and p.info["memory_info"].private > 8 * 2**30 for p in psutil.process_iter(["name", "memory_info"]))


def make_room(brain, bus) -> None:
    """While a game runs, its graphics memory comes first: the model leaves, comes back for a request, and leaves again.

    The same after five quiet minutes in light mode, or when the laptop is nearly out of memory: that gives 1 GB of it back, and 3.7 GB of the graphics card's."""
    playing = 0
    while True:
        time.sleep(5)
        try:
            if playing and not psutil.pid_exists(playing):
                playing = 0
                brain_mod.warm_up()
                bus.emit(type="info", text="🎮 The game is closed, so I'm fully awake again.")
            elif not playing and (playing := game()):
                bus.emit(type="info", text="🎮 A game is running, so I've left the graphics memory to it. Your first request takes a few seconds longer.")
                brain.at = 0.0
            if time.time() - brain.at < 60 or brain.lock.locked():
                continue
            idle = time.time() - brain.at > 300 and (tools.setting("light", False) or psutil.virtual_memory().percent > 92)
            if (playing or idle) and brain_mod.loaded():
                brain_mod.rest()
            elif not playing and bloated():
                log.info("the model's memory has grown: loading it afresh")
                brain_mod.rest()
                time.sleep(2)
                brain_mod.warm_up()
        except (httpx.HTTPError, OSError) as why:
            log.warning("couldn't make room: %s", why)
