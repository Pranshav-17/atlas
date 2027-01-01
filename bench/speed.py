"""How long until he answers? From the end of the last word you say to the first sound of his voice, or until it's done
when there's nothing to say, step by step.

The requests are spoken by his own voice and go through the same code as the microphone's. Nothing on the PC is touched, nothing is
played and nothing is looked up online, so for a question about the web its few seconds of searching come on top.
Close ATLAS first: two of him don't fit on an 8 GB card.

    python bench/speed.py
"""

import statistics
import threading
import time

import numpy as np
import run as bench
from atlas import brain, steps, voice

WAIT = voice.SILENCE_END * voice.CHUNK / voice.SR  # this much quiet means you're done
ASKED = {
    "a plain request": ["open Chrome", "pause the music", "set a timer for ten minutes", "add milk to my shopping list", "what's the time", "turn the volume to forty"],
    "free wording": ["my eyes are killing me, do something about this screen", "I can barely hear this", "it's way too loud in here", "I'm done with this tab"],
    "a question": ["why is the sky blue", "what's the capital of Australia", "tell me a fun fact about octopuses", "how do plants drink water"],
}


class Mouth(bench.Mouth):
    """Makes the sound of his first sentence and stops the clock there."""
    def __init__(self, tts):
        self.tts, self.at, self.took = tts, 0.0, 0.0

    def say(self, text):
        if text.strip() and not self.at:
            t = time.time()
            if hasattr(self.tts, "stream"):  # he starts as soon as there's a little of it, like Mouth._stream
                stop, got = threading.Event(), 0
                for part in self.tts.stream(text, stop):
                    got += part.size
                    if got >= 24000 * 0.3:
                        stop.set()
                        break
            else:
                self.tts(text)
            self.at, self.took = time.time(), time.time() - t
            self.brain.gen += 1  # the rest of the answer doesn't matter here


def main() -> None:
    tts, ears = voice.load_tts(), voice.Ears.__new__(voice.Ears)
    ears.model, ears.device = voice.load_stt()
    mouth = Mouth(tts)
    b = brain.Brain(bench.Bus(), mouth)
    mouth.brain, b._learn = b, lambda _: None
    b.on = {c: lambda: None for c in brain._COMMANDS}
    bench.pretend("")
    brain.ensure_ollama()
    brain.warm_up()
    print(f"Whisper on the {ears.device}. He waits {WAIT:.1f} s to be sure you're done; that's in every total.\n\n{'':18}hear  decide  speak  TOTAL (typical)  slowest")
    for turn in (0, 1):  # first one of each kind, to warm up
        for kind, asked in ASKED.items():
            rows = []
            for said in asked if turn else asked[:1]:
                sound = np.asarray(tts(f"Atlas, {said}.")).reshape(-1)
                sound = np.interp(np.arange(0, len(sound), 24000 / voice.SR), np.arange(len(sound)), sound).astype(np.float32)
                bench.pretend("")
                b.history, mouth.at, mouth.took = [], 0.0, 0.0
                t0 = time.time()
                heard = voice.parse_wake(ears.transcribe(np.concatenate([sound, np.zeros(voice.SR // 4, np.float32)])), False)
                t1 = time.time()
                b._ask(steps.tidy(heard or said))
                end = mouth.at or time.time()  # some things he only does, without a word
                rows.append((t1 - t0, end - mouth.took - t1, mouth.took, WAIT + end - t0))
            if turn:
                hear, decide, speak, total = (statistics.median(x) for x in zip(*rows))
                print(f"{kind:18}{hear:4.2f}  {decide:6.2f}  {speak:5.2f}  {total:5.2f}            {max(r[3] for r in rows):7.2f}")


if __name__ == "__main__":
    main()
