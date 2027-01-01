"""Files and copied text between the laptop and the paired phone. They're only put down: nothing is opened or run, here or there.

The phone fetches a file the user sent to it with a ticket that works once, and hands in what was shared with ATLAS on it."""

from __future__ import annotations

import contextlib
import itertools
import re
import secrets
import time
import unicodedata
from collections.abc import AsyncIterable
from pathlib import Path

from atlas import chat, device, everyday, hands, web

MOST = 200 * 2**20  # a file
LONG = 100_000  # letters of copied text: Android passes no more than about a megabyte on
# Documents, pictures, sound and video. Programs, scripts and web pages are neither taken nor sent.
KINDS = web.SAFE | set(".doc .xls .ppt .odt .ods .odp .rtf .heic .heif .opus .aac .amr .3gp .ics .vcf .json .srt".split())
_HUSH = "ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore", "CanIncludeInClipboardHistory"  # how browsers and password managers mark a copied password
_tickets: dict[str, tuple[Path, float]] = {}


# -- from the phone ------------------------------------------------------------------------

def name(raw: str) -> str | None:
    """A safe name for a file: no folders, and nothing that only looks like a picture. None = not a kind that's taken."""
    n = "".join(c for c in raw.replace("\\", "/").rsplit("/", 1)[-1] if unicodedata.category(c)[0] != "C")
    p = Path(re.sub(r'[<>:"|?*]', "_", n).strip(" ."))
    if p.suffix.lower() not in KINDS:
        return None
    dos = re.match(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt).)\s*(?:\.|$)", p.name, re.I)  # Windows would open a device
    return "_" * bool(dos) + p.stem[:100].rstrip(" .") + p.suffix


async def take(raw: str, chunks: AsyncIterable[bytes]) -> tuple[int, str]:
    """Put a file from the phone into Downloads: (200, its name there) or (what went wrong, "")."""
    if not (n := name(raw)):
        return 415, ""
    part, got = web.DOWNLOADS / f"{secrets.token_hex(8)}.part", 0
    try:
        with part.open("xb") as f:
            async for c in chunks:
                got += len(c)
                if got > MOST:
                    return 413, ""
                f.write(c)
        return 200, _put(part, Path(n))
    except OSError:  # the disk is full, most likely
        return 507, ""
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


def _put(part: Path, n: Path) -> str:
    for i in itertools.count(1):
        to = web.DOWNLOADS / (n.name if i == 1 else f"{n.stem} ({i}){n.suffix}")
        try:
            part.rename(to)  # Windows never does that over another file
        except FileExistsError:
            continue
        with contextlib.suppress(OSError), open(f"{to}:Zone.Identifier", "w") as mark:  # as for any download: Word and others then open it without its macros
            mark.write("[ZoneTransfer]\nZoneId=3\n")
        return to.name
    raise AssertionError


def caller(shown: str) -> str:
    """What's said when the phone rings."""
    who = " ".join("".join(c if unicodedata.category(c)[0] != "C" else " " for c in shown).split())[:60]
    return f"{who} is calling." if re.search(r"[^\W\d_]", who) else "Someone who isn't in your contacts is calling."


# -- to the phone --------------------------------------------------------------------------

def give(what: str) -> str:
    """Send a file to the phone. "" = what was copied."""
    if what:
        files = _here() if re.fullmatch(r"(?:this|that|it|these|those)(?: \w+)?|the (?:selected|open) \w+", what, re.I) else chat.files(what)[0]
    elif not (files := _copied()):
        return _text()
    files = [p for p in files if p.is_file()]
    if not files:
        return "I don't see which file you mean. Select it in its folder, or tell me its name. For a text or a link, copy it and say “send what I copied to my phone”." if what else "What you copied isn't a file."
    if bad := next((p for p in files if p.suffix.lower() not in KINDS), None):
        return f"I don't send {bad.name}: only documents, pictures, music, videos and zip files."
    if big := next((p for p in files if p.stat().st_size > MOST), None):
        return f"{big.name} is too big: {MOST >> 20} megabytes is the most I send."
    if len(files) > 20:
        return f"That's {len(files)} files. Twenty at a time is the most, or put them in a zip file."
    there = []
    for p in files:
        try:
            there.append(device.call("file", 40, ticket=ticket(p), name=p.name, size=p.stat().st_size)["saved"])
        except device.Trouble as why:
            return f"{len(there)} of {len(files)} went over. {why}" if there else str(why)
    what = files[0].name if len(files) == 1 else f"{len(files)} files"
    return f"{what} {'is' if len(files) == 1 else 'are'} in your phone's Downloads." if all(there) else f"Sending {what}. Your phone says when it's there, in its Downloads."


def _text() -> str:
    import win32clipboard as c

    if any(c.IsClipboardFormatAvailable(c.RegisterClipboardFormat(f)) for f in _HUSH):
        return device._WHY["secret"]
    if not (text := everyday.clipboard().strip()):
        return "There's no copied text or file. A copied picture has to be saved first."
    if len(text) > LONG:
        return "That's too much text to copy over. Save it as a file, and I'll send that."
    device.call("copy", text=text)
    return "Copied on your phone. Hold a text box there and press Paste."


def _copied() -> list[Path]:
    """The files that were copied in a folder."""
    import win32clipboard as c

    with contextlib.suppress(Exception):  # another program is using it
        c.OpenClipboard()
        try:
            return [Path(p) for p in c.GetClipboardData(15)] if c.IsClipboardFormatAvailable(15) else []
        finally:
            c.CloseClipboard()
    return []


def _here() -> list[Path]:
    """The files that are selected in the folder in front, or the one that's open there."""
    h = next((x for x in hands._tops() if not hands._own(x) and not hands.u32.IsIconic(x)), 0)
    title = hands._title(h)
    if hands._exe(h) == "explorer.exe":
        return _selected(h, title)
    if p := web.reading(title):
        return [p]
    for bit in re.split(r" [-–—|] ", title):  # "IMG_1.jpg - Photos"
        bit = bit.strip("*●• ")
        if Path(bit).suffix.lower() in KINDS and (p := web._find(bit)) and p.name == bit:
            return [p]
    return []


def _selected(h: int, title: str) -> list[Path]:
    import comtypes
    import comtypes.client

    comtypes.CoInitialize()
    open_ = comtypes.client.CreateObject("Shell.Application", dynamic=True).Windows()
    tabs = [w for i in range(open_.Count) if (w := open_.Item(i)) is not None and w.HWND == h]
    tabs.sort(key=lambda w: not title.startswith(w.LocationName))  # the tab in front first
    picked = tabs[0].Document.SelectedItems() if tabs else None
    return [Path(picked.Item(i).Path) for i in range(picked.Count)] if picked else []


def ticket(p: Path) -> str:
    """With this the phone may fetch that file: once, in the next ten minutes."""
    now = time.time()
    for old in [t for t, (_, until) in _tickets.items() if until < now]:
        del _tickets[old]
    t = secrets.token_urlsafe(16)
    _tickets[t] = (p, now + 600)
    return t


def fetched(t: str) -> Path | None:
    p, until = _tickets.pop(t, (None, 0.0))
    return p if p and time.time() < until and p.is_file() else None
