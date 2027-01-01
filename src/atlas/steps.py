"""Requests with several steps: "open Hotstar in Firefox, click my profile and play Special Ops season 2 episode 3".

The code keeps the order, waits for pages and finds things by their names. The small model is only asked when a
name isn't enough, because it loses its place in anything longer than one step."""

from __future__ import annotations

import difflib
import logging
import re
import time
from _ctypes import COMError
from urllib.parse import quote_plus

from atlas import apps, hands, sound, stores, sums, tools, watch, web

log = logging.getLogger("atlas.steps")

SEARCH = {  # a site's own results page, so "open Amazon and search for headphones" needs no typing on screen
    "hotstar": "https://www.hotstar.com/in/explore?search_query={}",
    "netflix": "https://www.netflix.com/search?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "amazon": "https://www.amazon.in/s?k={}",
    "flipkart": "https://www.flipkart.com/search?q={}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "reddit": "https://www.reddit.com/search/?q={}",
    "myntra": "https://www.myntra.com/{}",
    "ajio": "https://www.ajio.com/search/?text={}",
    "meesho": "https://www.meesho.com/search?q={}",
    "github": "https://github.com/search?q={}",
}
STREAM = ("hotstar", "netflix")  # shortcut: the streaming sites he knows by heart, add others when they're wanted
_VERB = (r"(?:open|launch|go to|click|press|tap|select|choose|pick|type|search|google|look up|scroll|play|watch|"
         r"continue|resume|put on|write|close|switch|(?:un)?mute|(?:(?:go|exit|make (?:it|the video)) )?full[ -]?screen)\b")
_AND = r"(?:and|then|after that|also)\b[\s,.;]*"
_SPLIT = re.compile(rf"\s*(?:[,.;]\s*(?:{_AND})*|\b{_AND}(?:{_AND})*)(?={_VERB})|"
                    r"\s+(?=(?:click|tap|select|choose)\s+(?:on\s+)?(?:my|the)\b)|(?<=profile)\s+(?=(?:play|watch)\b)", re.I)
_OPEN = re.compile(r"(?:open|launch|go to)(?: up)? (.+)", re.I)
_FIND = re.compile(r"(?:search|google|look up|find)(?: up)?(?: for)? (.+)", re.I)
_PLAY = re.compile(r"(?:play|watch|start|(?:resume|continue)(?: watching)?|put on)\s+(.+)", re.I)
_RESULT = re.compile(r"open (?:it|that|this|up|the (?:first|top|right|best)(?: (?:one|result|link|site|website))?|the (?:web)?(?:site|page|result|link))(?: up)?", re.I)
_VAGUE = re.compile(r"(?:(?:a|an|any|some|the|my)\s+)?(?:\w+\s+)?(?:series|shows?|movies?|films?|something|episodes?)(?:\s+(?:with|of|that|i|from)\b.*)?", re.I)
FAILED = re.compile(r"^(?:Something went wrong|Error|Refused|Stopped|That window|You moved|What you asked|That was taking|There's no|Windows wouldn't|I (?:couldn't|can't|don't|got stuck|stopped|looked|asked, but))")
_NUM = {n: i for i, n in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                                   "fifteen sixteen seventeen eighteen nineteen twenty".split())} \
    | {n: i for i, n in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1)} | {"to": 2, "too": 2, "for": 4}

_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}

_SITE = rf"(?:the )?({'|'.join(SEARCH)})(?: (?:app|site|website|page))?"
_HERE = r"(?:on|in|inside|within|at|from|of)"
_ON_SITE = re.compile(rf"(.+?) {_HERE} {_SITE}(?: (?:on|in|using|with) {tools._BROWSER})?", re.I)
_HOME = re.compile(rf"(?:(?:go|take me|get)(?: back)?|back) (?:to )?(?:the )?(?:({'|'.join(SEARCH)})(?:'s)? )?(?:home ?(?:page|screen)|home|main page|start page)(?: {_HERE} {_SITE})?", re.I)

_IS_ON = re.compile(rf"(.+?) is (?:on|in|a) {_SITE}\W+(?:(?:so|and|now|please)\W+)*(search|look|find|play|watch|open|show)(?: for| up| me)* (?:it|that)", re.I)
_NAMED = r"(?:named|called|titled|labell?ed|saying|that says)"
_THING = r"(?:thumbnail|button|link|video|title|tile|icon|picture|poster|show|movie|series|profile|option)"
_LOOK = re.compile(rf"(?:(?:(?:search|look)(?: (?:on|at|through))?|(?:check|scan)(?=.* {_NAMED} )) (?:the |my |this )?(?:screen|page|window) for (?:an? |the )?(?:{_THING} {_NAMED} )?|"
                   rf"(?:(?:do|can) you )?(?:see|find|look for) (?:an? |the |any )?{_THING} {_NAMED} )(.+?)(?: (?:on|in) (?:the |my |this )?(?:screen|page))?|"
                   r"(?:find|look for|search(?: for)?|locate|highlight) (?:(?:the )?(?:words?|phrase|term) )?(?!(?:it|this|that)\b)(.+?) (?:on|in|within) (?:this|the) (?:web ?)?(?:page|article|document|site|website)", re.I)
_THAT = re.compile(r"(click|press|tap|select|open|play|watch|start)(?: on)? (?:it|that|this|that one|this one)", re.I)
_PRESS = re.compile(r"(?:click|press|tap|select|choose|pick)(?: on)? (.+)", re.I)
# On a streaming site these are its buttons. Anything else that's named is a title, which can be searched for.
_BUTTON = re.compile(r"\b(?:button|icon|menu|settings?|next|skip|intro|recap|episodes?|seasons?|profile|play|resume|pause|back|close|list|home|more|"
                     r"subtitles?|captions?|audio|full ?screen|mute|volume|search|notifications?|key|space(?: ?bar)?|enter|return|esc(?:ape)?|tab|arrow|forwards?|rewind|"
                     r"backwards?|seconds?|minutes?|window|screen)\b|^.$", re.I)
_OTHER = re.compile(r"\b(?:songs?|music|videos?|trailers?|youtube|spotify|podcasts?|radio|news|timer|alarm|stopwatch|reminder|recording|next|previous|watching|"
                    r"highlights|playlist|chess|quiz|with me|on me|by (?!me\b|your\b)\w+)\b|^(?:(?:an?|some|the|my|any|another) )*(?:video )?games?$|"  # "a game", but not Squid Game
                    r"^(?:it|this|that)(?: (?:one|show|movie|film|series|in|from|on|again)\b.*)?$|^(?:in|from|at|on) (?:the |my )?(?:\w+$|start|beginning|\d)|"
                    r"^(?:out|playing|netflix|hotstar)$|^(?:(?:from )?where|the clock|the one|something|a different)\b|"
                    r"\b(?:first|second|third|fourth|fifth|last|other|left|right) (?:one|movie|show|film)\b", re.I)  # not a show on the site in front
_ELSEWHERE = re.compile(r"\b(?:on|in|from) (?:youtube|(?:amazon )?prime(?: video)?|disney(?: plus|\+)?|sony ?liv|zee ?(?:5|five)|jio ?cinema|crunchyroll|"
                        r"spotify|hulu|hbo(?: max)?|apple tv|mx player|vlc)\b", re.I)
# Said right after "which show?", these are something else. "How I Met Your Mother" is a show, though.
_ASKS = re.compile(r"\W*(?:(?:what|how|who|where|when|why)(?:'s| is| are| was| do| does| did| can| much| many| long| old| time)|is|can|could|do|does|"
                   r"you (?:choose|decide|pick)|nothing|anything|leave it|i don'?t|go back|show me|suggest|surprise me|set|remind|forget|turn|tell|remember|take|check|read|add|start an?|make|write|mute|unmute|increase|decrease|lower|raise)\b", re.I)

# A video player's own buttons. "Go back" alone stays the browser's.
_WHILE = r"(?: (?:by |for )?(?:\w+ ?(?:sec(?:ond)?s?|min(?:ute)?s?)|a (?:bit|little)(?: bit)?))"
_FILM = r"(?:(?:the |this |my )?(?:show|series|episode|movie|film|video))"
_SITES = "youtube|netflix|hotstar"
_SOUND = rf"(?: (?:it|this|that|{_SITES}|(?:the )?(?:sound|audio)(?: (?:on|of|in) {_FILM})?|{_FILM}))?"  # "the laptop" is not the video's
_FAST = r"(?:(?:double|half|normal|regular)|(?:\d(?:\.\d+)?|one|two|three)(?: point \w+(?: five)?)? ?(?:x|times)?(?: and a half)?)"
_WATCH = rf"(?:(?:play|watch|run|put|set|make)(?: (?:it|this|that|{_FILM}))?)"
_CONTROLS = [(do, re.compile(p, re.I)) for do, p in [
    ("next", r"(?:(?:play|go to|skip to|start|put on) )?(?:the )?next (?:episode|one|video)"),
    ("previous", r"(?:(?:play|go(?: back)? to|start) )?(?:the )?previous (?:episode|one|video)"),
    ("skip", r"skip(?: (?:the |this )?(?:intro(?:duction)?|recap|credits|opening|ads?|add)| this| it)?"),
    ("back", rf"rewind(?: it)?{_WHILE}?|(?:go|skip|jump|move) back(?:wards?)?{_WHILE}"),
    ("forward", rf"(?:fast )?forward(?: it)?{_WHILE}?|(?:go|skip|jump|move) (?:forwards?|ahead){_WHILE}?"),
    ("subtitles", r"(?:(?:turn|switch|put) )?(?:on |off )?(?:the )?(?:\w+ )?(?:subtitles?|captions?)(?: on| off)?|(?:enable|disable|show|hide|remove|add)(?: me)? (?:the )?(?:\w+ )?(?:subtitles?|captions?)"),
    ("speed", rf"(?:(?:make|let) (?:it|this|that|{_FILM}) )?(?:{_WATCH} |run |go )?(?:at |in |to )?{_FAST} ?speed|{_WATCH} (?:at |in )(?!half$){_FAST}|\d(?:\.\d+)?x|(?:playback |video )?speed (?:to |at )?{_FAST}|(?:(?:set|change|make|turn|put|increase|decrease)(?: up| down)? )(?:the )?(?:(?:playback|video) )?speed(?: (?:it|this|{_FILM}))?(?: (?:up|down))?(?: (?:to|at|by) {_FAST})?|"
              rf"(?:speed|slow) (?:(?:it|this|that|{_FILM}) )?(?:up|down)(?: (?:it|this|that|{_FILM}))?(?: a (?:bit|little))?(?: (?:to|by) {_FAST})?(?: ?speed)?|(?:make (?:it|this|that) )?(?:faster|slower)|(?:back to )?normal speed"),
    ("restart", rf"(?:restart|replay|rewatch)(?: (?:it|this|that|{_FILM}))?(?: again)?(?: from (?:the )?(?:very )?(?:start|beginning))?|(?:start|play|watch|put)(?: (?:it|this|that|{_FILM}))? (?:over(?: again)?|again|from (?:the )?(?:very )?(?:start|beginning|top|zero))|"
                r"(?:go |take me |jump |skip |rewind )?(?:back )?to the (?:very )?(?:start|beginning)(?: of (?:it|this|the (?:video|episode|movie|show|film)))?|start over"),
    ("like", rf"(?:dis)?like (?:it|this|{_FILM})(?: {_FILM})?|give (?:it|this|that|{_FILM})(?: {_FILM})? a (?:like|thumbs? up)|(?:hit|press|click)(?: on)? (?:the )?(?:dis)?like(?: button)?"),
    ("subscribe", r"subscribe(?: (?:to )?(?:this|the|that|his|her|their)(?: (?:channel|creator|guy|person))?| to (?:him|her|them))?|(?:hit|press|click)(?: on)? (?:the )?subscribe(?: button)?"),
    ("full screen", rf"(?:(?:(?:go|switch|get|enter|exit|leave)(?: \w+){{0,3}}|(?:make|put|play|open|watch|set|turn|show)(?: (?:it|this|that|{_FILM}))?(?: (?:in|into|on|off|to))?|"
                    rf"close|stop|toggle|click(?: on)?|press|hit) )?(?:the )?full[ -]?screen(?: (?:mode|button))?(?: (?:(?:on|in|for|of) )?(?:it|this|that|{_SITES}|{_FILM}))?"),
    ("mute", rf"mute{_SOUND}|turn (?:off the (?:sound|audio)|the (?:sound|audio) off)"),
    ("unmute", rf"un-?mute{_SOUND}|turn (?:on the (?:sound|audio)|the (?:sound|audio) on)"),
    ("pause", rf"paused?(?: (?:it|this|that|{_FILM}))?|stop (?:playing|{_FILM})"),
    ("play", rf"(?:play|resume|start|unpause|continue|keep)(?: (?:(?:it|this|that)(?: one)?|playing|watching|{_FILM}))?(?:(?: from)? where i left(?: off)?)?|watch (?:it|this|that)(?: one)?"),
]]
_PAGES = {  # (list, shows, movies, profiles)
    "netflix": ("https://www.netflix.com/browse/my-list", "https://www.netflix.com/browse/genre/83", "https://www.netflix.com/browse/genre/34399", "https://www.netflix.com/ProfilesGate"),
    "hotstar": ("https://www.hotstar.com/in/my-space", "https://www.hotstar.com/in/shows", "https://www.hotstar.com/in/movies", "https://www.hotstar.com/in/onboarding/profile"),
}
_PAGE = re.compile(r"(?:go to|open|show(?: me)?|take me to) (?:the |my )*(?:((?:watch ?)?list)|((?:tv )?(?:shows|series))|(movies|films))(?: (?:section|page|tab))?|((?:switch|change) (?:the |my )?profiles?)", re.I)
_PICK = re.compile(r"(?:open|play|watch|click|press|select|choose|pick)(?: on)? (?:the )?(\w+) (?:one|show|series|movie|film|video|result|thumbnail|title)(?: (?:here|on (?:the |my )?screen|in the list))?", re.I)

# Said with a site in front, without naming it: "search for Dark", "open Money Heist", "show me horror movies".
_SEEK = re.compile(r"(search|look|find|show me|see|open)(?: up)?(?: for)? (?!(?:how|what|why|where|when|who|which|is|can|my|this|that|it)\b)"
                   r"(?!.*\b(?:store|apps?|web ?sites?|folder|files?|settings|tab|window|page|links?|results?|flights?|weather|price|near)\b)(.+)", re.I)

playing: dict[str, str] = {}  # what was last played on each site: a player doesn't say what's on
later: tuple[list[str], str] | None = None  # the steps left when one of them needed a yes
asked = (0.0, "")  # when he asked "which show?", and for which site
missed = ("", 0.0)  # what a site didn't have, for "try YouTube" right after
last = ("", 0.0)  # the title he last found or opened, and when: what "play it" means


# -- understanding -------------------------------------------------------------------------


def _spelled(text: str) -> str:
    """A name spelled out loud ("R-H-Y-S", "R H Y S") as the word it is, also instead of how the name was heard just before."""
    def word(m):
        w = re.sub(r"[^A-Za-z]", "", m[2]).capitalize()
        heard = (m[1] or "").strip()
        return w if heard[:1].lower() == w[0].lower() and difflib.SequenceMatcher(None, heard.lower(), w.lower()).ratio() >= 0.35 else f"{m[1] or ''}{w}"
    return re.sub(r"(\b[A-Za-z]{3,},? )?\b((?:[A-Za-z]-\s?){2,}[A-Za-z]|(?:[A-Z](?:[.,]\s?|\s)){3,}[A-Z])\b(?!['’])", word, text)


def tidy(text: str) -> str:
    """Names as Whisper mishears them (JioHotstar comes out as "Geo Hot Star"), and "open Firefox and open Netflix" as the
    one thing it is: Netflix in Firefox."""
    text = re.sub(r"^\W*(?:(?:u+m+|u+h+|h+m+|er+|oh|ok(?:ay)?|so|bro|dude|yaar|actually|wait|sorry|i said|i told you to)\b\W*)+(?=\w)", "", text, flags=re.I)
    text = re.sub(rf"^(?:one|on|hope and|oven) (?=(?:{_SITES})\b)", "open ", text, flags=re.I)  # "open", as Whisper hears it
    text = re.sub(r"\bplay (?:the |my )?(?:(?:continue|currently) watching|current|last watched|same) (?:episode|part|one) (?:of|from) ", "resume ", text, flags=re.I)
    text = re.sub(r"\W+(?:bro|dude|yaar|instead|atlas|real quick)\W*$", "", text, flags=re.I)
    text = _spelled(text)
    text = re.sub(r"\binch team\b", "in steam", re.sub(r"\b(on|in|from) stream\W*$", r"\1 steam", text, flags=re.I), flags=re.I)
    text = re.sub(r"\bw(?:h?at['’]?s)[\s-]*app\b", "whatsapp", re.sub(r"\b(open|on|in) what['’]?s up\b", r"\1 whatsapp", text, flags=re.I), flags=re.I)
    text = re.sub(r"\bnet(?:[\s-]+fl(?:ix|icks?|iks|ex)|fl(?:icks?|iks))\b", "netflix", re.sub(r"\byou[\s-]+tube\b", "youtube", text, flags=re.I), flags=re.I)
    text = re.sub(r"\bclick (?=an? (?:photo|picture|pic|selfie|screenshot)$)", "take ", text, flags=re.I)
    text = re.sub(r"\b(?:(?:geo|jio|gio|jeo)[\s-]*)?hot[\s-]*star\b", "hotstar", text, flags=re.I)
    text = re.sub(rf"\b(?:in|on) ({'|'.join(SEARCH)}) and {tools._BROWSER}\b", r"on \1 in \2", text, flags=re.I)
    text = re.sub(rf"^(?=(?:{_SITES})(?: (?:in|on|using|with) {tools._BROWSER})? and (?:play|watch|search|find|show)\b)", "open ", text, flags=re.I)  # the first word gets lost after "Atlas"
    first = rf"\b(?:open|launch|start) {tools._BROWSER}(?:\s*,)?\s+(?:and |then )*"
    alone = r"\b(?! (?:in|on|using|with) )"
    text = re.sub(rf"{first}((?:play|watch|search for|find|show) [^,]+? (?:in|on) (?:{'|'.join(SEARCH)})){alone}", r"\2 in \1", text, flags=re.I)
    return re.sub(rf"{first}(?:(?:open|launch|go to) )?({'|'.join(sorted(tools.SITES, key=len, reverse=True))}){alone}",
                  lambda m: m[0] if apps.exact(m[2]) else f"open {m[2]} in {m[1]}", text, flags=re.I)


def _cut(text: str) -> list[str]:
    """Split where the next step begins. What's to be typed stays whole, and so does the Enter after it: he asks before sending."""
    out, at = [], 0
    for m in _SPLIT.finditer(text):
        here = text[at:m.start()]
        if re.match(r"\W*(?:type|write)\b", here, re.I) and (
                here.count('"') % 2 or not re.match(r"(?:click|press|tap)\b(?! (?:on )?(?:the )?(?:enter|return)\b)", text[m.end():], re.I)):
            continue
        out.append(here)
        at = m.end()
    return [*out, text[at:]]


def parts(text: str) -> list[str]:
    """The steps of a request, in order. [] = it's one thing, or not something to do on screen."""
    text = apps._AFTER.sub("", apps._POLITE.sub("", " ".join(tidy(text).split())))
    text = text.strip(" .,!?")
    if (m := re.fullmatch(r"(?:play|watch|start|put on) (?:the )?(?:latest|newest|last|most recent) episode (?:of|from) (.+)", text, re.I)) and (_ON_SITE.fullmatch(m[1]) or _site() in STREAM):
        text = f"open {m[1]}"  # shortcut: only the show's page, where they're listed; the sites don't say which one is the latest
    if m := _IS_ON.fullmatch(text):  # "The Mentalist is on Netflix, search for it"
        return [f"open {m[2]}", f"{'play' if m[3].lower() in ('play', 'watch') else 'show' if m[2].lower() in STREAM else 'search'} {m[1]}"]
    if m := _LOOK.fullmatch(text):
        return [f"look for {m[1] or m[2]}"]
    text = re.sub(rf"^(search|look) (?:on |in )?{_SITE} for (.+)", r"search \3 on \2", text, flags=re.I)
    text = re.sub(rf"^((?:open|go to) (?:{'|'.join(SEARCH)})(?: in \w+)?) and (find|show(?: me)?|look (?:up|for)|browse(?: for)?|check(?: out)?|start) ",
                  lambda m: f"{m[1]} and {'play' if m[2].lower() == 'start' else 'search'} ", text, flags=re.I)
    if m := re.fullmatch(r"(?:type|write) (.+) in (?:the |my )?(?!.*\b(?:box|bar|field)\b)(.+)", text, re.I):  # "type hello in Notepad"
        if apps.exact(m[2]):
            return [f"open {m[2]}", f"type {m[1]}"]
    here = _site()
    if missed[0] and time.time() - missed[1] < 60 and re.fullmatch(r"(?:(?:try|play|find|search|open)(?: (?:it|that|for it))? )?(?:(?:on|in|from) )?youtube", text, re.I):
        return [f"play {missed[0]} on youtube"]
    if here in STREAM and (m := _THAT.fullmatch(text)) and last[0] and time.time() - last[1] < 180:
        return [f"{'play' if m[1].lower() in ('play', 'watch', 'start') else 'click'} {last[0]}"]
    if not here and last[0] and time.time() - last[1] < 60 and re.fullmatch(r"(?:click|press|tap|select)(?: on)? (?:it|that)", text, re.I):
        return [f"click {last[0]}"]  # what he just pointed out
    if (m := re.fullmatch(r"(?:search|look|find)(?: up)?(?: for)? (.+?) (?:in|on|inside|within) (?:the |my )?(.+?)(?: app)?", text, re.I) or re.fullmatch(r"search (?:in |on |inside )?(?:the |my )?(.+?)(?: app)? for (.+)", text, re.I)) and not tools._IN.fullmatch(text):
        what, where = m.groups() if not re.match(r"search (?:in |on |inside )?(?:the |my )?[\w ]+? for ", text, re.I) or re.match("search for", text, re.I) else m.groups()[::-1]
        if re.fullmatch(r"here|this(?: app| window| page)?", where, re.I) and not _in_browser():
            return [f"look inside for {what}"]
        if (name := apps.exact(where)) and where.lower() not in {*SEARCH, *tools.SITES} and not re.search(r"chrome|firefox|edge|brave|opera", name, re.I):
            return [f"open {where}", f"look inside for {what}"]
    if (m := re.fullmatch(r"(?:search|look|find)(?: up)? for (.+) here", text, re.I)) and not _in_browser():
        return [f"look inside for {m[1]}"]
    if do := _control(text):
        if _video_on(text):
            return [text]
        if do in ("next", "skip", "subtitles") and "video" not in text.lower() and (on := _stream()):  # nothing else has those
            return [f"open {on}", text]
    if here in STREAM and re.fullmatch(r"(?:click|press|tap|select|choose|pick|open|go to)(?: on)? my profile", text, re.I):
        return ["choose my profile"]
    if here in STREAM and (m := re.fullmatch(r"(?!(?:play|watch|open|go|show|search|find|click|start|put|continue|resume|what|which|when|is|how|next|previous|season)\b)(.+? season (?:\d+|[a-z]+)(?: episode (?:\d+|[a-z]+))?)", text, re.I)):
        text = f"play {m[1]}"  # only the name: "Loki season 2"
    if here in (*STREAM, "youtube") and re.fullmatch(r"(?:the )?(?:\w+(?:st|nd|rd|th)) (?:one|video|show|movie|film|series|result)", text, re.I):
        text = f"play {text}"
    if here in STREAM and _PAGE.fullmatch(text) or here in (*STREAM, "youtube") and _nth(text):
        return [text]
    if here in STREAM and (m := re.fullmatch(r"(?:go|change|switch|move|jump|open|show(?: me)?)(?: to)? (?:the )?((?:season \w+|\w+ season)(?: (?:of|in|from) .+)?)", text, re.I)) and show_of(m[1])[1]:
        return [f"open {here}", f"show {m[1]}"]
    if here in STREAM or re.search(r" and (?:play|watch) (?:the )?(?:season|episode)\b", text, re.I):
        text = re.sub(r"^(?:open|go to|click(?: on)?|select) (?=(?:the )?(?:season \w+ )?(?:episode \w+|\w+ episode)\b(?<!next episode)(?<!previous episode))", "play ", text, flags=re.I)
        text = re.sub(r"^(?:open|go to|search(?: for)?|find) (.+?) and (?:play|watch) (?=(?:it$|season|episode|the \w+ episode))(?:it)?", r"play \1 ", text, flags=re.I).strip()
    if here in STREAM and len(c := hands.clicks(text) or []) == 1 and not _BUTTON.search(c[0]) and not hands._PLACE.search(c[0]):
        return [f"click {c[0]}"]
    p = [x.strip(" .,!?") for x in _cut(text) if x.strip(" .,!?")]
    if len(p) == 2 and _RESULT.fullmatch(p[1]) and (m := _FIND.fullmatch(p[0])):  # "search up a website and open it"
        if re.search(r"\b(?:web ?site|page|link|result)\b", text, re.I) or here not in (*STREAM, "youtube"):
            return [f"find {m[1]}"]
        return ["open youtube", p[0], "play the first one"] if here == "youtube" else [f"open {here}", f"show {m[1]}"]
    if len(p) == 2 and re.fullmatch(r"play (?:it|that)", p[1], re.I) and (m := _FIND.fullmatch(p[0])):  # "search Kesariya and play it"
        return [f"play {m[1]} on youtube"]
    if len(p) == 1 and here in (*STREAM, "youtube") and (m := _SEEK.fullmatch(text)) and not _ON_SITE.fullmatch(text) and not _ELSEWHERE.search(text) \
            and not tools._IN.fullmatch(text) and not apps._one(text):
        verb, what = m[1].lower(), m[2]
        if here == "youtube":
            return ["open youtube", f"search {what}"] if verb != "open" else []
        if _browsing():
            return [f"open {here}", f"{'search' if re.search(r'(?:movies|shows|films|series)$', what, re.I) else 'reach' if verb == 'open' else 'seek'} {what}"]
    if len(p) == 1 and here in SEARCH and here not in (*STREAM, "youtube") and (m := _SEEK.fullmatch(text)) and re.match("search|look|find", m[1], re.I) \
            and not _ON_SITE.fullmatch(text) and not re.search(r"\b(?:on|in|from|using|with) (?:google|chrome|the (?:web|internet))$", text, re.I) and not _ELSEWHERE.search(text) and not tools._IN.fullmatch(text):
        return [f"open {here}", f"search {re.sub(r'^(?:me )?(?:(?:an?|some) )?', '', m[2], flags=re.I)}"]  # "search for headphones" with Amazon in front
    if len(p) > 1:
        ok = all(re.match(_VERB, x, re.I) for x in p) and not all(re.match("open|launch|go to|close|switch", x, re.I) for x in p)
        return p if ok and not any(re.fullmatch(r"\w+ (?:it|that|them|those)", x, re.I) for x in p) else []
    if not p:
        return []
    if m := _HOME.fullmatch(p[0]):
        on = m[1] or m[2]
        return ([f"open {on}"] if on else []) + ["go home"] if on or _site() else []
    if (m := _ON_SITE.fullmatch(p[0])) and (q := _FIND.fullmatch(m[1]) or _OPEN.fullmatch(m[1]) or re.fullmatch(r"show(?: me)? (.+)", m[1], re.I)):
        there = f"open {m[2]}{' in ' + m[3] if m[3] else ''}"  # "open Modern Family in Hotstar"
        about = q.re is _FIND and re.match(r"\s*(?:of|from)\b", p[0][len(m[1]):], re.I)  # "the stock price of Amazon"
        if about or re.search(r"\b(?:tab|window)$", q[1], re.I):
            return []
        return [there, f"{'show' if q.re is not _FIND and m[2].lower() in STREAM else 'search'} {q[1]}"]
    if (m := _OPEN.fullmatch(p[0])) and (q := re.fullmatch(_SITE, _browser(m[1])[0], re.I)) and _at(q[1].lower(), _browser(m[1])[1]):
        return p  # it's open already: go there, don't pile up tabs
    m = _PLAY.fullmatch(p[0])
    if not m:
        return []
    what, browser = _browser(m[1])
    show, season, episode = show_of(what)
    on = re.search(rf"\b(?:on|from|in) ({'|'.join(STREAM)})\b", what, re.I)
    if on:
        where = on[1].lower()
    elif _ELSEWHERE.search(what):
        return []
    elif episode or season and show:
        where = here if here in STREAM else _stream() or "hotstar"
    elif here in STREAM and not _OTHER.search(what) and not re.match(r"start\b|continue (?!watching\b)(?:\w+ing\b|with|to|from|where|the)", p[0], re.I) and not apps._one(text):  # "play The Mentalist" with Netflix in front
        where = here
    else:
        return []
    return [f"open {where}{' in ' + browser if browser else ''}", f"play {what}"]


def _in_browser() -> bool:
    return any(f"{exe}.exe" in hands.BROWSERS for _, _, exe in apps._windows()[:1])


def _control(said: str) -> str:
    """Which button of a video player this asks for."""
    return next((do for do, rule in _CONTROLS if rule.fullmatch(said)), "")


def _nth(said: str) -> int:
    """2 from "play the second one"."""
    m = _PICK.fullmatch(said)
    return (int(n[1]) if (n := re.fullmatch(r"(\d+)(?:st|nd|rd|th)", m[1])) else _NUM.get(m[1].lower(), 0) if m[1].lower().endswith(("st", "nd", "rd", "th")) else 0) if m else 0


def _browser(what: str) -> tuple[str, str]:
    m = tools._IN.fullmatch(what.strip(" ."))
    return (m[1], m[2]) if m else (what, "")


def show_of(what: str) -> tuple[str, int, int]:
    """("Special Ops", 2, 3) from "Special Ops season two episode 3". 0 = not said."""
    got = {}
    what = re.sub(rf"\b((?:season|episode) (?:number )?)({'|'.join(_TENS)})[ -](\w+)", lambda m: f"{m[1]}{_TENS[m[2].lower()] + n}" if 0 < (n := _NUM.get(m[3].lower(), 0)) < 10 else m[0], what, flags=re.I)
    what = re.sub(r"\b(?:the )?(?:last|latest|newest|new|today'?s) episode(?: of)?\b", " ", what, flags=re.I)  # shortcut: carries on with the show, episode dates aren't read
    for key, short in (("season", "s"), ("episode", "e")):
        for form in (rf"\b(\w+(?:st|nd|rd|th))\s+{key}\b", rf"\b{key}\s+(?:number\s+)?(\w+)", rf"\b(\w+)\s+{key}\b", rf"\b{short}(\d+)(?=e\d|\b)"):
            m = re.search(form, what, re.I)
            w = re.sub(r"(?<=\d)(?:st|nd|rd|th)$", "", m[1].lower()) if m else ""
            if n := int(w) if w.isdigit() else _NUM.get(w, 0):
                got[key] = n
                what = what[:m.start()] + " , " + what[m.end():]
                break
    what = re.sub(rf"\b(?:on|from|in) (?:{'|'.join(STREAM)})\b", " ", what, flags=re.I)
    what = re.sub(r"\b(?:of|from|in|the)\s*(?=,|$)", " ", what, flags=re.I)
    what = re.sub(r"^(?:(?:of|from|in) )?(?:(?:the |a )?(?:(?:web )?series|show|movie|film) (?:called |named )?(?=\w))?", "",
                  " ".join(what.replace(",", " ").split()), flags=re.I)
    what = re.sub(r"\s+(?:(?:and |then )+(?:make it|turn|pause|put it|go|set)\b.*|(?:in|with|on) (?:(?:hindi|english|tamil|telugu|full ?screen|subtitles?|audio)\b ?)+|from the (?:start|beginning))$", "", what, flags=re.I)
    return what.strip(" ."), got.get("season", 0), got.get("episode", 0)


def answer(heard: str) -> str | None:
    """What was said right after "which show?", as a request."""
    global asked
    (when, site), asked = asked, (0.0, "")
    if time.time() - when > 60:
        return None
    heard = apps._POLITE.sub("", heard)
    if not any(show_of(heard)[1:]) and (tools._NO.match(heard) or _ASKS.match(heard) or apps.quick(heard) or re.match(rf"\W*(?!play|watch|continue){_VERB}", heard, re.I)):
        return None
    return f"play {_PLAY.sub(lambda m: m[1], heard.strip(' .'))} on {site}"


# -- doing ---------------------------------------------------------------------------------


def run(todo: list[str], site: str = "") -> str:
    """Do the steps. Stops at the first one that fails, and says so."""
    global later, asked
    todo, done, away = list(todo), [], False  # away: another app was opened on the way, so the site behind it isn't meant
    plan = [watch.say(p) if isinstance(p, list) else p for p in todo]
    while todo:
        _show_plan(plan, len(plan) - len(todo))
        if hands.cancel.is_set():
            return "Stopped, as you asked."
        part, began = todo.pop(0), time.time()
        log.info("step: %s", tools.private(str(part)))
        shown, part = (part, part[1]) if isinstance(part, list) else (None, part)  # one the user showed him
        on = site or ("" if away else _video_on(part))
        stream = on if on in STREAM else ""
        try:
            if shown:
                out = watch.do(shown)
            elif on in (*STREAM, "youtube") and _control(part) and (got := player(on, part)):
                out = got
            elif (act := stores.parts(part)) and not (on and act[0] in ("play", "game")):  # "open steam library and click the first game"
                out = stores.run(*act)
            elif m := re.fullmatch(r"look inside for (.+)", part):
                out = hands.search_in(m[1])
            elif stream and _control(part) == "play" and _open_show(_at(stream)):  # its page, not the player yet
                out = _show(stream, "")
            elif on in (*STREAM, "youtube") and _control(part) and not apps.quick(part):
                out = "I don't see a video to do that with."
            elif stream and (m := _PAGE.fullmatch(part)):
                out = page(stream, next(i for i in range(4) if m[i + 1]))
            elif on in (*STREAM, "youtube") and (n := _nth(part)):
                out = pick(on, n)
            elif not part.startswith("find ") and (m := _FIND.fullmatch(part)) and (on or not away or _in_browser()) and not re.search(r"\b(?:box|bar|field)\b", part, re.I):
                if on and (h := _ready(on)) and hands.bring(h):
                    _go(h, SEARCH[on].format(quote_plus(m[1])))
                    out = f"Here's {on.title()} results for {m[1]}."
                elif done and _in_browser():  # the tab or private window that was just opened
                    _go(apps._windows()[0][0], f"https://www.google.com/search?q={quote_plus(m[1])}")
                    out = f"Here's Google results for {m[1]}."
                else:
                    out = web.show_search(m[1])
            elif away and (m := _FIND.fullmatch(part)) and not re.search(r"\b(?:box|bar|field)\b", part, re.I):
                out = hands.search_in(m[1])  # "open Discord and search for general": there, not on Google
            elif m := re.fullmatch(r"find (.+)", part):
                what, browser = _browser(m[1])
                out = tools.open_site(re.sub(r"\s+(?:web)?site$", "", what, flags=re.I), browser)
            elif (m := _OPEN.fullmatch(part)) and not re.search(r"\b(?:tab|window|incognito)$|^(?:the )?(?:first|second|third|fourth|top) ", m[1], re.I):
                what, browser = _browser(m[1])
                site = m2[1].lower() if (m2 := re.fullmatch(_SITE, what, re.I)) else ""
                q = _FIND.fullmatch(todo[0]) if site and todo else None
                url = SEARCH[site].format(quote_plus(q[1])) if q else tools.SITES[site] if site else ""
                away = not site
                if site:
                    tools.favourite(site, browser)
                h = _at(site, browser) if site else 0
                if q:
                    todo.pop(0)
                name = f"{site.title()} results for {q[1]}" if q else site.title()
                if h and hands.bring(h):
                    hands.recent = (h, time.time())
                    if q:
                        _go(h, url)
                    out = f"Here's {name}."
                elif site:
                    out = tools.open_page(url, tools.favourite(site, browser), name)
                else:
                    out = tools.open_app(m[1])
            elif part == "go home":
                site = site or _site()
                h = _ready(site)
                if not h or not hands.bring(h):
                    return f"I couldn't get to {site.title()}."
                hands.recent = (h, time.time())
                _go(h, tools.SITES[site])
                out = f"Here's {site.title()}."
            elif re.fullmatch(r"(?:click|press|tap|select|choose|pick)(?: on)? my profile", part, re.I) and stream:
                out = choose_profile(stream)
            elif part.startswith("show ") and stream:
                show, season, episode = show_of(part[5:])
                out = _show(stream, show, season, episode, only_open=not episode)
            elif (m := re.fullmatch(r"(seek|reach) (.+)", part)) and stream:
                out = _show(stream, m[2], only_open=True, sure=True)
                if last[0] and FAILED.match(out):  # it only has other things, so the site wasn't meant
                    out = tools.open_app(m[2]) if m[1] == "reach" else web.show_search(m[2])
            elif m := re.fullmatch(r"(?:play|watch) (.+) on youtube", part, re.I):
                out = tools.play_youtube(m[1])
            elif m := re.fullmatch(r"look for (.+)", part):
                out = spot(m[1])
            elif (m := _PLAY.fullmatch(part)) and stream:
                if _VAGUE.fullmatch(m[1]) and not re.search(r"\bepisodes? of \w", m[1], re.I) or not any(show_of(m[1])):  # "a series with my choice of episode"
                    asked = (time.time(), stream)
                    return "Which show would you like, and which season and episode?"
                out = _show(stream, *show_of(m[1]))
            elif m and site == "youtube":
                out = tools.play_youtube(m[1])
            elif (m := _PRESS.fullmatch(part)) and stream and not _BUTTON.search(m[1]) and not hands._PLACE.search(m[1]):
                out = press_title(stream, m[1])
            elif acts := apps.quick(part):
                out = " ".join(tools.run(*a) for a in acts)
            elif m := re.fullmatch(r"(?:close|quit|exit) (?!(?:the|this|that|these|it|my|an?|all|every\w*)\b)(.+)", part, re.I):
                out = f"I don't see {m[1]} open."  # looking for a Close button would close whatever is in front
            else:
                out = hands.control(re.sub(r"^write\b", "type", part, flags=re.I))
        except (RuntimeError, OSError, LookupError) as exc:
            out = "Stopped, as you asked." if hands.cancel.is_set() else f"I couldn't do “{part}”: {exc}"
        except COMError:
            log.exception("lost what was on the screen")
            out = f"I couldn't do “{part}”: the window changed while I was at it"
        if tools.pending:
            later = (todo, site)
            return out
        if FAILED.match(out):
            return out
        done.append(out)
        while todo and out.startswith("Opened") and hands.recent[1] < began and time.time() < began + 8:
            time.sleep(0.2)  # until its window is in front: the next step happens in it
    _show_plan(plan, len(plan))
    return done[-1] if done else ""


def _show_plan(plan: list[str], at: int) -> None:
    """The window ticks off the steps of a longer request."""
    if tools._bus and len(plan) > 1:
        tools._bus.emit(type="steps", all=plan, at=at)


def go_on(reply: str) -> str:
    """After a yes to one step: the steps that were still to come."""
    global later
    rest, later = later, None
    if tools.pending or not rest or not rest[0] or FAILED.match(reply):
        if tools.pending:
            later = rest
        return reply
    return f"{reply} {run(*rest)}"


# -- streaming sites -----------------------------------------------------------------------


def _stream() -> str:
    """The open streaming site that was used last."""
    return next((s for _, title, exe in apps._windows() if f"{exe}.exe" in hands.BROWSERS and (s := _site_of(title)) in STREAM), "")


def _show(site: str, show: str, season: int = 0, episode: int = 0, only_open: bool = False, sure: bool = False) -> str:
    """sure: only when the site has this very title, not something like it."""
    global last
    last = ("", 0.0)
    out = {"hotstar": play_show, "netflix": play_netflix}[site](show or ("" if _open_show(_at(site)) else playing.get(site, "")), season, episode, only_open, sure)
    if only_open and not FAILED.match(out):
        last = (show, time.time())
    if m := re.match(r"Playing (.+?)(?:, season .+|\.)$", out):
        playing[site] = m[1]
    return out


def _sure(show: str, name: str) -> bool:
    """Close enough to play: the same title, one with a subtitle more, or a letter or two misheard. "Dark" isn't "Dark Desire"."""
    a, b = hands.norm(show), hands.norm(name)
    return bool(a and b) and (a in (b, hands.norm(name.split(":")[0]))
                              or a[0][0] == b[0][0] and difflib.SequenceMatcher(None, "".join(a), "".join(b)).ratio() > 0.85)


def _closest(show: str, site: str, name: str) -> str:
    """Not sure enough to play it. "Play it" does."""
    global last, missed
    last, missed = (name, time.time()), (show, time.time())
    return f"I couldn't find {show} on {site}. The closest is {name}. Say “play it” for that, or “YouTube” to look there."


def _ready(site: str) -> int:
    """Its window, once it's there: a page that was just opened needs a moment before its window says so."""
    hands.u32.SetThreadDpiAwarenessContext(hands.ctypes.c_void_p(-4))  # positions in real pixels
    return next((h for i in range(24) if (h := _at(site) or (_window_of(site) if i > 15 else 0)) or time.sleep(0.5)), 0)


def press_title(site: str, want: str) -> str:
    """Press what has this name, or else let the site search for it: rows of pictures go on for ever."""
    global last
    h = _ready(site)
    if not h:
        return f"I couldn't find a window with {site.title()} in it."
    if hands.same(want, _open_show(h)):
        return f"Here's {want}."
    found = hands.look_for(h, lambda els: hands.find(els, want), 2.5)
    if not found[0] and hands.own_name(want):
        return choose_profile(site)
    if not found[0]:
        if not hands.look_for(h, lambda els: any(e["kind"] == "link" for e in els), 4)[0]:  # the player, not a page with titles: don't leave it
            return f"I looked, but I don't see “{want}” here."
        return _show(site, want, only_open=True)
    if hands._RISKY.search(found[0]["name"]):
        return hands.control(f"click {want}")
    _press(h, found, found[0]["name"])
    last = (found[0]["full"], time.time())
    return f"Done. Pressed {found[0]['name']}."


def page(site: str, which: int) -> str:
    """The user's list, all shows, all films, or who's watching."""
    h = _ready(site)
    if not h or not hands.bring(h):
        return f"I couldn't get to {site.title()}."
    _go(h, _PAGES[site][which])
    return f"Here's {('your list', 'the shows', 'the movies', 'who can watch')[which]}."


def pick(site: str, n: int) -> str:
    """The nth picture on the page, counted as one reads: "play the second one"."""
    global last
    h = _ready(site)
    if not h:
        return f"I couldn't find a window with {site.title()} in it."

    r = hands.w.RECT()
    hands.u32.GetWindowRect(h, hands.ctypes.byref(r))

    def nth(_):  # also what's below the screen, but not what was scrolled past or sticks out of a row
        big = [e for e in hands.everything(h) if e["kind"] == "link" and e["box"][2] - e["box"][0] > 120 and r.left <= e["box"][0] < e["box"][2] <= r.right
               and e["box"][1] > r.top + 90 and (e["box"][3] - e["box"][1] > 90 if site != "youtube" else
                   # its pictures are nameless and mixed with channels; a video's title ends in how long it is
                   re.search(r"\d (?:second|minute|hour)s?\b", e["full"]) and "/watch" in str(e["it"].GetCurrentPropertyValue(30045)))]
        return sorted(big, key=lambda e: (e["box"][1] // 60, e["box"][0]))[n - 1:n]

    found = hands.look_for(h, nth, 8)
    if not found[0]:
        return "I don't see that many here."
    _press(h, (hands.into_view(found[0][0]), found[1]), f"number {n}")
    last = (found[0][0]["full"], time.time())
    return f"Here's {found[0][0]['name']}."


def player(site: str, said: str) -> str | None:
    """Press a button of the site's video player. None = there's no player on this page."""
    do, h = _control(said), _at(site)
    if not h or not hands.bring(h):
        return None
    hands.u32.SetThreadDpiAwarenessContext(hands.ctypes.c_void_p(-4))
    r = hands.w.RECT()
    hands.u32.GetWindowRect(h, hands.ctypes.byref(r))
    for _ in range(8):  # a video that was just started needs a moment
        for by in (0, 12):  # its buttons hide until the pointer moves
            hands.u32.SetCursorPos((r.left + r.right) // 2 + by, (r.top + r.bottom) // 2)
            time.sleep(0.15)
        time.sleep(0.3)
        els = hands.everything(h)
        if any(re.match(r"(?:play|pause)\b(?! all)", e["full"], re.I) for e in els if e["kind"] == "button") or "/watch" not in hands.address(h, site):
            break

    def named(name, kinds=("button", "link")):
        return next((e for e in els if e["kind"] in kinds and re.match(name, e["full"], re.I)), None)

    def press(el, note):
        _press(h, (el, []), note)

    if do in ("mute", "unmute"):  # a browser has its own "Mute tab"
        if do == "unmute":
            sound.pc_sound(True)  # or it stays silent anyway
        if want := named(rf"{do}\b(?! tab)"):
            press(want, do)
        return ("Muted." if do == "mute" else "The sound is on.") if want else "It is already." if named(r"(?:un)?mute\b(?! tab)") else None
    on, off, big, small = named(r"play\b(?! all)"), named(r"pause\b"), named(r"(?:go to )?full ?screen"), named(r"exit full ?screen|minimi[sz]e player")
    if not (on or off) or not (big or small):
        return None if do not in ("like", "subscribe") or "/watch" not in hands.address(h, site) else _youtube(do, said, h, named, press)
    if do in ("speed", "like", "subscribe"):
        return _youtube(do, said, h, named, press) if site == "youtube" else "I can only do that on YouTube."
    if do in ("pause", "play"):
        want = off if do == "pause" else on
        if want:
            press(want, do)
        return ("Paused." if do == "pause" else "Playing.") if want else f"It's {'paused' if do == 'pause' else 'playing'} already."
    if do == "restart":
        if not (bar := hands._uia()[1].ElementFromHandle(h).FindFirst(4, hands._uia()[1].CreatePropertyCondition(30005, "Seek slider"))):
            return "I can't jump to the start here. Say how many minutes to go back."
        bar.SetFocus()
        hands._chord(36)
        return "From the start."
    if do == "full screen":
        want = small if re.match("exit|leave|get out|close|stop|turn off", said, re.I) else big
        if want:
            press(want, do)
        return ("Out of full screen." if want is small else "Full screen.") if want else "It is already."
    if do in ("next", "previous") and site == "youtube":  # its button isn't in the list: Shift+N, and Alt+Left for the page before
        hands._chord(*((16, 0x4E) if do == "next" else (18, 37)))
        return "On to the next video." if do == "next" else "Back to the one before."
    if do == "previous":  # no button for that: from the show's own list
        at = next((i for i, e in enumerate(els) if re.fullmatch(r"E\d+", e["full"])), 0)
        m = re.match(r"Watch (.+?) S(\d+) Episode (\d+)", hands._title(h))
        name, season, now = (m[1], int(m[2]), int(m[3])) if m else (els[at - 1]["full"], 0, int(els[at]["full"][1:])) if at else ("", 0, 0)
        return _show(site, name, season, now - 1) if now > 1 else "There's no episode before this one."
    if do in ("next", "skip"):
        want = named(r"next(?: episode)?\b") if do == "next" else named(r"skip\b(?! navigation)")
        if not want and re.fullmatch(r"skip(?: this| it)?", said, re.I):
            want = named(r"next(?: episode)?\b")
        if not want:
            return "There's no next one here." if do == "next" else "There's nothing to skip right now."
        press(want, want["name"])
        return f"Pressed {want['name']}."
    if do == "subtitles":
        none = bool(re.search(r"\boff\b|disable|hide|remove", said, re.I))
        if cc := named(r"subtitles/closed captions"):  # YouTube has one button for both
            if "unavailable" in cc["full"]:
                return "This video has no subtitles."
            if (cc["it"].GetCurrentPropertyValue(30086) == 1) == none:
                press(cc, do)
            return f"Subtitles are {'off' if none else 'on'}."
        if not (menu := named("audio & subtitles")):
            return "I don't see subtitles here."
        x0, y0, x1, y1 = menu["box"]
        for by in range(4):  # it opens under a resting pointer, and closes when that leaves
            hands.u32.SetCursorPos((x0 + x1) // 2 + 4 * by, (y0 + y1) // 2)
            time.sleep(0.2)
        time.sleep(0.4)
        every = [e for e in hands.everything(h) if e["kind"] != "text"]
        no = next((e for e in every if e["full"].lower() == "off"), None)
        rows = [e for e in every if no and e["kind"] == no["kind"] and e["box"][1] > no["box"][1] and abs(e["box"][0] - no["box"][0]) < 30]  # the languages below "Off", not the ones for the sound
        asked_for = set(hands.norm(said)) - {"on", "turn", "subtitles", "subtitle"}
        want = no if none else next((e for e in rows if set(hands.norm(e["full"])) & asked_for), rows[0] if rows else None)
        if not want:
            return "I couldn't find that in the subtitles menu."
        hands._click(want, h)
        return f"Subtitles: {want['name']}."
    m = re.search(r"(\w+) ?(sec|min)", said, re.I)
    secs = (int(m[1]) if m[1].isdigit() else _NUM.get(m[1].lower(), 0) or _TENS.get(m[1].lower(), 10)) * (60 if m[2].lower() == "min" else 1) if m else 10
    if key := named(r"seek back|rewind \d+" if do == "back" else r"seek forward|forward \d+"):  # 10 seconds each
        press(key, said)
        for _ in range(min(60, round(secs / 10)) - 1):
            time.sleep(0.12)
            hands._click(key, h)
    else:  # YouTube: 5 seconds for each arrow key, on its slider
        _, uia = hands._uia()
        bar = uia.ElementFromHandle(h).FindFirst(4, uia.CreatePropertyCondition(30005, "Seek slider"))
        if not bar:
            return None
        bar.SetFocus()
        for _ in range(min(120, max(1, round(secs / 5)))):
            hands._chord(37 if do == "back" else 39)
            time.sleep(0.03)
    return f"{'Back' if do == 'back' else 'Forward'} {secs} seconds."


_speed = 1.0  # what he last set: the page doesn't say


def rate(said: str) -> tuple[float, bool]:
    """(1.5, True) from "speed it up to 1.5", (-0.25, False) from "slow it down"."""
    t = sums.digits(re.sub(r"(\d) ?x\b", r"\1", said.lower()))
    if m := re.search(r"(\d(?:\.\d+)?)( and a half)?", t):
        n = float(m[1]) + 0.5 * bool(m[2])
        by = re.search(r"\bby\b", t)
        return (-n if by and re.search("slow|decrease|down", t) else n), not by
    if m := re.search(r"double|half|normal|regular", t):
        return {"double": 2.0, "half": 0.5}.get(m[0], 1.0), True
    return (-0.25 if re.search(r"slow|decrease|down", t) else 0.25), False


def _youtube(do: str, said: str, h: int, named, press) -> str:
    global _speed
    if do == "speed":
        n, exact = rate(said)
        want = min(2.0, max(0.25, round((n if exact else _speed + n) * 4) / 4))
        _, uia = hands._uia()
        if bar := uia.ElementFromHandle(h).FindFirst(4, uia.CreatePropertyCondition(30005, "Seek slider")):
            bar.SetFocus()  # or the keys end up in the search box
        else:
            return "I don't see the video's controls."
        for key, times in ((0xBC, 8), (0xBE, round(want * 4) - 1)):  # Shift+< down to the slowest, then Shift+> up: 0.25 each
            for _ in range(times):
                hands._chord(16, key)
                time.sleep(0.04)
        _speed = want
        return f"Speed {want:g}." if want != 1 else "Normal speed."
    if do == "like":
        no = bool(re.search(r"dislike|thumbs? down", said, re.I))
        want = named(r"dislike this video" if no else r"like this video")
        if want and want["it"].GetCurrentPropertyValue(30086) == 1:
            return "It is already."
    elif not (want := named(r"subscribe\b")):
        return "You're subscribed already." if named(r"(?:subscribed|current setting)") else "I don't see a Subscribe button here."
    if not want:
        return "I don't see that button. It's below the video, so leave full screen first."
    press(hands.into_view(want), do)
    return "Subscribed." if do == "subscribe" else "Disliked." if no else "Liked."


def spot(want: str) -> str:
    """Find something on the page and outline it. On a streaming site, open its page when it isn't in view."""
    global last
    site, h = _site(), hands._window()
    if not h:
        return "There's no open window to look in."
    hands.u32.SetThreadDpiAwarenessContext(hands.ctypes.c_void_p(-4))
    found = hands.look_for(h, lambda els: hands.find(els, want), 2.5 if site in STREAM else 25, scroll=site not in STREAM)
    if not found[0]:
        return _show(site, want, only_open=True) if site in STREAM else f"I looked, but I don't see “{want}” here."
    last = (want, time.time())
    hands.target = found[0]["box"]
    time.sleep(2)
    hands.target = None
    return f"There it is: {found[0]['name']}."


def _open_show(h: int) -> str:
    """The show whose own page is open in this window."""
    m = re.match(r"Watch (.+?)(?: S\d+ Episode \d+)? on JioHotstar\b|(.+?) - (?:JioHotstar|Netflix)\b", hands._title(h))
    return (m[1] or m[2]) if m and m[2] not in ("Home", "Shows", "Movies", "Games", "New & Popular", "My Netflix") else ""


def _site_of(title: list[str]) -> str:
    """The site a window shows, from its title split at the dashes. Not a page about it: "Top 10 Netflix shows - YouTube" is YouTube."""
    for part in reversed(title):
        for s in SEARCH:
            if re.fullmatch(rf"(?:\(\d+\) )?(?:jio ?|disney ?\+? ?)?{s}(?:\.\w+)*(?:\s?[:·|,].*)?|\S*\b{s}\.\S+|.*\b{s}\.(?:com|in)|watch .+ on (?:jio)?{s}", part.strip(), re.I):
                return s
    return ""


def _window_of(site: str, browser: str = "") -> int:
    """A browser window showing this site, in this browser if one is given."""
    want = {"edge": "msedge"}.get(b := browser.lower().replace(" ", ""), b)
    return next((h for h, title, exe in apps._windows() if f"{exe}.exe" in hands.BROWSERS and want in ("", exe) and _site_of(title) == site), 0)


def _front_page() -> tuple[int, str]:
    """The window in front and the site he knows that it shows. ("" = another site, or no browser at all.)"""
    h, title, exe = next((x for x in apps._windows() if "overlay" not in x[2]), (0, [], ""))
    return h, _site_of(title) if f"{exe}.exe" in hands.BROWSERS else ""


def _site() -> str:
    return _front_page()[1]


def _video_on(said: str) -> str:
    """The site in front whose player he can press. "The video" can also be behind another app."""
    here = _site()
    if here or _control(said) not in ("mute", "unmute", "full screen") or not re.search(rf"\b(?:{_SITES}|{_FILM})\b", said, re.I):
        return here
    return next((s for _, title, exe in apps._windows() if f"{exe}.exe" in hands.BROWSERS and (s := _site_of(title)) in (*STREAM, "youtube")), "")


def _browsing() -> bool:
    """Is the streaming site in front showing its pages, not a video? Looking for something else would end the video."""
    h, on = _front_page()
    return on in STREAM and "/watch" not in (hands.address(h, on) or "/watch")


def _at(site: str, browser: str = "") -> int:
    """The window to use for a site: the one in front, else one in the browser that was asked for, now or before."""
    h, on = _front_page()
    return h if on == site and not browser else _window_of(site, browser or tools.favourite(site))


def _go(h: int, url: str) -> None:
    """To another address in the same tab."""
    hands.park(h)  # or the new page has the pointer on a tile, and its preview is what gets pressed
    for _ in range(2):
        hands._chord(17, 76)
        time.sleep(0.3)
        hands._type(url, h)
        if hands.typed().startswith(url):  # the user's own typing can land in the address bar too
            hands._chord(46)  # Delete: what the browser added by itself (an earlier search that began the same)
            break
    else:
        raise RuntimeError("you were typing at the same time, so I left it to you")
    hands._press("enter")
    time.sleep(1.5)


def choose_profile(site: str) -> str:
    """These sites ask who's watching, but not every time."""
    h = _ready(site)
    if not h:
        return f"I couldn't find a window with {site.title()} in it."
    me = tools.user_name().split()[:1]
    found = hands.look_for(h, lambda els: profile(els) or next((e for e in els if e["name"] in ("My Space", "Home")), None), 12)
    if not found[0]:
        return f"I couldn't find your profile on {site.title()}."
    if me and hands.same(me[0], found[0]["name"]):
        for _ in range(2):  # a press while the page is still loading does nothing
            _press(h, found, f"profile {me[0]}")
            if hands.look_for(h, lambda els: bool(els) and not profile(els), 5)[0]:
                break
        time.sleep(2)
        return f"You're in, {me[0]}."
    return "You're already in."


def profile(els: list[dict]) -> dict | None:
    """The user's own button, when the site shows its "who's watching" page."""
    me = tools.user_name().split()[:1]
    asks = any(e["name"] in ("Kids", "Manage Profiles") and e["kind"] == "button" for e in els)
    return next((e for e in els if asks and me and hands.same(me[0], e["name"])), None)


def _press(h: int, found: tuple, note: str) -> None:
    el, els = found
    log.info("press %r", el["full"][:80])
    if tools._bus:
        tools._bus.emit(type="info", text=f"🖱 {note}")
    hands.target = el["box"]
    hands.park(h)  # under a resting pointer, a tile grows into a preview that plays when it's pressed
    mouse = hands._cursor()
    time.sleep(0.8)  # let the user see what's about to be pressed
    if why := hands.halted(mouse):
        hands.target = None
        raise RuntimeError(why)
    try:
        for last in (False, True):
            if hands.front() != h:  # the user clicked elsewhere meanwhile
                hands.bring(h)
            try:
                return hands._click({**el, "box": hands.clear(el, els)}, h)
            except RuntimeError:
                if last:
                    raise
                time.sleep(0.5)
    finally:
        hands.target = None


# -- Hotstar -------------------------------------------------------------------------------


def result(els: list[dict], show: str, loose: bool = False) -> dict | None:
    """The show itself in the search results, not its clips. loose: take the site's best guess for a misheard name."""
    if not any(e["kind"] == "text field" and "shows" in e["name"] for e in els):
        return None  # not on the results page yet
    words = hands.norm(show)
    links = [e for e in els if e["kind"] in ("link", "item") and not re.search(r", (?:clip|trailer)\b|\bpromo\b", e["full"], re.I)]
    for ok in (lambda e: hands.norm(_title(e)) == words, lambda e: hands.norm(e["full"])[:len(words)] == words, lambda e: set(words) <= set(hands.norm(e["full"]))):
        if hit := next((e for e in links if ok(e)), None):
            return hit
    return next((e for e in links if loose and re.search(r"\b(?:19|20)\d\d\b", e["full"])), None)  # only real titles show a year


def _title(e: dict) -> str:
    return re.split(r"\s+(?:19|20)\d\d\b|,", e["full"])[0]


def play_show(show: str, season: int, episode: int, only_open: bool = False, sure: bool = False) -> str:
    h = _ready("hotstar")
    if not h:
        return "I couldn't find a window with Hotstar in it."
    me = tools.user_name().split()[:1]
    name = _open_show(h)
    if hands._title(h).startswith("Watch "):  # that's its player: the list is on its page
        show, name = show or name, ""
    if not show and not name:
        return "I couldn't tell which show you mean."
    for _ in range(3 if show and hands.norm(show) != hands.norm(name) else 0):  # "play episode 5": the show that's open
        hands.recent = (h, time.time())
        if not hands.bring(h):
            return "I couldn't bring Hotstar to the front."
        _go(h, SEARCH["hotstar"].format(quote_plus(show)))
        slow = time.time() + 5
        found = hands.look_for(h, lambda els: profile(els) or result(els, show, time.time() > slow), 12)
        if not found[0]:
            return f"I couldn't find {show} on Hotstar."
        if me and hands.same(me[0], found[0]["name"]):
            _press(h, found, f"profile {me[0]}")
            time.sleep(3)
            continue
        name = _title(found[0])
        if (sure or not only_open) and not _sure(show, name):
            return _closest(show, "Hotstar", name)
        _press(h, found, name)
        time.sleep(1.5)
        break
    if only_open and not season:
        return f"Here's {name}."

    if not season and not episode:
        found = hands.look_for(h, lambda els: next((e for e in els if re.match(r"(?:watch|continue|resume|play)\b(?!.*trailer)", e["name"], re.I)), None), 12)
        if not found[0]:
            return f"I couldn't find a play button for {name}. It may need a paid plan."
        _press(h, found, found[0]["name"])
        return f"Playing {name}."

    if not hands.look_for(h, lambda els: next((e for e in els if e["name"] == "Episodes" or re.search(r"\bS\d+ E\d+\b", e["full"])), None), 12)[0]:
        return f"I couldn't find a list of episodes for {name}."
    if season and not any(re.search(rf"\bS{season} ?E\d", e["full"]) for e in hands._elements(h)):  # it isn't the one that's open
        for _ in range(8):
            found = hands.look_for(h, lambda els: [e for e in els if re.fullmatch(r"Season \d+", e["name"])], 25, scroll=True)
            tabs = {int(e["name"].split()[1]): e for e in found[0] or []}
            if not tabs:
                if season == 1:  # a show with one season has no season buttons
                    break
                return f"I couldn't find season {season} of {name}."
            near = min(tabs, key=lambda n: abs(n - season))  # a long row: pressing the last one brings more into view
            _press(h, (tabs[near], found[1]), f"season {near}")
            time.sleep(1.5)
            if near == season:
                break
        else:
            return f"I couldn't find season {season} of {name}."
    if only_open:
        return f"Here's season {season} of {name}."
    if not episode:
        episode = 1
    want = re.compile(rf"\bS{season or r'[0-9]+'} ?E{episode}\b")
    r = hands.w.RECT()
    hands.u32.GetWindowRect(h, hands.ctypes.byref(r))
    low = r.top + (r.bottom - r.top) * 0.2  # a bar covers the top of the page

    def there(els):  # the episode, or the button for the rest of a long list
        rows = [e for e in els if e["kind"] == "link" and re.search(r"\bS\d+ ?E\d", e["full"])]
        hit = next((e for e in rows if want.search(e["full"]) and sum(e["box"][1::2]) / 2 > low and e["box"][3] - e["box"][1] > 60), None)
        further = all(int(re.search(r"\bS\d+ ?E(\d+)", e["full"])[1]) < episode for e in rows)
        return hit or next((e for e in els if e["name"] == "View More" and rows and further), None)

    for _ in range(6):
        found = hands.look_for(h, there, 45, scroll=True)
        if not found[0] or found[0]["name"] != "View More":
            break
        _press(h, found, "View More")
        time.sleep(1.5)
    if not found[0] or found[0]["name"] == "View More":
        return f"I couldn't find episode {episode}{f' of season {season}' if season else ''} of {name}."
    season = season or int(re.search(r"\bS(\d+) ?E", found[0]["full"])[1])
    _press(h, found, f"season {season} episode {episode}")
    return f"Playing {name}, season {season}, episode {episode}."


# -- Netflix -------------------------------------------------------------------------------


def tiles(els: list[dict]) -> list[dict]:
    """The pictures in Netflix's search results, best match first. [] = not on the results page yet."""
    if any(e["name"] == "Search" and e["kind"] == "button" for e in els):  # there it's a text field instead
        return []
    return [e for e in els if e["kind"] == "link" and e["box"][3] - e["box"][1] > 90]


def tile(els: list[dict], show: str) -> dict | None:
    """The show itself, also when its name was misheard a little. Netflix always shows something, so not just the first."""
    found, words = tiles(els), hands.norm(show)
    for ok in (lambda n: n == words, lambda n: n[:len(words)] == words, lambda n: set(words) <= set(n),
               lambda n: difflib.SequenceMatcher(None, "".join(n), "".join(words)).ratio() > 0.75):
        if hit := next((e for e in found if words and ok(hands.norm(e["full"]))), None):
            return hit
    return None


def main_button(els: list[dict]) -> dict | None:
    """The big one on a show's page: Play, Resume, Next Episode, ... Only that one is a link and a button in one."""
    also = {(e["name"], e["box"]) for e in els if e["kind"] == "button"}
    return next((e for e in reversed(els) if e["kind"] == "link" and (e["name"], e["box"]) in also), None)  # the show is on top of the page: last


def episodes(h: int) -> tuple[dict | None, list[dict], dict | None, int]:
    """Netflix's list, also the part below the screen: (season menu, one row for each episode, "show the rest", season)."""
    every, r = hands.everything(h), hands.w.RECT()
    hands.u32.GetWindowRect(h, hands.ctypes.byref(r))
    start = next((i for i, e in enumerate(every) if (e["kind"], e["full"]) == ("text", "Episodes")), len(every))
    end = next((i for i, e in enumerate(every) if i > start and (e["kind"], e["full"]) == ("text", "More Like This")), len(every))
    part = every[start:end]
    buttons = [e for e in part if e["kind"] == "button"]
    rows = [e for e in buttons if e["box"][2] - e["box"][0] > (r.right - r.left) * 0.4]  # they don't say their number, so it's counted
    rest = [e for e in buttons if e not in rows]
    menu = rest.pop(0) if rest and rows and buttons[0] is rest[0] else None  # a show with one season has none
    now = next((int(m[1]) for e in part if e["kind"] == "text" and (m := re.fullmatch(r"Season (\d+)", e["full"]))), 0)
    return menu, rows, rest[0] if rest else None, now


def play_netflix(show: str, season: int, episode: int, only_open: bool = False, sure: bool = False) -> str:
    h = _ready("netflix")
    if not h:
        return "I couldn't find a window with Netflix in it."
    me, name = tools.user_name().split()[:1], _open_show(h)
    if not show and not name:
        return "I couldn't tell which show you mean."
    for _ in range(3 if show and hands.norm(show) != hands.norm(name) else 0):  # "play episode 5": the show that's open
        hands.recent = (h, time.time())
        if not hands.bring(h):
            return "I couldn't bring Netflix to the front."
        _go(h, SEARCH["netflix"].format(quote_plus(show)))
        found = hands.look_for(h, lambda els: profile(els) or tile(els, show), 12)
        if not found[0]:
            close = tiles(found[1])[:1]
            return _closest(show, "Netflix", close[0]["full"]) if close else f"I couldn't find {show} on Netflix."
        if me and hands.same(me[0], found[0]["name"]):
            _press(h, found, f"profile {me[0]}")
            time.sleep(3)
            continue
        name = found[0]["full"]
        if (sure or not only_open) and not _sure(show, name):
            return _closest(show, "Netflix", name)
        _press(h, found, name)
        time.sleep(1.5)
        if "/watch" not in hands.address(h, "netflix"):  # else a preview got pressed and it's playing: once more
            break
    start = hands.look_for(h, main_button, 12)
    if not start[0]:
        return f"I couldn't find a play button for {name}. It may not be out yet."
    if only_open and not season:
        return f"Here's {name}."
    if not season and not episode:
        _press(h, start, f"{start[0]['name']} {name}")
        return f"Playing {name}."

    def there(test, secs=8):  # the list, once it's as it should be
        return hands.look_for(h, lambda _: next((x for x in [episodes(h)] if test(x)), None), secs)[0]

    def press(el, note):
        _press(h, (hands.into_view(el), []), note)

    got = there(lambda x: x[1])
    if not got:
        return f"I couldn't find a list of episodes for {name}."
    menu, rows, more, now = got
    if season and season != now and (menu or season > 1):
        if not menu:
            return f"I couldn't find season {season} of {name}."
        press(menu, "seasons")
        items = hands.look_for(h, lambda _: [e for e in hands.everything(h) if e["kind"] == "menu item" and re.search(r"\d+ episodes?\)", e["full"], re.I)], 5)[0] or []
        pick = next((e for e in items if re.match(rf"\D*{season}\b", e["full"])), None)
        if not pick:
            return f"I couldn't find season {season} of {name}. It has {len(items)}."
        press(pick, f"season {season}")
        old = [e["full"] for e in rows]
        if not (got := there(lambda x: x[1] and [e["full"] for e in x[1]] != old)):
            return f"I couldn't open season {season} of {name}."
        menu, rows, more, now = got
    if only_open:
        return f"Here's season {season} of {name}."
    episode = episode or 1
    if episode > len(rows) and more:
        press(more, "the rest of the episodes")
        few = len(rows)
        rows = (there(lambda x: len(x[1]) > few) or got)[1]
    if episode > len(rows):
        return f"I couldn't find episode {episode}{f' of season {now}' if now else ''} of {name}. It has {len(rows)}."
    press(rows[episode - 1], f"season {now or 1} episode {episode}: {rows[episode - 1]['full']}")
    return f"Playing {name}, season {now or 1}, episode {episode}: {rows[episode - 1]['full']}."
