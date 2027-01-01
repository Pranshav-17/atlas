"""Control from the user's phone: who may connect, pairing, and the private Tailscale address.

ATLAS only listens inside this PC. The phone comes in through `tailscale serve`, which also runs on this PC, so it
gets a port of its own: a request on that port is never mistaken for one from ATLAS's own window."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from atlas import tools

PORT = int(os.environ.get("ATLAS_PORT", "7700"))
PHONE_PORT = PORT + 1
FILE = tools.DATA / "phone.json"  # only a hash of the paired phone's key, and when it was last used
KEEP = 30 * 86400  # a pairing that isn't used for this long ends
_file = threading.Lock()
_code: tuple[str, float, int] = ("", 0.0, 0)  # (pairing code, valid until, tries left)


def at_door(conn) -> bool:
    """Did this come in on the phone's port, from the phone page itself? It may then see the pairing screen."""
    return conn.scope["server"][1] == PHONE_PORT and not _foreign(conn)


def _foreign(conn) -> bool:
    """Sent by some other website open in the browser."""
    origin = conn.headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != conn.headers.get("host")


def who(conn) -> str | None:
    """"window" (ATLAS's own window on this PC), "phone" (the paired one), or None: refuse it."""
    if _foreign(conn):
        return None
    if conn.scope["server"][1] == PHONE_PORT:
        return "phone" if _known(conn.cookies.get("atlas", "")) else None
    # Another name for this address means a website pointed its own domain here (DNS rebinding).
    return "window" if conn.headers.get("host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}") else None


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _read() -> dict:
    """What's kept of the paired phone: {"key", "seen"}. {} = there's none. Only reads: what asks whether a phone is paired must not change it."""
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return {"key": str(d["key"]), "seen": float(d.get("seen", 0))}  # 0: paired before this was kept
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _used(d: dict) -> None:
    with contextlib.suppress(OSError):
        tools.write_json(FILE, {"key": d["key"], "seen": time.time()})


def _fresh(d: dict) -> bool:
    return bool(d) and (not d["seen"] or time.time() - d["seen"] < KEEP)


def begin() -> None:
    """When ATLAS starts: a phone that was paired before its use was kept counts from now."""
    with _file:
        if (d := _read()) and not d["seen"]:
            _used(d)


def _known(key: str) -> bool:
    with _file:  # a phone that's being replaced must not be written back
        d = _read()
        if not _fresh(d) or not secrets.compare_digest(d["key"], _hash(key)):
            return False
        if abs(time.time() - d["seen"]) > 86400:  # once a day is enough to know it's in use
            _used(d)
        return True


def paired() -> bool:
    """Is there a phone that may come in?"""
    with _file:
        return _fresh(_read())


def ended(key: str | None = None) -> bool:
    """There is a phone, but it wasn't used for too long. With a key: and it's the one with this key."""
    with _file:
        d = _read()
        return bool(d) and not _fresh(d) and (key is None or secrets.compare_digest(d["key"], _hash(key)))


def new_code() -> str:
    global _code
    _code = (f"{secrets.randbelow(10**6):06}", time.time() + 300, 5)
    return _code[0]


def pair(code: str) -> str | None:
    """The phone's new key if the code is right. It replaces any phone paired before."""
    global _code
    want, until, tries = _code
    if not tries or time.time() > until:
        return None
    if not secrets.compare_digest(re.sub(r"\s", "", code).encode(), want.encode()):
        _code = (want, until, tries - 1)
        return None
    _code = ("", 0.0, 0)
    key = secrets.token_urlsafe(32)
    with _file:
        tools.write_json(FILE, {"key": _hash(key), "seen": time.time()})
    return key


def forget() -> None:
    with _file:
        FILE.unlink(missing_ok=True)


_EXE = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale/tailscale.exe"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(_EXE), *args], capture_output=True, text=True, encoding="utf-8", timeout=15,
                          creationflags=tools.NOWIN)


def _leads(port: int) -> set[str]:
    """Where Tailscale sends what comes in on this port of the PC's private address. Empty: the port is free."""
    s = json.loads(_run("serve", "status", "--json").stdout or "{}") or {}
    to = (s.get("TCP") or {}).get(str(port)) or {}
    pages = [p for at, w in (s.get("Web") or {}).items() if at.endswith(f":{port}") for p in (w.get("Handlers") or {}).values()]
    return {str(x).rsplit("//", 1)[-1] for x in ([to["TCPForward"]] if to.get("TCPForward") else [p.get("Proxy") for p in pages] or ["?"] * bool(to))}


_HERE = {f"127.0.0.1:{PHONE_PORT}"}


def shut() -> None:
    """Without a phone nothing has to come in, so what address() opened is closed. What another program opened stays."""
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        for kind, port in (("tcp", PHONE_PORT), ("https", 443)):
            if _leads(port) == _HERE:
                _run("serve", f"--{kind}={port}", "off")


def address() -> tuple[str, str]:
    """(the address to open on the phone, "") or ("", what the user has to do first)."""
    if not _EXE.exists():
        return "", "Install Tailscale on this PC and on your phone (tailscale.com/download), sign in to both, then try again."
    try:
        s = json.loads(_run("status", "--json").stdout or "{}")
        if s.get("BackendState") != "Running":
            return "", "Open Tailscale on this PC and sign in, then try again."
        me = s.get("Self") or {}
        number = next((ip for ip in me.get("TailscaleIPs") or [] if "." in ip), "")
        # Private to the user's own devices and encrypted by Tailscale either way, but phones only let a page use
        # the microphone over https, which the user has to switch on in Tailscale.
        secure = bool(s.get("CertDomains")) and _leads(443) <= _HERE  # another program's page there isn't pushed out
        said = "" if number else "this PC has no address yet"
        # By number, not by name: a phone with a private DNS of its own (an ad blocker, say) can't look up Tailscale's names.
        for port, to in ((f"--tcp={PHONE_PORT}", f"tcp://127.0.0.1:{PHONE_PORT}"), ("--https=443", str(PHONE_PORT)))[:2 if secure else 1]:
            r = _run("serve", "--bg", port, to)
            said += r.stdout + r.stderr if r.returncode else ""
    except subprocess.TimeoutExpired as exc:  # it waits when something must be switched on in the browser first
        said = "".join(o.decode("utf-8", "replace") if isinstance(o, bytes) else o or "" for o in (exc.stdout, exc.stderr)) \
            or "it took too long to answer"
    except (OSError, ValueError) as exc:
        said = str(exc)
    return ("", f"Tailscale says: {' '.join(said.split())[:300]}") if said else (f"https://{me['DNSName'].rstrip('.')}" if secure else f"http://{number}:{PHONE_PORT}", "")
