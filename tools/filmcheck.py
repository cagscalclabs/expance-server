"""Battle-film director evaluation on simulated fights (local tool).

Run from the server checkout:  python3 tools/filmcheck.py [scenario ...]
"""
import math
import pathlib
import sys
import tempfile

import numpy as np

sys.path.insert(0, ".")
from expance_server import battles as B, battlefilm as BF, protocol as P, vec as V  # noqa
from expance_server import fx as FX  # noqa
from expance_server import sim as S  # noqa
from expance_server.galaxy import HOME, Galaxy  # noqa
from tests.test_sim import ahead, clear_vex, pilot  # noqa

H = 720


def stage(seed, n_vex, players=1, far_vex=0, weak=False, level=1.0):
    sim = S.Sim(Galaxy(11, "alpha"), seed=seed)
    clear_vex(sim)
    info = sim.galaxy.sector(*HOME)
    pids = []
    for j in range(players):
        pid, s = pilot(sim, name="ABCD"[j])
        s.docked = None
        s.pos = V.add(info.bodies[4].pos, (40000.0 + 300 * j, 25000.0 + 200 * j, 3000.0))
        s.frame = V.Frame(V.norm(V.sub(info.bodies[3].pos, s.pos)))
        if weak:
            for sec in s.hull.sections:
                sec.armor *= 0.25
                sec.structure = max(1, sec.structure * 0.3)
        pids.append(pid)
    s0 = sim.ships[pids[0]]
    vs = []
    for k in range(n_vex):
        v = sim.spawn_vex(s0.sx, s0.sy, ahead(s0, 2500 + 800 * k, right=600 - 1500 * k, up=300 * k),
                          level=level)
        for pid in pids:
            v.hostile.add(pid)
        vs.append(v)
    for k in range(far_vex):     # reinforcements: open fire from far off, later
        v = sim.spawn_vex(s0.sx, s0.sy, ahead(s0, -26000, right=9000 * (k + 1)))
        for pid in pids:
            v.hostile.add(pid)
        vs.append(v)
    return sim, pids, vs


def fight(sim, pids, vs, rec, ticks=4000):
    for i in range(ticks):
        if i % 10 == 0:
            for pid in pids:
                s = sim.ships.get(pid)
                if s is None or s.destroyed:
                    continue
                foes = [x for x in vs if x.id in sim.ships and not sim.ships[x.id].destroyed]
                if foes and s.target not in [f.id for f in foes]:
                    near = min(foes, key=lambda f: V.dist(f.pos, s.pos))
                    sim.set_target(pid, near.id, follow=True)
                if foes:
                    sim.action(pid, P.Action.FIRE_AT_WILL)
        sim.step()
        for pid in pids:
            sim.drain(pid)
        rec.observe(sim)
        if rec.offers and not rec.battles:
            break
    rec.observe(sim)
    for o in list(rec.offers):
        rec.keep(next(iter(o.players)), sim.ticks)


SCENARIOS = {
    "1v1": dict(seed=11, n_vex=1),
    "1v1b": dict(seed=5, n_vex=1),
    "1v2": dict(seed=11, n_vex=2),
    "1v2b": dict(seed=3, n_vex=2),
    "1v3": dict(seed=7, n_vex=3),
    "dies": dict(seed=11, n_vex=3, weak=True),
    "2v3": dict(seed=13, n_vex=3, players=2),
    "far": dict(seed=11, n_vex=1, far_vex=1),
}


def record(name):
    d = pathlib.Path(tempfile.mkdtemp())
    done = []
    sim, pids, vs = stage(**SCENARIOS[name])
    rec = B.Recorder(d, done.append, "alpha")
    fight(sim, pids, vs, rec)
    return done


def proj(eye, basis, p):
    f, r, u = basis
    d = p - eye
    z = float(np.dot(d, f))
    if z <= 0.5:
        return None
    t = BF.TAN_HALF_Y
    return float(np.dot(d, r)) / (z * t * BF.ASPECT), float(np.dot(d, u)) / (z * t), z


def inside(pr, share=1.0):
    return pr is not None and abs(pr[0]) <= share and abs(pr[1]) <= share


def px(radius, pr):
    return 0.0 if pr is None else radius / (pr[2] * BF.TAN_HALF_Y) * H / 2


def deaths(r):
    out = []
    for e in r.effects:
        if int(e[9]) == FX.DEATH:
            out.append(dict(k=float(e[0]), pos=e[3:6].copy(), vel=e[6:9].copy(), size=float(e[10]),
                            victim=int(e[12]), by=int(e[13])))
    return out


def killing_round(r, d):
    """(fire tick, last tick, positions by tick) of the killer's last round
    that ended near the victim before it died, or None."""
    kd = int(d["k"])
    best = None
    for k in range(max(0, kd - 60), min(r.n, kd + 1)):
        for tab in (r.bolts[k], r.rockets[k]):
            for row in tab:
                if int(row[1]) != d["by"]:
                    continue
                rid = int(row[0])
                if best is None or k >= best[1]:
                    # does it vanish by kd+1 near the victim?
                    nxt = r.bolts[k + 1] if k + 1 < r.n else []
                    nxr = r.rockets[k + 1] if k + 1 < r.n else []
                    gone = rid not in [int(x[0]) for x in nxt] + [int(x[0]) for x in nxr]
                    if gone and np.linalg.norm(row[2:5] - d["pos"]) < 600:
                        best = (rid, k)
    if best is None:
        return None
    rid, last = best
    path = {}
    for k in range(last, max(-1, last - 80), -1):
        hit = [row for tab in (r.bolts[k], r.rockets[k]) for row in tab if int(row[0]) == rid]
        if not hit:
            break
        path[k] = hit[0][2:5].copy()
    return min(path), last, path


def evaluate(path, verbose=False):
    r = BF.load(str(path))
    fps = 30
    eye, look, shots = BF.plan(r, fps)
    n = hero_in = foe_n = foe_in = beyond = 0
    sizes_h, sizes_f, dists = [], [], []
    bases = [BF.camera_basis(eye[i], look[i], None) for i in range(len(eye))]
    switches = sum(1 for i in range(1, len(shots)) if shots[i] != shots[i - 1])
    for i in range(0, len(eye), 3):
        tau = i / 3
        pair = shots[i]
        if pair is None:
            continue
        pt = r.tracks[pair[0]]
        hs = BF.sample_track(pt, tau)
        if hs is None:
            continue
        n += 1
        ph = proj(eye[i], bases[i], hs[0])
        hero_in += inside(ph)
        sizes_h.append(px(BF._radius(pt), ph))
        dp = float(np.linalg.norm(hs[0] - eye[i]))
        dists.append(dp)
        ft = r.tracks.get(pair[1]) if pair[1] else None
        fs = BF.sample_track(ft, tau) if ft is not None else None
        if fs is not None:
            foe_n += 1
            pf = proj(eye[i], bases[i], fs[0])
            foe_in += inside(pf)
            beyond += float(np.linalg.norm(fs[0] - eye[i])) > dp
            sizes_f.append(px(BF._radius(ft), pf))
    kills = []
    for d in deaths(r):
        kr = killing_round(r, d)
        kt = r.tracks.get(d["by"])
        vt = r.tracks.get(d["victim"])
        res = dict(victim=d["victim"], by=d["by"], round=kr is not None)
        # the round: from its source (the killer at the firing tick) along its path
        if kr is not None:
            fire, last, pth = kr
            src = mid = tgt = 0
            cnt = 0
            for k in range(fire, last + 1):
                i = min(len(eye) - 1, int(k * 3))
                ks = BF.sample_track(kt, k) if kt else None
                vs = BF.sample_track(vt, k) if vt else None
                cnt += 1
                src += ks is not None and inside(proj(eye[i], bases[i], ks[0]))
                tgt += vs is not None and inside(proj(eye[i], bases[i], vs[0]))
                mid += inside(proj(eye[i], bases[i], pth[k]))
            res.update(src=src / cnt, round_in=mid / cnt, target=tgt / cnt,
                       flight=(last - fire) / 10)
        # the impact and the explosion: 0..2.5 s from death
        ex_in, ex_px = 0, []
        for j in range(0, 26, 2):
            i = min(len(eye) - 1, int((d["k"] + j) * 3))
            pr = proj(eye[i], bases[i], d["pos"] + d["vel"] * j * 0.1)
            ex_in += inside(pr, 0.9)
            ex_px.append(px(d["size"] * 1.6, pr))
        res.update(blast=ex_in / 13, blast_px=float(np.median(ex_px)))
        kills.append(res)
    step = np.linalg.norm(np.diff(eye, axis=0), axis=1)
    if verbose:
        for j in np.argsort(step)[-3:]:
            print("   big step", j, round(float(step[j] * fps)), shots[max(0, j - 2):j + 3])
    return dict(sec=round((r.n - 1) / 10), hero=hero_in / max(n, 1), foe=foe_in / max(foe_n, 1),
                beyond=beyond / max(foe_n, 1), dist=float(np.median(dists)) if dists else 0,
                dist90=float(np.percentile(dists, 90)) if dists else 0, switches=switches,
                hero_px=float(np.median(sizes_h)) if sizes_h else 0,
                foe_px=float(np.median(sizes_f)) if sizes_f else 0,
                jerk=float(np.abs(np.diff(step)).max()), top=float(step.max() * fps),
                kills=kills)


def main(names):
    tot = []
    for name in names:
        films = record(name)
        for p in films:
            m = evaluate(p, verbose='-v' in sys.argv)
            ks = m.pop("kills")
            print(f"{name:5s} {m['sec']:3d}s pilot {m['hero']:.2f} at {m['dist']:.0f}/{m['dist90']:.0f} m "
                  f"foe {m['foe']:.2f} beyond {m['beyond']:.2f} switches {m['switches']} "
                  f"px h {m['hero_px']:5.1f} f {m['foe_px']:5.1f} jerk {m['jerk']:4.1f} "
                  f"top {m['top']:5.0f} m/s  films {len(films)}")
            for k in ks:
                if k["round"]:
                    print(f"      kill {k['victim']}<-{k['by']}: flight {k['flight']:.1f}s src {k['src']:.2f} "
                          f"round {k['round_in']:.2f} tgt {k['target']:.2f} blast {k['blast']:.2f} "
                          f"{k['blast_px']:.0f}px")
                else:
                    print(f"      kill {k['victim']}<-{k['by']}: (no round found) blast {k['blast']:.2f} "
                          f"{k['blast_px']:.0f}px")
                tot.append(k)
    if tot:
        def mean(key):
            v = [k[key] for k in tot if key in k]
            return sum(v) / len(v) if v else float("nan")
        print(f"ALL kills {len(tot)}: src {mean('src'):.2f} round {mean('round_in'):.2f} "
              f"tgt {mean('target'):.2f} blast {mean('blast'):.2f} blast_px {mean('blast_px'):.0f}")


if __name__ == "__main__":
    names = [a for a in sys.argv[1:] if not a.startswith('-')]
    main(names or list(SCENARIOS))
