"""A Vex drawn away from its post goes back to it once nobody is near."""
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.galaxy import Galaxy


def at_mercury():
    sim = S.Sim(Galaxy(7470, "alpha"), seed=4)
    pid = sim.add_player("A")
    s = sim.launch(pid, SH.TEMPLATES[3].design)
    info = sim.galaxy.sector(s.sx, s.sy)
    j = next(i for i, b in enumerate(info.bodies) if b.name == "Mercury")
    s.docked = None
    return sim, pid, s, info, j


def put(sim, s, pos):
    s.pos, s.vel, s.fall, s.ref, s.set_speed = pos, V.ZERO, V.ZERO, -2, 0.0


def posted(sim, j):
    return [v for v in sim.ships.values() if v.garrison and v.garrison[2] == j and not v.destroyed]


def test_a_vex_the_corona_drew_away_is_back_for_the_next_patrol():
    sim, pid, s, info, j = at_mercury()
    post = lambda: sim.body_arrival(info, j)                      # noqa: E731
    put(sim, s, V.add(post(), (5000.0, 0.0, 0.0)))
    sim._wake_vex()
    v, = posted(sim, j)
    # carried 100 ls sunward together with the fight
    sun = sim.body_pos(info, next(i for i, b in enumerate(info.bodies) if b.name == "Sun"))
    there = V.add(post(), V.mul(V.norm(V.sub(sun, post())), 100.0 * S.LS))
    put(sim, s, there)
    put(sim, v, V.add(there, (3000.0, 0.0, 0.0)))
    sim._wake_vex()
    assert sim.dist(s, v) < 4000                                  # still in the fight: stays
    put(sim, s, V.add(there, (0.0, 20.0 * S.LS, 0.0)))            # the pilot leaves it
    sim._wake_vex()
    assert V.dist(v.pos, post()) <= 6001 and not v.awake
    assert posted(sim, j) == [v]                                  # one, not two
    for _ in range(ticks(60)):                                    # it rides with Mercury again
        sim.step()
    assert V.dist(v.pos, post()) < S.VEX_LEASH
    put(sim, s, V.add(post(), (5000.0, 0.0, 0.0)))
    sim._wake_vex()
    assert v.awake and sim.dist(s, v) < 15_000


def test_a_stray_does_not_appear_in_front_of_a_pilot_at_its_post():
    sim, pid, s, info, j = at_mercury()
    post = sim.body_arrival(info, j)
    put(sim, s, V.add(post, (5000.0, 0.0, 0.0)))
    sim._wake_vex()
    v, = posted(sim, j)
    far = V.add(post, (0.0, 50.0 * S.LS, 0.0))
    put(sim, v, far)
    sim._wake_vex()
    assert not v.awake and V.dist(v.pos, far) < 1.0
    put(sim, s, V.add(post, (S.VEX_RESPAWN_CLEAR * 1.5, 0.0, 0.0)))
    sim._wake_vex()
    assert V.dist(v.pos, post) <= 6001


def test_the_corona_leaves_mercury_alone_but_meets_whoever_flies_to_the_sun():
    sim, pid, s, info, j = at_mercury()
    put(sim, s, V.add(sim.body_arrival(info, j), (5000.0, 0.0, 0.0)))
    for _ in range(ticks(5)):
        sim.step()
    assert posted(sim, j) and "corona" not in sim.bosses
    i, sun = next((i, b) for i, b in enumerate(info.bodies) if b.name == "Sun")
    out = V.norm(V.sub(s.pos, sim.body_pos(info, i)))
    put(sim, s, V.add(sim.body_pos(info, i), V.mul(out, sim.star_stop(sun) * 1.02)))   # where
    sim._wake_vex()                                                # the autopilot stops
    assert "corona" in sim.bosses
