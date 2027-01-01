"""ATLAS's ears (mic -> wake word -> GPU Whisper) and mouth (Kokoro local voice on the GPU)."""

from __future__ import annotations

import collections
import contextlib
import difflib
import io
import logging
import os
import pathlib
import queue
import re
import threading
import time

import numpy as np

from atlas import sound, study, tools, whose

log = logging.getLogger("atlas.voice")
SR = 16000
CHUNK = 1280  # 80 ms
SILENCE_END = 9  # quiet chunks that end a request: 0.7 seconds
FOLLOW_UP = 8.0  # seconds after ATLAS speaks when no wake word is needed
# "the atlas" is a book, and "outlast" is only a misheard name at the very start
_WAKE = re.compile(r"\b(?<!\bthe )(?<!\ban )(?<!\bmy )(?:hey\s+|ok(?:ay)?\s+)?(atlas|atlus|atlass|attlas|atlis|(?:(?<=^)|(?<=^hey )|(?<=^ok ))(?:at las|outlast))\b[\s,.!?]*", re.I)
# A normal sentence works better than a list of names: 57 instead of 53 of 60 spoken requests came out right.
_HINT = "Atlas, turn on the subtitles. Atlas, open Hotstar, Netflix, YouTube, WhatsApp, ISRO"
_HALT = re.compile(r"\b(stop|quiet|shut up|enough|hold on|wait|cancel)\b", re.I)  # said over his voice
_NOISE = re.compile(r"^\W*(thank you\.?|thanks for watching\.?|you|bye\.?|\.+|okay\.?|hmm+\.?)\W*$", re.I)
_VIRTUAL = re.compile(r"virtual|steam|oculus|stereo mix|sound mapper|hands-free|cable|voicemeeter", re.I)


def from_hint(text: str) -> bool:
    """Mostly words of the hint. Faint talk in the background can bring it back as if it had been said: he once opened Hotstar and Netflix by himself."""
    words, hint = re.findall(r"\w+", text.lower()), re.findall(r"\w+", _HINT.lower())
    return len(words) > 1 and sum(w in hint for w in words) * 2 >= len(words)


def alike(a: str, b: str) -> bool:
    """About the same sounds: "At last, open hot star" for "Atlas, open Hotstar"."""
    return difflib.SequenceMatcher(None, *(re.sub(r"\W", "", x.lower()) for x in (a, b)), autojunk=False).ratio() >= 0.6


def parse_wake(text: str, awake: bool) -> str | None:
    """The request in what was heard: text after the wake word, or all of it when awake.

    None = not for ATLAS. "" = woken with no request ("Atlas?")."""
    text = text.strip()
    if not text or _NOISE.match(text):
        return None
    m = _WAKE.search(text)
    if m:  # his name may also come last: "what's the time, Atlas?"
        return text[m.end():].strip() or text[:m.start()].strip(" ,")
    return text if awake else None


def _cuda_dlls() -> None:
    """Let CTranslate2 find cuBLAS/cuDNN from the nvidia-* wheels (Windows doesn't search there)."""
    try:
        import nvidia
    except ImportError:
        return
    for base in nvidia.__path__:
        for b in pathlib.Path(base).glob("*/bin"):
            os.add_dll_directory(str(b))
            os.environ["PATH"] = str(b) + os.pathsep + os.environ["PATH"]


def load_stt():
    _cuda_dlls()
    from faster_whisper import WhisperModel

    try:
        m = WhisperModel(os.environ.get("ATLAS_STT", "small.en"), device="cuda", compute_type="float16")
        list(m.transcribe(np.zeros(SR, np.float32), language="en")[0])  # proves the GPU libs load
        return m, "GPU"
    except Exception as exc:
        log.warning("GPU speech-to-text failed (%s); falling back to CPU", exc)
        return WhisperModel("base.en", device="cpu", compute_type="int8"), "CPU"


def pick_mic(wanted: str = "") -> int | None:
    import sounddevice as sd

    mme = next(i for i, h in enumerate(sd.query_hostapis()) if h["name"] == "MME")
    mics = [(i, d["name"]) for i, d in enumerate(sd.query_devices())
            if d["max_input_channels"] > 0 and d["hostapi"] == mme]
    if wanted:
        for i, n in mics:
            if wanted.lower() in n.lower():
                return i
    default = sd.default.device[0]
    if default is not None and default >= 0 and not _VIRTUAL.search(sd.query_devices(default)["name"]):
        return default
    return next((i for i, n in mics if not _VIRTUAL.search(n)), None)


def decode(data: bytes) -> np.ndarray:
    """A recording in any common format -> speech at 16 kHz. faster-whisper's own reader breaks with newer PyAV."""
    import av  # comes with faster-whisper

    with av.open(io.BytesIO(data)) as c:
        to = av.AudioResampler(format="s16", layout="mono", rate=SR)
        parts = [f.to_ndarray() for frame in [*c.decode(audio=0), None] for f in to.resample(frame)]
    return np.concatenate(parts, axis=1)[0].astype(np.float32) / 32768.0


def stutter(text: str) -> bool:
    """"Netflix, Netflix, Netflix": Whisper does that with noise. "Stop, stop, stop" is a person."""
    w = re.findall(r"\w+", text.lower())
    return len(w) >= 3 and max(w.count(x) for x in ("hotstar", "netflix", "youtube")) / len(w) > 0.6


def _rms(chunk: np.ndarray) -> float:
    return float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))


def _talk(chunks) -> bool:
    """Is someone speaking? A small network that comes with Whisper tells, not the loudness: a key click is louder than a quiet voice."""
    return len(whose.speech(np.concatenate(chunks).astype(np.float32) / 32768.0)) > 0


_KOKORO = re.compile(r"[ab][fm]_")  # how Kokoro's English voices are named


def spoken(text: str) -> str:
    """Times and prices in words: the reader's voice stumbles over 5:00 and ₹1,299."""
    text = re.sub(r"\b(\d{1,2}):(\d\d)\b(?!:)", lambda m: m[1] if m[2] == "00" else f"{m[1]} {'oh ' if m[2][0] == '0' else ''}{int(m[2])}", text)
    text = re.sub(r"(?<=\d),(?=\d{2,3}\b)", "", text)
    return re.sub(r"(?:₹|\bRs\.?|\bINR)\s?(\d+(?:\.\d+)?)", lambda m: f"{m[1].removesuffix('.00')} rupees", text)


def stretch(x: np.ndarray, pace: float) -> np.ndarray:
    """Slower or faster speech at the same pitch: short overlapping pieces, each taken from where it continues the last one best (WSOLA)."""
    if abs(pace - 1) < 0.02 or len(x) < 4800:
        return x
    n, hop, look = 1200, 600, 240
    out, win, at = np.zeros(int(len(x) / pace) + 2 * n, np.float32), np.hanning(n).astype(np.float32), 0
    for k in range((len(x) - 2 * n - look - hop) // int(hop * pace)):
        if k:
            near = max(0, int(k * hop * pace) - look)
            want = x[at + hop:at + hop + n]
            at = near + int(np.argmax(np.correlate(x[near:near + n + 2 * look], want, "valid"))) if len(want) == n else near
        out[k * hop:k * hop + n] += x[at:at + n] * win
    return out[:int(len(x) / pace)]


def _night() -> bool:
    return tools.setting("night", True) and not 7 <= time.localtime().tm_hour < 22


def load_tts():
    """What turns text into his voice, at 24 kHz: a reader of public-domain audiobooks (Pocket TTS, on the processor), else Kokoro on the GPU.
    None = use the Windows voice."""
    if not _KOKORO.match(Mouth.VOICE):
        try:
            from pocket_tts import TTSModel

            m = TTSModel.load_model()
            who = m.get_state_for_audio_prompt(Mouth.VOICE)
            m.generate_audio(who, "Ready.")
            log.info("Voice: %s", Mouth.VOICE)

            def talk(text):
                return m.generate_audio(who, spoken(text)).numpy()
            talk.stream = lambda text, stop: (c.numpy() for c in m.generate_audio_stream(who, spoken(text), stop=stop))  # piece by piece, while it's being made
            return talk
        except Exception:
            log.exception("Pocket TTS failed; using Kokoro")
    try:
        _cuda_dlls()
        import onnxruntime as ort
        from kokoro_onnx import Kokoro

        d = tools.DATA / "voice"
        sess = ort.InferenceSession(str(d / "kokoro-v1.0.onnx"),
                                    providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
        k = Kokoro.from_session(sess, str(d / "voices-v1.0.bin"))
        name = Mouth.VOICE if _KOKORO.match(Mouth.VOICE) else "bm_lewis"
        k.create("Ready.", voice=name, lang="en-gb")  # warm-up: the first run builds GPU kernels
        log.info("Voice on %s", "GPU" if sess.get_providers()[0].startswith("CUDA") else "CPU")
        return lambda text: k.create(text, voice=name, speed=1.05, lang="en-gb")[0]
    except Exception:
        log.exception("Kokoro voice failed; using the Windows voice")
        return None


class Mouth:
    VOICE = os.environ.get("ATLAS_VOICE", "peter_yearsley")  # an older Londoner; others: stuart_bell, or Kokoro's bm_lewis, bm_george, bm_fable, bm_daniel

    def __init__(self, bus):
        self.bus = bus
        self.todo: queue.Queue = queue.Queue()
        self.ready: queue.Queue = queue.Queue()
        self.gen = 0
        self.pending = 0
        self.saying = ""
        self.lock = threading.Lock()
        self.tts, self.one = None, threading.Lock()
        self.last_spoke = 0.0
        threading.Thread(target=self._synth_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    def say(self, text: str, pace: float = 0) -> None:
        with self.lock:
            self.pending += 1
        self.todo.put((self.gen, text, pace))

    def tick(self) -> None:
        """A short soft note: he heard a request."""
        import sounddevice as sd

        if tools.setting("tick", True):
            t = np.arange(int(24000 * 0.05)) / 24000
            with contextlib.suppress(Exception):
                sd.play((np.sin(2 * np.pi * 520 * t) * np.hanning(len(t)) * (1000 if _night() else 2000)).astype(np.int16), 24000)

    def chime(self) -> None:
        """A soft two-note "I'm listening". The mic stays open."""
        import sounddevice as sd

        t = np.arange(int(24000 * 0.07)) / 24000
        notes = [np.sin(2 * np.pi * f * t) * np.hanning(len(t)) for f in (660, 880)]
        try:
            sd.play((np.concatenate(notes) * 3500).astype(np.int16), 24000)
        except Exception:
            log.exception("chime failed")

    def busy(self) -> bool:
        # Half-duplex: the mic is ignored while ATLAS talks, so it never hears itself.
        return self.pending > 0 or time.time() - self.last_spoke < 0.4

    def stop(self) -> None:
        import sounddevice as sd

        self.gen += 1
        sd.stop()

    def _done(self) -> None:
        with self.lock:
            self.pending -= 1
            idle = self.pending == 0
        self.last_spoke = time.time()
        if idle:
            self.bus.emit(type="state", state="idle")

    def sound(self, text: str, pace: float = 0) -> bytes:
        """The text in his voice: 24 kHz, 16 bits. Empty = there's only the Windows voice, or it's still loading."""
        if self.tts is None:
            return b""
        try:
            with self.one:
                samples = stretch(np.asarray(self.tts(text)).reshape(-1), pace or tools.setting("pace", 1.0)) * (0.5 if _night() else 1)
            return (np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes()
        except Exception as exc:
            log.warning("Voice failed (%s)", type(exc).__name__)
            return b""

    def _synth_loop(self) -> None:
        # One sentence is synthesized while the previous one plays, so there's no gap.
        self.tts = load_tts()
        while True:
            gen, text, pace = self.todo.get()
            if gen == self.gen and hasattr(self.tts, "stream") and abs((pace or tools.setting("pace", 1.0)) - 1) < 0.02:  # another pace needs the whole sentence
                self.ready.put((gen, text, parts := queue.Queue()))
                self._pieces(gen, text, parts)
            else:
                self.ready.put((gen, text, np.frombuffer(self.sound(text, pace), np.int16) if gen == self.gen else None))

    def _pieces(self, gen: int, text: str, parts: queue.Queue) -> None:
        """His voice as it's being made, so he starts to speak at once. Ends with None."""
        stop = threading.Event()
        try:
            with self.one:
                for part in self.tts.stream(text, stop):
                    if gen != self.gen:
                        stop.set()
                        break
                    parts.put((np.clip(part.reshape(-1) * (0.5 if _night() else 1), -1, 1) * 32767).astype(np.int16))
        except Exception as exc:
            log.warning("Voice failed (%s)", type(exc).__name__)
        finally:
            parts.put(None)

    def _stream(self, gen: int, parts: queue.Queue) -> bool:
        """Play the pieces while the next ones are made. False = there were none."""
        import sounddevice as sd

        first = []
        while sum(map(len, first)) < 24000 * 0.3 and (part := parts.get()) is not None:  # a little ahead, so a busy PC doesn't make him stutter
            first.append(part)
        if not first:
            return gen != self.gen
        now = np.concatenate(first)
        self.bus.emit(type="level", v=min(1.0, _rms(now) / 4000))
        with sd.OutputStream(samplerate=24000, channels=1, dtype="int16") as out:
            while now is not None:
                for i in range(0, len(now), 1920):
                    if gen != self.gen:  # "stop": at once, not after what's already in line
                        out.abort()
                        return True
                    out.write(now[i:i + 1920])
                now = parts.get() if part is not None else None
        return True

    def _play_loop(self) -> None:
        import sounddevice as sd

        while True:
            gen, text, audio = self.ready.get()
            try:
                if gen != self.gen:
                    continue
                self.saying = text
                self.bus.emit(type="state", state="speaking")
                if isinstance(audio, queue.Queue):
                    if self._stream(gen, audio):
                        continue
                    audio = None  # his voice failed: the Windows voice says it
                if audio is not None and len(audio):
                    self.bus.emit(type="level", v=min(1.0, _rms(audio) / 4000))
                    sd.play(audio, 24000)
                    if gen != self.gen:  # stopped while it was starting
                        sd.stop()
                    sd.wait()
                else:
                    import pyttsx3

                    eng = pyttsx3.init()
                    eng.say(text)
                    eng.runAndWait()
            except Exception:
                log.exception("playback failed")
            finally:
                self._done()


class Ears:
    def __init__(self, bus, mouth, on_request, on_halt):
        self.bus, self.mouth, self.on_request, self.on_halt = bus, mouth, on_request, on_halt
        self.force = threading.Event()  # HUD mic button / Space: listen without the wake word
        self.awake_until = 0.0
        self.called = False  # the window for a request is open because they said his name, not because he spoke
        self.device = "loading"
        self.muted = False
        self.level = 0.0  # live mic loudness, for the desk buddy
        self.back = None  # puts the PC's sound back after it was turned down to listen
        self.ignored_at = 0.0  # when speech was last heard without the wake word
        self.stranger_at = 0.0  # when someone who isn't the user last asked for something
        self.model = None
        self.lesson: list | None = None  # while he learns the user's voice: what he has so far
        self.again, self.lesson_ends = "", 0.0
        self.peeking = False

    def _read(self, s) -> np.ndarray:
        chunk = s.read(CHUNK)[0][:, 0]
        self.level = _rms(chunk)
        return chunk

    def mute(self) -> None:
        """Close the microphone until wake()."""
        self.force.clear()
        self.awake_until = 0.0
        self.muted = True

    def wake(self) -> None:
        self.muted = False
        self.force.set()

    def tell(self, text: str) -> None:
        self.bus.emit(type="atlas", text=text + " ")
        self.mouth.say(text)

    def only(self, mine: bool) -> None:
        """Listen to the user alone, or to everyone."""
        if not mine:
            whose.EVERYONE.touch()
        elif whose.MINE.exists():
            whose.EVERYONE.unlink(missing_ok=True)
        else:
            self.learn()

    def learn(self) -> None:
        """Get to know the user's voice: they read a few sentences aloud that the window shows."""
        if not whose.MODEL.exists():
            self.tell("I need one more file to tell voices apart. My README says which one, under Setup.")
            return
        self.lesson, self.again, self.lesson_ends = [], "", time.time() + 60
        self.tell("Read me the sentences in my window, one at a time.")
        self.bus.emit(type="reminders")  # so the window shows the first one
        self.wake()

    def reading(self) -> dict:
        """What the user should read aloud now. Empty = he isn't learning their voice."""
        got = self.lesson
        if got is not None and time.time() > self.lesson_ends:
            self.lesson = got = None
            self.bus.emit(type="info", text="I didn't hear the sentence, so I stopped the lesson. Settings → Learn my voice starts it again.")
        if got is None:
            return {}
        return {"at": f"{len(got) + 1} of {len(whose.READ)}", "text": whose.READ[len(got)], "again": self.again}

    def _study(self, heard: str, audio: np.ndarray, playing: bool) -> None:
        """Only the sentence that was asked for counts, so he can't learn the television or whoever else is talking."""
        got = self.lesson
        if not heard:
            self._rest()
            return
        self.again = "Something else is playing. Turn it off, then read it once more." if playing else "" if alike(heard, whose.READ[len(got)]) else f"I heard “{heard[:90]}”. Once more, please."
        if len(heard.split()) < 4 and _HALT.search(heard):
            self.lesson = None
            self.tell("All right, another time.")
        elif not self.again and len(got) + 1 == len(whose.READ):
            self.lesson = None
            self.tell("Thank you. From now on I only listen to you. The Talk button still works for anyone." if whose.keep([*got, whose.fingerprint(whose.speech(audio))])
                      else "That didn't sound like one voice, so I haven't kept it. Let's try again somewhere quieter.")
        elif not self.again:
            self.lesson, self.lesson_ends = [*got, whose.fingerprint(whose.speech(audio))], time.time() + 60
            self.mouth.chime()
            time.sleep(0.25)  # so the chime isn't taken for something that's playing
        self._rest()

    def _hush(self) -> None:
        """A show that's playing is louder than whoever asks for something."""
        if not self.back:
            with contextlib.suppress(Exception):
                self.back = sound.hush()

    def _unhush(self) -> None:
        back, self.back = self.back, None
        if back:
            with contextlib.suppress(Exception):
                back()

    def _rest(self) -> None:
        if self.bus.state == "listening":  # don't hide that ATLAS is still thinking
            self.bus.emit(type="state", state="idle")

    def run(self) -> None:
        import sounddevice as sd

        while True:
            try:
                self.model, self.device = load_stt()
                break
            except Exception as exc:
                log.exception("speech-to-text")
                self.bus.emit(type="info", text=f"I can't hear yet: the speech model didn't load ({type(exc).__name__}). Trying again in half a minute; you can type meanwhile.")
                time.sleep(30)
        log.info("Speech-to-text on %s", self.device)
        self.bus.emit(type="info", text=f"Ears ready (speech-to-text on {self.device}).")
        while True:
            if self.muted:
                self.level = 0.0
                self._rest()
                log.info("Microphone off")
                self.bus.emit(type="info", text="Microphone off. Press Talk or click the buddy to turn it on.")
                self.force.wait()
                self.muted = False
            try:
                dev = pick_mic(os.environ.get("ATLAS_MIC", ""))
                with sd.InputStream(samplerate=SR, channels=1, dtype="int16", blocksize=CHUNK, device=dev) as s:
                    name = sd.query_devices(dev)["name"] if dev is not None else "default mic"
                    log.info("Listening on %s", name)
                    self.bus.emit(type="info", text=f"Listening on {name}.")
                    if self.bus.state == "error":
                        self.bus.emit(type="state", state="idle")
                    try:
                        self._loop(s)
                    finally:
                        self._unhush()
            except Exception:
                log.exception("Microphone error; retrying in 3 s")
                self.level = 0.0
                self.bus.emit(type="state", state="error")
                time.sleep(3)
                if not self.mouth.busy():  # the list of microphones is only made at the start: make it again
                    with contextlib.suppress(Exception):
                        sd.stop()
                        sd._terminate()
                        sd._initialize()

    def _loop(self, s) -> None:
        noise = 50.0
        pre: collections.deque = collections.deque(maxlen=8)  # the soft start of a word
        over: collections.deque = collections.deque(maxlen=25)  # the last two seconds while he talks
        held: list = []  # "Atlas, …" said over his voice: the request has begun already
        since = 0
        while True:
            chunk = self._read(s)
            if self.muted:
                return
            if self.mouth.busy():
                self._unhush()
                pre.clear()
                (held or over).append(chunk)
                since += 1
                if self.mouth.pending and not held:
                    self.awake_until = time.time() + (30 if study.waiting() else FOLLOW_UP)  # an answer to a quiz question takes some thought
                    self.called = False
                    if since >= 6 and len(over) > 8 and max(map(_rms, over)) > 300:
                        since = 0
                        if word := self._halted(np.concatenate(over)):
                            held = list(over) if word == "call" else []
                            over.clear()
                continue
            over.clear()
            level = self.level
            forced = self.force.is_set()
            if self.back and not forced and time.time() > self.awake_until:
                self._unhush()
            if not forced and not held and (level < max(noise * 1.5, 50) or not _talk([*pre, chunk])):
                noise = noise * 0.97 + level * 0.03
                pre.append(chunk)
                continue
            self.force.clear()
            frames, voiced, quiet, t0 = [*held, *pre, chunk], bool(held) or not forced, 0, time.time()
            pre.clear()
            held, loud, meter = [], 0.0, None
            with contextlib.suppress(Exception):
                meter = sound.loudness()
                loud = meter()
            if forced:
                self._hush()
            if forced or self.bus.state == "idle":
                self.bus.emit(type="state", state="listening")
            while time.time() - t0 < 15:
                c = self._read(s)
                if self.muted:
                    return
                frames.append(c)
                lv = self.level
                self.bus.emit(type="level", v=min(1.0, (lv / 3000) ** 0.5))  # so a quiet voice shows, too
                if self.mouth.pending and not forced:  # he began to talk: this would be his own voice
                    voiced = False
                    break
                if meter:
                    with contextlib.suppress(Exception):
                        loud = max(loud, meter())
                if lv > max(noise * 1.5, 50):
                    voiced, quiet = voiced or _talk(frames[-SILENCE_END:]), 0
                    if voiced and len(frames) % 12 == 0:
                        self._peek(frames[:], forced)
                else:
                    quiet += 1
                if voiced and quiet >= SILENCE_END:
                    if not _talk(frames[-quiet:]):
                        break
                    quiet = 0  # a soft voice, not silence
                if not voiced and time.time() - t0 > 5:
                    break
            self._unhush()
            if not voiced:
                self._rest()
                continue
            self._handle(np.concatenate(frames), forced, playing=loud > 0.01)
            noise = max(noise, float(np.percentile([_rms(f) for f in frames], 10)))  # a fan that's always there isn't speech

    def _peek(self, frames: list, forced: bool) -> None:
        """Show the words in the window while they're still being said. Only what's surely meant for him."""
        if self.peeking or self.device != "GPU" or "window" not in getattr(self.bus, "clients", {}).values() or self.reading():
            return
        self.peeking = True

        def go() -> None:
            try:
                words = parse_wake(self.transcribe(np.concatenate(frames).astype(np.float32) / 32768.0, quick=True), forced or time.time() < self.awake_until and self.called)
                if words and self.bus.state == "listening":
                    self.bus.emit(type="partial", text=words)
            except Exception:
                log.exception("the words so far")
            finally:
                self.peeking = False

        threading.Thread(target=go, daemon=True).start()

    def _halted(self, pcm: np.ndarray) -> str:
        """Someone said "stop" or "Atlas" over his voice: be quiet and listen.

        The mic hears him too, so a word he is saying himself doesn't count."""
        heard = self.transcribe(pcm.astype(np.float32) / 32768.0, quick=True)
        own = self.mouth.saying.lower().replace("your phone", "your phone enough")  # that's what it sounds like to Whisper
        word = next((m[0].lower().strip(" ,.!?") for m in (*_WAKE.finditer(heard), *_HALT.finditer(heard)) if m[0].lower().strip(" ,.!?") not in own), None)
        if not word:
            return ""
        log.info("interrupted by %r", word)
        if call := bool(_WAKE.match(word)):
            self.on_halt()
        else:
            self.on_request("stop")  # drops an open question too: a later "okay" mustn't answer it
        self.awake_until = time.time() + FOLLOW_UP
        return "call" if call else "stop"

    def transcribe(self, audio: np.ndarray, quick: bool = False) -> str:
        """Speech at 16 kHz -> text."""
        def listen(hint: str | None) -> str:
            segs, _ = self.model.transcribe(audio, language="en", beam_size=5 if self.device == "GPU" and not quick else 1,
                                            vad_filter=True, hotwords=hint, condition_on_previous_text=False,
                                            without_timestamps=True)
            return " ".join(seg.text for seg in segs).strip()

        text = listen(_HINT)
        return "" if stutter(text) or from_hint(text) and not alike(text, listen(None)) else text

    def _handle(self, pcm: np.ndarray, forced: bool, playing: bool = False) -> None:
        audio = pcm.astype(np.float32) / 32768.0
        heard = self.transcribe(np.concatenate([audio, np.zeros(SR // 4, np.float32)]))
        if self.reading():
            self._study(heard, audio, playing)
            return
        halt = self.bus.state == "thinking" and len(heard.split()) < 4 and bool(_HALT.search(heard))
        # While he works, "stop" needs no name: he may be pressing things.
        # After his own answer no name is needed either, unless the PC is playing something: that could be a voice in a video.
        awake = forced or time.time() < self.awake_until and (self.called or not playing) or halt
        request = parse_wake(heard, awake)
        if request and playing and len(heard.split()) > 25 and not _WAKE.search(heard):  # nobody asks for something in 15 seconds of dialogue
            self.bus.emit(type="info", text="Something is playing, and I couldn't tell your words from it. Please say that again.")
            request = None
        # Anyone may stop him while he works, and whoever presses Talk is at the laptop anyway.
        if request is not None and not forced and not halt and not tools.guest and whose.only_mine() and not whose.is_mine(audio):
            log.info("Someone else's voice")
            if _WAKE.search(heard) or tools.pending:
                self.stranger_at = time.time()
                self.bus.emit(type="info", text="That didn't sound like you, so I left it. If it was you, say it again or press Talk.")
            self._rest()
            return
        if request is not None:  # what other people or videos say near the mic is never written down
            log.info("Heard %r (awake=%s)", tools.private(heard), awake)
        if request is None and tools.pending and playing and time.time() < self.awake_until and tools._YES.fullmatch(heard.strip()):
            self.mouth.say("Something is playing, so please say: Atlas, yes.")
            return
        if request is None:
            if heard and not _NOISE.match(heard):
                self.ignored_at = time.time()
            self._rest()
            return
        if not request:
            self.awake_until, self.called = time.time() + FOLLOW_UP, True
            self.bus.emit(type="atlas", text="Yes? ")
            self.mouth.chime()  # not a spoken "Yes?": he can't hear while he talks, and the request often follows at once
            time.sleep(0.25)  # so the chime itself isn't turned down
            self._hush()
            self._rest()
            return
        self.mouth.tick()
        self.on_request(request)


def _stay_local(hub: pathlib.Path = pathlib.Path.home() / ".cache/huggingface/hub") -> bool:
    """Once the speech models are on this PC, nobody is asked for them again. Right after signing in there's often no internet yet,
    and he then tried for 40 seconds before he could talk."""
    need = [f"models--Systran--faster-whisper-{m}/snapshots/*/model.bin" for m in (os.environ.get("ATLAS_STT", "small.en"), "base.en")]
    need += [] if _KOKORO.match(Mouth.VOICE) else [f"models--kyutai--pocket-tts*/snapshots/*/languages/*/embeddings/{Mouth.VOICE}.safetensors"]
    return all(any(hub.glob(n)) for n in need)


if _stay_local():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # read when the libraries load, so before they do
