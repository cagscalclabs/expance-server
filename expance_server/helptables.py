"""The stat tables of the website's user's guide (/help), built from the
game's own catalog (ships.py, tech.py), so the guide always shows the
numbers the server plays by.

help.html names each table with a placeholder, ``{{table:NAME}}``; web.py
fills them in with TABLES[NAME]() when the site loads.
"""
from __future__ import annotations

from html import escape

from . import ships as SH
from .clock import seconds
from .ships import ALLOYS, FRAMES, ITEMS, MUNITIONS, PARTS, SECTION_NAMES, TEMPLATES, ItemCat
from .tech import (AIM_MAX, SHIELD_PARTS, Amplifier, EFFICIENCY_RANGE, STATS, ArmorPlate, AutoRepair, Bridge, Capacitor, Collector, Drive, Emitter, Fabricator, Family, Generator, Hold,
                   Launcher, Radiator, Rcs, Sensor, Shield, StatId, upgrade_cost)

SECRET = {SH.ItemId.TEMPORAL}        # the end of the map is for pilots to find out in the game
DAMAGE_KIND = {Family.LASER: "Thermal", Family.PLASMA: "Thermal 70 % + explosive 30 %, heats the section",
               Family.DISRUPTOR: "Kinetic, half passes shields, jolts modules",
               Family.SOLAR: "Heat 75 % + thermal 25 %, × the starlight",
               Family.ELECTRIC: "Electric 70 % + thermal 30 %: knocks modules offline"}


def _table(head: list[str], rows: list[list[str]], wrap: tuple[int, ...] = ()) -> str:
    """A stat table: numbers stay on one line, the `wrap` columns (text) wrap."""
    out = ["<div class=\"tablewrap\"><table class=\"stats\"><thead><tr>"]
    out += [f"<th>{h}</th>" for h in head]
    out.append("</tr></thead><tbody>")
    for r in rows:
        out.append("<tr>" + "".join(f'<td class="w">{v}</td>' if i in wrap else f"<td>{v}</td>"
                                    for i, v in enumerate(r)) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def cr(n: float) -> str:
    return f"{int(n):,} cr" if n else "free"


def km(m: float) -> str:
    return f"{m / 1000:g} km" if m >= 1000 else f"{m:g} m"


def num(x: float) -> str:
    return f"{x:g}"


def where(mask: int) -> str:
    if mask == SH.ALL:
        return "any"
    return ", ".join(n for i, n in enumerate(SECTION_NAMES) if mask >> i & 1)


def effect(p: SH.Part) -> str:
    t = p.tech
    if isinstance(t, Bridge):
        return "Command and life support. Lose it and the ship is lost."
    if isinstance(t, Collector):
        return (f"Makes {num(t.trickle)} to {num(t.output * t.most)} PU/s, by how much "
                f"{ {'electric': 'electricity'}.get(t.source, t.source)} there is around it; see "
                '<a href="#flying-harvest">Reactors without fuel</a>.')
    if isinstance(t, Generator):
        if t.blast:
            return (f"Makes {num(t.output)} PU/s on {num(t.thirst)} times the gas a fusion reactor takes for the same "
                    "power. Explodes if destroyed, into the sections next to it too.")
        return f"Makes {num(t.output)} PU/s."
    if isinstance(t, Drive):
        warp = f"warp {num(t.warp)}" if t.warp else "no warp"
        stacks = "" if not t.holds else " Doesn't stack." if t.holds == 1 else \
            f" At most {t.holds} drives stack" + (", only with each other." if t.field else ".")
        return f"{num(t.thrust / 1e6)} MN thrust; {num(t.sublight)}c sublight, {warp}.{stacks}"
    if isinstance(t, Rcs):
        return "Turns the ship faster."
    if isinstance(t, ArmorPlate):
        return f"+{t.points} armor on its section (× its alloy's strength)."
    if isinstance(t, Radiator):
        return f"Removes {num(t.cooling)} heat/s from the hottest section."
    if isinstance(t, Hold):
        return f"Carries {num(t.kg / 1000)} t of cargo. Explodes if destroyed while it holds ammo."
    if isinstance(t, Shield):
        return f"{num(t.pool)}-point shield, recharges {num(t.recharge)}/s."
    if isinstance(t, Sensor):
        return (f"+1 light-second contact range, +1 long-range scan radius; weapons reach {num(100 * t.aim)}% further "
                f"(+2% per Range level, {num(100 * AIM_MAX)}% at most from all arrays).")
    if isinstance(t, AutoRepair):
        return (f"Mends the ship's damaged modules, one at a time, {num(t.rate)} point a second for 1 PU a point; "
                "sold only at stations in ring 1 and beyond.")
    if isinstance(t, Fabricator):
        return "Makes materials, rounds and gas from steel, for a starbase's stock; see Your own station."
    if isinstance(t, Amplifier):
        what = "shield" if t.feeds == SHIELD_PARTS else "energy weapon"
        return f"+1 free level in every upgradeable stat of every {what} aboard, +3 fully upgraded; see The heavy ships."
    if isinstance(t, Capacitor):
        return f"Stores {num(t.charge)} PU more."
    if isinstance(t, Emitter):
        return f"Energy weapon ({escape(DAMAGE_KIND[t.family].split(',')[0].lower())}); see Weapons."
    if isinstance(t, Launcher):
        return f"Launcher, {t.mag}-round magazine; see Weapons."
    return escape(p.blurb)


def parts() -> str:
    order = sorted(PARTS.values(), key=lambda p: (p.cat, p.cost))
    rows = []
    for p in order:
        power = f"+{num(p.power)}" if p.power > 0 else (num(p.power) if p.power else "0")
        shop = "station only" if p.id == SH.PartId.LIGHT_SHIELD else cr(p.cost)
        if p.id in SH.BLUEPRINTS:
            shop += " + blueprint"
        elif p.id in SH.OUTER_PARTS:
            shop += f" (ring {SH.OUTER_PARTS[p.id]})"
        rows.append([f"<strong>{escape(p.name)}</strong> <code>{p.abbr}</code>", shop,
                     f"{p.mass} t", power, (where(p.sections) if p.sections else "starbases only") + (" (1 aft)" if p.id in SH.WEAPON_PARTS else ""), str(p.hp) if p.hp else "—",
                     effect(p)])
    return _table(["Part", "Price", "Mass", "Power (PU/s)", "Sections", "HP", "What it does"], rows,
                  wrap=(6,))


def _arc(arc: float) -> str:
    """A weapon's half-angle, and its wider one on a dorsal/ventral mount."""
    from .actions import mount_arc
    return f"{num(arc)}° ({num(mount_arc(4, arc))}° dorsal/ventral)"


def energy_weapons() -> str:
    rows = []
    for p in sorted(PARTS.values(), key=lambda p: p.cost):
        t = p.tech
        if not isinstance(t, Emitter):
            continue
        rows.append([f"<strong>{escape(p.name)}</strong>", escape(DAMAGE_KIND[t.family]),
                     f"{num(t.damage)} → {num(t.damage_far)}",
                     f"{km(t.full)} / {km(t.range)}", f"{num(round(seconds(t.cooldown), 2))} s",
                     num(t.energy), num(t.heat), f"{num(t.speed / 1000)} km/s",
                     _arc(t.arc), str(t.bank)])
    return _table(["Weapon", "Damage type", "Damage (close → far)", "Full damage to / max range",
                   "Cooldown", "PU a shot", "Heat a shot", "Bolt speed", "Arc", "Volley"], rows,
                  wrap=(1,))


def launchers() -> str:
    rows = []
    for p in sorted(PARTS.values(), key=lambda p: p.cost):
        t = p.tech
        if not isinstance(t, Launcher):
            continue
        rounds = ", ".join(ITEMS[m.item].name for m in MUNITIONS.values()
                           if m.family == t.family and m.item not in SECRET)
        rows.append([f"<strong>{escape(p.name)}</strong>", escape(rounds), f"{t.mag} ({t.most} at most)" if t.most else str(t.mag),
                     f"{num(round(seconds(t.reload), 2))} s", f"{num(round(seconds(t.cooldown), 2))} s", _arc(t.arc)])
    return _table(["Launcher", "Fires", "Magazine", "Reload a round (from the hold)",
                   "Between launches", "Arc"], rows, wrap=(1,))


def rounds() -> str:
    rows = []
    for m in MUNITIONS.values():
        if m.item in SECRET:
            continue
        it = ITEMS[m.item]
        guide = (f"homing, {num(m.turn)}°/s, locks at {km(m.lock_range)}" if m.guided
                 else "unguided")
        rows.append([f"<strong>{escape(it.name)}</strong>", escape(Family(m.family).name.title()),
                     num(m.kinetic), num(m.explosive), num(m.kinetic + m.explosive),
                     f"{num(m.max_speed)} m/s", guide, cr(it.price) + (" + blueprint" if it.id in SH.ITEM_PRINTS else ""),
                     f"{it.mass_kg:,} kg"])
    return _table(["Round", "Launcher family", "Kinetic", "Explosive", "Total", "Top speed",
                   "Guidance", "Price", "Mass"], rows, wrap=(6,))


def shields() -> str:
    rows = []
    for p in sorted(PARTS.values(), key=lambda p: p.cost):
        t = p.tech
        if not isinstance(t, Shield):
            continue
        shop = ("Buy tab at a Waypoint, fitted at once" if p.id == SH.PartId.LIGHT_SHIELD
                else f"shipyard, {cr(p.cost)}")
        rows.append([f"<strong>{escape(p.name)}</strong>", num(t.pool), f"{num(t.recharge)}/s",
                     f"{num(t.draw)} PU/s", f"{p.mass} t", str(p.hp), shop])
    return _table(["Shield", "Pool (points)", "Recharge", "Power while recharging", "Mass", "HP",
                   "Where to get it"], rows, wrap=(6,))


def frames() -> str:
    rows = []
    for f in FRAMES.values():
        if not f.player:
            continue
        slots = " / ".join(str(n) for n in f.slots)
        rows.append([f"<strong>{escape(f.name)}</strong>", slots, str(f.structure), str(f.keel),
                     str(f.base_armor), f"{f.mass} t", f"{num(f.capacitor)} PU",
                     cr(f.cost) + (f", Waypoints from ring {f.ring}" if f.ring else "")])
    return _table(["Frame", "Slots fore / aft / port / starboard / dorsal / ventral",
                   "Structure a section", "Keel", "Base armor", "Mass", "Capacitor", "Price"], rows)


def templates() -> str:
    rows = []
    for t in TEMPLATES:
        st = SH.validate(t.design)
        layout = " / ".join("<code>" + (" ".join(PARTS[x].abbr for x in row) or "—") + "</code>"
                            for row in t.design.slots)
        warp = f"warp {num(st.warp)}" if st.warp else "no warp"
        rows.append([f"<strong>{escape(t.name)}</strong>", layout, cr(st.price),
                     f"{st.mass} t", f"{num(st.gen)} / {num(st.draw)}",
                     f"{num(round(st.sublight / SH.C, 2))}c, {warp}", f"{st.turn:.0f}°/s",
                     f"{num(st.shields)}" if st.shields else "—"])
    return _table(["Template", "Layout (fore / aft / port / starboard / dorsal / ventral)", "Price",
                   "Mass", "Power made / drawn", "Speed", "Turn", "Shield"], rows, wrap=(1,))


def alloys() -> str:
    rows = []
    for a in ALLOYS.values():
        it = ITEMS[a.item]
        get = cr(it.price) + " a plate" if it.stocked else \
            f"{cr(it.price)}, once you have docked in ring {SH.OUTER_ITEMS[a.item]}" if a.item in SH.OUTER_ITEMS else "Vex salvage only"
        rows.append([f"<strong>{escape(a.name)}</strong>", f"× {num(a.strength)}",
                     f"× {num(a.thermal)}", f"× {num(a.kinetic)}", f"× {num(a.explosive)}",
                     f"× {num(a.electric)}", f"× {num(a.density)}", get])
    return _table(["Alloy", "Strength (HP, armor)", "Thermal taken", "Kinetic taken",
                   "Explosive taken", "Electric taken", "Density", "Plates"], rows)


CAT_NAMES = {ItemCat.MATERIALS: "Ship materials", ItemCat.MODULES: "Ship modules",
             ItemCat.AMMUNITION: "Ammunition", ItemCat.UPGRADES: "Upgrades",
             ItemCat.SERVICES: "Services", ItemCat.GAS: "Gas (kg)"}


def items() -> str:
    rows = []
    for it in sorted((i for i in ITEMS.values() if i.price and i.id not in SECRET), key=lambda i: (i.cat, i.price)):
        price = cr(it.price) + ("" if it.stocked else f" (ring {SH.OUTER_ITEMS[it.id]})" if it.id in SH.OUTER_ITEMS
                                else " + blueprint") \
            if it.stocked or it.id in SH.OUTER_ITEMS or it.id in SH.ITEM_PRINTS else "not sold"
        rows.append([f"<strong>{escape(it.name)}</strong>", CAT_NAMES[it.cat], price,
                     cr(it.price * SH.SELL_RATE), f"{it.mass_kg:,} kg"])
    return _table(["Item", "Buy tab heading", "Price", "Station pays", "Mass"], rows)


LESS_NAMES = {StatId.RATE: "Cooldown", StatId.EFFICIENCY: "Energy a shot",
              StatId.RELOAD: "Reload time"}


def upgrades() -> str:
    by_stats: dict[tuple[int, ...], list[str]] = {}
    for p in PARTS.values():
        if p.tech.upgrades and p.id not in SH.BASE_PARTS:
            by_stats.setdefault(p.tech.upgrades, []).append(p.name)
    rows = []
    for stats, names in by_stats.items():
        effects = []
        for s in stats:
            spec = STATS[s]
            if spec.mode == "steps":
                effects.append(f"{spec.name} " + " / ".join(f"+{num(x)}" for x in spec.steps)
                               + f" (levels {' / '.join(str(k + 1) for k in range(len(spec.steps)))})")
            elif spec.mode == "add":
                effects.append(f"{spec.name} +{num(spec.step)}")
            elif spec.mode == "less":
                effects.append(f"{LESS_NAMES.get(s, spec.name)} −{num(spec.step * 100)} %"
                               + (f" and range +{num(EFFICIENCY_RANGE * 100)} %, and lasers can do point defense (Efficiency)"
                                  if s == StatId.EFFICIENCY else ""))
            else:
                effects.append(f"{spec.name} +{num(spec.step * 100)} %"
                               + (" out of a kilogram of gas, +20 % out of the background radiation"
                                  if s == StatId.ECONOMY else ""))
        rows.append([escape(", ".join(names)), escape("; ".join(effects))])
    return _table(["Parts", "Each level (up to 3)"], rows, wrap=(0, 1))


def upgrade_example() -> str:
    p = PARTS[SH.PartId.LASER]
    return ", ".join(cr(upgrade_cost(p.cost, lv)) for lv in (1, 2, 3))


def vex_posts() -> str:
    """The alpha world's Vex posts (the home sector), nearest the station first."""
    from .galaxy import HOME, Galaxy
    from .protocol import BodyKind
    info = Galaxy(0, "alpha").sector(*HOME)
    station = next(b for b in info.bodies if b.kind == BodyKind.STATION)
    rows = []
    for g in sorted(info.garrisons, key=lambda g: g.level):
        b = info.bodies[g.body]
        d = sum((a - c) ** 2 for a, c in zip(b.pos, station.pos)) ** 0.5
        ls = d / SH.C
        far = f"{ls:,.1f} light-seconds" if ls < 10 else f"{ls:,.0f} light-seconds"
        rows.append([f"<strong>{escape(b.name)}</strong>", str(g.count), num(round(g.level, 2)), far])
    return _table(["Post", "Vex", "Level", "From the station"], rows)


def techs() -> str:
    from .techlist import techs as every         # (it uses what is above)
    return every()


TABLES = {"techs": techs, "parts": parts, "energy": energy_weapons, "launchers": launchers, "rounds": rounds,
          "shields": shields, "frames": frames, "templates": templates, "alloys": alloys,
          "items": items, "upgrades": upgrades, "upgrade_example": upgrade_example, "vex_posts": vex_posts}
