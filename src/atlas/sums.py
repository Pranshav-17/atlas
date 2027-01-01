"""Sums and unit conversions, worked out here. A small language model guesses at arithmetic; this doesn't."""

from __future__ import annotations

import ast
import math
import operator
import re
import time

import httpx

_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: i * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_BIG = {"hundred": 100, "thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "million": 10**6, "crore": 10**7, "crores": 10**7, "billion": 10**9}
_WORD = "|".join([*_ONES, *_TENS, *_BIG])

last = (0.0, 0.0)  # the last answer, and when: what "that" means
_asked = 0.0  # when he asked "out of how much?"


def digits(text: str) -> str:
    """"twenty three point five" -> "23.5", inside any sentence."""
    def number(m: re.Match) -> str:
        total, part, before = 0, 0, []
        for w in re.findall(r"[a-z]+", m[0].lower()):
            low = part % 100
            if (w in _ONES or w in _TENS) and low and not (low in _TENS.values() and 0 < _ONES.get(w, 0) < 10):  # "seven thirty" is two numbers
                before.append(str(total + part))
                total = part = 0
            if w in _BIG:
                part = max(part, 1) * _BIG[w]
                if _BIG[w] > 100:
                    total, part = total + part, 0
            elif w != "and":
                part += _ONES.get(w, 0) + _TENS.get(w, 0)
        return " ".join([*before, str(total + part)])

    text = re.sub(r"(?<=\d),(?=\d{2,3}\b)", "", text)
    text = re.sub(rf"\b(\d+(?:\.\d+)?) ({'|'.join(w for w in _BIG if w != 'hundred')})\b", lambda m: f"{float(m[1]) * _BIG[m[2].lower()]:.10g}", text, flags=re.I)  # "2.5 lakh"
    text = re.sub(rf"\b(?:{_WORD})(?:(?:[ -]|(?<=hundred) and |(?<=thousand) and )(?:{_WORD}))*\b", number, text, flags=re.I)
    return re.sub(r"(\d+) point ((?:\d ?)+)", lambda m: f"{m[1]}.{m[2].replace(' ', '')}" + (" " if m[2].endswith(" ") else ""), text)


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def _work_out(node) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_work_out(node.operand))
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "sqrt" and len(node.args) == 1:
        return math.sqrt(_work_out(node.args[0]))
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _work_out(node.left), _work_out(node.right)
        if isinstance(node.op, ast.Pow) and (abs(a) > 1e6 or abs(b) > 100):
            raise OverflowError
        return _OPS[type(node.op)](a, b)
    raise ValueError("not a sum")


def spoken(n: float) -> str:
    if abs(n) >= 1e15 or 0 < abs(n) < 0.001:
        return f"about {n:.3g}"
    n = round(n, 2 if abs(n) >= 1 else 4)
    return f"{n:,.4f}".rstrip("0").rstrip(".")


_LEAD = re.compile(r"^[^\w(]*(?:(?:so|and|now|okay|then|please|tell me|can you|could you|what(?:'s| is| are| was| does| do)?|how much (?:is|are|does|do)|calculate|compute|work out|solve|find|add(?: up)?|the|answer|sum|total|result|value|of|to|"
                   r"(?:hot|what|watt|but|that|it) is)\s+)*", re.I)
_SPOKEN = [(r"\b(?:to the power(?: of)?|raised to(?: the power(?: of)?)?|power)\b|\^", "**"), (r"\bsquared\b|²", "**2"), (r"\bcubed\b", "**3"),
           (r"\b(?:square root|root) of (\d+(?:\.\d+)?)", r"sqrt(\1)"), (r"\b(?:multiplied by|times|multiply(?: by)?|into)\b|(?<=\d)\s*[x×]\s*(?=\d)", "*"),
           (r"\b(?:divided by|divide(?: by)?|over|upon)\b|÷", "/"), (r"\b(?:plus|add(?:ed to)?|and)\b", "+"), (r"\b(?:minus|less|subtract(?:ed by)?|take away)\b|[−–]", "-"),
           (r"\b(?:mod|modulo)\b", "%%")]


def calc(text: str) -> str | None:
    """The answer when all of this is a sum. None = it isn't one."""
    global last, _asked
    asked, _asked = time.time() - _asked < 60, 0.0
    t = digits(text.lower().strip(" .?!=")).replace("₹", "").replace("$", "")
    t = re.sub(r"\b(?:marks?|points|equals?(?: to)?|in total|altogether|total|rupees|dollars|bucks|exactly)\b", " ", t)
    recent = time.time() - last[1] < 180
    n = r"(\d+(?:\.\d+)?)"
    if m := re.fullmatch(rf".*?\b(?:percent(?:age)?|%) .*?\b{n}\s*(?:divided by|out of|over|/|of|upon)\s*{n}\W*", t) or re.fullmatch(rf"(?:.*? )?{n}\s*(?:out of|divided by|over|/)\s*{n}\b\D*?(?:percent(?:age)?|%)(?: (?:is|was|would) (?:that|it|this)| (?:be|come to|make))?\W*", t):
        a, b = float(m[1]), float(m[2])
        return _tell(100 * a / b, " percent") if b else "Nothing can be divided by zero."
    if recent and (m := re.fullmatch(rf"\W*(?:and )?(?:so )?(?:what(?:'s| is)?|calculate|tell me)?\s*(?:the |my |its )?percent(?:age)?(?: (?:of|for) (?:that|it|this))?(?:,? (?:out of|if it'?s out of|from) {n})?\W*", t)):
        if m[1] and float(m[1]):
            return _tell(100 * last[0] / float(m[1]), " percent")
        _asked = time.time()
        return "Out of how much?"
    if asked and (m := re.fullmatch(rf"\W*(?:it'?s |it is )?(?:out of )?{n}\W*", t)) and float(m[1]):
        return _tell(100 * last[0] / float(m[1]), " percent")
    if m := re.fullmatch(r".*?\b(?:average|mean) of ([\d.,\s]+(?:(?:,| and|\+)\s*[\d.]+)*)\W*", t.replace("+", " ")):
        if len(ns := [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m[1])]) > 1:
            return _tell(sum(ns) / len(ns))
    if m := re.fullmatch(rf"(?:split|divide|share) {n} (?:between|among|by|into|with) {n}(?: \w+)*\W*", t):
        return _tell(float(m[1]) / float(m[2]), " each" if m[2] != "1" else "") if float(m[2]) else "Nothing can be divided by zero."
    if recent:  # "divide that by 9", "add 10 to that", "plus 5"
        t = re.sub(r"\b(?:that|it|this|the answer|the result)\b", f"({last[0]!r})", t)
        if m := re.fullmatch(rf"\W*(?:(?:and|now|then|so) )*(?:(multiply|times|divide|subtract|add) (\(.+?\)) (?:by|to|from) {n}|(add|subtract) {n} (?:to|from) (\(.+?\)))", t):
            word, a, b = (m[1], m[2], m[3]) if m[1] else (m[4], m[6], m[5])
            t = f"{a} {dict(multiply='*', times='*', divide='/', add='+', subtract='-')[word]} {b}"
        t = re.sub(r"^\W*(?:(?:and|now|then|so) )*(?=(?:plus|minus|times|multiplied by|divided by)\b)", f"({last[0]!r}) ", t)
    t = _LEAD.sub("", t)
    t = re.sub(r"\b(?:(\d+) |a |an )?(half|third|quarter|fourth|fifth|sixth|eighth|tenth)s? of (?:a |the )?(?=\d)", lambda m: f"{m[1] or 1}/{dict(half=2, third=3, quarter=4, fourth=4, fifth=5, sixth=6, eighth=8, tenth=10)[m[2]]}*", t)
    t = re.sub(rf"{n} (?:plus|and|with) (?:an? )?{n}\s*(?:percent|%)(?: (?:gst|tax|vat|tip|service charge|interest))?", r"(\1*(1+\2/100))", t)
    t = re.sub(rf"{n}\s+(?:minus|less|with)\s+(?:a )?{n}\s*(?:percent|%)(?: (?:discount|off))?", r"\2 percent off \1", t)
    t = re.sub(rf"{n}\s*(?:percent|%)\s+(?:of|off(?: (?:on|of|from))?)\s+(?:a )?{n}(?: (?:so )?(?:what|how much) (?:do|will|would|should) i (?:have to )?pay)?", lambda m: f"({m[1]}/100*{m[2]})" if " off " not in m[0] else f"({m[2]}*(1-{m[1]}/100))", t)
    for said, sign in _SPOKEN:
        t = re.sub(said, sign, t)
    t = t.replace("%%", "%").strip()
    if not re.fullmatch(r"(?:sqrt|[\d\s.+\-*/%()])+", t) or not re.search(r"\d\)?\s*(?:[-+/%]|\*\*?)\s*\(?-?\s*(?:\d|sqrt)|sqrt\(\d|/100\*", t):
        return None
    if re.fullmatch(r"\d+(?:-\d+){1,2}|\d+/\d+/\d+", t):  # a phone number or a date
        return None
    try:
        return _tell(_work_out(ast.parse(re.sub(r"\b0+(?=\d)", "", t), mode="eval").body))
    except ZeroDivisionError:
        return "Nothing can be divided by zero."
    except OverflowError:
        return "That number is too big for me."
    except (SyntaxError, ValueError, TypeError):
        return None


def _tell(n: float, unit: str = "") -> str:
    global last
    if isinstance(n, complex):
        return "That has no real answer."
    last = (n, time.time())
    return f"{spoken(n)}{unit}."


# -- units ---------------------------------------------------------------------------------

_UNITS = {  # kind: {name: how many of the first one it is}
    "length": {"metre|meter|m": 1, "kilometre|kilometer|km": 1000, "centimetre|centimeter|cm": 0.01, "millimetre|millimeter|mm": 0.001, "mile": 1609.344, "yard": 0.9144, "foot|feet|ft": 0.3048, "inch|inches|in": 0.0254},
    "weight": {"gram|gm|g": 1, "kilogram|kilo|kg": 1000, "milligram|mg": 0.001, "tonne|ton": 10**6, "pound|lb": 453.59237, "ounce|oz": 28.349523, "stone": 6350.29318},
    "volume": {"litre|liter|l": 1, "millilitre|milliliter|ml": 0.001, "gallon": 3.785411784, "cup": 0.24, "pint": 0.473176, "tablespoon": 0.0147868, "teaspoon": 0.00492892},
    "time": {"second|sec": 1, "minute|min": 60, "hour|hr": 3600, "day": 86400, "week": 604800, "year": 31557600},
    "area": {"square metre|square meter": 1, "square foot|square feet": 0.09290304, "acre": 4046.8564224, "hectare": 10**4, "square kilometre|square kilometer": 10**6},
    "speed": {"metre per second|meter per second": 1, "kilometre per hour|kilometer per hour|kmph|km/h|kph": 1 / 3.6, "mile per hour|mph": 0.44704},
    "data": {"megabyte|mb": 1, "kilobyte|kb": 1 / 1024, "gigabyte|gb": 1024, "terabyte|tb": 1024**2},
}
_MONEY = {"INR": "rupee|₹|inr", "USD": "dollar|us dollar|american dollar|usd|\\$|buck", "EUR": "euro|eur|€", "GBP": "pound|british pound|pound sterling|gbp|£", "JPY": "yen|japanese yen|jpy", "AED": "dirham|aed",
          "CAD": "canadian dollar|cad", "AUD": "australian dollar|aud", "SGD": "singapore dollar|sgd", "CNY": "yuan|chinese yuan|cny", "CHF": "swiss franc|franc|chf"}
_NAMES = {"INR": "rupees", "USD": "US dollars", "EUR": "euros", "GBP": "pounds", "JPY": "yen", "AED": "dirhams", "CAD": "Canadian dollars", "AUD": "Australian dollars", "SGD": "Singapore dollars", "CNY": "yuan", "CHF": "Swiss francs"}
_rates: dict = {}


def _unit(word: str) -> tuple[str, float, str] | None:
    """(kind, size, its name) of a unit."""
    w = word.strip().lower()
    for kind, names in _UNITS.items():
        for name, size in names.items():
            if re.fullmatch(rf"(?:{name})s?", w) or kind == "speed" and re.fullmatch(name, re.sub(r"s(?= per )", "", w)):
                return kind, size, w
    return None


def _money(word: str) -> str | None:
    return next((code for code, names in _MONEY.items() if re.fullmatch(rf"(?:{names})s?", word.strip().lower())), None)


def _rate(a: str, b: str) -> float:
    """Today's exchange rate. Only the currency's three letters are sent."""
    if a not in _rates or time.time() - _rates[a][1] > 6 * 3600:
        _rates[a] = (httpx.get(f"https://open.er-api.com/v6/latest/{a}", timeout=8).raise_for_status().json()["rates"], time.time())
    return _rates[a][0][b]


def convert(text: str) -> str | None:
    """"10 miles to km", "how many grams in a pound", "100 dollars in rupees". None = not that."""
    if re.fullmatch(r"\W*how many days (?:are )?(?:there )?(?:in|are in) (?:a|one|the) year\W*", text, re.I):
        return "365, or 366 in a leap year."
    t = digits(re.sub(r"\b(?:an?|one)\b(?= [a-z])", "1", text.lower().strip(" .?!")))
    t = re.sub(r"(₹|\$|€|£)\s?(\d+(?:\.\d+)?)", r"\2 \1", t)
    n, u = r"(-?\d+(?:\.\d+)?)", r"((?:square |us |american |british |canadian |australian |singapore |chinese |japanese |swiss )?[a-z₹$€£/]+(?: per (?:hour|second))?(?: sterling)?)"
    if m := re.fullmatch(rf"(?:.*?\b)?{n} ?(?:foot|feet|ft)(?: and)? {n} ?(?:inch|inches|in)? (?:in|to|into|as) {u}", t) or re.fullmatch(rf"how many {u} (?:is|are|in) {n} ?(?:foot|feet|ft)(?: and)? {n} ?(?:inch|inches|in)?", t):
        g = m.groups()
        feet, inches, to = (float(g[0]), float(g[1]), g[2]) if m.re.pattern.startswith("(?:.*?") else (float(g[1]), float(g[2]), g[0])
        amount, frm = feet * 12 + inches, "inch"
    elif m := re.fullmatch(rf"(?:how (?:many|much)|what(?:'s| is)) {u} (?:is|are|in|make|for|do i get for|would be) (?:there in )?{n} ?{u}", t):
        amount, frm, to = float(m[2]), m[3], m[1]
    elif m := re.fullmatch(rf"(?:(?:convert|change|turn|what(?:'s| is| are)|how much (?:is|are)|how many is)\s+)?{n} ?(?:degrees? )?{u} (?:in|to|into|as|is how many|equals how many) (?:degrees? )?{u}", t):
        amount, frm, to = float(m[1]), m[2], m[3]
    else:
        return None
    heat = {"celsius": "c", "centigrade": "c", "c": "c", "fahrenheit": "f", "f": "f"}
    if frm in heat and to in heat and heat[frm] != heat[to]:
        return _tell((amount - 32) / 1.8 if heat[frm] == "f" else amount * 1.8 + 32, " degrees " + ("Celsius" if heat[frm] == "f" else "Fahrenheit"))
    a, b, x, y = _unit(frm), _unit(to), _money(frm), _money(to)
    if x and y and x != y:
        try:
            return f"About {_tell(amount * _rate(x, y), ' ' + _NAMES[y])}"
        except (httpx.HTTPError, KeyError, ValueError):
            return "I couldn't get today's exchange rate."
    if a and b and a[0] == b[0]:
        return _tell(amount * a[1] / b[1], " " + (b[2] if len(b[2]) < 3 or b[2].endswith("s") or b[2] in ("feet", "kmph", "mph", "km/h", "kph") or "per" in b[2] or amount * a[1] / b[1] == 1 else {"foot": "feet", "inch": "inches"}.get(b[2], b[2] + "s")))
    return None
