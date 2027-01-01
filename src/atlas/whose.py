"""Whose voice is it? A small network (WeSpeaker's ResNet34) turns speech into 256 numbers: close together for one person,
far apart for two. ATLAS keeps those of the user, never a recording, and compares."""

from __future__ import annotations

import functools
import logging

import numpy as np

from atlas import tools

log = logging.getLogger("atlas.whose")
SR = 16000
MODEL = tools.DATA / "voice" / "voxceleb_resnet34_LM.onnx"
MINE = tools.DATA / "my-voice.npy"  # the user's 256 numbers
EVERYONE = tools.DATA / "listen-to-everyone"  # this file exists while he should listen to other people too
READ = ["Atlas, open YouTube and play some music.", "Atlas, what's the weather like tomorrow morning?", "Atlas, remind me at six to call my brother.",
        "Atlas, turn the volume down a little, please.", "Atlas, how many days are left until my exam?"]  # what they read aloud, once


@functools.cache
def _tables() -> tuple[np.ndarray, np.ndarray]:
    """The window laid over each 25 ms, and 80 triangles that sum up the frequencies the way an ear does (the mel scale)."""
    mel = lambda f: 1127 * np.log(1 + f / 700)  # noqa: E731
    edges, at = np.linspace(mel(20), mel(SR / 2), 82), mel(np.arange(256) * SR / 512)
    low, mid, high = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    return np.hamming(400), np.maximum(0, np.minimum((at - low) / (mid - low), (high - at) / (high - mid)))


def spectrum(audio: np.ndarray) -> np.ndarray:
    """Speech at 16 kHz -> 80 loudnesses for every 10 ms, exactly as the network was trained on (Kaldi's "fbank")."""
    window, mels = _tables()
    x = np.lib.stride_tricks.sliding_window_view(audio.astype(np.float64) * 32768, 400)[::160]
    x = x - x.mean(1, keepdims=True)
    x = np.concatenate([x[:, :1] * 0.03, x[:, 1:] - 0.97 * x[:, :-1]], 1) * window
    power = np.abs(np.fft.rfft(x, 512)[:, :256]) ** 2
    out = np.log(np.maximum(power @ mels.T, 1.1920929e-07))
    return (out - out.mean(0)).astype(np.float32)


@functools.cache
def _network():
    import onnxruntime as ort

    few = ort.SessionOptions()
    few.intra_op_num_threads = 4
    return ort.InferenceSession(str(MODEL), few, providers=["CPUExecutionProvider"])


def fingerprint(audio: np.ndarray) -> np.ndarray:
    v = _network().run(None, {"feats": spectrum(audio)[None]})[0][0]
    return v / np.linalg.norm(v)


def speech(audio: np.ndarray) -> np.ndarray:
    """Without the silence in it."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    return np.concatenate([audio[:0], *(audio[t["start"]:t["end"]] for t in get_speech_timestamps(audio, VadOptions(speech_pad_ms=400)))])


def only_mine() -> bool:
    return MINE.exists() and MODEL.exists() and not EVERYONE.exists()


def keep(prints: list[np.ndarray]) -> bool:
    """Remember this voice, if it was one and the same person who read everything."""
    all_ = np.sum(prints, 0)
    if min(p @ (all_ - p) / np.linalg.norm(all_ - p) for p in prints) < 0.5:
        return False
    with MINE.open("wb") as f:
        np.save(f, all_ / np.linalg.norm(all_))
    EVERYONE.unlink(missing_ok=True)
    return True


def is_mine(audio: np.ndarray) -> bool:
    """Is it the user who speaks here? The best second and a half counts: with a film on, the rest is the film.

    One word says less about a voice than a sentence, so it needs less likeness: with more, he would ignore the user's own "yes"."""
    said, me = speech(audio), np.load(MINE)
    if len(said) < SR // 2:
        return False
    like = max(float(fingerprint(said[i:i + SR * 3 // 2]) @ me) for i in range(0, max(1, len(said) - SR), SR // 2))
    need = float(np.interp(len(said) / SR, [1.8, 2.1, 2.5], [0.29, 0.36, 0.42]))  # from tests with 14 voices
    log.info("Voice: %.2f alike, %.2f needed", like, need)
    return like >= need
