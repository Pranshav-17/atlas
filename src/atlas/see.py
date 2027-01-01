"""ATLAS's eyes for windows that name nothing in the accessibility tree: find a label or an icon in a picture of the window.

Words come from Windows' own text recognition (50 ms), icons from the local vision model (2 s). All of it stays on this PC.
What is read here is untrusted text, like the names in hands.py."""

from __future__ import annotations

import base64
import ctypes
import io
import json
import time
from ctypes import wintypes as w

import httpx
from PIL import Image

from atlas import brain
from atlas.hands import norm

Box = tuple[int, int, int, int]
_FOLD = str.maketrans("oil|", "0111", "_")  # what the recognition mixes up; never fuzzier: invoice_0412 is not invoice_0413


class _Rect(ctypes.Structure):
    _fields_ = [(c, ctypes.c_float) for c in "xywh"]


def _ocr(img: Image.Image) -> list[list[tuple[str, _Rect]]]:
    """Windows.Media.Ocr, called directly: lines of (word, place). The numbers are positions in each interface's method table."""
    import comtypes

    comtypes.CoInitialize()
    unk, com = ctypes.POINTER(comtypes.IUnknown), ctypes.WinDLL("combase")
    com.WindowsGetStringRawBuffer.restype = ctypes.c_wchar_p
    com.WindowsGetStringRawBuffer.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    com.WindowsDeleteString.argtypes = [ctypes.c_void_p]

    def get(p, slot, *a, out=unk):
        r = out()
        ctypes.WINFUNCTYPE(ctypes.HRESULT, *map(type, a), ctypes.POINTER(out))(slot, "get")(p, *a, ctypes.byref(r))
        return r

    def query(p, iid):
        r = unk()
        ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p)(0, "query")(p, ctypes.byref(comtypes.GUID(iid)), ctypes.byref(r))
        return r

    def factory(name, iid):
        h, p = ctypes.c_void_p(), unk()
        com.WindowsCreateString(ctypes.c_wchar_p(name), len(name), ctypes.byref(h))
        hr = com.RoGetActivationFactory(h, ctypes.byref(comtypes.GUID(iid)), ctypes.byref(p))
        com.WindowsDeleteString(h)
        if hr:
            raise ctypes.WinError(hr)
        return p

    def text(p):
        h = get(p, 7, out=ctypes.c_void_p)
        s = com.WindowsGetStringRawBuffer(h, None)
        com.WindowsDeleteString(h)
        return s

    def each(p):
        return [get(p, 6, w.UINT(i)) for i in range(get(p, 7, out=w.UINT).value)]

    raw = img.convert("L").tobytes()
    buf = get(factory("Windows.Storage.Streams.Buffer", "{71af914d-c10f-484b-bc50-14bc623b3a27}"), 6, w.UINT(len(raw)))
    ctypes.WINFUNCTYPE(ctypes.HRESULT, w.UINT)(8, "put_Length")(buf, len(raw))
    ctypes.memmove(get(query(buf, "{905a0fef-bc53-11df-8c49-001e4fc686da}"), 3, out=ctypes.c_void_p).value, raw, len(raw))
    bmp = get(factory("Windows.Graphics.Imaging.SoftwareBitmap", "{df0385db-672f-4a9d-806e-c2442f343e86}"), 9,
              buf, ctypes.c_int(62), ctypes.c_int(img.width), ctypes.c_int(img.height))  # 62 = 8-bit grey
    engine = get(factory("Windows.Media.Ocr.OcrEngine", "{5bffa85a-3384-3540-9940-699120d428a8}"), 10)
    if not engine:  # no recognition for any of the user's languages
        return []
    job = get(engine, 6, bmp)
    info, end = query(job, "{00000036-0000-0000-c000-000000000046}"), time.time() + 5
    while (state := get(info, 7, out=ctypes.c_int).value) == 0 and time.time() < end:
        time.sleep(0.005)
    if state != 1:
        return []
    return [[(text(x), get(x, 6, out=_Rect)) for x in each(get(line, 6))] for line in each(get(get(job, 8), 6))]


def read(img: Image.Image) -> list[dict]:
    """Every label in the picture, in the shape of hands._elements(), so its find() and needs_yes() work on them too."""
    out = []
    for line in _ocr(img):
        parts, high = [[line[0]]], max(r.h for _, r in line)
        for a, b in zip(line, line[1:], strict=False):  # File  Edit  View: a gap as wide as the line is high makes it another label
            if b[1].x - a[1].x - a[1].w > high:
                parts.append([])
            parts[-1].append(b)
        for p in parts:
            name = " ".join(t for t, _ in p)
            out.append({"name": name[:60], "kind": "text", "full": name,
                        "box": (int(min(r.x for _, r in p)), int(min(r.y for _, r in p)), int(max(r.x + r.w for _, r in p)), int(max(r.y + r.h for _, r in p)))})
    return out


def _key(t: str) -> str:
    return "".join(norm(t)).translate(_FOLD)


def labels(els: list[dict], want: str) -> list[dict]:
    """The labels that say this, else the ones that start with it and are hardly longer ("Buy" -> "Buy ₹1,299", but not a sentence)."""
    me, n = _key(want), len(norm(want))
    if len(me) < 2 and not me.isdigit():  # "the X" is a drawing
        return []
    hits = [e for e in els if _key(e["full"]) == me]
    if not hits:
        longer = [e for e in els if n < len(norm(e["full"])) <= n + 2 and _key(" ".join(norm(e["full"])[:n])) == me]
        hits = [e for e in longer if len(norm(e["full"])) == min(len(norm(x["full"])) for x in longer)]
    return hits


_BOXES = {"type": "object", "required": ["matches"], "properties": {"matches": {"type": "array", "maxItems": 3, "items": {
    "type": "object", "required": ["bbox_2d", "drawn"], "properties": {
        "bbox_2d": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}, "drawn": {"type": "string"}}}}}}


def _look(img: Image.Image, want: str) -> tuple[Box, str] | None:
    """Where the model sees it, and what it says is drawn there. It answers in thousandths of the picture. None = nowhere, or in more than one place."""
    small, buf = img.convert("RGB"), io.BytesIO()
    small.thumbnail((1280, 1280), Image.LANCZOS)  # smaller loses the small icons, larger only takes longer
    small.save(buf, "JPEG", quality=90)
    what = want if want.lower().startswith("the ") else f'the button or label "{want}"'
    r = httpx.post(f"{brain.OLLAMA}/api/chat", timeout=60, json={
        "model": brain.MODEL, "stream": False, "think": False, "keep_alive": -1, "format": _BOXES,
        "options": {**brain.OPTIONS, "temperature": 0, "num_predict": 160},
        "messages": [{"role": "user", "images": [base64.b64encode(buf.getvalue()).decode()], "content":
                      f"Locate every instance of {what} in this picture of a program's window. Often there is none: then the list is empty. "
                      "For each say in two or three words what is really drawn there. "
                      'JSON: {"matches": [{"bbox_2d": [x1, y1, x2, y2], "drawn": "..."}]}'}]})
    r.raise_for_status()
    try:
        found = [(*m["bbox_2d"], m["drawn"]) for m in json.loads(r.json()["message"]["content"])["matches"]]
    except (ValueError, KeyError):  # cut off
        return None
    out: list[tuple[Box, str]] = []
    for x0, y0, x1, y1, drawn in found:
        b = (x0 * img.width // 1000, y0 * img.height // 1000, x1 * img.width // 1000, y1 * img.height // 1000)
        if b[2] > b[0] and b[3] > b[1] and not any(o[0] <= (b[0] + b[2]) / 2 <= o[2] and o[1] <= (b[1] + b[3]) / 2 <= o[3] for o, _ in out):
            out.append((b, drawn[:60]))
    return out[0] if len(out) == 1 else None


def icon(img: Image.Image, want: str, els: list[dict]) -> tuple[Box, str] | None:
    """Where this drawing is and what it looks like, for what has no words on it. els: the words in the picture. None = not there, or not clear which."""
    if not (hit := _look(img, want)):
        return None
    b, first = hit
    wide, high = int(img.width * 0.3), int(img.height * 0.3)  # a second look from close by: puts it right, or finds it was something else
    x, y = min(max((b[0] + b[2] - wide) // 2, 0), img.width - wide), min(max((b[1] + b[3] - high) // 2, 0), img.height - high)
    hit = _look(img.crop((x, y, x + wide, y + high)).resize((800, 800 * high // wide), Image.LANCZOS), want)
    if not hit:
        return None
    b, drawn = hit
    b = tuple(o + v * wide // 800 for o, v in zip((x, y, x, y), b, strict=True))
    cx, cy, me = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, set(norm(want))
    for e in els:  # it points at text that says something else
        x0, y0, x1, y1 = e["box"]
        said = set(norm(e["full"]))
        if x0 <= cx <= x1 and y0 <= cy <= y1 and len(_key(e["full"])) > 2 and not (me <= said or said <= me):
            return None
    return b, f"{first}, {drawn}"
