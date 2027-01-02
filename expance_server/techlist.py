"""The guide's list of every tech (/help#techs): what it does, what it uses, how to
get it, and what each level of each upgrade makes of it.

The numbers all come from the catalog (ships.py, tech.py) and the code that acts for
the parts; only the words are written here. A part, a stat or a blueprint without
words stops the page from being built (a KeyError), so none can be forgotten:
tests/test_techlist.py.
"""
from __future__ import annotations

from html import escape

from . import actions as A
from . import advanced as AD
from . import cloak as CL
from . import fabricator as FB
from . import gas as GA
from . import pointdefense as PD
from . import repair as RP
from . import ships as SH
from . import stations as SN
from . import tech as T
from . import transport as TR
from .clock import seconds
from .helptables import DAMAGE_KIND, SECRET, _arc, _table, cr, km, num, where
from .ships import ITEMS, MUNITIONS, PARTS, ItemId, PartId as P
from .tech import STATS, StatId as S

GROUPS = (("power", "Power", SH.Cat.POWER), ("engines", "Engines", SH.Cat.ENGINE),
          ("maneuver", "Steering", SH.Cat.MANEUVER), ("weapons", "Weapons", SH.Cat.WEAPON),
          ("shields", "Shields", SH.Cat.SHIELD), ("armor", "Armor", SH.Cat.ARMOR),
          ("thermal", "Cooling", SH.Cat.THERMAL), ("sensors", "Sensors", SH.Cat.SENSOR),
          ("utility", "Utility", SH.Cat.UTILITY), ("command", "Command", SH.Cat.COMMAND))

# where each blueprint comes from
PRINTS = {
    P.ADVANCED_DRIVE: "the Vex Champion", P.CORONA_DRIVE: "the Vex Corona", P.SOLAR_PULSE: "the Vex Corona",
    P.CLOAK: "the Umbra", P.SLIPSTREAM: "the Umbra, from ring 2 outward", P.ARC_CANNON: "the Magnar Dynamo",
    P.FABRICATOR: "the Magnar Dynamo", P.QI_DRIVE: "the Relic Custodian",
    P.ADVANCED_SHIELDS: "your first Heavy Cruiser", P.ADVANCED_EMITTER: "your first Heavy Corvette",
}


def r2(x: float) -> str:
    return num(round(x + 1e-9, 2))


def pct(x: float) -> str:
    return f"{num(round(100 * x, 1))} %"


def many(n: float, one: str) -> str:
    return f"{num(n)} {one}{'' if n == 1 else 's'}"


# ---- what it does, and what it uses: (part, tech) -> html
def _gas(t) -> str:
    """How long a kilogram of hydrogen lasts at full output."""
    return f"{r2(GA.KINDS[ItemId.HYDROGEN].energy * t.yields / t.output / 60)} min"


def _hold(t) -> str:
    return (f"A bigger cargo hold: {num(t.kg / 1000)} t, in one slot. Otherwise the same: it explodes if it is "
            "destroyed with rounds in it, and on a starbase it adds to the inventory.")


WHAT = {
    P.BRIDGE: lambda t: "Command and life support. If it is destroyed, so is the ship. Every ship has exactly one.",
    P.FISSION: lambda t: f"Makes {num(t.output)} PU/s anywhere, for nothing: it needs no gas and never runs dry.",
    P.FUSION_REACTOR: lambda t: f"Makes {num(t.output)} PU/s while it has gas, and {num(t.dry_output)} without.",
    P.ANTIMATTER_CORE: lambda t: f"The strongest reactor that works anywhere: {num(t.output)} PU/s with gas, "
        f"{num(t.dry_output)} without. When it is destroyed it explodes, and hurts its own section and those next to it.",
    P.THERMAL_REACTOR: lambda t: f"Turns starlight into power: {num(t.output)} PU/s at Earth's distance from the Sun, "
        f"up to {num(t.output * t.most)} close to a star, {num(t.trickle)} far from any.",
    P.INDUCTION_CORE: lambda t: f"Draws power from electric and magnetic fields: up to {num(t.output * t.most)} PU/s by a "
        f"magnetar, less at gas giants, in nebulae and by rocky planets, {num(t.trickle)} in open space.",
    P.GRAVITY_REACTOR: lambda t: f"Draws power from gravity: up to {num(t.output * t.most)} PU/s close to a star or a black "
        f"hole, about {num(t.output)} in high orbit of Earth, {num(t.trickle)} in open space.",
    P.ION_DRIVE: lambda t: "The cheapest and lightest engine. No warp.",
    P.FUSION_DRIVE: lambda t: "The all-round engine: good thrust and a little warp. On a starbase it holds the station "
        "up against strong gravity, and can't be upgraded.",
    P.WARP_DRIVE: lambda t: "Faster in warp than the fusion drive, slower out of it.",
    P.ADVANCED_DRIVE: lambda t: "Better than the warp drive at everything, and lighter.",
    P.CORONA_DRIVE: lambda t: "A very fast drive with the strongest thrust of all.",
    P.SLIPSTREAM: lambda t: "The fastest single drive.",
    P.QUANTUM_DRIVE: lambda t: "A very fast drive made to be used in pairs.",
    P.RCS: lambda t: f"Turns the ship faster: {num(t.turn_k)}°/s divided by the ship's mass in tonnes, on top of the "
        f"{num(SH.BASE_TURN)}°/s every ship has, up to {num(SH.MAX_TURN)}°/s in all.",
    P.LASER: lambda t: "The all-round gun: steady damage at a fair range for little energy.",
    P.BURST_LASER: lambda t: "Many small shots in quick succession. Short range, very little energy a shot.",
    P.BEAM_LASER: lambda t: "One heavy shot at a time, further and faster than any other energy weapon.",
    P.PLASMA_CANNON: lambda t: f"Slow gold slugs. {pct(A.PLASMA_BURN)} of the damage is explosive, and each hit also "
        f"heats the section it strikes, by {num(A.PLASMA_HEAT)} heat for every point of damage.",
    P.DISRUPTOR: lambda t: f"{pct(A.DISRUPT_PIERCE)} of every bolt passes straight through shields. What it hits also "
        f"takes {num(A.DISRUPT_JOLT)} times the damage straight into the section's modules.",
    P.SOLAR_PULSE: lambda t: f"Charged by starlight: {num(A.STAR_GAIN_MIN)} to {num(A.STAR_GAIN_MAX)} times the damage "
        f"shown, 1 at Earth's distance from the Sun. {pct(A.SOLAR_HEAT)} of it is heat, which armor does not stop.",
    P.ARC_CANNON: lambda t: f"{pct(A.ARC_ELECTRIC)} of the damage is electric charge. It does no harm by itself, but a "
        "module that takes too much of it goes offline for a few seconds.",
    P.ROCKET_POD: lambda t: "Fires rockets: homing ones, or cheaper salvo rockets that fly straight.",
    P.TORPEDO_TUBE: lambda t: "Fires torpedoes: slow, but the hardest hits there are.",
    P.DART_RACK: lambda t: "Fires small, very agile darts, many and quickly. Each does little.",
    P.ARMOR: lambda t: f"Adds {t.points} armor to its section, times the strength of its alloy. It is not a module: "
        "it has no hit points and takes no upgrades, but it can be rebuilt in a better alloy.",
    P.RADIATOR: lambda t: f"Removes {num(t.cooling)} heat a second from the hottest section, on top of what every "
        "section loses by itself.",
    P.CARGO_HOLD: lambda t: f"Carries {num(t.kg / 1000)} t: rounds, plates, gas, goods. It explodes if it is destroyed "
        f"with rounds in it. On a starbase it adds to the {num(SN.STOCK_BASE_KG / 1000)} t the inventory holds.",
    P.LARGE_HOLD: lambda t: _hold(t),
    P.FREIGHT_HOLD: lambda t: _hold(t),
    P.BULK_HOLD: lambda t: _hold(t),
    P.LIGHT_SHIELD: lambda t: "The smallest shield. Fitted into your first free slot as soon as you buy it.",
    P.SHIELD: lambda t: "The standard shield. It covers the side of the ship that its section faces, or all of it "
        "if there is no other emitter.",
    P.HEAVY_SHIELD: lambda t: "The strongest shield, twice as heavy as the standard one.",
    P.SENSOR: lambda t: f"Your sensors see {r2(t.range / T.C)} light-second further, the long-range scan reaches one sector "
        f"further, and all your weapons reach {pct(t.aim)} further ({pct(T.AIM_MAX)} at most from all arrays). You also "
        "need one to scan ships and to find cloaked ones.",
    P.CAPACITOR: lambda t: f"Stores {num(t.charge)} PU more: for weapons, QI jumps and short power gaps.",
    P.CLOAK: lambda t: "Hides your ship from every pilot and enemy (<kbd>alpha</kbd> on the tactical map). Good sensors "
        f"may still find you for a few seconds. Firing shows you until {num(seconds(CL.RECLOAK_TICKS))} seconds after "
        "your last shot. Not in warp, nor docked.",
    P.AUTO_REPAIR: lambda t: f"Mends damaged modules, the worst first, {many(t.rate, 'hit point')} a second, also in a fight. "
        "It does not mend hull or armor. Two mend twice as fast.",
    P.QI_DRIVE: lambda t: "Takes you anywhere on the map at once: pick a body or a sector and press <kbd>alpha</kbd>. "
        f"You come out within {num(t.radius / 1000)} km of the mark. It needs guns that have been quiet for 3 seconds.",
    P.FABRICATOR: lambda t: "A factory for a starbase: it makes plates, rounds, gas and hardpoint kits, up to "
        f"{num(t.rate * 3600)} credits' worth an hour, even while you are away. "
        f"Upgrade Work slots (twice, to 3) to run up to 3 recipes at once.",
    P.ADVANCED_SHIELDS: lambda t: "Every shield emitter aboard works as if each of its stats had 1 more level, on top "
        "of those you paid for and past the usual top. Only the best one counts.",
    P.ADVANCED_EMITTER: lambda t: "Every energy weapon aboard works as if each of its stats had 1 more level, on top "
        "of those you paid for and past the usual top. Launchers gain nothing. Only the best one counts.",
    P.QTEL: lambda t: "Beams into a ship whose shields are down, from its own page of the map (your own shields must be "
        f"down too). Every {num(seconds(TR.INTRUSION_TICK))} seconds it either steals 1 to 3 of something in the hold or "
        "turns one of the ship's systems down by 1 to 3. A pilot you do it to may trace the beam back to you: their "
        "sensors help them, a cloak that is on helps you. It works only where you could also shoot at the ship. "
        "It also sends cargo to another pilot in range (alpha), when both have their shields down.",
}

# modules that take power only for what they do: (what the shipyard's sum counts is in the facts)
USES = {
    P.BRIDGE: lambda t: "1 PU/s for life support, always.",
    P.FISSION: lambda t: "Nothing.",
    P.CARGO_HOLD: lambda t: "Nothing.",
    P.LARGE_HOLD: lambda t: "Nothing.",
    P.FREIGHT_HOLD: lambda t: "Nothing.",
    P.BULK_HOLD: lambda t: "Nothing.",
    P.CAPACITOR: lambda t: "Nothing. The generators fill it with the power they have to spare.",
    P.ARMOR: lambda t: "Nothing.",
    P.RCS: lambda t: f"{num(_RCS)} PU/s.",
    P.RADIATOR: lambda t: f"{num(_RADIATOR)} PU/s.",
    P.SENSOR: lambda t: f"{num(_SENSOR)} PU/s.",
    P.CLOAK: lambda t: f"{num(t.draw)} PU/s while you are hidden.",
    P.AUTO_REPAIR: lambda t: f"{num(RP.PU_PER_POINT)} PU for each hit point it mends, from the capacitor, of which it "
        f"leaves the last {pct(RP.RESERVE)}. Nothing while there is nothing to mend.",
    P.QI_DRIVE: lambda t: f"{num(t.energy)} PU a jump, all at once, so it needs several capacitor banks.",
    P.FABRICATOR: lambda t: f"{num(-PARTS[P.FABRICATOR].power)} PU/s while it works, and materials from the station's "
        f"inventory: {_recipe(ItemId.TITANIUM)}, {_recipe(ItemId.ROCKET)}, {_recipe(ItemId.TORPEDO)}.",
    P.QTEL: lambda t: f"{num(t.intrusion_draw)} PU/s from the capacitor during an intrusion, "
        f"and 1 PU for every {t.efficiency_divisor} kg of cargo sent (at least 1).",
    P.THERMAL_REACTOR: lambda t: "Starlight. No gas.",
    P.INDUCTION_CORE: lambda t: "Electric and magnetic fields. No gas.",
    P.GRAVITY_REACTOR: lambda t: "Gravity. No gas.",
}


def _recipe(item: int) -> str:
    r = FB.RECIPES[item]
    needs = " and ".join(SH.amount(k, n) for k, n in r.needs.items())
    return f"{needs} for {SH.amount(item, r.makes)}"


def _draws() -> tuple[float, float, float, float, float]:
    from . import sim
    return sim.RCS_DRAW, sim.RADIATOR_DRAW, sim.SENSOR_ARRAY_DRAW, sim.WEAPON_DRAW, sim.SHIELD_HOLD


_RCS, _RADIATOR, _SENSOR, _WEAPON, _HOLD = 0.0, 0.0, 0.0, 0.0, 0.0     # (set as the list is built: sim.py is big)


def uses(p: SH.Part) -> str:
    t = p.tech
    if p.id in USES:
        return USES[p.id](t)
    if isinstance(t, T.Generator):                       # those that burn gas
        return (f"Gas, from its own {num(GA.TANK_KG)} kg tank: at full power a kilogram of hydrogen lasts "
                f"{_gas(t)}, and better gas longer. See <a href=\"#flying-gas\">Reactor gas</a>.")
    if isinstance(t, T.Drive):
        s = f"{num(-p.power)} PU/s at full sublight speed"
        return s + (f", {num(-p.power * SH.WARP_DRAW_FACTOR)} at top warp." if t.warp else ".")
    if isinstance(t, T.Emitter):
        return (f"{num(t.energy)} PU a shot from the capacitor, and each shot heats its own section by {num(t.heat)}. "
                f"{num(_WEAPON)} PU/s besides while it is switched on.")
    if isinstance(t, T.Launcher):
        rounds = [ITEMS[m.item].name.lower() + ("es" if ITEMS[m.item].name.endswith("o") else "s") for m in MUNITIONS.values()
                  if m.family == t.family and m.item not in SECRET]
        return f"Rounds from the cargo hold: {escape(', '.join(rounds))}. {num(_WEAPON)} PU/s while it is switched on."
    if isinstance(t, T.Shield):
        return f"{num(t.draw)} PU/s while it recharges, {r2(t.draw * _HOLD)} while it is full."
    if isinstance(t, T.Amplifier):
        return f"{num(-p.power)} PU/s."
    raise KeyError(p.name)


def numbers(p: SH.Part) -> str:
    """What the words leave out, for weapons, shields and drives."""
    t = p.tech
    if isinstance(t, T.Emitter):
        return (f"{escape(DAMAGE_KIND[t.family].split(',')[0].split(':')[0])} damage: {num(t.damage)} up to {km(t.full)}, falling to "
                f"{num(t.damage_far)} at {km(t.range)}. A shot every {r2(seconds(t.cooldown))} s. Arc {_arc(t.arc)}.")
    if isinstance(t, T.Launcher):
        return (f"Magazine {many(t.mag, 'round')}. {r2(seconds(t.cooldown))} s between launches, "
                f"{r2(seconds(t.reload))} s to reload each. Arc {_arc(t.arc)}.")
    if isinstance(t, T.Shield):
        return f"Holds {num(t.pool)} points, recharges {num(t.recharge)} a second."
    if isinstance(t, T.Drive):
        adds = f'each further one <a href="#drives">adds</a> {pct(t.share)} of its warp factor.'
        stack = "" if not t.warp else f" Stacks with other drives: {adds}" if not t.holds else \
            " Does not stack with any other drive." if t.holds == 1 else \
            f" Stacks only with {t.holds - 1} more of its kind, which adds {pct(t.share)} of its warp factor." if t.field else \
            f" Stacks with others, {t.holds} drives in all: {adds}"
        return (f"{r2(t.thrust / 1e6)} MN of thrust, {num(t.sublight)}c, "
                + (f"warp {num(t.warp)}." if t.warp else "no warp.") + stack)
    return ""


def getting(p: SH.Part) -> str:
    if p.id == P.LIGHT_SHIELD:
        return "The Buy tab of a Waypoint."
    if p.id in SH.BLUEPRINTS:
        verb = "which comes with" if p.id in SH.PERSONAL else "carried by"
        return f'With its <a href="#blueprints">blueprint</a>, {verb} {PRINTS[p.id]}.'
    if p.id in SH.OUTER_PARTS:
        return f"Any station, once you have docked in ring {SH.OUTER_PARTS[p.id]}."
    return "Every shipyard."


# ---- upgrades: what a level does in words, and what the stat is then
def _drive_warp(t) -> str:
    return f"warp {r2(t.warp)}"


UPGRADES = {
    S.DAMAGE: ("Every shot does more damage, near and far.", lambda t: f"{r2(t.damage)} → {r2(t.damage_far)}"),
    S.RATE: ("Less time between shots.", lambda t: f"{r2(seconds(t.cooldown))} s"),
    S.EFFICIENCY: ("Each shot takes less energy and reaches further.",
                   lambda t: f"{r2(t.energy)} PU, {r2(t.full / 1000)} / {r2(t.range / 1000)} km"),
    S.BANK: ("More shots each time you fire at will.", lambda t: many(t.bank, "shot")),
    S.MAGAZINE: ("More rounds ready to fire.", lambda t: many(t.mag, "round")),
    S.RELOAD: ("Rounds come up from the hold faster.", lambda t: f"{r2(seconds(t.reload))} s"),
    S.SPEED: ("Its rounds fly faster and turn quicker, for targets that outrun them.", lambda t: f"× {r2(t.speed)}"),
    S.POOL: ("The shield takes more before it is down.", lambda t: f"{r2(t.pool)} points"),
    S.RECHARGE: ("It comes back faster.", lambda t: f"{r2(t.recharge)}/s"),
    S.THRUST: ("The ship speeds up and slows down faster.", lambda t: f"{r2(t.thrust / 1e6)} MN"),
    S.WARP: ("Faster in warp.", _drive_warp),
    S.OUTPUT: ("More power.", lambda t: f"{r2(t.trickle)} to {r2(t.output * t.most)} PU/s" if isinstance(t, T.Collector)
               else f"{r2(t.output)} PU/s"),
    S.ECONOMY: ("Gas lasts longer, and it makes more without any.",
                lambda t: f"{_gas(t)} a kg, {r2(t.dry_output)} PU/s dry"),
    S.COOLING: ("Removes more heat.", lambda t: f"{r2(t.cooling)} heat/s"),
    S.RANGE: ("Sees further, your weapons reach further, and cloaked ships are easier to find.",
              lambda t: f"+{r2(t.range / T.C)} ls, weapons +{pct(t.aim)}"),
    S.CAPACITY: ("Room for more.", lambda t: f"{r2(t.kg / 1000)} t" if isinstance(t, T.Hold) else f"{r2(t.charge)} PU"),
    S.TURN: ("The ship turns faster.", lambda t: f"× {r2(t.turn_k / PARTS[P.RCS].tech.turn_k)}"),
    S.CLOAK: ("Harder for sensors to find.", lambda t: f"strength {num(t.strength)}"),
    S.REPAIR: ("Mends faster.", lambda t: f"{r2(t.rate)} HP/s"),
    S.PRECISION: ("You come out nearer to your mark.", lambda t: f"{num(t.radius / 1000)} km"),
    S.THRIFT: ("Takes less material and power for what it makes.", lambda t: pct(t.material)),
    S.HASTE: ("Makes things faster.", lambda t: f"{num(round(t.rate * 3600))} cr/h"),
    S.INTEL: ("Your <a href=\"#scan\">scans</a> of other ships succeed more often.", lambda t: f"+{t.intel:g}"),
    S.RESIST: ("Scans of your ship fail more often.", lambda t: f"+{t.resist:g}"),
    S.TARGETING: ("Lock several ships at once (<kbd>apps</kbd>).", lambda t: many(t.locks, "target")),
    S.GAIN: ("More free levels for what it feeds.", lambda t: f"+{t.gain}"),
    S.QTEL_SCRAMBLE: ("Makes the beam harder to trace: added to your roll, 1 to 100, against theirs.", lambda t: f"+{t.scramble_bonus}"),
    S.QTEL_INTRUSION: ("More uses in each intrusion, which takes more power.",
                       lambda t: f"{many(t.intrusion_pool, 'use')}, {num(t.intrusion_draw)} PU/s"),
    S.QTEL_EFFICIENCY: ("Sending cargo takes less power.", lambda t: f"{t.efficiency_divisor:,} kg a PU"),
    S.QTEL_RANGE: ("Reaches ships further away.", lambda t: f"{num(t.range_m / 1000)} km"),
    S.MULTITASK: ("Runs several recipes at the same time.", lambda t: many(t.slots, "slot")),
}


def upgrades(p: SH.Part) -> str:
    t = p.tech
    if not t.upgrades:
        return "<p class=\"none\">No upgrades.</p>"
    rows, tops = [], []
    for s in t.upgrades:
        words, value = UPGRADES[s]
        if s == S.EFFICIENCY and t.family == T.Family.LASER:
            words += (f' From level 1 it can do <a href="#weapons-point">point defense</a>, to {pct(PD.REACH)} of its range, '
                      f"for {num(PD.COMPUTE_PU)} PU more a shot.")
        top = T.top_level(t, s)
        tops.append(top)
        unit = f"{T.POINT_STATS[s]} point" if s in T.POINT_STATS else ""
        cells = [value(t.upgraded({s: n})) for n in range(top + 1)] + ["—"] * (T.SHIP_MAX_UPGRADE_LEVELS - top)
        rows.append([f"<strong>{escape(STATS[s].name)}</strong>", words + (f" A level costs 1 {unit}, no credits." if unit else ""),
                     *cells])
    if any(s not in T.POINT_STATS for s in t.upgrades):
        rows.append(["Price", "For each stat.", ""] + [cr(T.upgrade_cost(p.cost, n)) if n <= max(tops) else "—"
                                                       for n in range(1, T.SHIP_MAX_UPGRADE_LEVELS + 1)])
    return _table(["Upgrade", "What it does", "As sold", "Level 1", "Level 2", "Level 3"], rows, wrap=(1,))


def slug(name: str) -> str:
    return "tech-" + name.lower().replace(" ", "-")


def _facts(rows: list[tuple[str, str]]) -> str:
    return "<dl>" + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in rows) + "</dl>"


def entry(p: SH.Part) -> str:
    base = p.id in SH.BASE_PARTS
    fits = "Starbases only" if base else where(p.sections).capitalize() + (" (one weapon aft)" if p.is_weapon else "")
    if not base and p.id != P.BRIDGE:
        fits += "; starbases too" if p.id in SN.STATION_PARTS else "; ships only"
    facts = [("Uses", uses(p)), ("Get it", "Comes with every ship." if p.id == P.BRIDGE else getting(p)),
             ("Price", cr(p.cost)), ("Mass", f"{p.mass} t"), *([("Hit points", str(p.hp))] if p.hp else []),
             ("Fits", fits)]
    return (f'<article class="tech" id="{slug(p.name)}"><h4>{escape(p.name)} <code>{p.abbr}</code></h4>'
            f"<p>{WHAT[p.id](p.tech)} {numbers(p)}</p>{_facts(facts)}{upgrades(p)}</article>")


# ---- what is not a module
def _bought() -> list[tuple[str, str, list[tuple[str, str]], str]]:
    """(name, what it does, facts, its levels)."""
    out = []
    for key, what in ((T.DEFENSE, "Your shield emitters, and your sensor arrays' Intel resist, take more upgrade levels, "
                                  "and shield emitters and their upgrades cost less."),
                      (T.COMBAT, "Your weapons, and your sensor arrays' Intel, take more upgrade levels, and rounds and "
                                 "weapon upgrades cost less. A torpedo tube's magazine gets 1 more level a rank.")):
        b = AD.BRANCHES[key]
        rows = [[f"<strong>{AD.ROMAN[k + 1]}</strong>", f"{AD.COSTS[k]} {b.points} points", f"ring {AD.RINGS[k]}",
                 f"+{T.LEVELS_PER_RANK * (k + 1)} levels", f"−{pct(AD.DISCOUNT * (k + 1))}"] for k in range(T.ADVANCED_RANKS)]
        out.append((b.name, what + " It counts for your ship and your starbases, for good.",
                    [("Uses", f'<a href="#points">{b.points.capitalize()} points</a>, once a rank.'),
                     ("Get it", "The Refit tab of any station, once you have docked in the ring shown.")],
                    _table(["Rank", "Price", "Dock in", "Top level", "Prices"], rows)))
    out.append(("Advanced starbases", f"Every starbase you own, now or later: weapons, shields and armor plates are worth "
                f"{num(SN.ADVANCED_POWER)} times what they are on a ship, instead of {num(SN.STATION_MIGHT)}, and each can "
                f"have {SN.STATION_MAX_SLOTS + SN.ADVANCED_SLOTS} slots instead of {SN.STATION_MAX_SLOTS}.",
                [("Uses", "Your own credits, once."), ("Price", cr(SN.ADVANCED_COST)),
                 ("Get it", f"The Refit tab of any station, once you have docked in ring {SN.ADVANCED_RING}.")], ""))
    out.append(("Supply discount", f"Your starbases' daily supply runs cost {pct(SN.SUPPLY_OFF)} less, for good. "
                f"You can take it {SN.SUPPLY_DEALS} times ({pct(SN.SUPPLY_OFF * SN.SUPPLY_DEALS)} in all).",
                [("Uses", '1 <a href="#points">diplomacy point</a> each time.'),
                 ("Get it", "The Base Inv tab of your own station, in the supply orders.")], ""))
    kit = ITEMS[ItemId.HARDPOINT_KIT]
    out.append((kit.name, "Adds one module slot to a section of your ship, up to 4 in a section, or 5 on a "
                '<a href="#heavy">heavy ship</a>.',
                [("Uses", f"The kit, plates of the hull's alloy ({SH.slot_plates(SH.FrameId.SKIFF)} for a Skiff), and it adds "
                          f"{num(SH.HARDPOINT_T)} t to the ship."),
                 ("Price", cr(kit.price)), ("Get it", "The Buy tab. Fit it from the shipyard (Refit, <kbd>alpha</kbd>)."),
                 ], ""))
    return out


def techs() -> str:
    """The whole list, with its index."""
    global _RCS, _RADIATOR, _SENSOR, _WEAPON, _HOLD
    _RCS, _RADIATOR, _SENSOR, _WEAPON, _HOLD = _draws()
    index, body = [], []
    for key, title, cat in GROUPS:
        ps = sorted((p for p in PARTS.values() if p.cat == cat), key=lambda p: (p.cost, p.id))
        index.append(f"<li><strong>{title}:</strong> " + ", ".join(f'<a href="#{slug(p.name)}">{escape(p.name)}</a>' for p in ps)
                     + "</li>")
        body.append(f'<h3 id="techs-{key}">{title}</h3>' + "".join(entry(p) for p in ps))
    more = _bought()
    index.append("<li><strong>Not modules:</strong> " + ", ".join(f'<a href="#{slug(n)}">{escape(n)}</a>' for n, *_ in more)
                 + "</li>")
    body.append('<h3 id="techs-more">Not modules</h3>' + "".join(
        f'<article class="tech" id="{slug(n)}"><h4>{escape(n)}</h4><p>{what}</p>{_facts(facts)}{levels}</article>'
        for n, what, facts, levels in more))
    return f'<ul class="techindex">{"".join(index)}</ul>' + "".join(body)


__all__ = ["GROUPS", "PRINTS", "UPGRADES", "USES", "WHAT", "entry", "slug", "techs"]
