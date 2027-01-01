"""Two little games, and how ATLAS learns to play them by himself: "jump", a platform game, and "dash", where a cube
rushes on by itself and one button makes it jump.

Nobody tells him the rules. A few hundred random players try the same levels, the ones that got furthest have children
with small random changes, and that repeats: evolution of a small neural network. He sees only the tiles around him.
What counts is levels he has never seen, so every few rounds the best player is tested on those.

    python -m atlas.play [dash]     learn, writing the progress to ~/.atlas/game.json (dash.json) and the players to game.npz (dash.npz)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

DATA = Path(os.environ.get("ATLAS_HOME") or Path.home() / ".atlas")
MINUTES = 15  # of learning, then he stops by himself

# -- the game: everything is measured in tiles, and one step is 1/30 of a second -----------

W, H, DT = 180, 14, 1 / 30
FLOOR, GOAL, TIME = 3, W - 6, 60 * 30  # rows of ground, where the flag is, and the most steps a game may take
RUN, JUMP, SLOW, FAST = 7.0, 17.0, 36.0, 80.0  # speed, take-off, and gravity while the jump key is held or not
WIDE, TALL = 0.8, 0.95  # the player
FOES = 24  # at most, in one level
RUSH, HOP, PULL = 10.4, 19.5, 90.0  # the cube's speed, take-off and gravity


class Level:
    """Made from a number, so the same number is always the same level."""

    def __init__(self, seed: int):
        r = np.random.default_rng(seed)
        self.solid = np.zeros((H, W), bool)  # row 0 is the bottom
        self.solid[:FLOOR] = True
        self.spikes = np.zeros((H, W), bool)
        self.foes = np.array(self.build(r) + [(-99, -99, -99, 0, 0)] * FOES, float)[:FOES]  # from, to, row, speed, start

    def build(self, r: np.random.Generator) -> list[tuple]:
        """Puts the ground in place, and returns those who walk on it."""
        foes, x = [], 12
        while x < GOAL - 10:
            kind = r.choice(["gap", "wall", "foe", "steps", "bridge", "roof"], p=[.24, .2, .24, .12, .1, .1])
            if kind == "gap":
                n = int(r.integers(2, 5))
                self.solid[:FLOOR, x:x + n] = False
            elif kind == "wall":
                n, high = int(r.integers(1, 3)), int(r.integers(1, 4))
                self.solid[FLOOR:FLOOR + high, x:x + n] = True
            elif kind == "foe":
                n = int(r.integers(5, 9))
                foes.append((x, x + n - 1, FLOOR, r.uniform(1.5, 3), r.uniform(0, 2)))
            elif kind == "steps":
                n = int(r.integers(2, 4)) * 2
                for i in range(n):
                    self.solid[FLOOR:FLOOR + 1 + i // 2, x + i] = True
            elif kind == "bridge":  # over a wide hole
                n = int(r.integers(9, 13))
                self.solid[:FLOOR, x:x + n] = False
                self.solid[FLOOR + 1, x + 3:x + n - 3] = True
            else:  # a low roof with someone under it: jump early or late, not there
                n = int(r.integers(5, 8))
                self.solid[FLOOR + 3, x:x + n] = True
                foes.append((x + 1, x + n - 2, FLOOR, r.uniform(1, 2), r.uniform(0, 2)))
            x += n + int(r.integers(3, 7))
        return foes

    def foes_at(self, step: int) -> np.ndarray:
        """Where each of them is: they walk to and fro."""
        a, b, _, speed, start = self.foes.T
        way = np.maximum(b - a, 1e-9)
        go = (start * way + speed * step * DT) % (2 * way)
        return np.where(go < way, a + go, b - (go - way))


class Dash(Level):
    """Spikes, blocks and pits, and no way to slow down: a wall, a ceiling or a spike ends the run."""

    def build(self, r: np.random.Generator) -> list[tuple]:
        x = 14
        while x < GOAL - 12:
            kind = r.choice(["spikes", "block", "pit", "pillars", "low", "island"], p=[.28, .18, .14, .16, .12, .12])
            if kind == "spikes":
                n = int(r.choice([1, 2, 3], p=[.35, .4, .25]))
                self.spikes[FLOOR, x:x + n] = True
            elif kind == "block":  # with a spike behind it, sometimes
                n = int(r.integers(1, 5))
                self.solid[FLOOR, x:x + n] = True
                if r.random() < .5:
                    self.spikes[FLOOR, x + n] = True
                    n += 1
            elif kind == "pit":
                n = int(r.integers(2, 4))
                self.solid[:FLOOR, x:x + n] = False
            elif kind == "pillars":  # each one higher, with spikes between them
                k = int(r.integers(2, 4))
                n = 4 * k - 2
                self.spikes[FLOOR, x:x + n] = True
                for i in range(k):
                    self.spikes[FLOOR, x + 4 * i:x + 4 * i + 2] = False
                    self.solid[FLOOR:FLOOR + 1 + i, x + 4 * i:x + 4 * i + 2] = True
            elif kind == "low":  # spikes hang from a ceiling: don't jump here
                n = int(r.integers(4, 8))
                self.solid[FLOOR + 3, x:x + n] = self.spikes[FLOOR + 2, x:x + n] = True
            else:  # over a wide pit, with a spike on the island sometimes
                n = int(r.integers(11, 14))
                self.solid[:FLOOR, x:x + n] = False
                self.solid[FLOOR - 1, x + 3:x + n - 3] = True
            x += n + int(r.integers(5, 10))
        return []


GAMES = {"jump": Level, "dash": Dash}


def files(game: str) -> tuple[Path, Path]:
    """Where his players and his progress in this game are kept."""
    name = {"jump": "game", "dash": "dash"}[game]
    return DATA / f"{name}.npz", DATA / f"{name}.json"


SEE_X, SEE_Y = np.arange(-1, 9), np.arange(-3, 5)  # the tiles he sees: one behind to eight ahead, three down to four up
INPUTS = len(SEE_X) * len(SEE_Y) * 2 + 3
HIDDEN = 16
PLAYERS, LEVELS, HARDER = 240, 6, 120  # in one round of learning, and from which round there are twice as many levels
SIZE = (INPUTS + 1) * HIDDEN + (HIDDEN + 1) * 2


def think(genes: np.ndarray, seen: np.ndarray) -> np.ndarray:
    """What each player does now in each level: (run?, jump?). genes: [players, SIZE], seen: [players, levels, INPUTS]."""
    n, cut = len(genes), (INPUTS + 1) * HIDDEN
    first, second = genes[:, :cut].reshape(n, INPUTS + 1, HIDDEN), genes[:, cut:].reshape(n, HIDDEN + 1, 2)
    mid = np.tanh(seen @ first[:, :-1] + first[:, -1:])
    return mid @ second[:, :-1] + second[:, -1:] > 0


def play(genes: np.ndarray, levels: list[Level], record: bool = False) -> tuple[np.ndarray, np.ndarray, list]:
    """Every player plays every level (of one game). Returns how far each got (0..1), the seconds it took when it finished
    (else 0), and for `record` a film of each player in the first level: at each step x, y, the keys held (1 run, 2 jump) and
    the others still there (a bit for each)."""
    dash = isinstance(levels[0], Dash)
    P, L = len(genes), len(levels)
    genes, busy, eyes = genes.astype(np.float32), np.arange(P), np.zeros((P, L, INPUTS), np.float32)
    thinking = genes
    solid = np.stack([np.pad(v.solid, ((8, 8), (8, 12))) for v in levels])  # so looking over the edge is allowed
    solid[:, :, :8] = True  # a wall behind the start
    spikes = np.stack([np.pad(v.spikes, ((8, 8), (8, 12))) for v in levels])
    lev, who = np.tile(np.arange(L), P), np.repeat(np.arange(P), L)
    n = P * L
    x, y, vx, vy = np.full(n, 3.0), np.full(n, float(FLOOR)), np.zeros(n), np.zeros(n)
    ground, held, alive, won = np.ones(n, bool), np.zeros(n, bool), np.ones(n, bool), np.zeros(n)
    far, since = x.copy(), np.zeros(n, int)
    foe_on = np.stack([v.foes[:, 2] >= 0 for v in levels])[lev]
    foe_y = np.stack([v.foes[:, 2] for v in levels])
    film, bits = [], 1 << np.arange(FOES)

    def full(i, px, py, what=solid):
        return what[lev[i], np.clip(np.floor(py).astype(int), -8, H + 7) + 8, np.clip(np.floor(px).astype(int), -8, W + 11) + 8]

    for step in range(TIME):
        i = np.flatnonzero(alive)
        if not len(i):
            break
        foe_x = np.stack([v.foes_at(step) for v in levels])

        # what he sees: tiles, the others, and how he's moving
        cx, cy = np.floor(x[i] + WIDE / 2).astype(int), np.floor(y[i] + 0.01).astype(int)
        view = lev[i][:, None, None], np.clip(cy[:, None, None] + SEE_Y[None, :, None], -8, H + 7) + 8, np.clip(cx[:, None, None] + SEE_X[None, None, :], -8, W + 11) + 8
        tiles, seen = solid[view], spikes[view].astype(float)
        dx, dy = np.floor(foe_x[lev[i]] + 0.5).astype(int) - cx[:, None] - SEE_X[0], foe_y[lev[i]].astype(int) - cy[:, None] - SEE_Y[0]
        a, f = np.nonzero(foe_on[i] & (dx >= 0) & (dx < len(SEE_X)) & (dy >= 0) & (dy < len(SEE_Y)))
        seen[a, dy[a, f], dx[a, f]] = 1
        eyes[who[i], lev[i]] = np.concatenate([tiles.reshape(len(i), -1), seen.reshape(len(i), -1), x[i, None] % 1 if dash else vx[i, None] / RUN, vy[i, None] / JUMP, ground[i, None]], axis=1)
        playing = np.unique(who[i])
        if len(playing) != len(busy):  # only those still in the game have to think
            busy, thinking = playing, genes[playing]
        do = think(thinking, eyes[busy])[np.searchsorted(busy, who[i]), lev[i]]

        # moving
        run, jump = do[:, 0], do[:, 1]
        if dash:
            vx[i], up = RUSH, jump & ground[i]  # holding the button keeps him jumping
            vy[i] = np.where(up, HOP, vy[i] - PULL * DT)
        else:
            vx[i] += np.clip(run * RUN - vx[i], -40 * DT, 40 * DT)
            up = jump & ground[i] & ~held[i]  # a new press each time
            vy[i] = np.where(up, JUMP, vy[i] - np.where(jump & (vy[i] > 0), SLOW, FAST) * DT)
        vy[i] = np.maximum(vy[i], -22)
        held[i] = jump
        nx = x[i] + vx[i] * DT
        hit = full(i, nx + WIDE, y[i] + 0.05) | full(i, nx + WIDE, y[i] + TALL - 0.05)
        nx = np.where(hit, np.floor(nx + WIDE) - WIDE - 1e-6, nx)
        vx[i] = np.where(hit, 0, vx[i])
        x[i] = nx
        ny = y[i] + vy[i] * DT
        down = (vy[i] <= 0) & (full(i, nx + 0.05, ny) | full(i, nx + WIDE - 0.05, ny))
        roof = (vy[i] > 0) & (full(i, nx + 0.05, ny + TALL) | full(i, nx + WIDE - 0.05, ny + TALL))
        ny = np.where(down, np.floor(ny) + 1, np.where(roof, np.floor(ny + TALL) - TALL - 1e-6, ny))
        vy[i] = np.where(down | roof, 0, vy[i])
        y[i], ground[i] = ny, down

        # the others: land on one and it's gone, touch it and you are
        touch = foe_on[i] & (np.abs(foe_x[lev[i]] + 0.4 - (x[i, None] + WIDE / 2)) < 0.75) & (np.abs(foe_y[lev[i]] - y[i, None]) < 0.8)
        stomp = touch & (vy[i, None] < 0) & (y[i, None] > foe_y[lev[i]] + 0.25)
        foe_on[i] &= ~stomp
        vy[i] = np.where(stomp.any(1), 10, vy[i])
        dead = (touch & ~stomp).any(1) & ~stomp.any(1) | (y[i] < -1)
        if dash:  # a spike is smaller than its tile, so a close shave is allowed
            dead |= hit | roof | np.any([full(i, x[i] + a, y[i] + b, spikes) for a in (.25, .55) for b in (.4, .8)], axis=0)

        better = x[i] > far[i] + 0.05
        far[i], since[i] = np.maximum(far[i], x[i]), np.where(better, 0, since[i] + 1)
        done = x[i] >= GOAL
        won[i[done]] = (step + 1) * DT
        if record:
            keys = np.zeros(n)
            keys[i] = (run | dash) + 2 * jump
            film.append((np.stack([x, y, keys, foe_on @ bits], 1)[::L], alive[::L].copy()))
        alive[i[dead | done | (since[i] > 90)]] = False
    films = [np.array([shot[p] for shot, on in film if on[p]]) for p in range(P)] if record else []
    return (np.minimum(far, GOAL) - 3).reshape(P, L) / (GOAL - 3), won.reshape(P, L), films


# -- learning ------------------------------------------------------------------------------


def score(far: np.ndarray, won: np.ndarray) -> np.ndarray:
    """Getting far, much more for getting there, and a little for being quick."""
    return (100 * far + (won > 0) * (60 + 10 * (1 - won / (TIME * DT)))).mean(1)


def evolve(game: str = "jump", seed: int = 1, players: int = PLAYERS, train: int = LEVELS, genes: np.ndarray | None = None, after: int = 0):
    """Yields after each round: (round, scores, everyone, sorted from the best down). `genes` and `after`: go on from there."""
    r = np.random.default_rng(seed + after)
    genes = r.normal(0, 0.5, (players, SIZE)) if genes is None else genes
    keep = players // 8
    for rnd in range(after + 1, 1_000_000):
        change = max(0.06, 0.25 * 0.985 ** rnd)
        n = train * (1 + (rnd >= HARDER))  # good players only differ over many levels
        levels = [GAMES[game](10**9 + 1000 * rnd + i) for i in range(n)]  # new ones each time, or he learns the levels by heart
        got = score(*play(genes, levels)[:2])
        order = np.argsort(-got)
        yield rnd, got[order], genes[order]
        top = genes[order[:keep]]
        a, b, c = r.integers(0, keep, (3, players - keep))
        mum, dad = top[np.minimum(a, b)], top[c]  # the better of two, so good ones have more children
        child = np.where(r.random((players - keep, SIZE)) < 0.75, mum, dad)
        child += r.normal(0, change, child.shape) * (r.random(child.shape) < 0.12)
        genes = np.concatenate([top, child])


def _write(path: Path, save) -> None:
    """All or nothing, so whoever reads it never gets half a file."""
    with open(path.with_suffix(".new"), "wb") as f:
        save(f)
    os.replace(path.with_suffix(".new"), path)


def main() -> None:
    import psutil

    if "--child" in sys.argv:  # ATLAS holds the other end: when he stops it, or is gone himself, so is this
        threading.Thread(target=lambda: (sys.stdin.buffer.read(), os._exit(0)), daemon=True).start()
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    game = "dash" if "dash" in sys.argv else "jump"
    players, progress = files(game)
    choose, exam = [GAMES[game](k) for k in range(41, 241)], [GAMES[game](k) for k in range(1, 41)]  # he's picked on one set and graded on another
    history, genes, best = state(game)["history"], None, None
    if history and players.exists():
        with np.load(players) as old:
            genes, best = old["genes"], old["best"]
    else:
        history = []
    last = history[-1] if history else {"round": 0, "secs": 0}
    mark = score(*play(best[None], choose)[:2])[0] if best is not None else -1
    begun = time.time()
    for rnd, _, genes in evolve(game, genes=genes, after=last["round"]):
        spent = time.time() - begun
        if rnd % 5 and rnd != 1:
            continue
        for one in genes[:3]:  # the first of a round may just have been lucky
            if (new := score(*play(one[None], choose)[:2])[0]) > mark:
                mark, best = new, one
        far, won, _ = play(best[None], exam)
        history.append({"round": rnd, "games": (rnd + max(0, rnd - HARDER + 1)) * PLAYERS * LEVELS, "secs": round(last["secs"] + spent), "won": int((won > 0).sum()), "far": round(float(far.mean()), 3)})
        _write(players, lambda f: np.savez(f, genes=genes, best=best))
        _write(progress, lambda f: f.write(json.dumps(history).encode()))
        if sys.stdout:
            print(history[-1], flush=True)
        if spent > MINUTES * 60:
            break


# -- for the page and the voice ------------------------------------------------------------

_proc, _at = None, ""  # the learning, and which game


def learning() -> str:
    """The game he's learning now, if any."""
    return _at if _proc is not None and _proc.poll() is None else ""


def state(game: str = "jump") -> dict:
    try:
        history = json.loads(files(game)[1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        history = []
    return {"game": game, "learning": learning() == game, "history": history}


def learn(game: str = "jump", over: bool = False) -> None:
    """Go on learning, in a process of its own so that he stays quick. One game at a time."""
    global _proc, _at
    if over or learning() != game:
        stop()
    if over:
        for path in files(game):
            path.unlink(missing_ok=True)
    if not learning():
        _at = game
        _proc = subprocess.Popen([sys.executable, "-m", "atlas.play", game, "--child"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env={**os.environ, "OPENBLAS_NUM_THREADS": "1"}, creationflags=subprocess.CREATE_NO_WINDOW)


def stop() -> bool:
    if not learning():
        return False
    _proc.stdin.close()
    _proc.wait(5)
    return True


CROWD = 60  # how many of them can be seen at once


def show(seed: int, game: str = "jump", crowd: bool = False) -> dict:
    """The best player's go at a level, step by step. crowd: everyone tries it, and the one who got furthest is followed."""
    with np.load(files(game)[0]) as old:
        genes = np.concatenate([old["best"][None], old["genes"]]) if crowd else old["best"][None]
    level = GAMES[game](seed)
    far, won, films = play(genes, [level], record=True)
    lead = int(np.argmax(score(far, won)))
    others = [np.round(f[:, :2], 2).ravel().tolist() for k, f in enumerate(films[:CROWD + 1]) if k != lead]
    return {"seed": seed, "game": game, "goal": GOAL, "far": float(far[lead, 0]), "won": round(float(won[lead, 0]), 2),
            "film": [[round(x, 2), round(y, 2), int(keys), int(there)] for x, y, keys, there in films[lead].tolist()],
            "tried": len(genes), "passed": int((won > 0).sum()), "crowd": others[:CROWD],
            **{k: ["".join("01"[t] for t in row) for row in getattr(level, k).astype(int)] for k in ("solid", "spikes")},
            "foes": level.foes[level.foes[:, 2] >= 0].tolist()}


if __name__ == "__main__":
    main()
