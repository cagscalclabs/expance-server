# ExpanCE — ship design, power and damage model

Status: **for review** (protocol 1.3). All numbers live in
`expance_server/ships.py` (parts, frames, engines, templates, prices),
`expance_server/sim.py` (power draw, flight, weapons) and
`expance_server/combat.py` (damage). This file describes them, and
`tests/test_ships.py`, `tests/test_sim.py` and `tests/test_combat.py` pin the
important ones.

## 1. Design system: templates + slot refit

A ship is a **hull frame** with six **sections**: fore, aft, port, starboard,
dorsal, ventral. Each section has a fixed number of slots. Every slot holds one
**part** (or is empty). The frame sets each section's structure and base armor,
the keel, the empty mass and the built-in capacitor.

New pilots start from a **template** and may refit any slot in the shipyard.
Everything costs **credits (cr)**. Pilots start with 15,000 cr. Commissioning
charges the difference from the pilot's saved design: added parts (and a new
frame) at full price, removed parts (and the old frame) refunded at 50 %.
Relaunching the same design is free, and so is respawning (insurance).

Placement rules: exactly one bridge, at least one **generator**, at least one
**engine**. Engines go aft only. Weapons go in any section, but aft
takes only one (a single tail gun, of any type). The server validates everything; the client only offers parts allowed in
the selected section. Each check returns a DESIGN_RESULT with full stats,
price, the charge and the pilot's balance, so the calculator shows live
numbers while you edit. A design whose nameplate draw exceeds its generators
is allowed ("power short at full load"). Running it means managing power in
flight.

Why not a free grid? A grid needs a 2-D editor on a 320×240 screen and makes
damage mapping fuzzy. Slots per section keep the UI one list, keep
"damage to a section hits the modules there" exact, and still allow
meaningful trade-offs (armor vs. guns vs. agility vs. power).

Pilot records (saved design + credits) persist per pilot (JSON, keyed by
callsign; later the OIDC subject). A saved design that no longer validates
(catalog change) is dropped, and the pilot goes back to the templates.

### Frames

| Frame | Slots F/A/P/S/D/V | Structure / section | Keel | Mass | Capacitor | Price | Base armor |
|---|---|---|---|---|---|---|---|
| Skiff | 2/2/2/2/1/1 | 40 | 70 | 60 t | 40 PU | 1,000 cr | 8 |
| Corvette | 3/3/2/2/2/2 | 60 | 110 | 140 t | 60 PU | 2,500 cr | 8 |
| Heavy Cruiser (ring 4+) | 3/3/3/3/3/3 | 70 | 140 | 180 t | 120 PU | 30,000 cr | 8 |
| Heavy Corvette (ring 4+) | 3/3/3/3/3/3 | 120 | 260 | 340 t | 160 PU | 40,000 cr | 16 |
| Vex raider (AI only) | 2/2/1/1/1/1 | 45 | 60 | 70 t | 40 PU | — | 5 |
| Starbase (player stations only) | 3/3/3/2/2/2 | 3,000 | 15,000 | 2,500 t | 400 PU | 50,000 cr founding (+25,000 for each owned) | 120 |

The **heavy ships** are sold only at a Waypoint in ring 4 or further out
(`HullFrame.ring`, `ships.sold_elsewhere`); a pilot who has one refits it at any
station, and gets it back after a loss like any other ship. A section holds 5
slots with hardpoint kits, not 4 (`HullFrame.room`).

- The **Heavy Cruiser** is fast and efficient: its engines' thrust and its RCS × 1.3
  (`drive`), its sublight speed and warp factor × 1.15 (`swift`), and its systems
  draw × 0.8 (`thrift`; not life support, nor the energy of a shot). 56 m, with a
  corvette's beam: 1.4 times a corvette's skin would be 196 t, less for a lighter truss.
- The **Heavy Corvette** is the battleship: twice a corvette's structure and armor
  and 2.4 times its keel, with no help for its engines. 60 m, 1.5 times a corvette
  every way: 2.25 times the skin is 315 t, and the plating is thicker.

No ship goes past warp 25.5 (`tech.WARP_TOP`).

Each comes with a **blueprint** (`HullFrame.blueprint`), the first time it is bought:
the cruiser's for Advanced shields, the heavy corvette's for the Advanced emitter
(see *Advanced shields and emitters*).

The **Starbase** frame is a player station's hull (`stations.py`), never in
the shipyard: it does not move (no engine; it turns its emitters, not
itself), its slots are only the bookkeeping for where modules are drawn,
and its modules are bought from the station's pool (see Upgrades). It is
built for a siege: 50 corvettes' structure a section, a keel 136 times a
corvette's, and losing its hub (the bridge) does not destroy it, only its
keel does (`HullFrame.bridge_fatal`). Measured: a bare one takes a lone
Lancer about 4.3 minutes, a Warden 4.9, four Lancers 3. Mass
2,500 t: about six times the ISS (about 420 t, 109 m across) for a
pressurised ring and spine some 300 m across, built of 250 steel plates
(24.5 t) of skin over a frame and fittings shipped up with it.

### Parts

Power is the nameplate figure in PU/s: + for generators, − for the most a part
draws.

| Part | Price | Mass | Power | Where | Module HP | Effect |
|---|---|---|---|---|---|---|
| Bridge | 0 | 10 t | −1 | any | 30 | command + life support; lose it, lose the ship |
| Fission reactor | 900 | 20 t | +12 | any | 30 | generator; needs no gas |
| Fusion reactor | 1,500 | 25 t | +20 | any | 30 | generator; burns gas (see *Reactor gas*) |
| Antimatter core | 8,000 | 32 t | +32 | any | 30 | generator; burns twice the gas for the same power; **explodes when destroyed** (60 blast in its section, 20 % of it in each one next to it); **sold once you have docked in ring 1** |
| Thermal reactor | 1,200 | 18 t | +8 rated | any | 26 | generator; 2 to 40 PU/s by the starlight (see *Reactors without fuel*) |
| Induction core | 4,000 | 21 t | +12 rated | any | 28 | generator; 3 to 48 PU/s by the electric and magnetic fields; **sold once you have docked in ring 2** |
| Gravity reactor | 9,000 | 32 t | +14 rated | any | 34 | generator; 3.5 to 70 PU/s by the pull; **sold once you have docked in ring 4** |
| Ion drive | 600 | 14 t | −4 | aft | 25 | 3.0 MN; **0.1c sublight, no warp** |
| Fusion drive | 1,200 | 18 t | −8 | aft | 25 | 4.5 MN; **0.3c sublight, warp 2** |
| Warp drive | 2,600 | 22 t | −12 | aft | 25 | 3.5 MN; **0.2c sublight, warp 3** (4.05 fully upgraded) |
| Advanced drive | 3,400 + blueprint | 20 t | −10 | aft | 28 | 5.5 MN; **0.35c sublight, warp 4** (5.05 fully upgraded) |
| Corona drive | 6,800 + blueprint | 26 t | −14 | aft | 32 | 7.0 MN; **0.4c sublight, warp 7** (8.05 fully upgraded); 3 stack at most |
| Slipstream drive | 14,000 + blueprint | 30 t | −18 | aft | 34 | 6.0 MN; **0.4c sublight, warp 10** (11.05 fully upgraded); doesn't stack |
| Quantum drive | 12,000 | 28 t | −16 | aft | 33 | 6.5 MN; **0.4c sublight, warp 8.5** (9.55 fully upgraded); 2 stack, only with each other; **sold once you have docked in ring 3** |
| RCS cluster | 400 | 4 t | −1 | any | 15 | turn rate |
| Pulse laser | 1,400 | 6 t | −0.5 | any (1 aft) | 20 | thermal beam; 4 PU from the capacitor per shot |
| Burst laser | 1,100 | 5 t | −0.4 | any (1 aft) | 18 | rapid light thermal bolts; 1.5 PU per shot |
| Beam laser | 2,600 | 11 t | −1 | any (1 aft) | 24 | slow heavy thermal bolt, long reach; 12 PU per shot |
| Plasma cannon | 2,200 | 12 t | −1 | any (1 aft) | 22 | slow hot slug: thermal + explosive, heats the section; 9 PU per shot |
| Disruptor bank | 2,000 | 9 t | −0.8 | any (1 aft) | 20 | kinetic bolt, half pierces shields, jolts modules; 7 PU per shot |
| Solar pulse | 4,800 + blueprint | 13 t | −1.2 | any (1 aft) | 24 | mostly heat, stronger near a star; 10 PU per shot |
| Arc cannon | 5,200 + blueprint | 12 t | −1.2 | any (1 aft) | 22 | mostly electric, knocks modules offline; 11 PU per shot |
| Rocket pod | 1,000 | 8 t | −0.5 | any (1 aft) | 20 | 4-round magazine; reloads 1 round per 3 s from the cargo hold |
| Torpedo tube | 2,400 | 14 t | −0.5 | any (1 aft) | 24 | one heavy torpedo; reloads in 10 s |
| Dart rack | 1,200 | 6 t | −0.5 | any (1 aft) | 18 | 8 small agile darts; 1 s per round |
| Armor plate | 300 | 15 t | 0 | any | — | +20 armor on its section |
| Radiator | 400 | 4 t | −0.5 | any | 12 | removes 8 heat/s from the hottest section |
| Cargo hold | 400 | 6 t | 0 | any | 15 | carries 10 t of cargo; detonates when destroyed while it carries ammo |
| Large hold | 1,500 | 8 t | 0 | any | 18 | carries 16 t, else like a Cargo hold; **sold once you have docked in ring 1** |
| Freight hold | 3,500 | 11 t | 0 | any | 22 | carries 24 t; **sold once you have docked in ring 3** |
| Bulk hold | 7,000 | 13 t | 0 | any | 26 | carries 32 t; **sold once you have docked in ring 6** |
| Shield emitter | 1,800 | 8 t | −3 | any | 15 | 40-point shield that absorbs damage first |
| Heavy shield | 4,200 | 16 t | −7 | any | 20 | 100-point shield, faster recharge |
| Light shield | 700 | 4 t | −1.5 | any | 10 | 15-point shield; **station module**, not in the shipyard (see below) |
| Sensor array | 700 | 5 t | −2 | any | 12 | +1 ls contact range, +1 LONGSCAN radius; weapons reach 5 % further (below) |
| Capacitor bank | 600 | 8 t | 0 | any | 15 | +60 PU stored power |
| Cloaking device | 9,000 + blueprint | 12 t | −6 | any | 20 | hides the ship (see *Cloaking*) |
| QI Drive | 24,000 + blueprint | 34 t | −4 | any | 26 | jumps to its course, anywhere on the map (see *The QI Drive*) |
| Auto-repair | 6,500 | 8 t | −1 | any | 18 | mends damaged modules in flight (see *Auto-repair*); **sold once you have docked in ring 1** |
| Fabricator | 12,000 + blueprint | 40 t | −6 | **starbases only** | 24 | makes goods from steel (see *The Fabricator*); a small factory: one big five-axis machining centre is about 20 t |

| Advanced shields | 16,000 + blueprint | 10 t | −3 | any | 20 | +1 level in every stat of every shield aboard (see *Advanced shields and emitters*) |
| Advanced emitter | 18,000 + blueprint | 11 t | −3 | any | 20 | +1 level in every stat of every energy weapon aboard (likewise) |

**Blueprint parts** (`ships.py BLUEPRINTS`) are in no shipyard until a
blueprint a boss drops is handed in (below). No other drive is rated above warp
4, but for the Quantum drive (sold from ring 3). Their masses: the Advanced drive (20 t) is a bigger fusion chamber and a
compact Vex warp coil, between the Fusion drive's 18 t and the Warp drive's 22
(an older, bulkier coil); the Corona drive (26 t) has a larger coil
than the Warp drive's and shielding against a star; the Slipstream drive
(30 t) has two coils round one core; the Solar pulse (13 t) is
a beam laser's optics (11 t) and a light collector; the Arc cannon (12 t) is a
capacitor stack and a plasma channel, as heavy as a plasma cannon; the Cloaking device (12 t)
is a field generator between a shield emitter (8 t) and a heavy shield (16 t).
The QI Drive (34 t) is the heaviest part of all: a field ring that has to hold a
whole ship, and the banks that fire it at once, over the Slipstream drive's 30 t.
The Auto-repair (8 t) is a bench of manipulators and spare stock, as heavy as
a shield emitter.

The Quantum drive (28 t) is a Corona drive's coil and a cryostat for its core.
The Antimatter core (32 t) is a fusion core (25 t) that makes antimatter of its gas, and
the magnetic traps and shielding that hold it.
The bigger holds are the Cargo hold's box (6 t for 10 t) scaled up: the walls grow with the
skin and the load with the volume, so 8 t for 16 t, 11 t for 24 t and 13 t for 32 t.
The Thermal reactor (18 t) has no core and no shielding, but absorber panels, a heat
engine and its cold side: a little under a fission reactor (20 t). The Induction core
(21 t) is superconducting pickup coils and their cryostat. The Gravity reactor (32 t)
is heavy masses on long lever arms: its weight is what makes its power.

Derived performance:

- acceleration = Σ engine thrust / mass
- sublight rating = best working engine's rating (× 0.5 if that engine is
  below half HP) × engine power level
- warp rating = the best working warp-capable engine's factor + 0.6 × each
  other one's (`tech.ship_warp`; two warp-2 engines: 2 + 0.6 × 2 = 3.2),
  each factor × 0.5 if that engine is below half HP, × engine power level
- how many stack (`Drive.holds`, `field`, `share`): with a Corona drive in it, 3 in
  all; Quantum drives only with each other, 2 of them, the second one adding 0.9 × its
  factor; a Slipstream drive with nothing. The fastest stack aboard counts, and drives
  past the limit still push. Fully upgraded: 2 Quantum drives 18.1, 3 Corona drives 17.7
- turn = min(120, 25 + 6000 × RCS / mass) °/s (25 °/s with no working RCS),
  scaled by the RCS power level
- cargo adds its mass: acceleration and the turn bonus above 25 °/s scale
  by design mass / (design mass + cargo)

### Weapons and shields

Eleven types, all but the solar pulse (it needs a blueprint) for sale in the shipyard and refittable at a docked
Waypoint station. Ticks are 0.1 s.

**Tech records.** Every part carries a tech record (`tech.py`): an
`Emitter`, `Launcher`, `Shield`, `Generator`, `Drive`… with its stats and
its actions as function references (`fire`, and each round's `hit`) defined
in `actions.py`. A weapon fires as `w.tech.fire(sim, ship, w)`; a bolt or
round hits as `spec.hit(...)`. Adding a weapon is adding a record that
points at existing actions (or a new one). `ships.py EMITTERS / LAUNCHERS /
SHIELDS / MUNITIONS` are views of those records. Upgrades (below) are the
same record with boosted fields (`Tech.upgraded`).

**Mounts and arcs.** A weapon fires out of its section: fore along the nose,
aft behind, port left, starboard right, dorsal up, ventral down. It engages
only within its arc, the target's silhouette counting: a 45° half-angle (a
90° cone) for every weapon, and 67.5° (a 135° cone) on a dorsal or ventral
mount, which looks out over a whole half of the sky. The starters mount
their guns fore. Engaged in ATK Z80 (DESIGN.md, Combat), the ship turns to
put the target in the selected weapon's arc and
paces it at 80 % of the weapon's full-damage range (800 m to 2 km; 1.5 km
for a launcher): close enough that bolts land before a Vex can jink. Over
20 duels (Patrol and Warden, pulse lasers, fire held) that took the hit rate
from 76 % to 87 %, Vex killed from 12 to 17, and fights from 63 s to 36 s,
against the old fixed 2 km.

| Energy weapon | Family | Cooldown | PU/shot | Damage (≤ full → at range) | Full / range | Heat/shot | Bolt speed | Arc | Volley |
|---|---|---|---|---|---|---|---|---|---|
| Pulse laser | laser | 0.5 s | 4 | 20 → 8 thermal | 1.2 / 4.0 km | 3 | 2.0 km/s | 45° | 3 |
| Burst laser | laser | 0.2 s | 1.5 | 8 → 3 thermal | 0.9 / 3.0 km | 1.5 | 2.4 km/s | 45° | 6 |
| Beam laser | laser | 1.2 s | 12 | 60 → 30 thermal | 2.5 / 6.0 km | 8 | 3.5 km/s | 45° | 1 |
| Plasma cannon | plasma | 1.0 s | 9 | 48 → 24: 70 % thermal, 30 % explosive, + half as heat | 1.5 / 3.5 km | 6 | 1.4 km/s | 45° | 2 |
| Disruptor bank | disruptor | 0.8 s | 7 | 22 → 12 kinetic; half passes shields; 0.6 × into the section's modules | 1.5 / 3.5 km | 4 | 2.6 km/s | 45° | 3 |
| Solar pulse | solar | 2.0 s | 10 | (18 → 10) × starlight: 75 % heat, 25 % thermal | 2.0 / 4.5 km | 7 | 2.2 km/s | 45° | 2 |
| Arc cannon | electric | 1.6 s | 11 | 30 → 14: 70 % electric, 30 % thermal | 1.5 / 4.0 km | 5 | 2.6 km/s | 45° | 2 |

**Starlight** (`actions.star_gain`): a solar pulse does its listed damage in
Earth's sunlight and changes as 1 / distance to the star: × 2.6 at Mercury,
× 3 at the autopilot's stop at the Sun (166 ls), at most × 5 (100 ls), at
least × 0.25 (the outer planets, sectors with no star). Its heat part
(`Damage.heat`) goes straight into the section it hits: armor does nothing to
it, a shield soaks it like any damage, radiators carry it off.

| Launcher | Family | Magazine | Reload/round | Cooldown | Arc |
|---|---|---|---|---|---|
| Rocket pod | rocket | 4 | 3 s | 1.5 s | 45° |
| Torpedo tube | torpedo | 1 | 10 s | 3 s | 45° |
| Dart rack | dart | 8 | 1 s | 0.3 s | 45° |

**Families.** A launcher fires only rounds of its family, and several
rounds share a family; the pilot picks one per launcher (PART screen, op 6;
saved with the ship). A new launcher loads its family's first round.

| Round | Family | Kinetic + explosive | Top speed | Turn | Lock range | Notes |
|---|---|---|---|---|---|---|
| Homing rocket | rocket | 8 + 32 | 600 m/s | 90 °/s | 8 km | the pod's default |
| Salvo rocket | rocket | 14 + 22 | 900 m/s | — | — | unguided, fast and cheap: for fire at will at close range |
| Torpedo | torpedo | 30 + 140 | 378 m/s | 25 °/s | 12 km | the tube's default |
| Heavy torpedo | torpedo | 45 + 260 | 270 m/s | 15 °/s | 14 km | slower still, breaks a corvette |
| Grav torpedo | torpedo | 45 + 260 | 270 m/s | 15 °/s | 14 km | as the heavy one, but 35 % of it passes shields and armor and strains every section alike (`actions.hit_grav`) |
| Dart | dart | 3 + 9 | 900 m/s | 180 °/s | 5 km | |

**Fire at will** (ACTION 10, 5 PU from the capacitor, a hostile lock):
every weapon with the target in its arc empties at it, one shot or round
every 0.2 s: an energy weapon its volley (above, each shot paid as usual),
a launcher its magazine. A torpedo tube then has its usual 3 s cooldown, and reloads
one torpedo at a time. Its magazine holds **1**, **2 upgraded**, 3 with Advanced
Combat I and 4 with II (`tech.Launcher.most`), on a ship and on a starbase.

| Shield | Pool | Recharge | Draw while recharging |
|---|---|---|---|
| Shield emitter | 40 | 4 /s | 3 PU/s |
| Heavy shield | 100 | 6 /s | 7 PU/s |
| Light shield | 15 | 2 /s | 1.5 PU/s |

The **light shield** is sold at a docked Waypoint station on the Buy tab
(item 0x95), not in the shipyard. Buying it fits it into the
first free slot at once; selling removes it for half price. It is weak on
purpose: 15 points stops one pulse-laser hit, not a fight. Mass 4 t: half an
emitter, a single small projector coil and its power conditioning.

The Buy tab also fits the other station modules on the spot: the
radiator, sensor, capacitor, RCS thrusters and armor plate, and the
launchers (rocket pod, torpedo tube and dart rack, any section; aft only if no
weapon is there yet), so
the rockets, torpedoes and darts sold there have something to fire them. A
launcher fitted at the station starts empty and loads from the hold. Masses
are the parts' own (torpedo tube 14 t, rocket pod 8 t, dart rack 6 t).

Torpedoes are slow and turn badly but break a ship; darts are cheap and
agile but need many hits; burst lasers trade reach for rate; the beam laser
outranges everything but drains the capacitor in a few shots.

### Items and cargo

**Rule: everything with mass gets a realistic mass when it is added**
(parts above in tonnes, items here in kg). `ships.py ITEMS`; a test checks
every part, frame and item has one.

| Item | Mass | Price | Station pays | Used by | Reference |
|---|---|---|---|---|---|
| Homing rocket | 60 kg | 50 cr | 25 cr | Rocket pod | between a 15 kg unguided 70 mm rocket and an 85 kg short-range air-to-air missile |
| Torpedo | 500 kg | 400 cr | 200 cr | Torpedo tube | between a 150 kg medium-range air-to-air missile and a 690 kg anti-ship missile |
| Dart | 15 kg | 15 cr | 7 cr | Dart rack | a laser-guided 70 mm rocket (about 15 kg) |
| Salvo rocket | 30 kg | 20 cr | 10 cr | Rocket pod | between a 15 kg unguided 70 mm rocket and a 48 kg unguided 127 mm rocket; no seeker |
| Heavy torpedo | 1,200 kg | 950 cr | 475 cr | Torpedo tube | between a 690 kg anti-ship missile and a 1.7 t heavyweight torpedo |
| Grav torpedo | 1,300 kg | 1,600 cr + blueprint | 800 cr | Torpedo tube | a heavy torpedo (1,200 kg) and 100 kg of tungsten: the pair of dense masses that make its wave |
| Temporal charge | 1,400 kg | not sold | — | Torpedo tube | a heavy torpedo (1,200 kg) and the device that does the rest; below a 1.7 t heavyweight torpedo |
| Hydrogen | 1 kg | 2 cr | 1 cr | Fusion reactor | gas by weight: a unit is a kilogram |
| Deuterium | 1 kg | not sold | 3 cr | Fusion reactor | likewise |
| Helium-3 | 1 kg | not sold | 6 cr | Fusion reactor | likewise |
| Exotic gas | 1 kg | not sold | 20 cr | Fusion reactor | likewise |
| Hardpoint kit | 1,200 kg | 2,500 cr | 1,250 cr | SYSTEMS op 7 | a prefabricated mount bay: frame ring, rails, power and data trunking (a fighter's weapons bay and racks are about a tonne) |
| Steel plate | 98 kg | 25 cr | 12 cr | repairs, rebuilds | 1 m × 0.5 m × 25 mm of structural steel (7,850 kg/m³) |
| Titanium plate | 55 kg | 150 cr | 75 cr | repairs, rebuilds | the same plate in Ti-6Al-4V (4,430 kg/m³) |
| Durasteel plate | 100 kg | not sold | 200 cr | repairs, rebuilds | the same plate in maraging / armor steel (about 8,000 kg/m³); Vex salvage only |
| Electrum | 10 kg | not sold | 10 cr | electrum plate | native gold and silver, about 15 g/cm³: a piece of 0.7 litres |
| Electrum plate | 75 kg | 600 cr, from ring 6 | 300 cr | repairs, rebuilds | the same plate, a quarter of its weight electrum: 6 g/cm³ |
| Freight crate | 250 kg | not sold | — | planet missions | a loaded pallet box: a 1.2 m × 1 m pallet carries up to about 1.5 t, a mixed load a few hundred kilograms. It belongs to the planet that sent it |

- Cargo lives in **Cargo holds** (10 t each, any section; the Large, Freight and Bulk hold
  16, 24 and 32 t, before upgrades). Capacity counts
  only working holds; when a hold is knocked out, cargo beyond what the rest
  carry is lost (heaviest items first).
- Cargo is bought and sold at a docked Waypoint station (PANEL: the
  client's [y=] Buy and Sell tabs, carts committed with [enter]). Stations
  pay back half the price. Items in the pilot's **Vault** (50 t, on the tab
  of that name at every Waypoint and every station of their own) are not lost with the
  ship or a station; what is in a station's own inventory is lost with the station.
- Cargo is saved with the pilot (`designs.json`) and lost with the ship.
  So is the ship itself between sessions: where it is and its damage
  (DESIGN.md, Credits).
  Commissioning a design with less hold space sells the excess at half
  price.
- A launcher fires from its own magazine (a pod: 4 rounds) until it is
  empty, and pulls one round per 3 s from the hold while the hold has its
  ammo. New ships, respawns and completed patrols come with full magazines;
  the hold is restocked only by buying (later: a synthesizer module).

### Templates

| Template | Layout (F / A / P / S / D / V) | Price | Mass | Gen / draw | Sublight / warp | Turn | Rockets | Armor F/A/P/S/D/V |
|---|---|---|---|---|---|---|---|---|
| **Skiff Patrol** (default) | LASR RCKT / FDRV COOL / ARMR RCS / HOLD ARMR / BRDG / FISN | 7,300 | 166 t | 12 / 11.5 | 0.3c / W2 | 61 | 4 + hold | 8/8/28/28/8/8 |
| Skiff Lancer | LASR LASR / FDRV COOL / ARMR RCS / COOL ARMR / BRDG / FUSN | 8,300 | 167 t | 20 / 12 | 0.3c / W2 | 61 | 0 | 8/8/28/28/8/8 |
| Skiff Courier | LASR SENS / WARP COOL / ARMR RCS / BATT ARMR / BRDG / FUSN | 9,200 | 174 t | 20 / 17 | 0.2c / W6 | 59 | 0 | 8/8/28/28/8/8 |
| Corvette Warden | LASR RCKT RCKT / FDRV FDRV COOL / SHLD ARMR / ARMR ARMR / BRDG RCS / FUSN HOLD | 13,700 | 300 t | 20 / 23 | 0.3c / W3.2 | 45 | 8 + hold | 8/8/28/48/8/8, 40 shield |
| Vex raider (AI) | LASR RCKT / FDRV COOL / ARMR / RCS / BRDG / FISN | — | 155 t | 12 / 11.5 | 0.3c / W2 | 64 | 4 | 5/5/25/5/5/5 |

Patrol is the all-rounder and fits a new pilot's budget with room for a
refit. Lancer trades rockets for a second laser, a second radiator and a big
reactor. Courier is the explorer: warp 3, long sensors and a deep capacitor,
but one gun and a light frame. Warden is the brick: slow to turn, heavy armor,
a shield, two pods (8 rounds ready) fed from a hold, and more draw than its
reactor at full load. "Rockets" is the rounds ready in the magazines; the
hold starts empty (buy rockets at a station).

## 2. Power

Each tick the server works out what every system asks for (PU/s), at its
power level 0–10:

| System | Draw at level 10 |
|---|---|
| Engines | Σ drive nameplate × (0.1 + 0.9 × set speed / sublight rating) while moving, 0 at rest. In warp: × 1.5 × 2^N / 2^max. |
| Shields | 3 per emitter while recharging, 10 % of that while full |
| Sensors | 0.5 (bridge) + 2 per sensor array |
| Weapons | 0.5 per online weapon (standby); lasers also take 4 PU from the capacitor per shot |
| Cooling | 0.5 per radiator |
| RCS | 1 per cluster |
| Life support | 1 (always level 10) |

Supply = Σ generators × (0.25 + 0.75 × health), or 0 while the generator's
section is ≥ 150 heat (scram). Surplus charges the capacitor. A deficit drains
it. A system's effect is its level (engines: sublight speed and warp factor;
shields: recharge rate; sensors: contact range and LONGSCAN radius; weapons:
rate of fire; cooling: radiator capacity; RCS: turn rate above the 25 °/s
base).

### Reactors without fuel

`harvest.py`. Output = rated × gain (+10 % a level of Output), never under a quarter
of the rated output, whatever its damage.

| Reactor | Gain | ×1 | Best |
|---|---|---|---|
| Thermal | √(starlight / Earth's), so 1 / distance | Earth | ×5, inside a star's heat; about ×3 where the autopilot stops |
| Induction | the strongest of: a magnetar (×4 within 60 ls, falling as its flares do), a gas giant (×1.5 to 3.5 radii), a rocky planet of 3,000 km radius or more (×0.5 likewise), both falling with distance^1.5; inside a nebula ×1 | a nebula | ×4 |
| Gravity | √(pull in m/s²) | 1 m/s², about Earth's high orbit | ×5 |

A docked ship's make their rated output at least. The shipyard and the "power
short" warning count the quarter only. They carry what load they can before a
fusion reactor burns gas. Stations fit them too.

### Reactor gas

Fusion reactors and Antimatter cores burn gas (`gas.py`); fission reactors need none and carry
what they can of the load first. Each one that burns gas brings a 100 kg tank, full
of hydrogen on a new ship. Use goes with the power really made, so a ship at
rest burns a quarter of what it does at top warp. An Antimatter core takes twice
the gas for the same power: at its full 32 PU/s a tank of hydrogen lasts it 2.6
hours. Beside fusion reactors it makes its share of the load by their outputs.

| Gas | 1 kg at full output (20 PU/s) | Where | Collecting 1 kg |
|---|---|---|---|
| Hydrogen | 5 min | the L4 and L5 clouds by the Moon; sold at stations | 5 s |
| Deuterium | 8 min | nebulae | 10 s |
| Helium-3 | 12 min | gas giants, up to 3.5 radii (high orbit is at 3) | 15 s |
| Exotic gas | 25 min | the dark cloud in void space | 20 s |

- **Collecting is automatic**, for any ship out of warp in a cloud or by a gas
  giant: the tank first, then the hold. All gas can be sold.
- A full tank of hydrogen lasts 8 hours at full output, 10 for a Lancer at
  warp 2. The poorest gas burns first, and the hold tops the tank up.
- **Out of gas**, a reactor's capacitor feeds off the background radiation:
  7 PU/s, or 11.2 with Efficiency 3. Not enough for everything: the pilot has
  to cut systems. With all but the engines and life support off, the stock
  ships hold warp 1 to 1.4 (1.7 to 2.1 with Efficiency 3).
- Docked ships, ships of pilots who are signed off, practice fights, player
  stations and the server's own ships burn nothing.
- The pilot is warned at 25 % and 10 % of a tank, when it is empty, and when a
  course set needs more gas than there is aboard.

**Power failure.** When demand outruns the generators and the capacitor
together, the ship goes dead in the water (STATUS `flags2` 0x01): every
system but life support is down, the shields collapse, no weapon fires, it
cannot turn or thrust, and a warp bubble collapses to sublight momentum (at
most the sublight rating); it coasts. The generators refill the capacitor
meanwhile, and at 25 % of capacity the systems come back at the levels the
pilot set. So a pilot sheds load before the capacitor runs dry, or after
the restart, or it fails again.

Examples at level 10: a Patrol cruising at 0.3c draws ~12 PU/s against
12. At warp 2 the fusion drive alone wants 12, so the capacitor runs dry in
about 10 s and the ship loses power. Turning sensors, weapons, RCS and
cooling down and easing the factor to 1.5 keeps it running. A
generator at half HP gives 62.5 % output, which is how battle damage makes
pilots pull power back.

## 3. Damage model

Every weapon deals a **damage packet** with three parts. Each interacts with
armor, structure, heat and modules differently. **Shields** come first: the
facet facing the hit soaks the whole packet from its pool until it is empty
(HIT flag 0x08). Each section with an emitter is one facet (its emitters
pool), covering the hits nearest its axis: one emitter covers the whole
ship, two split it in half, up to six. Each facet recharges 2 s after the
last hit at its own emitters' rate (4 points/s for a standard emitter, ×
shield power).

**Which section is hit?** The direction from the target toward the shooter, in
the target's body frame. The dominant axis picks the section; port/starboard
are weighted ×1.15 because the flanks are the largest silhouette. So which
way you face matters: turn your armored bow to the enemy.

### Thermal (lasers): heat first

- Armor reflects 0.5 % per armor point (max 50 %). The rest becomes **heat**
  in that section.
- Armor ablates 0.25 per thermal point.
- Below 5 armor the beam **burns through**: 0.25 structure per thermal point.
- A section above **100 heat** is *overheated*. Its modules stop working
  (guns, drives, RCS there go dark) and it loses 0.2 structure per second per
  heat point over 100. Heat caps at 250.
- Cooling: 3 heat/s passive per section, 15 %/s conduction to the four
  adjacent sections (never to the opposite one), and radiators drain the
  hottest section first (× cooling power).
- Firing your own laser adds 3 heat to its section.

### Explosive (rockets): blast first

- Armor soaks up to 60 % of the blast and loses half of what it soaked.
- The rest is structure damage.
- 20 % of the blast **splashes** onto each of the four adjacent sections
  (same armor rules).
- 0.2 heat per blast point.

### Kinetic (rocket casings now; slugs and rams later)

- Armor stops at most 30 % and loses 0.2 per point. Most of it goes straight
  to structure.

### Structure, modules, keel

- Structure damage in a section also damages the modules there. One random
  module takes 70 % of it and each of the others 17.5 %. Below half HP a
  module works at half efficiency (half fire rate, half turn contribution,
  half engine rating); at 0 it is offline. Generators lose output smoothly
  with HP. The player gets a message for every lost module.
- A section at 0 structure is **breached**: everything in it is lost, and
  further damage there overflows into the **keel**.
- The ship is destroyed when the keel reaches 0 or the bridge is lost.
- A destroyed Cargo hold carrying ammo detonates (30 blast in its section).
- A destroyed Antimatter core always does: 60 blast in its section, and 20 % of it
  in each section next to it. A whole section of a corvette takes
  it; one at half structure is breached and loses everything in it, the bridge too.
- HUD "hull %" = (keel + Σ section structure) / max, so every structural hit
  shows. It reads 0 once the ship is destroyed.

Current weapons:

| Weapon | Packet | Range | Rate | Cost |
|---|---|---|---|---|
| Pulse laser | thermal 20 (≤1.2 km) → 8 (4 km) | 4 km; mounts swivel up to 12° (+ target size) onto the selected target, else aim assist 2.5°; bolt flies 2 km/s | 2/s (÷ weapons power) | 4 PU capacitor, +3 self-heat |
| Rocket | kinetic 8 + explosive 32 | lock 8 km within 30°; 12 s burn, 600 m/s, 90 °/s homing | 1 per pod per 1.5 s; magazine 4, reload 1 per 3 s from the hold | 1 homing rocket (50 cr) |

No weapon fires in warp, and warp needs 1 s after the last shot.

### Alloys

Every part, and the hull frame, is built from an alloy; a new ship is all
steel. `ships.py ALLOYS`. Strength scales a module's hit points and an armor
plate's armor; the three resistances multiply the damage of that kind that
reaches a module (lower is better); density scales the alloy share (20 %) of
the part's mass.

The **hull frame's** alloy (`Design.hull_alloy`) works the same way on the
frame: strength scales every section's structure and the keel, the
resistances scale what structure and keel lose to each kind of damage (the
modules in a struck section are still hit by the damage as it arrived), and
density scales 20 % of the empty frame's mass. A titanium Skiff frame has
52 structure per section and a 91 keel, takes 75 % of laser damage to them,
and weighs 55 t instead of 60.

| Alloy | Strength | Thermal | Kinetic | Explosive | Electric | Density | Real-life basis |
|---|---|---|---|---|---|---|---|
| Steel | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | structural steel: ~400–550 MPa tensile, melts ~1,500 °C |
| Titanium | 1.3 | 0.75 | 0.85 | 0.9 | 0.6 | 0.56 | Ti-6Al-4V: ~900 MPa at 56 % of steel's density; melts ~1,650 °C and holds its strength hotter (best against lasers), a little less tough than steel against blast; a poor conductor and not magnetic (best against electric charge) |
| Durasteel | 1.6 | 1.05 | 0.65 | 0.7 | 1.1 | 1.02 | (fictional) modelled on maraging / armor steel: ~1,900 MPa and very tough (best against slugs and blast), but melts lower (~1,410 °C), so slightly worse against lasers; magnetic, and holds a field |
| Electrum | 1.7 | 0.7 | 0.65 | 0.7 | 0.3 | 0.76 | (fictional) titanium with a skin and veins of gold-silver alloy, the best conductors of heat and charge there are |

**Electric damage** (`combat.Hull.surge`): arc cannons and a magnetar's flares. It
harms nothing. It goes past armor into the modules of the section it hits: all of it
into one of them, 35 % into each of the others, times the module's alloy (above). A
module holds as much charge as it has hit points at full; a tenth of that leaks away
a second. Charged past it, the module is **scrambled**: offline for 4 s, longer the
more it was too much, 8 s at most. It comes back by itself, and nothing scrambles it
again for 6 s. Without its bridge a ship flies on but loses its target lock. A shield
soaks electric damage like any other. Holding against it: steel 1, durasteel 1.45,
titanium 2.2, electrum 5.7 times. The part screen has it as "EMP limit".

**Workshop** (the client's [window] Systems screen when not in a fight;
`workshop.py`, protocol SYSTEMS_OP / SYSTEMS). One job at a time:

- **Repair** a part 1 point per 5 s, paid in plates of its own alloy: a
  repair from nothing to full costs a quarter of a rebuild. The hull row
  (structure and keel) mends 1 point/s for one plate of the frame's alloy
  per 10 × its strength points.
  Docked, the station repairs instead.
- **Rebuild** a part in a better alloy (steel < titanium < durasteel < electrum): 2
  plates per tonne of the part, taken when it starts and refunded if it is
  stopped; 20 s per tonne, 4× faster docked or within 50 km of a station.
  The part keeps working and comes back whole. Refits keep the alloy of
  every part that stays in its slot, and the yard remembers the alloy of one
  that comes off (Upgrades, below); the design (with alloys) is saved.
- **Rebuild the hull frame** in a better alloy: 1 plate per 2 tonnes of the
  empty frame (Skiff 30, Corvette 70), 20 s per tonne (Skiff 20 min,
  Corvette about 47 min; 4× faster at a station). Every section's structure
  and the keel come back whole. A refit to the same frame keeps its alloy;
  a new frame is steel, and the old one is bought back at the usual half of
  its steel price.
- Jobs pause during a fight.

### Upgrades

Docked, the PART screen (SYSTEMS [stat]) upgrades a module's stats, each
up to level 3. A level costs 35 % of the part's price × the level (at least
50 cr) and 15 s of work per tonne of the part × the level at the station
rate. Upgrades are part of the design (`Design.mods`) and stay with the part
through refits that keep it in its slot and through rebuilds in another alloy.
A module that comes off (or moves to another slot, or is sold) leaves its
upgrades and its alloy with the yard, for that pilot: the next part of its
kind they fit, on any ship, gets them back, the most improved first
(`ships.refit_design`, `Kept`). The part itself is still sold and bought at
the usual prices.

| Part | Stats (per level) |
|---|---|
| Energy weapons | damage +10 %, fire rate −10 % cooldown, efficiency −10 % PU/shot and +25 % range (both the full-damage and the maximum distance; three levels' worth at most, also on a station; bosses get none of it), volley +1 |
| Launchers | magazine +1 (a torpedo tube: one level, one more per rank of Advanced Combat), reload −15 %, round speed +15 % (acceleration and homing turn rate too, so a faster round turns as tightly; a torpedo goes from 378 to 548 m/s at level 3). Bosses do without it |
| Shields | pool +15 %, recharge +15 % |
| Engines | thrust +10 %; max warp +0.35 a level (+1.05 in all; warp-capable engines only) |
| Generators | output +10 % |
| Fusion reactor, Antimatter core (ships) | also Efficiency: +10 % out of a kilogram of gas, +20 % out of the background radiation |
| Radiator | cooling +15 % |
| Sensor array | range +15 %, and 2 % more weapon reach; ships only: Intel +1 to a scan, Intel resist +1 against one, Targeting +1 ship locked at once (2 levels: 2, then 3; the best array counts) |
| Auto-repair | repair rate +0.5 / +0.5 / +1 point a second (1.5, 2, 3) |
| Capacitor bank, cargo hold | capacity +20 % |
| RCS cluster | turning +10 % |
| Advanced shields, Advanced emitter | boost: +1 free level (2 levels: +2, then +3 in all) |
| Cloaking device | cloak strength; paid in **stealth points**, 1 a level |

Bridge and armor plates have none (armor improves with its alloy).

The caps are `tech.SHIP_MAX_UPGRADE_LEVELS` (3, ships) and
`tech.BASE_MAX_UPGRADE_LEVELS` (10, a player station's modules; max warp,
a fixed list of steps, is capped by its list). Levels add the same factor
each (a station generator at level 10: output × 2); "less" stats
(cooldown, PU a shot, reload) stop at 25 % of the base (`LESS_FLOOR`).
Station upgrades are paid from the station's pool at the same cost per
level and need no station time.

### Advanced training

Points buy a pilot higher caps and lower prices, on the Refit tab at any station,
once they have docked far enough out (`advanced.py`; DESIGN.md, What a ring opens):

| | Paid in | Rank I, from ring 3 | Rank II, from ring 6 (needs I) |
|---|---|---|---|
| Advanced Defense | diplomacy | 2 points | 4 points |
| Advanced Combat | combat | 2 points | 4 points |

Each rank adds **2 levels** to the caps above (4 in all: ships 7, player
stations 14) and takes **15 %** off. Defense: every shield's stats and a sensor
array's Intel resist, and the price of shields and of those upgrades. Combat: every weapon's stats and a sensor
array's Intel, and the price of rounds and of those upgrades (not of the weapons). A "less" stat gets
only the levels that still change it (reload stops at 5 on a ship).

### Cloaking

ACTION 15 ([alpha] on the tactical map) turns the cloaking device on or off
(`cloak.py`). A cloaked ship is never **seen**: not in a view, a battle film or
on the website's map. It may still be **found**: every 8 s each ship in range
tries its sensors against the cloak. If they win, that ship alone has it on its
sensors (to lock, follow and shoot at, still not to see) until the next try.

- One plain sensor array never finds a cloak; upgraded arrays do sometimes,
  two fully upgraded ones mostly (at most 90 %). Each cloak level helps.
- Firing drops the cloak; it is back 6 s after the last shot.
- It needs 25 % of the device's hit points and power, and does not work in
  warp or docked.
- The blueprint comes from the Umbra (below).

### The QI Drive

ACTION 16 ([alpha] on the sector chart or the galaxy map) puts the ship at the
mark of its course at once, wherever on the map that is (`qi.py`): a body, a
station, a sector's centre.

- It lands at random within 1,000 km of the mark; its three Precision upgrades
  make that 500, 200 and 50 km. Never inside a body.
- A jump takes 300 PU out of the capacitor in one go. A stock ship stores far
  less, so it needs about three upgraded capacitor banks too.
- Guns have to have been cold for 3 s. A gravity well does not matter.
- It is no engine: the ship still needs one.
- The blueprint comes from the Relic's Custodian (below).

### Advanced shields and emitters

Two modules (`tech.Amplifier`) that work as free upgrade levels: **Advanced shields**
as 1 more level of pool and recharge on every shield aboard, the **Advanced emitter**
as 1 more of damage, fire rate, efficiency and volley on every energy weapon (not
launchers). Upgraded twice, they give 2, then 3.

- The free levels come on top of the paid ones and go past the top level. Two limits
  stay: "less" stats stop at 25 % (`LESS_FLOOR`), and efficiency adds range for three
  levels at most.
- The best one of a kind counts; a second adds nothing.
- It works while it is online. Destroyed or scrambled, the levels are gone until it is
  back (`Hull.amplify`).
- 3 PU/s, off the power share of what it feeds (shields or weapons).
- Masses: Advanced shields (10 t) are a shield emitter's coils (8 t) and a quarter as
  much again in control gear; the Advanced emitter (11 t) is a pulse-forming network
  with its cooled bus bars, as heavy as a beam laser.
- Any ship can fit them, and so can a starbase (for a pilot who has unlocked them), on
  top of its 1.5 times (1.75 with Advanced starbases). The blueprints come with the heavy ships and are the buyer's
  alone (`ships.PERSONAL`): the Refit tab of a Waypoint or their own station unlocks
  the part for them, never for others, and pays nothing. Lost with the ship if it is
  not unlocked first; buying the ship again (from another) brings it back.

### Auto-repair

`repair.py`. It mends damaged modules one at a time, the worst off first and
then until that one is whole: 1 point a second, 1.5, 2 and 3 with its three
upgrades. Each point takes 1 PU from the capacitor, and it leaves the last 10 %
of the charge alone. It works in a fight, and brings a knocked-out module back
("Auto-repair: beam laser back online."), but not itself; it stops docked and
in a power failure. Several add up. Hull and armor stay the workshop's. It is
sold to pilots who have docked in ring 1; a ship that has one keeps it anywhere.
All three bosses carry one at level 3.

### Electrum

`electrum.py`. A mineral that only gathers near strong magnetic fields: magnetars and
black holes, those adrift between sectors too. (The map has no pulsars; one would be
another line there.) A ship out of warp within 1.5 times the distance the autopilot
stops at takes a 10 kg piece into its hold every 15 s, by itself. Four pieces and two
titanium plates make an **electrum plate**, the best alloy there is. It is sold only
to pilots who have docked in ring 6; before that it takes a Fabricator.

### The Fabricator

A starbase's factory (`fabricator.py`; how it is run: DESIGN.md). A batch takes its
price in time, at 0.5 cr a second:

| Makes | From | Time |
|---|---|---|
| Titanium plate | 3 steel | 5 min |
| Durasteel plate | 8 steel | 13 min |
| Electrum plate | 2 titanium, 4 electrum | 20 min |
| 3 darts | 1 steel | 1.5 min |
| 2 salvo rockets | 1 steel | 1.3 min |
| Homing rocket | 1 steel | 1.7 min |
| Torpedo | 2 titanium, 4 steel | 13 min |
| Heavy torpedo | 4 titanium, 10 steel | 32 min |
| Grav torpedo | 4 titanium, 20 steel | 53 min |
| Temporal charge | 4 electrum plates, 12 steel | 80 min |
| Hardpoint kit | 10 titanium, 20 steel | 83 min |
| 20 kg hydrogen, 8 deuterium, 4 helium-3 or 1 exotic gas | 1 steel | 1.2 to 1.6 min |

The materials weigh at least what comes out, and (electrum's goods aside) cost at least
what a station pays for it, so steel does not turn into credits by itself.

### Scanning a ship

[math] scans the locked ship (`intel.py`), within 100 km. It is a roll:

    d20 + reading  against  10 + guard

| | |
|---|---|
| reading (who scans) | best working sensor array: 2 + its Intel levels; each further array +1 |
| guard (who is scanned) | best working array: 2 + its Intel resist levels; each further array +1; a boss +5; another hostile +2 for each level above 1, at most +4 |

Both are scaled by an array's health and the sensors' power. A 20 always works, a 1
never. **Failed**: the ship turns hostile, and cannot be scanned again for 20 s.
**Worked**: a 25 % chance that it noticed, and turns hostile. From then on [math] opens what is
known of it, kept up to date for as long as it is in the sector: hull, the shield
over each section, and every module's place, state, alloy and upgrades. A pilot
who notices is told who it was, sees them as hostile for 60 s (PvP on), and
can fire at them in that time without it counting as unprovoked. Stations cannot be scanned.

### Sensors and aim

A working sensor array lets a ship's weapons reach further: 5 %, and 2 % more
for each of its Range levels (11 % at level 3), times its health and the sensor
power level; several add up to 15 % at most (`tech.py AIM_MAX`). It
stretches the full-damage and the maximum distance of energy weapons and the
lock range of launchers. Bosses' own guns get none of it.

### Temporal charges

The Time-shifters' torpedo (`temporal.py`, `endgame.py`).
40 kinetic + 320 explosive, always. If it damaged modules, 25 % chance that one
of the ship's upgrades goes back a level, for good (at most 3 a fight, never in
practice). 3 % chance that the ship turns up 5 to 20 km away. Their bases, under
attack, have a 25 % chance every 10 s to get 10 % of their hull back.

### Hardpoints

A **hardpoint kit** (2,500 cr, 1.2 t, MARKET "Upgrades") fitted in the
workshop (SYSTEMS op 7, docked or near a station, 60 s there; the client
orders it from the refit shipyard, [alpha] and a section, and shows the time
left there, not on Systems; [alpha] [del] stops it) adds one slot
to a section, up to 4 (5 on a heavy ship). It also takes plates of the frame's alloy: 25 % of
a frame rebuild's, at least 2 (a Skiff 8, a Corvette 18, a Heavy Cruiser 22, a Heavy Corvette 42). Each hardpoint
adds 1.2 t to the frame. The new slot is empty until a refit fills it; the
hardpoints stay with the frame through refits (`Design.extra`).

### The workshop queue

Repairs, rebuilds, upgrades and hardpoints queue (6 jobs) and run one at a
time in the background (a refit ends them, except for hardpoints on the same
frame); each start, pause and finish is a console message.
A job that has to wait for a dock (upgrade) or a station (hardpoint) lets
the first one that doesn't go ahead. A repair's plate, once taken, stays
credited to that part: switching jobs never loses it.

The queue is saved with the ship. Signed off **at a dock** (a Waypoint or a
player station), the work goes on at the station rate: at the next sign-in
the time away is credited, job by job in order, the shipyard shows the
result and the console lists what was finished. Signed off anywhere else,
the queue waits as it was. If the ship itself cannot come back (another
design is launched), the jobs end and what they took is given back.

### Repair

Docked at a Waypoint station ([y=] within the ring + 600 m; the ship slows
to 30 m/s first): 20 % of everything a second, capacitor and shields refilled. Ammo is
bought, not refilled.
Respawn after 3 s at the nearest station with a fully repaired ship, free.

## 4. Balance (headless, `tools/balance.py --seeds 10`)

A scripted pilot that keeps its nose on the nearest Vex, holds 150 m/s beyond
1.2 km and 60 m/s inside, and fires when aligned (rockets beyond 2.5 km,
lasers inside), against the Vex AI. Skill 0.6 means the pilot steers on only
60 % of ticks.

| Matchup (skill 1.0) | Patrol | Lancer | Courier | Warden |
|---|---|---|---|---|
| 1 v 1, win rate | 9/10 | 10/10 | 9/10 | 10/10 |
| 1 v 1, time to kill | ~15 s | ~19 s | ~40 s | ~11 s |
| 1 v 1, structure left | 87 % | 82 % | 70 % | 96 % |
| 1 v 2, wins / losses / draws | 0 / 9 / 1 | 3 / 7 / 0 | 0 / 10 / 0 | 4 / 5 / 1 |

(Re-run after the dogfighting Vex AI and leading, dodgeable bolts.)

Those are level-1.0 Vex (Venus, Mars). The alpha world's posts scale them
(`--level`, see DESIGN.md "The alpha world"); a Skiff Patrol, 6 seeds:

| Vex level | 1 v 1 wins | 1 v 2 wins (skill 1.0 / 0.6) |
|---|---|---|
| 0.4 (Moon) | 6/6, ~7 s, no damage | 6/6 / 6/6, 84–90 % structure left |
| 1.0 (Mars) | 6/6, ~13 s | 0/6 / 2/6 |
| 1.8 (Jupiter) | 4/6 / 5/6, 40–75 s | 1/6 / 0/6 |

Reading it:

- 1 v 1 is comfortably won by every template; the Vex are a skirmish threat,
  not a duel threat. That's intended for the first sectors.
- Two Vex now beat a lone Skiff most of the time, and the Warden only breaks
  even: they circle and take turns, so one is usually on the pilot's tail
  while the other is in front. Damage taken grows
  roughly with the square of the enemy count, and the scripted pilot never
  evades, never manages power and never uses terrain. Real pilots should do
  better. Groups of two or more are meant for wingmen.
- Lasers are capacitor-bound (4 PU a shot against a 40 PU Skiff capacitor)
  and a turning target spreads heat over several sections, so the
  laser-only Lancer and Courier win slowly. The knobs are `LASER_ENERGY`,
  frame capacitors, and `HEAT_BASE_DISSIPATION`.
- Training and practice drones are Vex raiders made easy to follow by eye:
  - They fire lasers at half rate and never fire rockets.
  - They fly at 50 % speed and turn at 50 % rate, slower than any stock ship.
  - They evade half as often, and leave time for human reaction: each jink
    leg lasts 1.5 s instead of 0.7 s, and 6 s pass between evasions instead
    of 3 s.
  - A pilot turning at full rate toward where a drone was 0.3 s earlier (a
    human reaction delay) keeps it on screen 99.7 % of the time. It sweeps
    across the view at 12°/s at the 90th percentile (a full Vex: 30°/s, even
    with no delay). Its closest pass per fight averages 170 m (full Vex: 50 m).
- Fights are fought at kilometres: a Vex circles at ~2.5 km and extends to
  ~4.5 km, and lasers reach 3–6 km (full damage inside 0.9–2.5 km).
- Headless duels with a bot pilot (a laggy screen and a coarse deadband,
  flying a Skiff Patrol at 150 m/s) against one full Vex: pilot 1, Vex 2,
  time 5 over 8 seeds of 120 s. They stand ~1.2–2 km apart on average, the
  Vex circling the pilot 400–1200°. Against a training drone the bot wins
  in 43–55 s.

**Vex bosses** (the solar system only; `sim.py BOSSES`). Two one-off Vex,
each with its own frame (not in the shipyard) and the raider's shape,
bigger and recoloured:

| Boss | Where | Frame | Guns | Defence | Toughness | Bounty |
|---|---|---|---|---|---|---|
| Vex Champion | Pluto's high orbit (wakes as a pilot nears it) | Vex champion, 36 m, gold | 2 beam lasers and a torpedo tube with **one torpedo** (no spares) fore, a burst laser each side, a beam laser aft; lasers upgraded 3 levels, firing every 2.8 s | light shield, armour 1 plate each side, a level-3 auto-repair; bridge not fatal | hull and heat × 4 | 5,000 cr + steel/titanium/durasteel plates + **Advanced drive** blueprint |
| Vex Corona | in orbit around the Sun, out of sight of the first pilot within 183 ls (the autopilot stops at 166; Mercury, at 193, is left alone) | Vex corona, 60 m, white-hot | 2 **solar pulses** and a rocket pod (7 rounds, no spares) fore, a solar pulse dorsal and one aft, a burst laser each side | 2 heavy shields (port and starboard facets), titanium hull, a level-3 auto-repair; bridge not fatal | hull and heat × 5 | 20,000 cr + titanium/durasteel plates + **Corona drive** and **Solar pulse** blueprints |

**Void space** (`void.py`): one sector in each ring, without a star or a
Waypoint, where a third of all sensor readings fail (ERR). A pilot who stays
out of warp there is hunted by cloaked **Shades** (a raider's hull with a
disruptor and a pulse laser), in waves of 1–2, 2–3, 3–4 and 4–5, then by the
**Umbra** (a champion's hull, 3 disruptors, 2 burst lasers, one torpedo, a
shield, a level-3 auto-repair, hull and heat × 4) with 5 more. They show only while they fire. The
Umbra pays 12,000 cr (and 25 % more per ring, below), plates, the **Cloaking device** blueprint, from ring 2
outward the **Slipstream drive** blueprint too (`void.DROP_RING`), and, once in
each void sector, 5 stealth points. Then the sector is quiet for 30 min; left
empty for 5 min, it starts over.

**Magnetars** (`magnetar.py`): one sector in each ring (not in rings that were
open before there were any: world.json `magnetar_from`), without a Waypoint: a dead star
about 12 km across, burnt worlds, rubble. Every 45 s it **flares**; pilots are warned
8 s ahead. A flare is electric damage: 90 within 60 ls of the star, then less with the
square root of the distance (45 at 240 ls, 22 at 960, 11 at 3,800), nothing past
about 19,000. The shield facing the star takes it first; what is left goes into
every module on that side, and half of it into all the others. Behind a planet
there is none, nor in warp or docked. A pilot who stays out of warp there is hunted
by **Magnars** (a raider's hull with an arc cannon, a pulse laser and a shield), in waves
of 1, 2 and 2–3, then by the **Magnar Dynamo** with one more: the Corona's hull in titanium with
3 arc cannons, a pulse laser, 2 burst lasers, one torpedo, 3 shields and a level-3
auto-repair; hull and heat × 3.5. Its arcs carry 4 times the charge, half of it past
shields, and leap on into every other section at 40 % (`Boss.surge`). Flares do nothing
to any of them, and give the Dynamo 35 % of its shields back. It pays 14,000 cr (more
with strength, and 25 % more per ring), plates and the **Arc cannon** and **Fabricator** blueprints; then the
sector is quiet for 30 min. In simulated fights a lone Warden with level-3 guns loses, in 25 s
in steel and nearly 90 s in titanium; three win or hold out.

**Black holes** (`singularity.py`): one sector in each ring (not in rings that were
open before there were any: world.json `singular_from`), without a Waypoint, round a
black hole ("Singularity"): 55 % of them 5–50 suns, 25 % 100–5,000, 20 % supermassive, 100,000–110,000 suns
(more, and its gravity well would fill the sector). Of a supermassive one there is
one warning, when a pilot comes in: "Command indicates that the event horizon of this
singularity is closer than we think. Proceed with caution." What it feeds on is random
(`galaxy.hole_look`): 0–3 gas clouds, which make its disc brighter, and how hot that is. The
radiation of a hot one heats ships as starlight does, as far as 0.5 or 0.9 radii of its gravity
well. **Gamma-ray bursts** come 30 to 110 s apart, with 10 s of warning: 60 thermal within
half a well's radius, then less with the square root of the distance; the shield facing
the hole takes it first, and behind a planet, in warp or docked there is none. A pilot who stays out of
warp there is hunted by **Baryx** (a raider's hull with a beam laser, a shield and one grav torpedo;
damage × 0.6), in waves of 1, 2 and 2–3, then by the **Baryx Maw** with one more: the
Corona's hull in titanium with 3 disruptors, a plasma cannon, 2 burst lasers, a torpedo tube
(4 grav torpedoes in all), 3 shields and a level-3 auto-repair; hull and heat × 7, damage × 0.7.
It aims for drives and reactors (`Boss.aim`), and each shot does 0.7 of its damage to one of them
besides, whatever is in the way (`Boss.bite`). A pilot without a drive or without
anything that makes power it leaves alone: it and its Baryx turn away, and the ship falls into the hole within
75 s, unless a drive and power come back or the Maw is destroyed. Radiation, bursts and tides do nothing to any of them.
It pays 15,000 cr (more with strength, and 25 % more per ring), plates and the **Grav torpedo** blueprint;
then the sector is quiet for 30 min. In simulated fights in ring 1 a lone Corvette with every
upgrade at level 3 beats the Maw one time in three, two of them nearly always; three Wardens with level-3 guns
mostly end up in the hole.

**The Relic** (`relic.py`): one sector of ring 9 has a machine the size of a moon,
and the last conventional boss. The **Relic Custodian** (the Corona's hull in
durasteel: 3 disruptors, a beam laser, 2 plasma cannons, a torpedo tube, 3 heavy
shields, a level-3 auto-repair; hull and heat × 11, damage + 20 %, both on top of
the ring's) wakes 2 **Sentinels** when the fight starts and one more every 90 s, at
most 3 at a time. While one flies, it feeds the Custodian 5 % of its shields a
second, so they go first. It pays 40,000 cr × 3.25, the **QI Drive** blueprint and,
once in a pilot's life, 5 combat points to all who damaged it. Its first end starts
the invasion.

**The Time-shifters** (`endgame.py`) hold 5 sectors of ring 10, which opens 7 days
after the Custodian's end. (Growing older never opens it.)

- Each has a **base**, a pilots' station with every slot full (2 fusion reactors, 3
  heavy shields, 3 disruptors, 2 plasma cannons, capacitor, sensors), hull × 0.8, damage × 0.35. It
  has 200,000 cr, half of it for whoever breaks it.
- **It is a war of resources** (`fleet.py`). Once a day each of their bases that stands,
  one they took included, brings 10,000 cr: first for repairs, then for ships. They hold
  at most a day and a half's income, in ships and credits together. What is destroyed is
  gone until the next supply:

  | Ship | Price | Hull × | Damage × | Speed × | Armed with | Breaks off below |
  |---|---|---|---|---|---|---|
  | **Flicker**, fast | 4,000 | 1.5 (raider) | 0.4 | 1.5 | disruptor, pulse laser | 60 % |
  | **Paradox**, offense | 8,000 | 1.2 (champion) | 0.5 | 1 | 2 disruptors, plasma cannon, temporal charges (3) | 50 % |
  | **Monolith**, tank | 10,000 | 2.2 (champion) | 0.4 | 0.7 | disruptor, temporal charges (2), 3 heavy shields, auto-repair | 40 % |

- One hurt that much (keel, bridge or hull as a whole) stops shooting, runs, and is gone
  20 s later. It needs up to 10 h in the yard and up to 40 % of its price.
- Pilots in such a sector are swarmed by ships of the fleet: 10 s after they come in, and
  45 s after the last of a swarm is gone, up to as many as they have bases, until none is left.
- 12 h after the ring opens, and every 6–12 h from then on, 50 to 75 % of the ships that are
  ready (2 to 6) go for a pilots' station, which everybody hears 15 min before. They reach
  ring 6, and one ring further in for each station they have taken; never Home. After an
  hour they give up. A station that falls is theirs in 30 min unless the raiders there
  are destroyed: a base more (hull × 0.7, 60,000 cr), so more credits every day.
- **Allies**: a pilot with a treaty (DESIGN.md, "The end of the map") has that sector's
  boss along, as strong as it is as a foe: Champion, Corona, Custodian, or that void
  sector's Umbra. One per treaty, and all of them fly. Enemies and bases shoot at them too.
- With the first five bases gone the rest collapse and it is over: 3 combat points,
  once, to everyone who damaged one.

Simulated with fully upgraded Corvettes (5 fights each), the wins: Custodian 0 of 5
with 1 or 2 ships, 2 with 3, 4 with 4. One against one: a Flicker 3 of 5, a Paradox 2, a
Monolith 1. Three against two Flickers, a Paradox and a Monolith: 4. A raid with
nobody there: a bare station falls 5 of 5, a middling one (2 shields, 3 guns) 2, one built
like a base 0; with two pilots there the middling one always held. A base with no ships left
to guard it: 0 with 3 or 4, 5 with 5 (4 Heavy Corvettes: 4 of 5); with its whole fleet, 0 with 5.
Three days of raids: undefended, 1 to 4 of 7 stations fall and the fleet stays at its
most; with 3 or 4 pilots at every raid who also strike back once a day, none falls and the
fleet shrinks to between 1 and 9 ships.

**Ghosts** (`wake.py`) live in the space between two sectors, within 1,000 ls of
the border. A ship that crosses it at warp, however fast, has a 25 % chance of
picking one up, which comes 1–6 s later unless the ship has left warp. It slips into the ship's wake and stays there, 1.5–2.4 km behind however the
ship turns, swaying from side to side, and fires at the stern in bursts of
6 s, 5 s apart (a raider's hull with a beam laser, a pulse laser and a warp
drive). The two share a warp field, so weapons work between them, but only what
bears aft reaches it. It is locked as it arrives, so an aft weapon only has to be
selected and fired. The hull is 2 × its place's level (below); the bounty
follows. It keeps up to warp 12 in ring 1 and 0.5 more for each ring out (16 in
ring 9). No single drive beats that, nor three stock ones (10.45 at most); a
corvette with two or three upgraded Corona drives (14, 19.25) can.

- Leave warp yourself and it loses you. Warp on within 90 s and it is back in
  6 s, as damaged as it was.
- Shot out of warp (drive or power gone), you have it alongside, and it fights
  on like a raider.
- Break its drive, or outrun it, and it falls behind (no bounty).

**How strong an enemy is** depends on where it is (`galaxy.danger`). At Home the
Vex go from 0.4 at the Moon to 3.0 at Pluto (`VEX_POSTS`). In every other sector
it is the other way round, hardest at the centre, and each ring is a step up:

| | Hull, bounty and salvage | Damage dealt |
|---|---|---|
| ring *r*, at the sector's edge | 1 + 0.5 *r* | 1 + 0.15 *r* |
| at its centre | × 1.5 | + 0.10 |

Every bounty (bosses too) and every patrol also pays 25 % more for each ring out
(`sim.py RING_PAY`): × 1.25 in ring 1, × 1.5 in ring 2, × 3.25 in ring 9.
Ring 1 is 1.5–2.25, ring 2 2.0–3.0, ring 3 2.5–3.75. The Umbra's × 4 is at
ring 1's edge and grows in the same proportion.

**Adrift between sectors** (`Galaxy._strays`): one border in five has a rogue
planet (35 %), comet (30 %), asteroid (25 %) or black hole of 3–10 solar masses
(10 %) near its middle, 350–800 ls from the border. They have the gravity their
mass gives them, so they can pull a ship out of warp.

**Sensors** (`sensors.py`) know nothing of a sector until the pilot has entered
it; from then on it is on their charts for good. On entering one whose hostiles
are more than 1.5 × the ship's tech level the pilot is warned. A tech level is
sqrt(damage per second × damage it can take) against a plain Vex raider's (a
Skiff Patrol is 1.0, a Corvette Warden 1.5), times how many come at once.

**Blueprints** go to the pilot who destroys the boss (`Boss.drops`), unless one
is aboard already or shared with everyone. They take no hold space, are saved
with the pilot, and are lost if the ship is. The pilot hands them in, one by
one, in the station's Refit tab (`Sim.redeem_blueprint`):

- at a station they *own* (being a member is not enough): the part is in their
  shipyard from then on, at any station, and in nobody else's;
- at a Waypoint: the part is in **every** pilot's shipyard for good
  (`shared.json` in the data dir), and the one who brought it gets **10,000 cr
  and 1 diplomacy point**. That happens once a blueprint: from then on the boss
  no longer drops it, and other copies aboard are worth nothing.

The two that come with the heavy ships are the exception: the pilot's alone at
either place, with no pay.

The part itself is still bought like any other. A pilot who has unlocked one for
themself can win another and share it.

**Every boss gives combat points** to each pilot who damaged it, once: the Champion 1,
the Corona 2, the Relic Custodian 5. The Umbra, the Magnar Dynamo and the Baryx Maw, whose
hulls grow with the ring, give 2 in rings 1 to 3, 3 in rings 4 to 6 and 4 in rings 7 to 9,
once in each of their sectors.

**The Corona leads the fight into the Sun** (`sim.py _boss_wakes`), where its
pulses are strongest. Dogfight speeds would take days, so its wake does it:
while a pilot it fights is within 8 km, everything within 30 km (ships, shots) is
carried sunward together at 0.3c, about 45 ls in a typical fight. Nothing
changes between them. It stops at 80 ls, outside the Sun's gravity well, so warp
always works; warping out, or opening the range past 8 km, ends it. Pilots are
warned when it starts.

Bosses never stop to look: they attack the first pilot they see, and never
withdraw. Unlike other Vex, a boss fires every gun that bears, not only the
nose (`sim.py _boss_fire`), so with its tail gun there is no blind side to
sit in. Toughness scales the hull and how slowly it
heats (`Hull.heat_soak`), and losing the bridge doesn't kill it
(`HullFrame.bridge_fatal`). It comes back 30 min after it is destroyed, and
every pilot hears who did it. Headless fights (`Boss.gun_cd` scales the gun
cooldowns) against bots in Corvette Wardens with upgraded weapons, engaged
in ATK Z80 and firing at will, 12 seeds each (the wing: 8):

- Champion vs 1 Warden: pilot 8, boss 4; about 40 s of contact.
- Corona vs 1 Warden with its one radiator: pilot 6, boss 6. With three upgraded
  radiators (in place of three armor plates): pilot 10, boss 2.
- Corona vs 2 Wardens (guns only): pilots 8 of 8, in about 2 minutes.
- A stock Warden that only flies straight lasts 7–38 s from the first hit
  against the Champion, 21–62 s against the Corona (mostly lost to heat).

The bots never lose the target or look away: expect people to do worse.

Tuning knobs, all in one place each: part table (`ships.py PARTS`), engines
(`ENGINES`), frames (`FRAMES`), economy (`START_CREDITS`, `REFUND_RATE`,
`sim.py BOUNTY`, `MISSION_PAY`), power draw (`sim.py *_DRAW`, `GEN_FLOOR`),
weapon constants (`sim.py LASER_*`, `ROCKET_*`, `VEX_*`), bosses (`sim.py BOSSES`), damage constants
(`combat.py` top).

## 5. Open questions for review

1. **Refit location**: today only in the pre-launch shipyard. Should docking
   at any Waypoint station open the shipyard (and spend credits there)?
2. **Credit sinks**: ammo now costs credits; repairs are still free. Charge
   for repairs too, or keep insurance generous while the game is small?
3. **Firing arcs**: weapons fire along the nose only. Should port/starboard
   mounts get side arcs (turrets later), giving a reason to place guns there?
4. **Generator crits**: should a reactor breach have its own effect
   (explosion), like a cargo hold full of rockets?
