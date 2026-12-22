"""The public world map runs DELAY seconds behind the game (webmap.py)."""
import json

from expance_server import ships as SH
from expance_server import webmap as M
from expance_server.galaxy import Galaxy
from expance_server.sim import Sim


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


def test_map_is_pending_then_delayed():
    sim = Sim(Galaxy(7470), training_drones=False)
    pid = sim.add_player("Kai")
    sim.launch(pid, SH.TEMPLATES[0].design)
    clock = Clock()
    feed = M.MapFeed(sim, "alpha", clock)
    feed.sample()
    first = json.loads(feed.body())
    assert first["pending"] and first["ships"] == [] and first["sectors"]
    assert all(p["alive"] is None for s in first["sectors"] for p in s["posts"])
    start = clock.t
    while clock.t - start < M.DELAY - M.SAMPLE:
        clock.t += M.SAMPLE
        feed.sample()
    assert json.loads(feed.body())["pending"]          # not yet DELAY old
    clock.t += M.SAMPLE
    feed.sample()
    snap = json.loads(feed.body())
    assert not snap["pending"] and snap["updated"] == int(start)
    pilots = [s for s in snap["ships"] if s["kind"] == "pilot"]
    assert [p["name"] for p in pilots] == ["Kai"] and pilots[0]["id"] == pid
    assert len(feed.samples) <= M.DELAY / M.SAMPLE + 1


def test_snapshot_shape():
    sim = Sim(Galaxy(7470), training_drones=False)
    sim.launch(sim.add_player("Kai"), SH.TEMPLATES[0].design)
    snap = M.snapshot(sim, "alpha", 5.0)
    home = [s for s in snap["sectors"] if s["home"]]
    assert len(home) == 1 and any(b["kind"] == "star" for b in home[0]["bodies"])
    ship = snap["ships"][0]
    assert {"id", "kind", "name", "sx", "sy", "x", "y", "z", "vx", "vy", "vz", "docked"} <= set(ship)
    json.dumps(snap)
