"""Free wording -> one plain command that the code already knows.

"My eyes are killing me, do something about this screen" matches no rule. The small model is bad at choosing between 25 tools, but
good at saying the same thing in other words. So it only rewrites, and the code does the rest and says what really happened."""

from __future__ import annotations

import re

import httpx

from atlas import sums

# "…" is where the user's own words go. The self-test makes sure the code understands every one of these.
FORMS = """
open … | close … | switch to … | minimize … | maximize … | close this window | minimize this window | close everything | show me the desktop | what apps are open | is … open
put … on the left | put … on the right | put … on the left and … on the right | open settings | open … settings | press …
open the documents folder | open the downloads folder | open the pictures folder | open the music folder | open the videos folder | open the desktop folder
open a new tab | close this tab | reopen the last tab | next tab | previous tab | go to the … tab | refresh | go back | go forward | open a new window | open an incognito window
zoom in | zoom out | reset the zoom | bookmark this page | print this page | find … on this page | scroll down | scroll up | go to the top | go to the bottom
search for … on Google | search for … on Amazon | search for … on YouTube | open … in Firefox | summarize this page | translate this page to …
pause | play | next song | previous song | next episode | previous episode | restart the video | go back a little | go back … seconds | go forward … seconds | skip the intro | skip the ad | play it at … speed | make it faster | make it slower
full screen | exit full screen | turn on the subtitles | turn off the subtitles | volume up | volume down | set the volume to … percent | mute | unmute
play … on YouTube | play … on Spotify | play … on Netflix | play … on Hotstar | play … season … episode … on Hotstar | what song is this
brightness up | brightness down | set the brightness to … percent | turn on dark mode | turn off dark mode | turn on bluetooth | turn off bluetooth | is bluetooth on | turn on wifi | turn off wifi
am I connected to the internet | turn off the screen | keep the laptop awake | lock my laptop | shut down the laptop | restart the laptop | how much battery do I have left
how much storage do I have left | what's slowing down my laptop | take a screenshot | show my screenshots | record my screen | stop recording
set a timer for … minutes | set a timer for … hour … minutes | cancel the timer | how much time is left on the timer | remind me at … to … | remind me in … minutes to … | remind me tomorrow at … to …
remind me every day at … to … | remind me every … hours to … | wake me up at … | what are my reminders | delete the reminder about … | start a stopwatch | stop the stopwatch | start a pomodoro
what time is it | what's the date today | what time is it in … | how many days until …
add … to my shopping list | what's on my shopping list | remove … from my shopping list | clear my shopping list | add … to my to-do list | what's on my to-do list | remove … from my to-do list
take a note, … | read my notes | delete the last note | delete all my notes
read the selected text | explain the selected text | summarize the selected text | translate the selected text to … | fix the grammar of the selected text
make the selected text formal | make the selected text shorter | make the selected text simpler | read what I copied | explain what I copied | summarize what I copied | translate what I copied to …
… percent of … | … plus … | … minus … | … times … | … times … times … | … divided by … | … percent off … | … out of … as a percentage | convert … to … | … dollars in rupees
what's the weather in … | what's the weather tomorrow | will it rain today | give me the news headlines | my morning briefing | directions to …
open the latest download | delete the note about … | open the file named … | find the file named … | read the file named … | create a folder called … on the desktop | download a picture of …
what games do I have | open my Steam library | search for … on Steam | search for … on Epic Games | learn to play the game | play the game you learned
who messaged me | open … on my phone | take a photo on my phone | take a selfie on my phone | ring my phone | turn on my phone's torch | what's my phone's battery | show me my phone | set an alarm on my phone for …
stop listening | hide the desk buddy | close yourself
"""
FORMS = [f.strip() for line in FORMS.strip().splitlines() for f in line.split("|")]
_SHOWN = [  # none of these is in the benchmark
    ("could you get rid of that browser thing, chrome", "close chrome"), ("I can barely see anything on this display", "brightness up"),
    ("my friend told me about the new phone", "none"), ("who invented the telephone", "none"), ("I want to hear some old Kishore Kumar songs", "play old Kishore Kumar songs on YouTube"),
    ("give me a shout in 20 minutes so I call the plumber", "remind me in 20 minutes to call the plumber"), ("jump ahead by half a minute", "go forward 30 seconds"),
    ("we're out of toothpaste", "add toothpaste to my shopping list"), ("that was a really long day", "none"), ("I should check the oven", "none"), ("why is the sky blue", "none"),
    ("get spotify and notepad next to each other", "put spotify on the left and notepad on the right"), ("write a poem about rain", "none"), ("how much would 15 people pay each for 4500", "4500 divided by 15"),
    ("can you get the calculator on the screen", "open calculator"), ("this display is way too strong at night", "brightness down"), ("did I put any alarms", "what are my reminders"),
    ("carry on with the song", "play"), ("put this one down for a while", "minimize this window"), ("where did I leave my phone", "ring my phone"), ("I lost my project report", "find the file named project report"),
    ("my download is done, let me see it", "open the latest download"), ("hold it right there", "pause"), ("I copied something in Spanish, what is it", "translate what I copied to English"), ("I didn't catch that line", "go back a little"), ("this advert is so long", "skip the ad"), ("they speak so fast in this lecture", "make it slower"),
    ("I can't hear anything on this laptop", "unmute"), ("a bus ticket is 20 and I ride twice a day, what's that in a week", "20 times 2 times 7"), ("put all of these away for a second", "show me the desktop"), ("go to the wikipedia site", "open wikipedia.org"), ("is there a farming game on epic", "search for farming game on Epic Games"), ("how many seconds in a day and a half", "convert 1.5 days to seconds"), ("my sister has to be at school by eight", "none"),
    ("the laptop at work was broken last week", "none"), ("start the camera on the phone", "open camera on my phone"), ("what does this highlighted sentence say in German", "translate the selected text to German"), ("the washing machine timer is annoying", "none"),
    ("is there anything about chemistry in my files", "find the file named chemistry"), ("click the blue button and type my name", "none"), ("what is the capital of Peru", "none"),
]
_ORDER = ("You turn what someone says to the assistant on their laptop into ONE plain command, chosen from this list. … stands for their own words: copy names and numbers exactly, "
          "and never make any up.\n" + "\n".join(FORMS) + "\nAnswer only the command. Answer none when no command does what they want, when it's a question about the world, "
          "or when they are just talking, telling something or speaking to someone else.")
_KNOWN = {w[:5] for f in FORMS for w in re.findall(r"[a-z]{3,}", f.lower())} | {"degre", "secon", "hours", "marks", "are", "you", "his", "her", "org", "com", "engli"}
_LONG = re.compile(r"^\W*(?:why|who (?:(?:is|was) (?!singing|playing|calling)|are|were|invented|wrote|made|won)|explain|tell me (?:about|a|more)|write|describe|remember|don'?t forget that|(?:open|close|launch|start)\b.*\b(?:and|then)|what do you think|how (?:do|does|did|can) (?!i\b)|ask claude)\b", re.I)


def _table(text: str) -> list[tuple[re.Pattern, re.Pattern]]:
    return [tuple(re.compile(x.strip(), re.I) for x in line.split("=>")) for line in text.strip().splitlines()]


# When nothing fits the model still picks a command, so what was said must point to it: "hide all my windows" once became "close everything".
# On the left the command, on the right what has to be in the request.
_NEEDS = _table(r"""
show me the desktop|minimi[sz]e (?:all|everything)    =>  desktop|every|\ball\b|minimi|taskbar|clear|hide|windows
close everything                                      =>  \b(?:close|shut|quit|exit|kill|end)\b.*\b(?:every|all)|\b(?:every|all).*\b(?:close|shut|quit|exit|kill)
the selected text                                     =>  select|highlight|\b(?:this|these|it)\b|\bthat (?:text|part|paragraph|sentence|word|line|bit)\b
th(?:is|e) page                                       =>  \b(?:this|here|it|that|the) ?(?:page|article|site|website|post|blog|recipe|thing)?\b
what I copied                                         =>  cop(?:y|ied)|clipboard
storage                                               =>  storage|space|disk|drive|\broom\b|\bfull\b|\bgb\b
battery                                               =>  batter|charg|power|juice|plug|\bdie|dying
slowing down                                          =>  slow|lag|hang|stuck|freez|heavy|memory|\bram\b|cpu|eating|hog|using|sluggish|\bfan|\bhot\b
what song                                             =>  song|music|playing|track|tune|singing
weather|\brain                                        =>  weather|rain|temperature|hot|cold|warm|umbrella|forecast|sunny|wind|outside|jacket|sweater|storm|humid|snow|cloud
headlines                                             =>  news|headline|world|happening
briefing                                              =>  brief|morning|my day|catch me up|up to speed
open settings                                         =>  setting
wifi                                                  =>  wi-? ?fi|internet|wireless|network
turn off bluetooth                                    =>  blue ?tooth
bluetooth                                             =>  blue ?tooth|ear ?(?:bud|phone|pod)|head ?(?:phone|set)|air ?pod|speaker
connected                                             =>  connect|online|internet|wi-? ?fi|network|offline
search for .* on Google                               =>  search|google|look up|find|browse|look for|results
the game                                              =>  game|mario|\blevel
keep the laptop awake                                 =>  awake|sleep|\b(?:keep|stay|leave)\b.* on\b
turn off the screen                                   =>  screen|display|monitor
find the file                                         =>  file|document|\bdoc|pdf|report|sheet|note|assignment|presentation|photo|picture|\bcv\b|resume|certificate|ticket|bill|invoice|form|letter|project|paper|slide|syllabus|folder|saved|timetable|essay|book
Steam library                                         =>  steam|library|games
open the documents                                    =>  document
open the downloads                                    =>  download
open the desktop                                      =>  desktop
open the pictures                                     =>  pic|photo|image
open the music                                        =>  music|song|audio
open the videos                                       =>  video|movie|film|clip
delete the last                                       =>  last|latest|that|recent|previous|just
delete all|clear my                                   =>  \ball\b|every|clear|empty|wipe|whole|notes|reset|fresh|start over
shut down the laptop                                  =>  shut|power|turn|switch
restart the laptop                                    =>  restart|reboot
lock my laptop                                        =>  \block|\b(?:nobody|no ?one|anyone|anybody) (?:else )?(?:uses?|touch|see|open|get)
close yourself                                        =>  \byou|atlas
stop listening                                        =>  listen|\bmic|hear
hide the desk                                         =>  buddy|face|desk
close this window                                     =>  \b(?:close|shut|quit|exit|kill|rid|done|finished)\b
(?:close|minimi[sz]e|maximi[sz]e) this window         =>  \b(?:this|it|that|here|current|window|alt ?f4)\b
full screen                                           =>  full|maximi|whole|entire|bigg|larg|fill|expand|small|tiny
^mute                                                 =>  mute|quiet|silen|sound|nois|hush|shut|shh|volume|loud|voice
stop recording                                        =>  record|captur|film
cancel the timer                                      =>  cancel|stop|delete|remove|\boff\b|don'?t need|forget|kill|never ?mind
stopwatch                                             =>  stop ?watch|\btime (?:me|this|it|how|did|taken)|count|how (?:long|much time)
volume                                                =>  volume|sound|loud|quiet|music|speaker|hear|audio|nois|voice|song|\bears\b
turn off dark mode                                    =>  \boff\b|light (?:mode|theme)|white|\bday\b|normal|stop|disable|\bdark\b|can'?t see|hard to (?:see|read)
brightness                                            =>  bright|dim|dark|light|screen|display|eyes|glare|see\b|read
make it (?:faster|slower)                             =>  fast|slow|speed|quick
skip the ad                                           =>  \bad(?:s|vert\w*)?\b|commercial|sponsor
record my screen                                      =>  screen|display|desktop|\bthis\b|what i
take a screenshot                                     =>  screen|captur|snap|grab|picture|photo|shot
remind me|wake me                                     =>  \b(?:me|my|i|we|us|our|remind(?:er)?|alarm|wake|nudge|ping)\b
on my phone|my phone's|ring my phone                  =>  phone|mobile|android|cell
torch                                                 =>  torch|flash|light
on epic                                               =>  epic
on hotstar                                            =>  hotstar
on netflix                                            =>  netflix
on amazon                                             =>  amazon
""")
# And here what must NOT be in it, because then it's about something else: "news about ISRO", "translate good morning", "the article at bbc.com".
_NOT_WITH = _table(r"""
headlines                                             =>  \b(?:about|on|of|regarding|from|in) (?!(?:in|at|with|today|the (?:day|world|moment|news|headlines)|my|this|short|brief)\b)\w+
the selected text|(?:summarize|translate) this page|what I copied  =>  \w\.(?:com|org|net|in|io|co)\b|\b(?:about|mean by) (?!(?:this|it|that|the|i)\b)\w+
^open \S+\.\w+/                                       =>  
^open \S+\.\w+$                                       =>  \b(?:read|summari[sz]e|tell|what|article|about)\b
^remind me                                            =>  ^\W*(?:tell|ask|message|text|send) (?!me\b)
^remind me                                            =>  \bremember (?:that|this)\b
^take a note                                          =>  \bremember\b
^restart the video                                     =>  \bloop|\brepeat
^(?:pause|play)$                                      =>  \bauto.?play
^set a timer                                          =>  \b(?:starts?|begins?|ends?|opens?|closes?) at\b
^mute|volume down                                     =>  \b(?:no|any) (?:sound|audio|voice)\b|(?:can'?t|cannot|can not|couldn'?t) hear|too (?:quiet|low)
this window                                           =>  \bad(?:s|vert\w*)?\b|timer|alarm|remind|song|video
""")


def made_up(command: str, said: str) -> bool:
    """Does it contain a name or a number that nobody said?"""
    if any(a.search(command) and not b.search(said) for a, b in _NEEDS) or any(a.search(command) and b.search(said) for a, b in _NOT_WITH):
        return True
    if re.search(r"(?<!['’]m )(?<!\bam )\b(?:on|in|of|from) (?:my|the) (?:phone|mobile)\b", said, re.I) and not re.search(r"phone|mobile", command, re.I):
        return True  # it's about the phone, not the laptop
    said = f"{said.lower()} {sums.digits(said.lower())}"
    if set(re.findall(r"\d+", sums.digits(command))) - set(re.findall(r"\d+", said)) and not re.search(r"half|quarter|couple|dozen|minute|hour|noon|midnight|twice|thrice|double", said) \
            and not (" times " in command and re.search(r"\b(?:day|week|month|year)", said)):  # 30 days in a month
        return True
    return any(w[:5] not in _KNOWN and w[:4] not in said for w in re.findall(r"[a-z]{3,}", command.lower()))


def by_name(command: str) -> tuple[str, dict] | None:
    """The tool for "close Excel" when no app of that name is known here. It says itself when there's no such window."""
    if m := re.fullmatch(r"(close|switch to|minimize|maximize) (?!th(?:is|at)\b|it\b|everything\b)(.+?)(?: window| app)?", command, re.I):
        return "control_window", {"action": m[1].lower().split()[0], "app": m[2]}
    if m := re.fullmatch(r"is (.+) open", command, re.I):
        return "open_now", {"name": m[1]}
    m = re.fullmatch(r"put (?!all\b|every|these\b|this\b)(.+) on the (left|right)", command, re.I)
    return ("snap", {"name": m[1], "side": m[2].lower()}) if m else None


def _on_time(command: str, said: str) -> str:
    """The model drops "tomorrow" and "at night" when it rewrites, and then it rings at the wrong time."""
    if not re.match(r"(?:remind|wake) me\b", command, re.I):
        return command
    if re.search(r"\btomorrow\b", said, re.I) and not re.search(r"\btomorrow\b", command, re.I):
        command = re.sub(r"^((?:remind|wake) me(?: up)?)", r"\1 tomorrow", command, flags=re.I)
    half = "pm" if re.search(r"\b(?:evening|night|tonight|afternoon)\b", said, re.I) else "am" if re.search(r"\bmorning\b", said, re.I) else ""
    if half and not re.search(r"\d ?[ap]\.?m\b|\b[ap]m\b|morning|evening|night|noon", command, re.I):
        command = re.sub(r"\bat (.+?)(?= to |$)", rf"at \1 {half}", command, count=1, flags=re.I)
    return command


def command(said: str) -> str | None:
    """The plain command for this, or None when it isn't one."""
    from atlas import brain

    if _LONG.match(said) or len(said.split()) > 30:
        return None
    r = httpx.post(f"{brain.OLLAMA}/api/chat", timeout=30, json={
        "model": brain.MODEL, "stream": False, "think": False, "keep_alive": -1, "options": {**brain.OPTIONS, "temperature": 0, "num_predict": 40},
        "messages": [{"role": "system", "content": _ORDER}, *({"role": who, "content": x} for q, a in _SHOWN for who, x in (("user", q), ("assistant", a))), {"role": "user", "content": said}]})
    r.raise_for_status()
    out = r.json()["message"]["content"].strip().strip(".\"'“”`").splitlines()[0] if r.json()["message"]["content"].strip() else "none"
    if out == "how much battery do I have left" and re.search(r"phone|mobile", said, re.I):
        out = "what's my phone's battery"  # it forgets whose
    if out == "turn off dark mode" and made_up(out, said):
        out = "brightness down"  # sore eyes: a white screen would be the wrong way
    return None if re.match(r"none\b", out, re.I) or "…" in out or made_up(out, said) else _on_time(out, said)
