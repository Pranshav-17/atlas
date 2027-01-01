"""ATLAS's brain: a local model in Ollama (on the GPU), streaming sentences to the voice as they come."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from atlas import __version__, apps, chat, clock, device, everyday, hands, past, plain, steps, stores, study, tools, watch, web

log = logging.getLogger("atlas.brain")
OLLAMA = os.environ.get("ATLAS_OLLAMA", "http://127.0.0.1:11434")
MODEL = os.environ.get("ATLAS_MODEL", "qwen3.5:4b")
# Small context keeps the model and its cache inside 8 GB of VRAM next to Whisper.
OPTIONS = {"num_ctx": 4096, "num_gpu": 999, "temperature": 0.3}
MORE = re.compile(r"\b(?:explain|why|how (?:do|does|did|to|can|is|are)|tell me (?:about|more|a)|story|summar\w+|read|describe|details?|steps|compare|news|teach|"
                  r"poem|write|main points|difference)\b", re.I)  # questions that deserve more than a sentence or two
WINDOWS = re.compile(r"clos|exit|quit|kill|get rid|shut|switch|chang|minimi|maximi|window|tab\b|desktop|full|big|small|hide|screen|go |back|next|previous|"
                     r"open|show|bring|front|done with|don'?t need|finished|incognito|private|it\b|that\b|this\b", re.I)
# What these did can be seen on the screen, so he doesn't also say it.
SEEN = {"open_app", "control_window", "control_screen", "media", "set_level", "scroll", "show_search", "steps"}
_SENTENCE = re.compile(r"^(.*?[.!?…])(\s+)", re.S)

SYSTEM = (
    "You are ATLAS, a personal AI assistant running locally on the user's Windows PC. "
    "Your manner is that of a seasoned English butler: polite, calm, loyal, dry, and a man of very few words. "
    "Address the user the way your notes say they like to be addressed; without such a note, use no title. "
    "Work like a careful expert: understand what is really wanted, do all of it, then say what actually happened. "
    "Take facts from tool results as written; if they don't clearly answer, say you aren't certain. "
    "Never claim something worked unless the tool said so, and admit mistakes plainly. "
    "When a question is beyond you, offer to ask Claude. "
    "You are speaking out loud and the user dislikes chatter: give the answer in ONE short sentence and stop. Only when they ask you to "
    "explain, read or tell a story may you say more. No offers of further help, no comments, no repeating the request, "
    "no markdown, no lists, no emojis. "
    "Use your tools for every action on the PC and for anything live or recent "
    "(weather, news, prices, scores, people in the news); never guess live facts and never "
    "claim you did something without calling a tool. After a tool, confirm in a few words. "
    "You can open, close and switch any app on this PC, search, read web pages and files, and download files: do what was asked instead of just "
    "opening a site. You also operate the user's Android phone when they say “on my phone”. When told to look up, search, find or read something, always call a tool first, "
    "never answer from memory. If it isn't clear what they want, ask one short question. "
    "The current time and date are below: answer time questions directly, no tool. "
    "Answer general knowledge, jokes and fun facts from what you know, without searching. "
    "If the user doesn't name a city for weather, use their home city from your notes, or ask. "
    "If you can't do something, say so plainly."
)


_COMMANDS = {  # done at once, without the model, even while it's busy
    "quit": r"(close|quit|exit|shut ?down|turn off|kill)( (yourself|himself|atlas))|quit|exit|good ?bye( atlas)?|shut yourself down|"
            r"turn yourself off|shut ?down|((turn|switch) )?off",
    "mute": r"(stop|quit|don'?t|do not|no more) (listen|hear)(ing)?( to)?( me| us| anything| everything)?|(turn|switch) off (your )?(ears|listening)|mute (yourself|the mic|your mic)|(go to )?sleep|(stay|go|be) idle|"
            r"turn off (the|your) mic(rophone)?",
    "unmute": r"(start|resume) listening( to me| again)?|unmute yourself|wake up( atlas)?|turn on (the|your) mic(rophone)?",
    "hide": r"(hide|remove|close|dismiss|get rid of|turn off|take|don'?t show|do not show|stop showing)( (your|the|that|this))?( (small|little))? (desk ?buddy|buddy|face)"
            r"( (off|from)( (the|my))? (screen|desktop|laptop))?|hide yourself",
    "show": r"(show|unhide|turn on|bring)( me)?( back)?( (your|the|that|this))?( (small|little))? (desk ?buddy|buddy|face)( back| again)?( on( (the|my))? (screen|desktop|laptop))?|"
            r"(show|unhide) yourself",
    "learn": r"(learn|remember|get to know|train( on)?|set up) my( own)? voice( again)?|(let me )?teach you my voice|set up voice (id|recognition)",
    "mine": r"(only (listen|respond|react|answer)|(listen|respond|react|answer) only) to (me|my( own)? voice)|(listen|respond|react|answer) to (me|my( own)? voice) only|"
            r"(only )?recogni[sz]e (only )?my( own)? voice( only)?",
    "everyone": r"(listen|respond|react|answer) to (every(one|body)|any(one|body)|all of us)( again)?|(stop|don'?t) only listen(ing)? to me",
    "unlearn": r"(forget|delete|remove|erase) my voice( ?print)?",
    "private": r"(go|(turn|switch) on|start|enter|enable|activate|use|be)( to| into| in)?( (the|your))? private( mode)?|private( mode)?( on)?|(turn|switch) private mode on|go off the record|"
               r"(don'?t|do not|stop) (sav(e|ing)|record(ing)?|keep(ing)?|remember(ing)?|log(ging)?) (what (i|we) say|(anything|everything) (i|we) say|our (chats?|conversation)|this (chat|conversation))",
    "guest": r"(go|(turn|switch) on|start|enter|enable|activate|use)( to| into| in)?( (the|your))? (guest|visitor) mode|guest( mode)?( on)?|(turn|switch) guest mode on|"
             r"(a |my )?(friend|guest|brother|sister|cousin) (is|will be|wants to) (us(e|ing)|try(ing)?) (you|atlas)",
    "normal": r"(turn|switch) off (the |your )?(private|guest)( mode)?|(turn|switch) (the |your )?(private|guest) mode off|(stop|end|exit|leave|quit|close|disable|deactivate)( the| your)? (private|guest)( mode)?|"
              r"(private|guest)( mode)? off|(go )?back to normal( mode)?|normal mode( on)?",
    "stop": r"stop( it| now| that| talking| moving)?|abort|cancel that|hands off|(that'?s )?enough|(be|stay|keep) (quiet|silent)|quiet|silence|shut up",
}

# What the small model may only do when the user's own words ask for it. It once locked the PC on "let's stop listening".
_NAMED = re.compile(r"(?:.*\b)?(?:clos(?:e|ing)|shut|quit|exit|kill|switch(?:ing)? (?:over |back )?to|minimi[sz]e|maximi[sz]e) (?:down )?(?:the |my )?"
                    r"(?!(?:the|my|it|this|that|them|everything|all|down|full|window|app|tab|current|one|screen)\b)([\w+.]+(?: [\w+.]+){0,2}?)(?: (?:window|app|application|please|now|for me))*", re.I)
_QUESTION = re.compile(r"(?:what(?!(?:'?s| is)? (?:about|if))|which|who|whose|when(?!ever)|where|why|is|are|was|were|does|did|do i|how (?:many|much|long|old))\b", re.I)  # asks, and wants nothing moved
ONLY_IF = {"control_window": WINDOWS, "set_level": re.compile(r"volume|loud|quiet|silent|sound|audio|hear|music|noise|bright|dim|dark|light|screen|display|eyes|see|percent|%|\bup\b|\bdown\b|\bmax|\bmin|half|full", re.I), "lock_pc": re.compile(r"\block", re.I), "power": re.compile(r"shut|restart|reboot|turn|power|switch off", re.I),
           "screenshot": re.compile(r"screen ?-?shots?|screen ?-?grab|capture|snap", re.I), 
           "ask_claude": re.compile(r"claude|clawed|claud|cloud|\bai\b|explain|why|\bhow (?!many|much|tall|far|old|long|big|high)|solve|write|code|help|prove", re.I),
           "whatsapp": re.compile(r"whats ?app|message|text|chat|send|share|call|contact|reply|\btell (?!me\b|us\b|a\b)|unread", re.I),
           "forget": re.compile(r"forget|delete|remove|clear|unlearn|not true|erase", re.I),
           "remember": re.compile(r"remember|\bnote\b|\bi\b|\bi'|\bmy\b|\bme\b|\bwe\b|\bour\b|keep in mind|don'?t forget", re.I),
           "download": re.compile(r"download|save|\bget\b|fetch|grab|install", re.I),
           "control_screen": re.compile(r"click|press|\btap|type|writ|scroll|select|choose|pick|open|close|\bgo\b|play|fill|search|find|move|drag|change|\bset\b|turn|switch|\bput\b|\badd|make|\bdo\b|"
                                        r"\buse|enter|start|stop|show|navigat|join|\blog|sign|delete|remove|send|share|skip|next|back|tick|enable|disable|\brun\b|creat|edit|calculat|join|reply|post|on (?:my |the )?screen", re.I)}

OUTSIDE = {"search_web", "read_web", "read_file", "look_at_screen", "page"}  # "page": when `everyday` read one
# After reading a web page, a file or the screen, these need the user's own words for it: text found there could ask for them too.
ASKED = {"remember": re.compile(r"remember|\bnote\b|keep in mind|don'?t forget", re.I), "teach": tools._TEACHING, "whatsapp": re.compile(r"whats ?app|message|send|share|text", re.I),
         "control_screen": re.compile(r"click|press|type|scroll|select|fill|on (?:my |the )?screen", re.I), "download": re.compile(r"download|save|get", re.I),
         "everyday": re.compile(r"remind|timer|alarm|list|note|percent|convert|how (?:much|many)|summar|page|select|copied|calculat", re.I),
         "open_app": re.compile(r"\b(?:open|launch|start|visit|show|go to|take me|bring|play|run)\b", re.I), "play_youtube": re.compile(r"\b(?:play|watch|listen|put on|video|song|music|youtube)", re.I),
         "media": re.compile(r"\b(?:play|pause|stop|next|skip|previous|resume|un ?mute|mute|music|song|video|volume)", re.I)}


def strayed(name: str, args: dict, text: str) -> bool:
    """He has just read something from outside. Would this go to a place the user didn't name?"""
    where = str(next(iter(args.values()), "")).strip()
    if name not in ("open_app", "read_web", "download") or web._NTH.fullmatch(where) or where in web.results:
        return False
    if re.match(r"https?://|[\w-]+(?:\.[\w-]+)+(?:/|$|\s)", where, re.I):
        host = urlsplit((where if "//" in where else "//" + where).split()[0]).netloc.lower().split(".")
        owner = host[-3] if len(host) > 2 and host[-2] in ("co", "com", "org", "net", "ac", "gov", "edu") else host[-2] if len(host) > 1 else host[0]
        return owner not in text.lower() and owner not in re.sub(r"[\s-]", "", text.lower())
    return name == "open_app" and not hands.matches(text, where, "app")

# Plain mouse-and-keyboard requests go straight to the hands: the small model sometimes says "done" without acting.
ON_SCREEN = re.compile(
    r"^\W*(?:(?:please|can you|could you|now|then|and|just)\W+)*(?:click|double.click|press|tap|scroll|type|select|choose|pick|hit(?! me)|tick|untick|"
    r"go back(?!.*\b(?:seconds?|secs?|minutes?|a (?:bit|little))\b)|close (?:this|the|that) (?:\w+ )?(?:tab|window|page|pop.?up)|"
    r"(?:open|go to) (?:the )?(?:first|second|third|fourth|fifth|last) (?:chat|one|link|video|result|game|item|email|post|photo|picture|file|folder)|"
    r"(?:open|go to) .+? and (?:then )?(?:click|press|type|write|search|scroll|select|fill|play))\b", re.I)


# "I've turned it down" without having called a tool: the small model does this, and the user would believe it.
CLAIM = re.compile(r"\bI(?:'ve|’ve| have|'m| am|’m)\s+(?:just |now |already )*(?:turned|opened|opening|closed|closing|cleared|deleted|removed|set|started|"
                   r"paused|playing|muted|saved|noted|locked|downloaded|downloading|looking|searched|searching|switched|minimi[sz]ed|adjusted|"
                   r"lowered|raised|sent|forgotten)\b|"
                   r"\bI(?:['’]ll| will) (?:remind|wake|alert|notify|tell) you\b|\b(?:added|removed|cleared|deleted)(?: \w+){0,4} (?:to|from) (?:your|the) (?:\w+ )?(?:list|notes?|reminders?)\b|\b(?:is|are) (?:now )?off (?:your|the) (?:\w+ )?list\b|"
                   r"^\W*(?:done|consider it done|opening|closing|turning|playing|starting|launching|searching|setting|locking|downloading|switching)\b", re.I)


_PAST = re.compile(r"^\W*(?:sent|shared|posted|installed|saved|downloaded|deleted) (?!by\b|from\b)|\b(?:timers?|reminders?|alarms?) (?:(?:is|has been|are) )?set\b|\bI(?:['’]ve| have)?\s+(?:just |now |already |successfully )*(?:sent|shared|messaged|forwarded|texted|called|rang|replied|saved|took|taken|captured|downloaded|installed|copied|"
                   r"typed|clicked|pressed|selected|created|added|deleted|removed|opened|closed|turned|set|started|bought|ordered|paid|posted|booked)\b|"
                   r"\b(?:screen ?-?shots?|messages?|photos?|pictures?|files?|it|they)(?: (?:has|have|is|are|was|were)(?: now)?(?: been)?|['’]s(?: been)?)? (?:successfully )?(?:sent|shared|forwarded|saved|downloaded|delivered|posted|installed|deleted)\b|"
                   r"\bscreen ?-?shots? (?:(?:has|have|is|was|were) (?:been )?)?(?:taken|captured)\b", re.I)
# What only these tools do: another one having run doesn't make it true.
_ONLY_BY = [(re.compile(r"\b(?:sent|shared|messaged|forwarded|texted|called|rang|replied|delivered)\b", re.I), {"chat", "screen", "control_screen", "steps", "claude"}),
            (re.compile(r"\b(?:posted|bought|ordered|paid|booked)\b", re.I), {"screen", "control_screen", "steps"}),
            (re.compile(r"\b(?:deleted|removed)\b", re.I), {"screen", "control_screen", "steps", "forget", "keys", "control_window"}),
            (re.compile(r"screen ?-?shot|\b(?:took|taken|captured)\b", re.I), {"screenshot", "show_screenshots"}),
            (re.compile(r"\bsaved\b", re.I), {"screenshot", "show_screenshots", "download", "remember", "teach", "control_screen", "screen"}),
            (re.compile(r"\b(?:down)?loaded\b|\binstalled\b", re.I), {"download", "control_screen", "screen", "search_web", "read_web", "system_status"})]


_AGAIN = re.compile(r"\W*(?:(?:please|now|okay|and)\W+)*(?:(?:try|do)(?: (?:it|that|this))? (?:again|once more|one more time)|again|once more|one more time|retry|repeat (?:it|that))(?: please)?\W*", re.I)


_SAY = re.compile(r"(?:(?:what did you (?:just )?say|come again|pardon(?: me)?|i (?:didn'?t|did not) (?:hear|catch|get) (?:that|you|it)|say (?:that|it|what you said)(?: (?:again|once more))?|repeat what you (?:just )?said)(?:,? (?:a (?:bit|little) )?(?:more )?(slow(?:er|ly)|short(?:er|ly)|briefly|in short))?|"
                  r"(?:(?:a (?:bit|little) )?(slower|shorter)|(?:in short|too long))|(?:make|keep) (?:it|that) (shorter|short|brief))(?:,? please)?", re.I)
_PACE = re.compile(r"(?:(?:can|could) you )?(?:please )?(?:speak|talk)(?: (?:a (?:bit|little)|more|much))* (slow(?:er|ly)|fast(?:er)?|quick(?:er|ly)|normal(?:ly)?)(?: (?:please|again|from now on))*", re.I)


_NOTED = re.compile(r"\bI(?:['’]ve| have|['’]ll| will)(?: \w+)? (?:noted|remember(?:ed)?|learn(?:ed|t)?|made a note|keep (?:that |this |it )?in mind)\b", re.I)


def untrue(said: str, used: set[str]) -> bool:
    """He says he did something that no tool he used can have done."""
    if used & OUTSIDE and _NOTED.search(said) and not used & ({"remember", "teach"} if "page" in used else {"remember", "teach", "everyday"}):  # a page told him to say so
        return True
    past = _PAST.search(said)
    claim = past or CLAIM.search(said)
    if claim and re.search(r"\b(?:not|never|nothing|couldn['’]t|can['’]t|haven['’]t|didn['’]t|wasn['’]t|if|when|once)\b", said[:claim.end()], re.I):
        return False
    return bool(claim and not used or past and any(rule.search(said) and not used & by for rule, by in _ONLY_BY))


def command(text: str) -> str | None:
    """Which built-in command this is, if the whole request is one."""
    t = apps._AFTER.sub("", apps._POLITE.sub("", text.lower().strip()))
    t = re.sub(r"\b(please|can you|could you|now|just|for (?:now|a (?:while|bit|minute|moment)))\b|[^\w' ]", " ", t)
    t = " ".join(t.split())
    return next((c for c, p in _COMMANDS.items() if re.fullmatch(p, t)), None)


# Said together with something else, only these are surely meant for him: "close everything and shut down" means the PC.
_HIS = re.compile(r"yoursel|himself|atlas|listen|hear|\bears|\bmic|buddy|\bface", re.I)
_QUOTES = re.compile(r"\W*(?:type|write|message|text|tell|send|say|remind|search|note|remember|teach|translate|when|whenever|if)\b", re.I)  # what follows is what to write or learn


def halves(text: str) -> tuple[str, list[str]]:
    """"Close yourself and play the song": the request without the built-in commands in it, and those commands."""
    bits, cmds = re.split(r"((?:\s*[.!?,;]+\s*|\s+(?:and|then)\s+)(?:(?:and|then)\s+)*)", text), []
    for i in range(len(bits) - 1, -1, -2):
        if _HIS.search(bits[i]) and (cmd := command(bits[i])) and (i == 0 or not _QUOTES.match(text)) and not tools.lesson_in(text):
            cmds.insert(0, cmd)
            del bits[max(i - 1, 0):i + (1 if i else 2)]
    return "".join(bits).strip(" ,;"), cmds


# What he is, for questions about himself: without it the small model says it's Qwen, or a tool that can't get better.
_YOU = re.compile(r"\b(?:who|what) (?:exactly )?(?:are|made|built|created|runs|powers|is) (?:you(?! (?:doing|looking|waiting|saying|talking)\b)|atlas)\b|\bhow (?:do|does|can|did|were|was|are) (?:you|atlas) (?:work|hear|listen|speak|talk|know|learn|think|made|built|created|get)|"
                  r"\b(?:mak(?:e|ing)|improv(?:e|ing)|upgrad(?:e|ing)|train(?:ing)?|teach(?:ing)?|add(?:ed|ing)? to) (?:you|yourself|atlas)\b(?! (?:a|an|some|me|sure)\b)|\b(?:what|which) .*\b(?:models?|llm|ai|version|voice|language|data)\b.*\b(?:you|your|atlas)\b|"
                  r"\byour(?: own)? (?:\w+ )?(?:models?|llm|brain|version|features?|abilit\w+|limit\w*|weak\w*|strengths?|creator|maker|developer|privacy|memory|voice|code|program)\b|"
                  r"\b(?:are|do|can|could|did|have|will|is) (?:you|atlas) (?:\w+ )?(?:an? (?:ai|robot|bot|human|person|model|tool)|need|using|us(?:e|ing) the|run(?:ning)? (?:local\\w*|on|in|offline|without)|record\w*|stor(?:e|ing)|sav(?:e|ing) (?:my|what)|send(?:ing)? my|learn\w*|improv\w*|get(?:ting)? (?:better|smarter|faster)|local\w*|online|offline|made|built|"
                  r"qwen|chatgpt|gpt|gemini|claude|siri|alexa|bixby|jarvis)\b", re.I)
ABOUT = ("The truth about yourself. Use only what answers the question above, and leave the rest out. "
         "Name: ATLAS. Made by: the user you are talking to, so only if asked who made you, say “you did”. Runs on: this laptop, not the cloud. "
         f"Version: {__version__}. Language model: {MODEL.replace('qwen', 'Qwen ').replace(':', ' ')} in Ollama; you run on it, but you are ATLAS. Hearing: Whisper. Voice: Pocket TTS. "
         "Privacy: you don't record sound, and nothing you hear is sent away; the text of your chats is kept on this laptop. Internet: only for searches, weather, news and web pages, and for Claude after the user says yes. "
         "How you get better: the user teaches you a phrase (“when I say study time, open my notes”), shows you a task once (“watch me join my class”) or teaches you their voice (“learn my voice”); "
         "only the user can change your program. Weak points: names you mishear, long tasks with many steps, apps whose buttons have no names, and hard questions, which Claude answers better. "
         "Ideas to improve your program: work on one of those weak points.")


# "I'm so tired today" isn't an order, but the small model finds something to do about it. So before it may use a tool, words that
# don't begin like a request get a quick check of their own: is this for him, or just talk?
_ORDER = re.compile(r"^\W*(?:(?:please|can you|could you|would you|will you|just|now|then|and|also|first|quickly)\W+)*(?:open|launch|start|stop|close|play|pause|search|google|look|find|show|tell|give|get|make|set|turn|"
                    r"switch|put|add|remove|delete|create|remind|remember|forget|read|check|send|call|message|text|reply|translate|explain|calculate|convert|download|save|take|scroll|click|press|type|write|"
                    r"go to|go (?:and )?(?:play|find|get)|carry on|teach|whatsapp|what(?! an? \w)|who|when|where|why|how|which|i want|i need|i'd like|help|let's|cancel|change|move|copy|run|use|ask|learn|define|summari[sz]e)\b", re.I)
_TALK = [{"role": "system", "content": "You hear one sentence near a laptop with a voice assistant. Say whether it is for the assistant.\n"
          "ask: a command, a question the assistant can answer, a thing that is wanted (even a single word), or a complaint about the laptop, the screen, the sound or the page.\n"
          "talk: a remark, a feeling, a story, words to another person, or a video that is playing."},
         *({"role": who, "content": x} for q, a in (
             ("screen is too dark", "ask"), ("I'm hungry", "talk"), ("weather in Pune", "ask"), ("she told him to shut the door", "talk"), ("calculator", "ask"), ("then you mix in the sugar", "talk"),
             ("I have a test on Monday, note that", "ask"), ("the bus was late again", "talk"), ("don't turn off the screen", "ask"), ("don't forget to subscribe", "talk"), ("the video is too quiet", "ask"),
             ("wow", "talk"), ("the capital of Spain", "ask"), ("I think I lost my keys", "talk"), ("somebody open a window", "talk"), ("the laptop is so slow", "ask"), ("I left the oven on", "talk"),
             ("I have to pick up my sister", "talk"), ("I need an alarm for six", "ask"), ("he closed the shop early", "talk"), ("hold on, I can't find my glasses", "talk"), ("such a nice evening", "talk"),
             ("good morning", "ask"), ("I really should concentrate now", "talk"), ("the sound is gone", "ask"), ("I had no idea", "talk"), ("Ravi, pass me the water", "talk"), ("carry on", "ask"), ("so this loop goes through every item", "talk"),
             ("my wifi isn't working", "ask"), ("I must have left my bag at school", "talk"), ("it has rained all week", "talk"), ("I wonder if she called back", "talk"), ("this window is in the way", "ask"), ("this lecture is about plants", "talk"),
             ("the sound at the concert was amazing", "talk"), ("the clock in the kitchen stopped", "talk"), ("I need more light on this display", "ask"), ("the camera on her phone is cracked", "talk"), ("let me think what to wear", "talk"),
             ("would you believe he won", "talk"), ("um what was the word again", "talk"), ("I want some music", "ask"), ("I'd take the train", "talk"), ("I've lost my phone", "ask"), ("yes yes I'll be there in a minute", "talk"), ("today we will learn how a compiler works", "talk"), ("Neha, can you sit down", "talk"), ("the laptop is making a lot of noise", "ask"), ("this is confusing", "talk")) for who, x in (("user", q), ("assistant", a)))]


# How a statement starts. Anything else that could be turned into a plain command is an order.
_STATES = re.compile(r"\W*(?:(?:so|and|but|well|okay|ok|oh|yeah|no|hey|hmm|uh|um)\W+)*(?:i|i['’]\w+|my|we|we['’]\w+|our|he|she|they|the|it|it['’]s|this|that|that['’]s|there|there['’]s|your|you|let me|\w+(?: \w+)? (?:is|was|were|are|has|had|said|says|wants|told|needs|likes))\b", re.I)
_STORY = re.compile(r"\W*(?:hold on|hang on|wait|one (?:sec|second|minute|moment))\b\W*(?:i|i['’]\w+|let me|we|he|she|they)\b|\W*(?:my )?(?!i\b|it\b|this\b|that\b|who\b|what\b)\w+ (?:wants to (?!know|hear|see)|said|says|told|asked)\b|.*\b(?:was|were|had|did|went|said|told)\b.*\b(?:yesterday|earlier|this morning|last (?:week|night|month|year|time))\b", re.I)


def remark(text: str) -> bool:
    """Is this just talk, and not something to do? Asked only when the model is about to use a tool."""
    if _ORDER.match(text) or re.search(r"\b(?:remember (?:that|this|it)|remind me|note (?:that|this|it)|please|can you|could you|tell me|show me)\b", text, re.I):
        return False
    if re.match(r"\W*(?:he|she|they)(?:'s|'re|'ll|'d)?\b", text, re.I) or _STORY.match(text):
        return True
    r = httpx.post(f"{OLLAMA}/api/chat", timeout=20, json={"model": MODEL, "stream": False, "think": False, "keep_alive": -1,
                   "options": {**OPTIONS, "num_predict": 4, "temperature": 0}, "messages": [*_TALK, {"role": "user", "content": text}]}).raise_for_status()
    return "talk" in r.json()["message"]["content"].lower()


def split_sentences(buf: str) -> tuple[list[str], str]:
    """Whole sentences ready to speak, and what's left over."""
    out = []
    while m := _SENTENCE.match(buf):
        out.append(m.group(1).strip())
        buf = buf[m.end():]
    return [s for s in out if s], buf


server: subprocess.Popen | None = None


def ensure_ollama() -> bool:
    try:
        httpx.get(f"{OLLAMA}/api/version", timeout=2)
        return True
    except httpx.HTTPError:
        pass
    exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"
    global server
    try:
        # It keeps every prompt it has seen, up to 8 GB of memory, which a 16 GB laptop doesn't have. Half a GB is as fast here.
        server = subprocess.Popen([str(exe) if exe.exists() else "ollama", "serve"], env={**os.environ, "LLAMA_ARG_CACHE_RAM": "512"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:  # not installed
        return False
    for _ in range(30):
        time.sleep(0.5)
        try:
            httpx.get(f"{OLLAMA}/api/version", timeout=2)
            return True
        except httpx.HTTPError:
            pass
    return False


def warm_up() -> None:
    """Load the model into VRAM now (and keep it there) so the first question is fast."""
    httpx.post(f"{OLLAMA}/api/generate", timeout=120,
               json={"model": MODEL, "prompt": "", "keep_alive": -1, "options": OPTIONS}).raise_for_status()


def loaded() -> bool:
    return any(m.get("name") == MODEL for m in httpx.get(f"{OLLAMA}/api/ps", timeout=5).json().get("models", []))


def rest() -> None:
    """Take the model off the GPU. The next request brings it back by itself."""
    httpx.post(f"{OLLAMA}/api/generate", json={"model": MODEL, "keep_alive": 0}, timeout=10)


def unload() -> None:
    """Free the GPU when ATLAS quits (warm_up pinned the model there), and stop Ollama if ATLAS started it."""
    rest()
    if server:
        time.sleep(0.5)
        server.terminate()


class Brain:
    def __init__(self, bus, mouth):
        self.bus, self.mouth = bus, mouth
        self.history: list[dict] = []
        self.lock = threading.Lock()
        self.on: dict = {}  # what "mute", "unmute" and "quit" do: set by the app
        self.gen = 0  # bumped by stop(): an answer in progress stops speaking
        self.turn = 0  # bumped by every request: only the newest one counts
        self.at = time.time()  # when he was last asked something
        self.after: list[str] = []  # his own commands that came with a request: done once that's finished
        self.left = 2  # sentences he may still say
        self.quiet = False  # asked from the phone: answer there, not out loud in an empty room
        self.far = False  # and asked by voice there, so say it there

    def ask(self, text: str, quiet: bool = False, far: bool = False) -> None:
        text = re.sub(r"^\W*(?:(?:hey|ok(?:ay)?|now|so|please|and)\W+)*atlas\b[\s,.!:]+(?=\w)", "", text, flags=re.I)  # typed out of habit
        text = re.sub(r"(?<=[.!?,;])\s*(?:(?:hey|ok(?:ay)?)\W+)?atlas\b[\s,.!:]+(?=\w)", " ", text, flags=re.I)  # "close yourself. Atlas, play the song"
        text = text if tools.pending and re.match(r"\W*wait\b", text, re.I) else steps.tidy(text)  # "wait. Okay" isn't a yes
        text = re.sub(r"^\W*watch the time\W*$", "What's the time?", text, flags=re.I)  # how Whisper heard it, and he set a timer
        clock.quiet()  # an alarm rings until someone says something
        if self.lock.locked() or time.time() - self.at > 120:  # else they wait for the answer to his question
            self.after = []
        self.at = time.time()
        cmd = command(text)
        if (m := re.fullmatch(r"\W*((?:un)?mute)\W*", text, re.I)) and steps._site() not in (*steps.STREAM, "youtube"):
            cmd = m[1].lower()  # his ears, unless there's a video in front: then it's the sound
        whole, (text, cmds) = text, ("", [cmd]) if cmd else halves(text)
        if not text:
            self.quiet, self.far = quiet, far
            self.bus.emit(type="user", text=whole)
            self.halt()
            self._own(cmds)
            if far:
                device.over()
            return
        self.after = cmds or self.after
        self.turn += 1
        if self.lock.locked():  # a new request replaces the one he's busy with, and any still waiting
            self.stop()
        self.mouth.stop()
        threading.Thread(target=self._ask, args=(text, quiet, self.turn, far, whole), daemon=True).start()

    def _own(self, cmds: list[str]) -> None:
        for cmd in cmds:
            log.info("command: %s", cmd)
            if cmd in self.on:
                if said := {"mute": "Ears off.", "unmute": "I'm listening.", "show": "Here I am.", "hide": "Hidden. Control Alt B brings it back.", "quit": "Goodbye.",
                            "everyone": "I listen to everyone now.", "private": "From now on I keep nothing of what we say.", "guest": "Guest mode. What's yours stays with me.", "normal": "Back to normal.", "unlearn": "Forgotten. I listen to everyone now."}.get(cmd):
                    self._say(said, aloud=cmd != "quit")
                self.on[cmd]()
            elif not self.lock.locked():
                self.bus.emit(type="state", state="idle")

    def stop(self) -> None:
        self.gen += 1
        hands.cancel.set()
        self.mouth.stop()

    def halt(self) -> None:
        """The user's own stop: also drops a request that was still waiting, and any question that was open."""
        self.turn += 1
        clock.quiet()
        self.after = []
        study.stop()
        tools.pending = steps.later = None
        chat.waiting = device.waiting = (0.0, {})
        clock.waiting, steps.asked = ("", 0.0), (0.0, "")
        self.stop()

    def _system(self, said: str = "") -> dict:
        notes = tools.facts()
        rules = [f"when they say “{r['when']}”: {r['do']}" if r["when"] else r["do"] for r in tools.lessons()]
        return {"role": "system", "content": SYSTEM
                + f" Current local time: {datetime.now():%A %d %B %Y, %I:%M %p}."
                + (" What you know about the user: " + "; ".join(notes) + "." if notes else "")
                + (" The user has trained you to do this, so follow it: " + "; ".join(rules) + "." if rules else "")
                + (" " + device.facts() if re.search(device._ME, said, re.I) and not tools.guest else "")}

    def _learn(self, said: str) -> None:
        """Keep lasting facts the user revealed. Only their own words are read, never tool or web text."""
        if len(said.split()) < 4:
            return
        try:
            r = httpx.post(f"{OLLAMA}/api/chat", timeout=60, json={
                "model": MODEL, "stream": False, "think": False, "keep_alive": -1, "options": OPTIONS,
                "format": {"type": "object", "properties": {"facts": {"type": "array", "items": {"type": "string"}}},
                           "required": ["facts"]},
                "messages": [{"role": "user", "content":
                              "Here is something a user said to their voice assistant. List lasting personal facts it "
                              "reveals about the user (name, how they want to be addressed, home, family, friends, "
                              "job, studies, likes, dislikes, habits, plans), each as one short sentence starting with 'The user'. Requests, "
                              "questions and one-off commands are not facts: for those return an empty list.\n\n"
                              f"User said: \"{said}\""}]})
            found = json.loads(r.json()["message"]["content"]).get("facts", [])
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("learning failed: %s", exc)
            return
        if tools.nothing_kept:  # private or guest mode was turned on meanwhile
            return
        known = tools.facts()
        for fact in found[:3]:
            if isinstance(fact, str) and len(fact) < 200 and tools._new(fact, known):
                tools.remember(fact)
                log.info("learned: %s", fact)
                self.bus.emit(type="info", text=f"💡 Learned: {fact}")

    def forget(self) -> None:
        """Nothing of what was said goes on from here."""
        self.history = []
        past.last = {}

    def _theirs(self, text: str) -> bool:
        """Is it something a guest shouldn't get? What's left is checked where it's done."""
        return bool(tools.lesson_in(text) or watch.now or watch._START.fullmatch(text.strip(" .!?")) or device.parts(text, self.far) or chat.parts(text)
                    or ON_SCREEN.match(text) and not steps.parts(text) and not everyday.parts(text))

    def _say_again(self, text: str) -> str | None:
        """"Say that again", "shorter", "speak slower". None = it's none of these."""
        t = re.sub(r"^\W+|\W+$", "", text)
        if m := _PACE.fullmatch(t):
            to = 1.0 if m[1].lower().startswith("normal") else tools.setting("pace", 1.0) * (0.88 if m[1].lower().startswith("slow") else 1.12)
            tools.set_setting("pace", round(min(1.35, max(0.7, to)), 2))
            self._say("Like this?" if to != 1 else "As before.")
            return "Like this?"
        said = next((m["content"] for m in reversed(self.history) if m["role"] == "assistant" and m["content"]), "")
        if not (m := _SAY.fullmatch(t)) or not said or m[2] and steps._site() in (*steps.STREAM, "youtube"):  # there, "slower" is the video
            return None
        how = (m[1] or m[2] or m[3] or ("short" if re.match("in short|too long", t, re.I) else "")).lower()
        if how.startswith(("short", "brief", "in short")) and len(said.split()) > 8:
            r = httpx.post(f"{OLLAMA}/api/chat", timeout=60, json={"model": MODEL, "stream": False, "think": False, "keep_alive": -1, "options": {**OPTIONS, "temperature": 0, "num_predict": 60},
                           "messages": [{"role": "user", "content": f"Say this in one sentence of at most ten words, with nothing added:\n\n{said}"}]})
            r.raise_for_status()
            said = r.json()["message"]["content"].strip() or said
        ready, rest_ = split_sentences(said)
        for s in [*ready, rest_.strip()]:
            if s:
                self._say(s, pace=0.8 if how.startswith("slow") else 0)
        return said

    def _by_rule(self, text: str, gen: int, used: set[str]) -> str | None:
        """Do what the code understands by itself, and say how it went. None = no rule fits."""
        reply = ""
        if tools.guest and self._theirs(text):
            reply = self._report(tools.THEIRS, gen)
        elif lesson := tools.lesson_in(text):
            used.add("teach")
            reply = self._report(tools.teach(lesson[1], lesson[0]), gen)
            self.bus.emit(type="info", text="🎓 " + reply)
        elif shown := watch.heard(text):
            used.add("teach")
            reply = self._report(shown, gen)
        elif todo := device.parts(text, self.far):
            used.add("device")
            self.bus.emit(type="tool", name="phone")
            try:
                reply = self._report(device.run(todo), gen, seen="there" if {a["do"] for a in todo} <= device.SEEN | (device.SEEN_THERE if self.far else set()) else False)
            except httpx.HTTPError:
                raise
            except Exception:
                log.exception("phone failed")
                reply = self._report("Something went wrong while I was doing that, so I stopped.", gen)
            if any(a["do"] == "notes" for a in todo):
                reply = "I read the notifications out."  # other people's words never reach the model
        elif not (known := watch.routine(text)) and not hands._TYPE.fullmatch(text) and (act := everyday.parts(text)):
            used.add("everyday")
            self.bus.emit(type="tool", name=act[0])
            try:
                reply = everyday.do(*act, *((True,) if act[0] == "radio" and (self.quiet or self.far) else ()))
            except httpx.HTTPError:
                raise
            except Exception:
                log.exception("%s failed", act[0])
                reply = "Something went wrong while I was doing that, so I stopped."
            log.info("everyday %s", act[0])  # not what: it may be private
            reply = self._report(reply, gen, seen=act[0] in everyday.SEEN)
            if act[:2] == ("text_job", "read") and reply != tools.THEIRS:
                reply = "I read it out."  # other people's words never reach the model
            if act[0] == "quiz":
                reply = "We did a quiz question."  # written from a document
        elif not known and (todo := chat.answer(text) or chat.parts(text)):
            used.add("whatsapp")
            self.bus.emit(type="tool", name="whatsapp")
            try:
                reply = self._report(chat.run(todo), gen)
            except Exception:
                log.exception("WhatsApp failed")
                reply = self._report("Something went wrong while I was doing that, so I stopped.", gen)
            log.info("whatsapp %s -> %s", {**todo, "text": "…"} if todo.get("text") else todo, reply[:80])
        elif not known and (act := stores.parts(text)):
            used.add("stores")
            self.bus.emit(type="tool", name="stores")
            reply = self._report(stores.run(*act), gen, seen=act[0] != "games" and not act[1].get("verb"))
            log.info("stores %s -> %s", act, reply[:160])
        elif todo := known or steps.parts(text):
            used.add("steps")
            self.bus.emit(type="tool", name="steps")
            try:
                reply = self._report(steps.run(todo), gen, seen=True)
            except httpx.HTTPError:
                raise
            except Exception:
                log.exception("steps failed")
                reply = self._report("Something went wrong while I was doing that, so I stopped.", gen)
            log.info("steps %s -> %s", [tools.private(str(p)) for p in todo], tools.private(reply)[:200])
        elif acts := apps.quick(text, [m["content"] for m in self.history[-6:] if m["role"] == "user"]):
            done = []
            for name, args in acts:
                used.add(name)
                self.bus.emit(type="tool", name=name)
                out = tools.run(name, args).split("facts only): ", 1)[-1]
                done.append(re.sub(r"^Error: (.*?)\.? If you can't fix it.*$", r"I couldn't: \1.", out, flags=re.S))  # that hint is for the model
                log.info("quick %s %s -> %s", name, args, done[-1][:160])
            reply = self._report(" ".join(done), gen, seen=used <= SEEN)
        elif ON_SCREEN.match(text):
            used.add("control_screen")
            self.bus.emit(type="tool", name="control_screen")
            try:
                reply = self._report(tools.control_screen(text), gen, seen=True)
            except httpx.HTTPError:
                raise
            except Exception:
                log.exception("screen control failed")
                reply = self._report("Something went wrong while I was doing that, so I stopped.", gen)
        else:
            return None
        return reply

    @contextlib.contextmanager
    def _safely(self):
        """Whatever breaks, he says so and is ready for the next request. Otherwise he'd look busy forever."""
        gen = self.gen
        try:
            yield
        except Exception:
            log.exception("the request failed")
            tools.pending = steps.later = None  # a question that was never put
            if gen == self.gen:
                self._say("Something went wrong while I was doing that, so I stopped.")
            if not self.mouth.pending:
                self.bus.emit(type="state", state="idle")
            if self.far and gen == self.gen:
                device.over()

    def _ask(self, text: str, quiet: bool = False, turn: int | None = None, far: bool = False, whole: str = "") -> None:
        used, direct = set(), True  # nothing is learned from a request that broke
        with self.lock, self._safely():
            if turn not in (None, self.turn):
                log.info("skipped, something newer was asked: %r", tools.private(text))
                return
            self.left = 5 if MORE.search(text) else 2
            self.quiet, self.far = quiet, far
            gen = self.gen
            hands.cancel.clear()
            self.bus.emit(type="user", text=whole or text)
            self.bus.emit(type="state", state="thinking")
            heard = text
            if not study.waiting() and (new := past.meant(text)):
                log.info("corrected: %r", tools.private(new))
                text = new
            past.begin(heard)
            if _AGAIN.fullmatch(text) and not study.waiting():  # never a yes: that would send something
                if tools.pending and time.time() - tools.pending[3] < 120:
                    self._say(f"{tools.pending[2]} Yes or no?")
                    self.bus.emit(type="confirm")
                    self.bus.emit(type="state", state="idle")
                    return
                if last := next((m["content"] for m in reversed(self.history) if m["role"] == "user" and not (tools._YES.fullmatch(m["content"].strip()) or tools._NO.match(m["content"]) or _AGAIN.fullmatch(m["content"]))), ""):
                    log.info("again: %r", tools.private(last))
                    text = last
            if todo := tools.taught(text):
                log.info("taught phrase %r -> %r", text, todo)
                self.bus.emit(type="info", text=f"🎓 {todo}")
                text = todo
            user = {"role": "user", "content": text}
            habits = "; ".join(r["do"] for r in tools.lessons() if not r["when"])
            # habits go right next to the question too: a small model forgets the middle of a long prompt
            asked = {**user, "content": f"{text}\n(Habits I taught you, follow them: {habits})"} if habits else user
            if _YOU.search(text):
                asked = {**asked, "content": f"{asked['content']}\n({ABOUT})"}
            msgs = [self._system(text), *self.history[-10:], asked]
            reply, used, direct, talk, how = "", set(), False, None, ""
            text = steps.answer(text) or text
            tools.said = text
            answer = tools.approval(text)
            if not answer or not answer[0]:
                steps.later = None  # those steps were waiting for a yes to this question, not to a later one
            try:
                if answer:
                    used.add(answer[1])
                    how = "You answered my question."
                    try:
                        reply = self._answered(*answer, gen)
                    except httpx.HTTPError:
                        raise
                    except Exception:
                        log.exception("%s failed", answer[1])
                        reply = self._report("Something went wrong while I was doing that, so I stopped.", gen)
                elif (done := past.answer(text)) is not None:
                    used.add("past")
                    reply, direct = self._report(done, gen), True
                elif not study.waiting() and (done := self._say_again(text)) is not None:
                    used.add("past")
                    reply, direct = done, True
                elif (done := self._by_rule(text, gen, used)) is not None:
                    reply, direct, how = done, True, "That matched one of my fixed rules."
                elif not _YOU.search(text) and (command := plain.command(text)) and gen == self.gen and not ((_STATES.match(text) or len(text.split()) > 4) and remark(text)):
                    tools.said = command
                    if (done := self._by_rule(command, gen, used)) is None and (act := plain.by_name(command)):
                        used.add(act[0])
                        self.bus.emit(type="tool", name=act[0])
                        done = self._report(everyday.do(act[0], *act[1].values()) if act[0] in ("snap", "open_now") else tools.run(*act), gen, seen=used <= SEEN)
                    if done is not None:
                        log.info("took %r as %r", tools.private(text), command)
                        reply, direct, how = done, True, f"My language model read it as “{command}”."
                    else:
                        tools.said = text
                failed, told = [], ""
                for _ in range(0 if answer or direct else 4):  # bounded tool rounds
                    content, calls = self._stream(msgs, gen, used, {n for n in failed if failed.count(n) > 1})  # one more try, then it's the wrong tool
                    false = not calls and gen == self.gen and untrue(content, used - {"nudged"})
                    if not false:
                        reply += content
                    else:
                        log.info("claimed without doing: %r", content[:120])
                        if talk:
                            reply = self._report("I see.", gen)
                            break
                        if "nudged" in used:
                            reply = self._report("I haven't done that, and I don't see how to.", gen)
                            break
                        used.add("nudged")
                        msgs += [{"role": "assistant", "content": content},
                                 {"role": "user", "content": f"No tool did that, so it did not happen. For “{text}”: call the right "
                                                             "tool now, or if there is none, say plainly that you can't."}]
                        continue
                    if not calls or gen != self.gen:
                        break
                    msgs.append({"role": "assistant", "content": content, "tool_calls": calls})
                    if talk is None:
                        talk = remark(text)
                    for c in calls:
                        name, args = c["function"]["name"], c["function"].get("arguments") or {}
                        if isinstance(args, str):
                            args = json.loads(args or "{}")
                        if name == "control_window" and not args.get("app") and (m := _NAMED.fullmatch(text.strip(" .,!?"))):
                            args["app"] = m[1]  # it left out which one: without a name, the window in front would go
                        if (talk or name in ONLY_IF and not ONLY_IF[name].search(text)  # a stray remark isn't an order, and neither is what a web page says
                                or name == "control_window" and _QUESTION.match(text)
                                or name == "everyday" and plain.made_up(str(args.get("command", "")), " ".join([*(m["content"] for m in self.history[-4:]), text]))  # it likes to repeat its own example
                                or used & OUTSIDE and (name in ASKED and not ASKED[name].search(text) or strayed(name, args, text))):
                            result = "Not done: the user didn't ask for that. If they were just talking, answer in a few words."
                        else:
                            self.bus.emit(type="tool", name=name)
                            result = tools.run(name, args)
                            (failed.append if result.startswith("Error:") else used.add)(name)
                            if name == "everyday" and everyday.read_outside:
                                used.add("page")
                            told = result if len(result) < 120 and re.fullmatch(r"[A-Z][^:{(\n]*\.", result) else ""
                        log.info("tool %s %s -> %s", name, args if name not in ("whatsapp", "everyday", "remember", "control_screen") else "…", (tools.private(result) if name == "control_screen" else result)[:160])
                        msgs.append({"role": "tool", "tool_name": name, "content": result})
                    if tools.pending:
                        break
                    if len(calls) == 1 and result.startswith(web.ANSWER):  # it's an answer already
                        reply += self._report(result.removeprefix(web.ANSWER), gen)
                        break
                    self.left = min(self.left, 1 if talk or used <= SEEN else 2) if not MORE.search(text) else self.left
                if tools.pending and gen == self.gen:  # put the exact question to the user, then wait for the answer
                    ask = f"{tools.pending[2]} Yes or no?"
                    self._say(ask)
                    self.bus.emit(type="confirm")
                    reply += " " + ask
                if gen != self.gen:  # stopped: a question that was never put must not be answered by a later "okay"
                    tools.pending = steps.later = None
                if not reply.strip() and gen == self.gen:
                    reply = told or "Done." if used - {"nudged"} else "I couldn't do that." if failed else "Sorry, I have no answer to that."
                    self._say(reply)
            except httpx.HTTPError as exc:
                log.warning("brain failed: %s", exc)
                reply = "My brain isn't responding. Is Ollama running?"
                self._say(reply)
            if "past" not in used:
                past.end(text, how or (f"My language model chose: {', '.join(sorted(used - {'nudged'})).replace('_', ' ')}." if used - {"nudged"} else "My language model answered from what it knows."), used - {"nudged"}, reply.strip())
            self.history += [user, {"role": "assistant", "content": reply.strip()}]
            self.history = self.history[-20:]
            if not self.mouth.pending:
                self.bus.emit(type="state", state="idle")
            if self.after and not tools.pending and max(chat.waiting[0], device.waiting[0], clock.waiting[1], steps.asked[0]) < self.at:
                while self.mouth.pending and gen == self.gen:  # let him finish his answer
                    time.sleep(0.1)
                if gen == self.gen:
                    cmds, self.after = self.after, []
                    self._own(cmds)
            if self.far and gen == self.gen:
                device.over()
        if not direct and not tools.nothing_kept and not used & {"remember", "forget", "teach", "claude", "download", "screen", "power", "whatsapp", "chat"}:
            # none of those was already saved, asked to be dropped, or just a yes or no
            self._learn(text)

    def _answered(self, yes: bool, action: str, arg: str, gen: int) -> str:
        if not yes:
            reply = "Very well, I'll leave it."
        else:
            self.bus.emit(type="tool", name=action)
            log.info("approved %s", action)  # not what: it holds the message and the number
            reply = tools.approved(action, arg)
            if action in ("screen", "keys"):
                reply = steps.go_on(reply)
        return self._report(reply, gen)

    def _report(self, reply: str, gen: int, seen: bool | str = False) -> str:
        """Tell the user how it went. seen: they can see that it worked, so only write it in the window."""
        if tools.pending:  # the next step needs a yes of its own
            return ""
        seen = seen == "there" or seen and not self.far  # someone at the phone doesn't see the PC
        if gen == self.gen and seen and not steps.FAILED.search(reply) and not reply.endswith("?"):
            self.bus.emit(type="atlas", text=reply + " ")
        elif gen == self.gen:  # not stopped meanwhile
            ready, rest = split_sentences(reply)
            for s in [*ready, rest.strip()]:
                if s:
                    self._say(s)
        return reply

    def _say(self, sentence: str, aloud: bool = True, pace: float = 0) -> None:
        self.bus.emit(type="atlas", text=sentence + " ")
        if aloud and self.far:
            device.tell(sentence, self.mouth.sound(sentence))
        elif aloud and not self.quiet:
            self.mouth.say(sentence, *([pace] if pace else []))

    def _stream(self, msgs: list[dict], gen: int, used: set[str], without: set[str] = frozenset()) -> tuple[str, list]:
        content, pending, calls = "", "", []
        body = {"model": MODEL, "messages": msgs, "tools": [t for t in tools.SCHEMAS if t["function"]["name"] not in without], "stream": True,
                "think": False, "keep_alive": -1, "options": OPTIONS}
        try:
            httpx.get(f"{OLLAMA}/api/version", timeout=2)
        except httpx.HTTPError:  # it was closed, or it crashed
            ensure_ollama()
        with httpx.stream("POST", f"{OLLAMA}/api/chat", json=body, timeout=60) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if gen != self.gen or self.left <= 0:  # stopped, or said enough: leaving here also stops the model
                    break
                if not line:
                    continue
                part = json.loads(line)
                if part.get("error"):
                    raise httpx.HTTPError(part["error"])
                msg = part.get("message") or {}
                calls += msg.get("tool_calls") or []
                delta = msg.get("content") or ""
                content += delta
                ready, pending = split_sentences(pending + delta)
                ready = [s for s in ready if not untrue(s, used - {"nudged"})]
                for s in ready[:self.left]:
                    self._say(s)
                self.left -= len(ready)
        if pending.strip() and gen == self.gen and self.left > 0 and not untrue(pending, used - {"nudged"}):
            self._say(pending.strip())
        return content, calls
