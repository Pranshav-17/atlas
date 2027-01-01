"""ATLAS's backup: once a day, a copy of his code and of what he has learnt goes to every drive that has a folder "ATLAS backup"."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import threading
import time
import zipfile
from datetime import date
from pathlib import Path

from atlas import tools

log = logging.getLogger("atlas.backup")
ROOT = Path(__file__).parents[2]
FOLDER, KEEP = "ATLAS backup", 14
_one = threading.Lock()  # he may be asked for one just as the daily one runs
_NAME = re.compile(r"ATLAS (\d{4}-\d\d-\d\d)\.zip")
_SKIP = {".venv", ".ruff_cache", "__pycache__", "build"}  # made again by the setup
# What he has learnt and the key of the phone app. Left out on purpose: the chat and the user's voice, which "Clear chat" and
# "forget my voice" promise to delete, the phone's pairing key, and the voice models, which can be downloaded again.
_KINDS = {".json", ".npz", ".jks", ".txt"}
_NOT = {"phone.json"}
HOW = """How to bring ATLAS back from this backup

1. Unzip it. There are two folders in it: "atlas" and "memory".
2. Put "atlas" where you keep your projects.
3. Copy everything in "memory" into the folder .atlas in your user folder (C:\\Users\\your name\\.atlas). Make that folder if it isn't there.
4. On a new PC, follow "Setup" in atlas\\README.md. On this PC, run "uv sync" in the atlas folder.
5. Start him with "Start ATLAS.cmd". Teach him your voice again with "learn my voice", and pair your phone again.

Keep this file to yourself: it holds his notes about you and the key that signs your phone app.
"""


def places() -> list[Path]:
    return [p for d in os.listdrives() if (p := Path(d, FOLDER)).is_dir()]


def copies(place: Path) -> list[Path]:
    """His backups there, oldest first. Nothing else in that folder is ever touched."""
    return sorted(p for p in place.iterdir() if _NAME.fullmatch(p.name))


def _write(new: Path) -> None:
    with open(new, "wb") as f:
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("HOW TO RESTORE.txt", HOW)
            for top, dirs, names in os.walk(ROOT):
                dirs[:] = [d for d in dirs if d not in _SKIP]
                for n in names:
                    z.write(p := Path(top, n), Path("atlas", p.relative_to(ROOT)))
            for p in tools.DATA.iterdir():
                if p.suffix in _KINDS and p.name not in _NOT:
                    z.write(p, Path("memory", p.name))
        f.flush()
        os.fsync(f.fileno())  # a pendrive may be pulled out right after
    with zipfile.ZipFile(new) as z:
        if bad := z.testzip():
            raise OSError(f"{bad} can't be read back")


def make(place: Path) -> Path:
    """Write today's backup, check it, and only then let go of the oldest ones."""
    to, new = place / f"ATLAS {date.today()}.zip", place / "ATLAS.new"
    with _one:
        try:
            _write(new)
            os.replace(new, to)
        finally:
            new.unlink(missing_ok=True)
        for old in copies(place)[:-KEEP]:
            old.unlink()
    log.info("backed up to %s", place)
    return to


def backup(pendrive: bool = False) -> str:
    """Right now, everywhere. pendrive: also make the folder on the one that's plugged in."""
    if pendrive:
        sticks = [d for d in os.listdrives() if ctypes.windll.kernel32.GetDriveTypeW(d) == 2 and os.path.isdir(d)]
        if len(sticks) != 1:
            return "I don't see a pendrive." if not sticks else "I see more than one pendrive. Leave only the right one in."
        Path(sticks[0], FOLDER).mkdir(exist_ok=True)
    if not (where := places()):
        return f"I have no place for it yet. Make a folder called {FOLDER} on another drive, or plug in a pendrive and say “back yourself up to my pendrive”."
    try:
        for p in where:
            make(p)
    except OSError as why:
        log.warning("backup failed: %s", why)
        return f"I couldn't back up to {p.drive[0]}: {why.strerror or why}."
    return f"Backed up to {' and '.join(p.drive[0] for p in where)}."


def last() -> str:
    """When the newest backup was made, and where."""
    newest = [(c[-1], p.drive[0]) for p in places() if (c := copies(p))]
    if not newest:
        return "There's no backup yet. Say “back yourself up”."
    said = [f"{'today' if (d := _NAME.fullmatch(f.name)[1]) == str(date.today()) else date.fromisoformat(d).strftime('%d %B').lstrip('0')} on {drive}" for f, drive in newest]
    return f"Last backup: {' and '.join(said)}."


def run(bus) -> None:
    """Looks every minute, so a pendrive gets its copy soon after it's plugged in."""
    failed: set[tuple] = set()
    while True:
        time.sleep(60)
        try:
            for p in places():
                today = (p, date.today())
                if today not in failed and not (p / f"ATLAS {date.today()}.zip").exists():
                    try:
                        make(p)
                        bus.emit(type="info", text=f"💾 Backed up to {p.drive}")
                    except OSError as why:
                        failed.add(today)  # once a day is enough to hear about it
                        log.warning("backup to %s failed: %s", p, why)
                        bus.emit(type="info", text=f"I couldn't back up to {p.drive} today: {why.strerror or why}. Say “back yourself up” to try again.")
        except OSError as why:
            log.warning("looking for backup places failed: %s", why)  # a pendrive that was just pulled out
