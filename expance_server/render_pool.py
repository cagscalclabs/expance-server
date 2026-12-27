"""Views rendered on the other CPU cores.

Python runs one thread at a time, so the server keeps the simulation and
the network in the main process and hands VIEW rendering to worker
processes. Each worker holds a copy of the world, replaced before each
requested batch of views (`publish`). Each player stays with the same
worker because it also keeps the player's sprite
cache (the server's mirror of the calculator's sprite pool).

Per view the main process sends only what the published world lacks: the
view number and the viewer's steering (controls, and how far INPUTs have
turned the ship).
The worker answers with the encoded SPRITE and VIEW frames, ready to
write to the socket.

A worker that is still busy with an earlier view skips the next one for
its players (counted in `skipped`), so a slow core costs frame rate, not
latency. If a worker dies, the server renders inline again.

The two sides talk pickle over a private pipe between this process and
the workers it spawned; nothing from the network is ever unpickled.
(SAST "avoid-pickle" is suppressed below for that reason: the pipe is an
anonymous socketpair only these processes hold, and multiprocessing itself
pickles over it. Anything able to write to it already runs as this user.
Client data (names, models, textures) is only ever *pickled* as plain
values, which cannot make the receiving side run code.)
"""
from __future__ import annotations

import logging
import multiprocessing as mp
import os
import pickle
import queue
import threading
from dataclasses import dataclass, field
from typing import Callable

from . import protocol as P
from .galaxy import ALPHA_EPOCH_UNIX

log = logging.getLogger("expance.render")

MAX_WORKERS = 8
MAX_PENDING = 2              # a player's views queued at a worker before the next is skipped
# the parts of the world a view is drawn from (Sim attributes)
WORLD_FIELDS = ("aims", "ticks", "ships", "bolts", "rockets", "effects")


MiB = 1 << 20
# Memory budget for the automatic worker count. The main process (numpy,
# numba, Mesa, the sim, the sessions, and the shared libraries' page cache,
# which a container is charged for once) needs about 190 MiB; each worker
# is its own interpreter with its own heap and JIT code, about 100 MiB more
# once it has rendered for a while. The margins keep a busy server clear
# of the OOM killer.
MAIN_MEMORY = 256 * MiB
WORKER_MEMORY = 128 * MiB
# cgroup v2, then v1: the container's memory limit
_CGROUP_LIMITS = ("/sys/fs/cgroup/memory.max",
                  "/sys/fs/cgroup/memory/memory.limit_in_bytes")


def memory_limit() -> int | None:
    """Bytes this process may use: the container's cgroup limit, else the
    machine's RAM; None if neither can be read."""
    for path in _CGROUP_LIMITS:
        try:
            with open(path) as f:
                text = f.read().strip()
        except OSError:
            continue
        if text.isdigit() and int(text) < 1 << 60:   # v1 writes a huge number for "none"
            return int(text)
        break                                        # "max": no limit, use RAM
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return None


_CGROUP_CPU = "/sys/fs/cgroup/cpu.max"           # cgroup v2: "<quota> <period>" or "max <period>"


def cpu_limit() -> int:
    """Whole CPUs this process may use: the cores it may run on, capped by
    the container's CPU quota (docker --cpus), rounded down, at least 1."""
    try:
        cores = len(os.sched_getaffinity(0))
    except AttributeError:                       # macOS
        cores = os.cpu_count() or 1
    try:
        with open(_CGROUP_CPU) as f:
            quota, period = f.read().split()[:2]
        if quota != "max" and int(period) > 0:
            cores = min(cores, int(quota) // int(period))
    except (OSError, ValueError):
        pass
    return max(1, cores)


def default_workers(memory: int | None = None, cores: int | None = None) -> int:
    """One worker per spare core (the main process keeps one), as many as
    the memory limit leaves room for."""
    if cores is None:
        cores = cpu_limit()
    n = min(MAX_WORKERS, cores - 1)
    if memory is None:
        memory = memory_limit()
    if memory is not None:
        n = min(n, (memory - MAIN_MEMORY) // WORKER_MEMORY)
    return max(0, n)


@dataclass
class WorldConfig:
    """How to build the worker's own Sim (the static parts of the world)."""
    seed: int
    world: str
    training_drones: bool
    stock_only: bool
    pvp: bool
    raster: str = "numpy"                        # raster.BACKENDS
    start: float = ALPHA_EPOCH_UNIX              # the galaxy's start (where the bodies are)
    rings: int = 0                               # how far the alpha world reaches
    ring_seeds: tuple[int, ...] = ()
    final: int | None = None                     # the last ring's seed, once it is open
    hole: bool = False                           # the white hole is there
    odd_from: int = 1                            # the first ring with odd stars
    magnetar_from: int = 1                       # ... with a magnetar
    singular_from: int = 1                       # ... with a black hole's sector
    systems_from: int = 1                        # ... with the star systems of systems.py


@dataclass
class _Worker:
    proc: mp.Process
    conn: object                                 # multiprocessing Connection
    outq: "queue.SimpleQueue[bytes | None]"
    pending: dict = field(default_factory=dict)  # pid -> views queued, not yet back
    players: set = field(default_factory=set)
    alive: bool = True


class RenderPool:
    def __init__(self, n: int, cfg: WorldConfig,
                 deliver: Callable[[int, int, int, bytes], None],
                 failed: Callable[[], None]) -> None:
        """`deliver(pid, serial, number, frames)` gets each finished view
        (on the event loop); `failed()` is called once if a worker dies."""
        import asyncio
        self.loop = asyncio.get_running_loop()
        self.deliver = deliver
        self.failed = failed
        self.broken = False
        self.closing = False
        self._needs_world = False
        self._final = cfg.final
        self.skipped = 0
        self.rendered = 0
        self.backends: list[str] = []             # what each worker rasterises with
        self.assign: dict[int, _Worker] = {}
        self._sent: dict[int, tuple[int, int]] = {}  # pid -> (serial, assets_rev) published
        ctx = mp.get_context("spawn")           # fresh interpreters: no inherited loop/threads
        self.workers: list[_Worker] = []
        for i in range(n):
            here, there = ctx.Pipe()
            proc = ctx.Process(target=worker_main, args=(there, cfg), daemon=True,
                               name=f"expance-render-{i}")
            proc.start()
            there.close()
            w = _Worker(proc, here, queue.SimpleQueue())
            self.workers.append(w)
            threading.Thread(target=self._writer, args=(w,), daemon=True).start()
            threading.Thread(target=self._reader, args=(w,), daemon=True).start()
        log.info("rendering views on %d worker processes", n)

    # ---------------------------------------------------------- main side
    def begin_slot(self, sim) -> None:
        """Defer serialization until a view clears both flow-control checks."""
        self._needs_world = True
        # Release departed players even if all remaining clients are idle.
        if any(pid not in sim.players for pid in self._sent):
            self.publish(sim)

    def publish(self, sim) -> None:
        """The world after this tick, for every worker."""
        if self.broken:
            return
        players = {}
        for pid, st in sim.players.items():
            ident = (st.serial, st.assets_rev)
            assets = None
            if self._sent.get(pid) != ident:
                assets = (st.name, st.formats, st.models, st.textures, st.palette)
                self._sent[pid] = ident
            players[pid] = (st.serial, st.sprites_epoch, sim.shares_assets(st), assets)
        for pid in [p for p in self._sent if p not in sim.players]:
            del self._sent[pid]
        for pid in [p for p in self.assign if p not in sim.players]:
            w = self.assign.pop(pid)
            w.players.discard(pid)
            w.pending.pop(pid, None)
        if sim.galaxy.final != self._final:          # the last ring has opened (endgame.py)
            self._final = sim.galaxy.final
            for w in self.workers:
                w.outq.put(pickle.dumps(("final", self._final)))  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
        world = {k: getattr(sim, k) for k in WORLD_FIELDS}
        blob = pickle.dumps(("world", world, players), pickle.HIGHEST_PROTOCOL)  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
        for w in self.workers:
            w.outq.put(blob)
        self._needs_world = False

    def request(self, sim, pid: int, number: int) -> bool:
        """Queue a view for pid. False if its worker is too far behind (or
        the pool is down): the view is skipped."""
        if self.broken:
            return False
        w = self.assign.get(pid)
        if w is None:
            w = min(self.workers, key=lambda x: len(x.players))
            w.players.add(pid)
            self.assign[pid] = w
        if w.pending.get(pid, 0) >= MAX_PENDING:
            self.skipped += 1
            return False
        if self._needs_world:
            self.publish(sim)
        s = sim.ships[pid]
        # what changed since the tick was published: INPUTs between ticks
        # turn the ship and set its steering
        own = (s.controls, s.third_person, s.target, s.weapon_sel, s.frame.copy(), s.turned,
               s.seq, s.held)
        w.pending[pid] = w.pending.get(pid, 0) + 1
        w.outq.put(pickle.dumps(("view", pid, sim.players[pid].serial, number, own),  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
                                pickle.HIGHEST_PROTOCOL))
        return True

    def close(self) -> None:
        self.closing = True
        for w in self.workers:
            w.outq.put(pickle.dumps(("stop",)))  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
            w.outq.put(None)
        for w in self.workers:
            w.proc.join(timeout=2.0)
            if w.proc.is_alive():
                w.proc.terminate()

    # ---------------------------------------------------------- threads
    def _writer(self, w: _Worker) -> None:
        while True:
            blob = w.outq.get()
            if blob is None:
                return
            try:
                w.conn.send_bytes(blob)
            except (OSError, EOFError):
                return

    def _reader(self, w: _Worker) -> None:
        while True:
            try:
                msg = pickle.loads(w.conn.recv_bytes())  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
            except (OSError, EOFError):
                if w.alive:
                    w.alive = False
                    self.loop.call_soon_threadsafe(self._lost, w)
                return
            self.loop.call_soon_threadsafe(self._done, w, msg)

    def _done(self, w: _Worker, msg) -> None:
        if msg[0] == "ready":
            log.info("%s rasterises sprites with %s", w.proc.name, msg[1])
            self.backends.append(msg[1])
            return
        _, pid, serial, number, frames = msg
        if w.pending.get(pid, 0) > 0:
            w.pending[pid] -= 1
        if frames:
            self.rendered += 1
            self.deliver(pid, serial, number, frames)

    def _lost(self, w: _Worker) -> None:
        if self.broken or self.closing:
            return
        self.broken = True
        log.error("render worker %s died (exit code %s): rendering views inline",
                  w.proc.name, w.proc.exitcode)
        self.failed()


# -------------------------------------------------------------- worker side
class _Shares:
    """The worker's stand-in for the asset policy: whose custom ship may be
    shown to others, as decided in the main process."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    def shareable(self, name: str) -> bool:
        return name in self.names

    def suspended(self, name: str) -> bool:    # pragma: no cover - uploads stay in main
        return False


def worker_main(conn, cfg: WorldConfig) -> None:
    from . import raster as R
    from .galaxy import Galaxy
    from .sim import PlayerState, Sim
    from .sprites import SpriteCache

    logging.basicConfig(level=logging.WARNING)
    R.use(cfg.raster)
    gpu = R._gpu_ctx()
    backend = f"the GPU ({gpu.renderer})" if gpu is not None else R.active()
    try:
        conn.send_bytes(pickle.dumps(("ready", backend)))  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
    except (OSError, EOFError):
        return
    shares = _Shares()
    sim = Sim(Galaxy(cfg.seed, cfg.world, cfg.start, cfg.rings, cfg.ring_seeds, cfg.final, cfg.hole,
                     cfg.odd_from, cfg.magnetar_from, cfg.singular_from, cfg.systems_from),
              training_drones=cfg.training_drones, seed=cfg.seed, policy=shares, stock_only=False, pvp=cfg.pvp)
    stock_only = cfg.stock_only
    epochs: dict[int, tuple[int, int]] = {}      # pid -> (serial, sprites_epoch)
    while True:
        try:
            msg = pickle.loads(conn.recv_bytes())  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
        except (OSError, EOFError):
            return
        kind = msg[0]
        if kind == "stop":
            return
        if kind == "final":
            sim.galaxy.open_final(msg[1])
            continue
        if kind == "world":
            _, world, players = msg
            for k, v in world.items():
                setattr(sim, k, v)
            keep = {}
            names = set()
            for pid, (serial, epoch, share, assets) in players.items():
                st = sim.players.get(pid)
                if st is None or st.serial != serial:
                    st = PlayerState("")
                    st.serial = serial
                if assets is not None:
                    st.name, st.formats, st.models, st.textures, palette = assets
                    st.palette = palette
                    st.looks = {}
                if epochs.get(pid) != (serial, epoch):
                    st.sprites = SpriteCache()   # new client, or a new palette
                    epochs[pid] = (serial, epoch)
                if share and not stock_only:
                    names.add(st.name)
                keep[pid] = st
            sim.players = keep
            sim.begin_output()
            shares.names = names
            for pid in [p for p in epochs if p not in keep]:
                del epochs[pid]
            continue
        if kind == "view":
            _, pid, serial, number, own = msg
            frames = b""
            st = sim.players.get(pid)
            s = sim.ships.get(pid)
            if st is not None and st.serial == serial and s is not None:
                (s.controls, s.third_person, s.target, s.weapon_sel, s.frame, s.turned,
                 s.seq, s.held) = own
                try:
                    frames = b"".join(P.encode(m) for m in sim.view_msgs(pid, number))
                except Exception:            # a rendering bug costs one frame
                    logging.getLogger("expance.render").exception("view for %d failed", pid)
            try:
                conn.send_bytes(pickle.dumps(("done", pid, serial, number, frames),  # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
                                             pickle.HIGHEST_PROTOCOL))
            except (OSError, EOFError):
                return
