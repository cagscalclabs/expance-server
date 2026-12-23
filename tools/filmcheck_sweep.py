import sys, random
import numpy as np
sys.path.insert(0, "."); sys.path.insert(0, "tools")
import filmcheck as E
rng = random.Random(1)
allk, rows = [], []
for seed in range(20, 20 + int(sys.argv[1] if len(sys.argv) > 1 else 16)):
    cfg = dict(seed=seed, n_vex=rng.choice([1, 2, 3]), players=rng.choice([1, 1, 2]),
               far_vex=rng.choice([0, 0, 1]), weak=rng.random() < 0.25)
    E.SCENARIOS["s"] = cfg
    films = E.record("s")
    for p in films:
        m = E.evaluate(p)
        ks = m.pop("kills"); allk += ks
        rows.append((seed, cfg, len(films), m))
        bad = [k for k in ks if min(k.get('src', 1), k.get('round_in', 1), k.get('target', 1), k['blast']) < 0.8]
        print(seed, cfg, "films", len(films), f"{m['sec']}s hero {m['hero']:.2f} foe {m['foe']:.2f} hpx {m['hero_px']:.0f} top {m['top']:.0f}",
              "kills", len(ks), "BAD" if bad else "", [(k['victim'], k['by'], round(k.get('src', -1), 2), round(k.get('round_in', -1), 2), round(k.get('target', -1), 2), round(k['blast'], 2)) for k in bad])
def mean(key):
    v = [k[key] for k in allk if key in k]
    return sum(v) / len(v) if v else float('nan')
print(f"TOTAL kills {len(allk)} (no round found {sum(not k['round'] for k in allk)}): src {mean('src'):.3f} round {mean('round_in'):.3f} tgt {mean('target'):.3f} blast {mean('blast'):.3f} px {mean('blast_px'):.0f}")
print("hero", np.mean([r[3]['hero'] for r in rows if r[3]['hero']]).round(3), "foe", np.mean([r[3]['foe'] for r in rows if r[3]['foe']]).round(3))
