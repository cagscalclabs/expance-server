# ExpanCE — game design

ExpanCE is a multiplayer space game for the TI-84 Plus CE. You fly a ship of
your own design on the edge of charted space. You run patrols against **Vex**
raiders, cross sectors at sublight or warp, and dock at **Waypoint stations**
to repair and rearm. The server is authoritative and does the heavy lifting,
including 3-D projection. The calculator draws what it is sent and sends
inputs.

All names, factions and terms here are original to ExpanCE.

Ship design, power, damage and balance: see **SHIPS.md**. Wire format:
**PROTOCOL.md** (1.3).

## Factions

| Faction | Role | Notes |
|---|---|---|
| Players | pilots | each flies a ship built in the shipyard |
| Vex | hostile | raiders; garrison planets and asteroid fields, respawn slowly |
| Free traders | neutral (contact kind 3) | reserved, not spawned yet |
| Waypoints | unaligned | the server's stations: everyone docks, no combat within 20 km |

## The galaxy

- **256 × 256 sectors**, generated lazily and deterministically from a 32-bit
  seed (`--seed`), so a seed is a shareable map.
- **Space is continuous.** A sector is a chart tile of **65,536 light-seconds**
  on each side: ±32,768 ls from its centre, the full `int16_t` range at
  1 unit = 1 light-second. Flying past an edge moves you into the
  neighbouring sector (EVENT 4 + a fresh SECTOR). Only the galactic rim
  stops you. The z extent is ±32,768 ls as well.
- The server simulates in metres relative to each entity's sector centre and
  computes every relative vector with the sector offset. No galaxy-wide float
  coordinate exists, so precision does not degrade far from home.
- Bodies per sector (≤ 32): a star at the centre (60 % of sectors), 0–4
  planets on 60–4000 ls orbits, a Waypoint station in high orbit (3 planet
  radii) around a planet, 0–2 asteroid fields, and sometimes a nebula. Every
  4 × 4 block of sectors has at least one station.
- **Stars** are as hot as their size makes them, and that is their colour: red
  dwarfs below 3,700 K, then orange, yellow (like the Sun), white and, over
  7,500 K, blue ones. About a quarter are something else (`galaxy.ODD_STARS`): **white
  dwarfs** (12 %; as small as a planet, 14,000 K, and faint: a ship can go close),
  **red giants** (8 %; 14 to 34 Suns across, their heat reaches some 1,000 to 2,000 ls)
  and **blue giants** (6 %; their heat reaches up to 4,500 ls). The chart
  names them. A map from before there were odd ones has them only in the rings
  that open later (world.json `odd_from`): no star changes under a station.
- **Beyond Home** the alpha world's ordinary and Waypoint sectors are dealt by
  `systems.py` instead, as nature has them (rings from world.json `systems_from` on; the ones
  open before it stay as they were). The core is a star (86 %), a planet with no sun (12 %),
  a black hole (1 %) or a pulsar (1 %). Star kinds follow a census of the Sun's neighbours: 72 % red
  dwarfs, 12.5 % orange, 6.5 % yellow, 5.7 % white dwarfs, 2 % white, 0.8 % blue, giants 0.5 %.
  `systems.KINDS` has what each brings: 0 to 4 planets for nine in ten, gas giants only from the snow line
  out (3 % of red dwarfs have one like Jupiter, 14 % of yellow stars), company for 26 % of red
  dwarfs and 68 % of blue stars, and 2 % in a cluster of 4 to 6 young stars. Planets circle a
  close pair from 3.5 times its distance, or one star of a wide pair out to a quarter of it.
  Moons lie well inside their planet's Hill sphere. Two in five systems have a Vex post (`danger()` strong), one in
  eight of those a second, never within 100 ls of a Waypoint. Bent for the game: nothing circles
  in a star's well or heat, belts are commoner than known, and cluster stars stand still.
  The magnetar's and the black hole's sectors follow the same rules (`generate_core`), the core always
  body 0 at rest in the middle, with at least one planet to hide behind. A magnetar has 1 to 3 burnt
  worlds, its debris and its cloud, and seldom (12 %) another star. Half the holes up to 50
  Suns have company, and feed on it if it is close. Round heavier ones circles a swarm of up to five stars,
  some with planets; round a supermassive one all of it lies just outside the gravity well.
- About 2 % of sectors that would have a star have a **black hole** instead
  (5–30 solar masses, an event horizon of 15–90 km). Their planets
  are pushed out past the reach of its tides and its gravity well. What falls into a
  hole decides its look (`galaxy.hole_look`, `defaults.hole`): from a thin ring to a bright,
  bent disc, a tenth of its well across. Each ring outward has one sector built round one, of any size
  (`singularity.py`; SHIPS.md, "Black holes").
- Sector (128,128) is **Home**: a station on Planet 1 (200 ls out), a Vex
  post of up to two at Planet 2 (~190 ls from the station), a gas giant at
  900 ls, and a small asteroid field 0.45 ls from the station.

### The alpha world (`--world alpha`, the default)

A small world for testing combat with other people: **one sector** (Home,
128,128; the rim stops you at its edges), PvP on.

- **The solar system**: the Sun at the sector centre; Mercury to Pluto (and
  Ceres) on their real orbits (J2000 mean elements, circular, inclined),
  where they are on the date the server starts (see *Moving bodies*); the main belt; the larger
  moons (the Moon, Phobos, Deimos, the Galilean moons, Titan, Triton).
  Every body has its name on the wire (SECTOR), so the map says "Mars", not
  "Planet 8".
- **Earth** (6,371 km), the **Waypoint** station in high orbit over it (3
  Earth radii), the **Moon** (1,737 km) at its real 384,400 km, dust clouds
  at the Earth–Moon L4 and L5 points.
- **Vex** posts get stronger the further out they are. A post's *level*
  scales each Vex's hull (structure, armor, keel, part hit points); a Vex
  below level 1 also carries fewer rockets (level × 4, at least 1); bounty
  and salvage plates scale with it (durasteel chance × level, at most 50%).

  | post | Vex | level |
  |---|---|---|
  | Moon | 2 | 0.4 |
  | Earth–Moon L4, L5 | 2 each | 0.55 |
  | Venus, Mars | 2, 3 | 1.0 |
  | Mercury | 3 | 1.3 |
  | Main belt | 3 | 1.5 |
  | Jupiter, Saturn, Uranus, Neptune, Pluto | 3 each | 1.8, 2.1, 2.4, 2.7, 3.0 |

  All are more than 300,000 km from the station. A destroyed Vex respawns
  at its post 90 s later, once no player is within 100 km of it. One drawn
  far from its post is back there once no pilot is near it or the post.
- **PvP**: players are hostile to each other (lasers gimbal on, rockets lock
  on), outside the Waypoint's no-combat zone (below).
- `--world galaxy` is the full generated galaxy (PvE only).

Scale constants are deliberately in one place each, so they are easy to
change: `galaxy.LS` / `galaxy.SECTOR_HALF_LS` (unit and sector size) and
`protocol.GALAXY_SIZE` (grid).

### Moving bodies

Everything is in orbit (`physics.py` has the constants: G, the solar mass
and luminosity, densities).

- **Masses.** Alpha bodies have their real masses. In generated sectors a
  star's mass follows its radius (M ∝ R^1.25) and its light its mass
  (L ∝ M^3.5); a planet's mass is its volume × a rocky or gas density.
- **Orbits on rails.** Each body moves in a circle around its parent (a
  planet around the star, a moon around its planet) at the rate gravity
  gives, sqrt(G(M+m)/a³): Earth at 29.8 km/s, the Moon at 1 km/s around it.
  There is no n-body simulation; rails are exact and cost nothing.
- **Dated.** The server places the bodies where they are on the date it
  starts and they move on from there, so after the nightly restart they are
  a day further round (Earth about 2.6 million km).
- **Stations and the near-station fields** keep a fixed place beside their
  planet and move with it. Generated stations sit where the planet's pull is
  at most 2 m/s².
- **Frames.** A ship, bolt, rocket, effect or Vex post near a moving body
  rides along with it (its *frame*: the innermost moving body whose sphere
  of influence, at least 4.5 radii, holds it). Speeds are relative to that
  frame, so a ship parked by Earth stays by Earth and a dogfight there plays
  as if Earth were still. A ship keeps its frame until it flies into
  another; frames never change a ship's velocity.
- The chart (SECTOR) is sent again every 30 s with the bodies where they are
  now. Saved ships remember the body they were beside and come back beside
  it.
- Starless sectors have nothing to orbit; they stay still.

### Gravity

- Every massive body pulls with **G·M/r²** (the pull of the body a ship
  rides with is the frame's own and cancels out; what is left is the tidal
  difference, plus every other body's pull).
- The drive holds a ship against gravity first, out of its acceleration;
  what it has to spare is for manoeuvring. If the pull is more than the
  drive can hold (or the ship has no power) the ship **falls**, and wins the
  speed back once the drive can. A Warden holds 30 m/s²; Earth pulls
  9.8 m/s² at its surface, the Sun 274.
- Flying into a body is fatal: "crashed into Earth", "burned up in the
  Sun", "fell into Black hole 1".
- **Gravity wells.** Warp needs space nearly flat: a drive rated up to warp 2
  holds its bubble where a body's pull is at most **0.3 m/s²** (the well:
  Earth's reaches 36,000 km, the Sun's 70 ls). A stronger one holds it deeper,
  in proportion to its rating (`physics.warp_pull`: 0.15 m/s² per warp factor),
  never within 2 radii of the body. By the Sun: warp 3 to 57 ls, warp 4 to 50,
  warp 7 to 37, warp 10 to 31. The rating is that of the engines still working
  (damage counts, the engine power level does not). The limit is the same both
  ways: closer in warp is refused, and a ship that warps in drops out there
  ("Gravity well"), slowed to what it can stop from. A drive damaged deep in a
  well drops out where it is.
- **Heat does not end warp.** The Sun's light heats a hull within 158 ls, well
  outside its well: a ship that warps in is warned (ALERT, and "Overheat" on
  the HUD while it is in the heat) and it is up to the pilot to pull out.
- The **autopilot** routes around wells, as close as its drive can warp (round
  a star's heat instead if crossing it could burn the hull, `AP_HEAT_DOSE`: a
  giant's) and around bodies
  (at 2 radii; the one it is going to at 2.4, when its arrival point, 3 radii
  out, is on the far side), slows near surfaces and in asteroid fields, keeps its
  sublight cruise at what the generator can sustain, and stops by a star
  where a ship can idle: outside its well and its heat, where the drive holds
  against the pull (10 m/s²) and clear of its tides (1.5 × where they would
  strain a 200 m hull), at least 3 radii out. For the Sun that is 166 ls.
  It brakes in warp toward a stop (not toward the lowest factor's 2c, which
  left a fast ship far above its braking curve: a Courier at warp 6 once
  dropped out at 11c and coasted through Earth) and drops out once down to
  sublight speed.

### Hazards

- **Starlight.** Beyond 10 × the sunlight at Earth, a star's light heats the
  side of the ship facing it: 6 heat/s per squared decade of flux above
  that. The shield facet toward the star soaks it first; when it is gone the
  hull section heats, and burns past its heat limit ("overheated near Sun").
  Mercury is safe. At the autopilot's stop a Warden holds, a Skiff Patrol
  lasts about 100 s; at 2 solar radii nothing lasts 20 s. ALERT messages
  warn every 10 s.
- **Tides.** Near a black hole the pull differs across the ship's length:
  past 50 m/s² of stretch every section takes structural strain ("torn
  apart by Black hole 1's tides"). Around a 29-solar-mass hole that starts
  near 400,000 km.
- **Rocks.** In an asteroid field's core (its radius, at most 100,000 km) a
  ship meets a rock about every 4 core radii flown (a dust cloud: every 20,
  and pebbles). A rock hits with its kinetic energy: 5 damage for 10 kg at
  the field's safe speed (core / 30 s), nothing at a dogfight's speed, a
  wreck at several times the safe speed. The HUD warns on entering a core
  too fast.

## Flight

- Orientation is a full 3-D frame. Arrows pitch (up = nose up) and yaw;
  [4]/[6] roll.
- **Engines have ratings.** For example, a fusion drive does **0.3c
  sublight, warp 2**. An ion drive does 0.1c and has no warp; a warp drive
  does 0.2c and warp 3. No drive sold to everyone is rated above warp 4; the
  ones from blueprints go further.
- **Sublight**: [+]/[−] step the set speed up a ladder: 10, 25, 50, 100 m/s …
  1, 10, 100, 1000 km/s … up to the engine rating × engine power level.
  Flight assist pushes the velocity toward set speed × nose. The approach is
  the drives' acceleration plus an exponential term, so dogfight speeds feel
  like thrust and 0.3c is reached in about ten seconds. [÷] is all stop.
- **Warp**: [×] engages or drops warp. While in warp, [+]/[−] change the
  factor N in 0.1 steps (1.0 to the engine's rating). Speed is **2^N c**.
  That is all warp is: faster travel through the same continuous space, not a
  jump. You can cruise for days at sublight, or warp and get there sooner.
  Warp is refused while docked, without a warp-capable engine, within 1 s
  of firing, or in a gravity well (see *Gravity*). Weapons are locked while in warp, and Vex ignore ships in warp.
  Leaving warp (by hand, the autopilot, a well, power) the bubble's speed
  goes with it: the ship carries on at no more than its sublight rating.
- **Autopilot**: pick a body (or a sector centre) on the map and press
  [enter]. The ship turns, accelerates, engages warp on long legs (if fitted),
  and brakes on a stopping-distance profile. It parks 5 km short of a planet's
  arrival point, inside docking range of a station, or where a star's pull
  is 10 m/s² (at least 3 radii). It goes around gravity wells and bodies in
  the way.
  Manual steering, [+]/[−] or "cancel course" hands control back.
- Camera: third person by default (75 m behind, 20 m up;
  further for the heavy ships); [zoom] toggles the
  first-person cockpit.

## Power

Every ship needs a **generator**. Generators make PU/s. Systems draw PU/s
continuously (engines in proportion to speed, plus shields, sensors, weapons
standby, radiators, RCS and life support), and lasers take a lump from the
capacitor per shot. A capacitor buffers the difference.

The Antimatter core (ring 1) is the strongest reactor that works anywhere, 32 PU/s against a
fusion reactor's 20: it is heavy, takes twice the gas for the same power, and explodes when
it is destroyed. Only ships fit it.

Three reactors burn nothing and live off what is around the ship or station: starlight
(Thermal, in every shipyard), electric and magnetic fields (Induction core, ring 2) and
gravity (Gravity reactor, ring 4). Each beats a fusion reactor in its own places and makes
a quarter of its rating in open space (`harvest.py`; numbers in SHIPS.md).

- [trace] opens the **power screen**: one row per system with its level
  (0–10, [+]/[−]), draw and supply. Lowering a level sheds load (and
  capability). [÷] is all stop here too.
- When demand exceeds generator output and the capacitor together, the
  ship suffers a **power failure**: dead in the water. Every system but life
  support goes down: shields collapse, no weapon fires, the ship cannot turn
  or thrust and drops out of warp, coasting at sublight. The generators
  refill the capacitor meanwhile, and at 25 % of capacity the systems come
  back. The HUD shows POWER FAILURE until then.
- A damaged generator produces less (25 % at 0 HP while still online, 100 %
  at full). An overheated generator section (≥ 150 heat) scrams to 0. So
  battle damage forces the pilot to pull power back from systems.
- Some designs are meant to run short. A Skiff Patrol at warp 2 loses power
  in about 10 s unless you turn other systems down and ease to warp 1.5.

## Sensors and the map

[graph] opens the **sector map and sensor control**:

- the galaxy grid around you (from LONGSCAN) with a cursor; [enter] sets a
  course to a sector centre;
- the current sector chart (SECTOR bodies, your position and heading, contacts
  by range and bearing) with a body list; [enter] sets a course to a body;
- **Tactical** mode ([←]/[→] switch it with the celestial chart): ships
  within 20 × sensor range (minimum 30 km), labelled enemy (hostile to you), neutral, player or ally (a
  pilot you made a member of a starbase of yours, or who flies with you by
  treaty); a pilot who attacked you in the last 10 minutes is a player in
  another red (`Sim.standing`; a spar does not count). [alpha] locks the selected ship (TARGET); [enter] sets an
  **intercept**: the autopilot chases it and stops 2.5 km off, matching its
  speed; [X,T,θ,n] locks it and **engages** it (below);
- the **gravity line** (both charts): from the ship toward the pull on it,
  shorter as less of it lies in the chart's plane, coloured by the pull as
  a share of what the drive holds against (its acceleration at the
  engines' power level): green under 66 %, yellow 66–89 %, red from 90 %.
  None below 0.05 m/s² or 5 % (no meaningful gravity), nor in warp, docked
  or in orbit. At 90 % the HUD status reads "Gravity!" and the pilot gets
  an ALERT to check the sensors ("Gravity: Earth at 93%. [graph]"; past
  100 %, "pulls you in!"), again every 15 s while it lasts and once more
  only after it eases below 80 % (`Sim.grav_share`, STATUS `grav`);
- **collision warnings** (HUD "Collision!", STATUS `flags2` COLLIDE, and
  an ALERT "Collision: Earth ahead! Slow down.", again every 10 s): the
  ship's velocity runs into a planet, moon or star and full braking would
  stop it short with under 5 s in hand (no drive to brake: under 30 s to
  impact); clear with 8 s in hand (`Sim._collision_warning`). Not on an
  autopilot course to a place or an intercept, which slows near surfaces
  itself; engaged (follow) it does. Gravity alone seldom kills: a drive
  holds 1 g with about a third of its strength, so it is speed that does;
- the **patrol** under the sensor bar, in yellow: "Vex 0/2 Mars" (Vex
  destroyed of how many, and the post's body; its sector when the post is
  in another), with that body yellow in the list, until the patrol is done
  (STATUS `patrol_*`, `Sim._patrol_status`);
- the sensor power level, and [2nd] for a LONGSCAN. Its radius is 1 sector,
  2 with sensors at ≥ 50 % power, and 3 with a sensor array fitted. It only
  shows sectors the pilot has entered (sensors.py), those in range first.

[math], here or in flight, scans the locked ship, a roll against its sensors, and once
it is read opens its loadout and state (SHIPS.md, Scanning a ship).

Contact range is 50 km (bridge sensors) plus 1 ls per sensor array, scaled by
the sensor power level. Stations in your sector are always listed.

Pressing [graph] or [trace] again goes back to the space view.

## Combat

[2nd] fires the selected weapon **group** (every weapon of that type with a
target in its arc, `actions.py has_target`; the others hold their fire; rocket
pods alternate), [mode] cycles groups, [X,T,θ,n] **engages** (below) and
[alpha] orders **fire at will**: 5 PU from the capacitor, and
every weapon with the locked hostile in its arc empties at it (a launcher
its magazine; an energy weapon its volley). After a screen change [2nd]
fires only once it has been released, so a key pressed on a menu never
fires. Each weapon fires out of its section's mount (fore, aft, port,
starboard, dorsal, ventral) and engages only within its arc: 45° either
side for every weapon, 67.5° on a dorsal or ventral mount (SHIPS.md). Laser mounts swivel within the arc onto
the selected target (other ships get a 2.5° aim assist). Lasers fire a bolt from the mount (the nose for fore lasers, the
hull side for the others) with a small aim assist; it flies at 2 km/s (pulse),
aimed where the target will be (lead), and bends only 1°/s after launch. It
hits if its path passes within the target's radius + 4 m, so a target that
jinks hard enough while the bolt is in flight makes it miss. Views draw a
bolt on the line from its gun, where that is now, to the point it was aimed
at (`sim.py _bolt_seen`): the shooter turns and flies on after the shot, and
drawn from where it truly left, a bolt seemed to come from beside the ship. Shots of one
mount within 0.6 s of each other at one target are drawn as one stream, from the last
one's tail to the first one's head (`_streams`): one object instead of four or five.
Each shot still hits by itself, with its own damage. Rounds of launchers are never merged. Each shot needs 4 PU of capacitor.
Rockets are slower (up to about 600 m/s). A pod fires from its 4-round
magazine and reloads one round every 3 s from the cargo hold, until the hold
runs out. Rockets home on the selected target if it is within the pod's
arc (otherwise the nearest hostile in it). Launchers fire only rounds of
their own family (rocket pods: homing or salvo rockets; torpedo tubes:
torpedoes or heavy torpedoes; dart racks: darts), chosen per launcher on
the part's stats screen. The energy weapons are lasers (thermal), the plasma
cannon (thermal + explosive, heats the section it hits), the disruptor
bank (kinetic, half through shields, jolts modules), the solar pulse
(mostly heat, stronger near a star; from a blueprint) and the arc cannon
(electric: knocks modules offline for seconds; from a blueprint). Shield emitters absorb damage
first and recharge 2 s after the last hit. Details and numbers are in
SHIPS.md.

- A Vex post wakes with **one Vex** when a pilot first comes within wake range
  of it (1.25 × the larger of the 120 km forget range and the pilot's own
  ship-detection range, so the ship is always there before it could be
  seen). A Vex with no pilot in wake range idles: it stops where it is and
  the sim stops stepping it until one comes back (checked once a second).
  Unspawned posts count as one Vex in long-range scans and missions.
  **Reinforcements** come one at a time: every 2 minutes while a pilot is
  near the post it rolls for one more, each roll less likely than the last
  (35 % for a 2nd, 25 % for a 3rd, 10 % for a 4th, 2 % for a 5th; the post's
  size is the cap), and a failed roll ends the chain. So one Vex is all but
  certain, two happen about a third of the time, three rarely (~9 %), four
  almost never (~1 %). Losing a Vex reopens the chain at the smaller
  count's better odds. Each Vex
  roams waypoints within 40 km of its post (60 km leash). A ship that comes
  within 60 km draws one Vex in to **inspect** it: it closes to ~3 km and
  shadows the ship for 5–11 s, then either turns hostile (55 %) or withdraws
  at speed and leaves that ship alone for 90 s. Hostility is per ship and
  ends when the ship is beyond 120 km, docks, warps away or leaves. Shooting
  a Vex makes it, and every Vex within 15 km of it, hostile to the shooter.
  A Vex turning hostile sends the pilot an alert (MESSAGE channel 3).
- **Vex dogfighting.** A Vex flies with the same turn rate and drive as a
  player ship, banking into its turns, in one of four modes:
  Fights are fought at kilometres, where the lasers reach.
  - *attack*: lead pursuit, firing lasers within 12° of the nose (rockets at
    2–6.5 km). On a target's six it matches the target's speed and stays there.
    It breaks off (*extend*) inside 900 m or when a collision is less than 3 s
    away.
  - *circle*: a ~2.5 km circle around the target on a tilted axis, snapping
    shots as the nose crosses, then turning back in.
  - *evade*: when hit, or now and then when the target's nose is on it, it
    jinks across the line of fire at full speed, reversing every 0.7 s.
    Committed to an attack run (nose within 30°), only a hit can shake it, and
    then only about a third of the time.
  - *extend*: runs out on a slant to ~4.5 km, then turns back in.
  It never closes inside 400 m on its own. A ship whose engines are shot out coasts on
  at the speed it had: no drive, no change of velocity.
- Each player's combat (shots, shots with a target in reach, hits each way,
  kills, deaths) is logged when they leave.
- **Fights** (`fights.py`): from a pilot's first shot fired or taken until
  10 s pass without either and no hostile is left within the pilot's sensor
  range (`Sim.engaged`; not a drone, not while docked): turning away to
  reposition does not end it. At the end the pilot gets a summary ("Fight
  over, 42s: 31 shots, 12 hits (38%), dealt 240, took 85, 1 kill.") and
  the log a `fight ...` line: design, shots and hits per weapon, damage
  each way, opponents, outcome. `tools/combat_report.py` totals those
  lines for tuning.
- **Practice drones**: free on a Waypoint's Buy tab. Booked, one
  launches ahead of the pilot (locked as the target) once they are 3 km
  clear of the station: a training-strength Vex that fights only them.
  When it ends (drone destroyed, pilot beaten, docked, 30 km away, warp,
  60 s quiet) the ship is restored exactly as it launched, so practice
  damage is never permanent. Beaten by the drone, the pilot is not
  destroyed; killed by anything else during practice, they are.
- **Sparring** (`/spar NAME`, `accept`, `reject`; spar.py): a dogfight two
  pilots agree to. The challenger's autopilot flies to the other, sensors or
  no. At 10 km, or at the first hit, both ships and holds are noted. When
  either is destroyed (by a planet too) its pilot respawns and both are put
  back as noted, so damage from before the spar stays. The two may fight in
  the no-combat zone and with PvP off; it earns no points, is no attack, and
  the workshop, planet missions and gas collecting wait. Docking, warp, 50 km,
  2 min quiet, signing off or a third ship calls it off, both put back; only
  then does the third ship's hit land. Saves meanwhile are of the ships as noted.
- **Combat cues**: the crosshair turns red while the selected weapon has a
  firing solution (lasers: the locked target inside the mounts' swivel cone
  and range; launchers: a hostile inside lock range and cone). A round
  homing on the pilot within 4 km sets off an alert ("Incoming torpedo,
  3.2 km!"), at most one per 2 s.
- An emptied post gets its one Vex back 90 s after the last loss, only while
  no player is near the sector (alpha world: near the post); more come as
  reinforcements.
- Player destroyed: STATUS flag `0x80` for 3 s, then respawn at the nearest
  station with a full refit. **Insurance covers the ship**: it costs nothing.
- `--training-drones 1` (dev and harness only; compose `EXPANCE_TRAINING_DRONES`): each newly launched ship gets a weaker Vex drone just
  off its nose (half laser rate, 75% speed, half as likely to evade, no
  rockets, no bounty), and a new one 20 s
  after a kill.


**Engaging.** [X,T,θ,n] locks the next contact (nearest first) and engages
it: the autopilot follows it at the selected weapon's full-damage range
(80 % of it, 800 m to 2 km; 1.5 km for a launcher), turning no faster than
the ship can. Again, it disengages and keeps the lock. Engaged, steering
stays the pilot's (held keys override the turn) and the speed keys take the
throttle without letting go; warp, a course, a new lock or sensors at 50 %
end it. With a planet, moon or star between the two it goes round that first,
nose ahead, in every mode (`Sim._follow_round`), and it slows in time for any
its nose or its way points at (`_follow_brake`), except where the pilot has
both the steering and the throttle. Keys 1–3 pick the **combat mode**, kept between engagements:
**ATK Z80** turns the selected weapon's mount onto the target's lead point;
**ATK eZ80** leaves the steering to the pilot, selects the strongest weapon
that bears each tick (or none) and fires all that bear; **DEFENSE** turns
the shield facet with the most charge toward the target (no shield up: the
section with the most armour and structure), holding a facing until another
is a quarter stronger. The HUD shows the mode while engaged.

**Several targets.** A sensor array's Targeting upgrade (2 levels) keeps 2,
then 3 ships locked; [apps] switches between one and several. The server
picks the extra ones (`Sim._step_locks`): the nearest ships already hostile to
the pilot, never a neutral one. [2nd] fires every weapon that bears
on one of them, each at its own; a weapon that bears on several takes them in
turn (`Sim._share`), so single-target is still the way to concentrate fire. ATK Z80
turns the ship to one target, so it is not available with more than one locked.

**Point defense** (`pointdefense.py`). A laser (pulse, burst or beam) with
Efficiency 1 or more can shoot down rounds; [.] switches it on and off, and a
player station always does it. Such a gun fires by itself at the nearest round
that homes on the ship or will pass close, in its arc and within half its range,
at its usual rate, energy and heat plus 1 PU, before the pilot's own fire. No
chance is involved: the bolt flies straight to where the round would be if it kept
its course (`pointdefense.meet`) and hits if it passes through it. Rounds come
straight at a ship that flies steadily, so nearly every shot hits; one that dodges
makes them bend, and more shots miss. Rounds have hit points (`Munition.tough`:
dart 30, rocket 90, torpedo 180, heavy ones 300), which is what balances it: a big
enough volley gets through. More Efficiency is more range, so more shots.
Against ships a station's turrets turn all round; against rounds each laser
covers its own side (60 deg), so a side without one is open to missiles. Every
boss does it too with the lasers it has, each in its own arc, also as a pilot's ally;
ordinary Vex and the Time-shifters do not.

**Shield facets.** Each section with a working emitter is a facet; emitters
in one section pool. A hit goes to the facet whose section axis is nearest
its direction (ties to the stronger), so one emitter covers the ship and two
split it in half. Facets charge from their own emitters; `Ship.shield` is
their total (setting it shares a total out by the facets' pools). The pilot
moves charge between them (`shields.py`): [(] shares it equally, [)] sends it
to the facets hit in the last 5 s from the others. It is free and instant, but
makes no charge: the sides it leaves are bare until their emitters refill them.

## Credits

**Credits (cr)** are the currency. New pilots start with **15,000 cr**.

- **Daily pay**: once a day every pilot gets **2,500 cr**, and **500 cr** more
  for each finished starbase they own (`ships.py DAILY_CREDITS`,
  `DAILY_PER_STATION`). It comes the first time they fly that day, or at
  midnight (the server's local time) if they are flying then; days away are
  not made up.
- The shipyard prices every part and frame. Commissioning a design charges
  the difference from your saved design: new parts at full price, removed
  parts refunded at 50 %. Relaunching the same design is free.
- A destroyed Vex pays its killer a **bounty** straight away (200–600 cr,
  400 on average; EVENT credits, reason 1) and its **salvage** goes straight
  into the hold: usually 2–6 steel plates (85 %), rarely 1–2 durasteel
  plates (8 %). What does not fit in the hold is left behind.
- Bounties, bosses' included, and patrol pay grow by **25 % per ring**
  outward (`sim.py ring_pay`).
- Completing patrol orders pays for what was destroyed: **1,500 cr × each
  Vex's level** (at least 1,000 cr), and reloads the launchers' magazines.
- **[y=] docked** opens the station's tabs ([←]/[→] cycle them; up/down a
  row, [+]/[−] amounts, [enter] does it, [del] empties or removes). At a
  Waypoint: **Buy | Sell | Vault | Refit**. Buy and Sell are carts: [+]/[−]
  fill them and nothing changes hands until [enter], so the fifth torpedo
  you did not want costs nothing. **Vault** keeps up to 50 t of items
  ([+] into it, [−] back aboard, [enter] moves them): each pilot has one, the same at
  every Waypoint and every station of their own, and it is not lost with a ship or a station. **Refit** opens the shipyard.
- Waypoints sell supplies into the cargo hold, listed by category: **ship
  materials** (alloy plates for the workshop: steel 25 cr, 98 kg; titanium
  150 cr, 55 kg), **ship modules** (below), **ammunition** (homing rockets
  50 cr, 60 kg; salvo rockets 20 cr, 30 kg; torpedoes 400 cr, 500 kg; heavy
  torpedoes 950 cr, 1.2 t; darts 15 cr, 15 kg), **upgrades** (hardpoint
  kits, 2,500 cr, 1.2 t) and **services** (practice drones). All are bought
  back at half price; durasteel is not sold, only bought back.
- **Systems** ([window] in flight, when not in a fight; [←]/[→] switch to
  its **Cargo** tab, the hold): every part's alloy and health. Repair a
  part from the plates in the hold ([enter]), rebuild it in a better alloy
  ([+]/[−] pick it, [2nd] builds; SHIPS.md, Alloys). Hardpoint kits are
  fitted from the shipyard instead: in a docked refit, [alpha] picks the
  section to add a slot to (it also takes plates of the frame's alloy). The
  order joins this queue, but only the shipyard shows it and its time left.
  Orders queue (up to 6) and run one at a time in the background: the pilot
  can close the screen and fly on, and the console says when each one
  starts, pauses and finishes. [stat] on a part opens its **stats**: hit
  points, alloy and resistances, its numbers (damage, magazine, shield pool
  and so on), the rounds a launcher can load (pick one), and, docked, its
  **upgrades**: up to three levels per stat (`SHIP_MAX_UPGRADE_LEVELS`;
  stations' modules take `BASE_MAX_UPGRADE_LEVELS`, 10), for credits and
  station time (SHIPS.md, Upgrades).
- Waypoints also sell **modules** (light shield, radiator, sensor and so
  on) on the Buy tab, fitted into the first free slot on [enter].
- **Refit at the station**: docked, [enter] on the Refit tab opens the
  shipyard. Commissioning rebuilds the ship where it is docked at the
  usual refit price; cargo, position and dock carry over, the old magazines
  go back into the hold and the new launchers load from it.
- Credits persist with the pilot record (`--data-dir`), keyed by callsign for
  now and by the OIDC subject later.
- **The ship waits where you left it.** Leaving (or a server restart) saves
  the ship: sector, position, heading, dock, hull and module damage,
  magazines, shields and energy; it is also saved every minute in case the
  server stops without warning. Launching the same design again puts it back
  exactly so, at rest; a different design, or a ship that was destroyed,
  starts fresh at the home station. Leaving ends a practice (the ship as it
  was before it). The workshop queue is saved with the ship: at a dock the
  work goes on while the pilot is away (the time is credited at the next
  sign-in, or after a server restart), in space it waits. Launching a
  different design ends the jobs and gives back what they took. Nobody
  should have to keep a calculator on for a long job.

## Docking and orbit

One key, [y=] (ACTION 9), and the pilot decides; nothing docks by itself.

- **Dock**: within the station ring + 600 m and not in warp. The throttle
  goes to 0 and the course is cancelled; at ≤ 30 m/s the ship docks at once
  (EVENT docked), otherwise it slows ("Docking: slowing down.") and docks
  when it gets there. Throttle, a course, warp or drifting out of range
  cancels the request. Weapons fire does not undock a ship. Docked ships repair 20 % a second and get their
  capacitor and shields back. Ammo is bought on the station's tabs (PANEL,
  above); [+] undocks.
- **No combat at a Waypoint.** Within 20 km of one (or docked) no ship does
  or takes damage (training and practice drones excepted: they are there to
  be fought), and the Vex leave pilots there alone. Waypoint control tells
  a shooter so.
- **Orbit**: within 6 radii of a planet's centre (high orbit, where the
  autopilot parks, is 3) and not in warp. The ship goes into a circular orbit
  at its current height (at least 2 % of a radius up) in the plane of its
  motion (or its nose, if stopped), at the real circular speed for the
  planet's mass, sqrt(GM/r), so Earth three radii out is 4.6 km/s, a 7 h
  lap. The orbit is around the planet as it moves.
  An orbit coasts without thrust or power. The pilot can still turn to look
  and aim, and fire. STATUS flag 0x40 is set. [y=] again, the speed keys,
  all stop, warp or a course leave orbit; the drive then cruises on at the
  orbital speed (or the engine's limit).
- Autopilot arrival says what [y=] will do ("Autopilot: arrived. [y=] dock.").
- Nothing in range: [y=] opens the **station screen for empty space**:
  found a station here, or deliver steel to yours (below).

## What a packet costs

The calculator's TCP/IP stack hands over about one packet each time it is
serviced, and each costs it 10-15 ms, whatever is in it. In a fight (150 ms a
frame) they used to queue up faster than they were taken, and the picture was
1.5 s old. So: the client takes what there is after a slow frame, and the server
bundles. What a tick queues goes out in one write, with the VIEW a render worker
is still drawing (at most 50 ms); a client that is behind with its VIEWs gets
STATUS, CONTACTS and POWER with the next one, not on their own (at most 0.5 s).

## Light

Space near something that shines is lit (`glow.py`, VIEW's glow block): the
whole view takes on its colour, more the closer it is, and a halo brightens toward
it. The server renders the halo, a sprite the calculator keeps and blits; the
colours are palette entries, so a change of light repaints nothing. (The
calculator used to paint rings over the whole view: that halved its frame rate
in a turn.) A star's glow starts at 0.3 × Earth's sunlight and is full at 150 × (about
41 ls from the Sun); a black hole's starts 30 of its discs away (a bare one has none); a nebula tints
the space in and round it. Faint stars are lost in the light. A new kind of
source (a pulsar) is one entry in `glow.SOURCES`; a flare or a gamma-ray burst raises
the level of the one it comes from.

Close to a star or a black hole (from level 0.6 on: about 100 ls from the Sun)
space itself lights up: the ambient colour and the halo both grow faster.

The light has the star's colour (`defaults.STARS`): dull red round a red dwarf,
bluish white round a blue star. How far it reaches goes with what the star radiates:
a red dwarf's glow starts tens of light-seconds out, a blue giant's thousands.
Planets wear it too. The star of another sector is a point in its colour, never a second sun.

Ships and stations are lit by the brightest source of their sector, from where
it is and in its colour (`glow.starlight`, `raster.lamp`): one side bright, one
in shadow, stronger near it. In a dark sector the old light, over the camera's
shoulder, is back. The pilot's own hull holds still on the screen, so its light
moves in steps of 24 degrees in a turn and settles when the turn ends
(`glow.lamps`): a turn costs about 130 bytes a view, not a hull each.

## Missions (patrol)

- After launch a player gets **patrol orders**: destroy *N* Vex (N = min(3,
  the Vex at the post now; an unwoken post counts one)) at a garrisoned
  body, for example "Destroy 2 Vex at Moon, sector 128,128, for about
  1,200 cr. Set course on the map."
- **Bosses and blueprints**: the Champion (Pluto), the Corona (the Sun) and
  the Umbra (void space) drop blueprints for parts no shipyard sells (Advanced
  drive; Corona drive and Solar pulse; Cloaking device and, from ring 2
  outward, Slipstream drive), and so does the Relic's Custodian (QI Drive). At their own station the pilot unlocks the part for
  themself alone; at a Waypoint they share it with every pilot, for 10,000 cr
  and a diplomacy point. Either way the part is still to be bought. Losing the
  ship first loses the blueprint (SHIPS.md, Vex bosses).
- **Points** (`store.py POINTS`): diplomacy, combat and stealth, saved with
  the pilot and shown on the Cargo screen. Diplomacy: 1 for each blueprint
  shared. Combat: 1 for each pilot beaten in a fight, the same one again after 7 days (`pvp.py`), and for
  each boss, to every pilot who damaged it, once (`sim.py FEATS`, `feat_points`; one
  who has signed off gets it when they next launch): Champion 1, Corona 2, Custodian 5.
  Umbra, Dynamo and Maw: 2, and 1 more every 3 rings, once in each of their sectors. Stealth:
  5 for the Umbra, once in each void sector.
- **Enough is enough** (`fairplay.py`): a pilot who has destroyed the same pilot 3 times
  within 24 hours, began each of those fights and flies a ship at least twice as strong
  (`sensors.tech_level`; their strongest of the last 24 hours) can't lock that pilot for
  7 days ("Target lock rejected. That's enough. Fight someone else."), and their hits,
  and their allies', do nothing to them. Not counted: fights the weaker one began or joined,
  or had coming (caught scanning), those in which somebody helped them, those within 60 km
  of a starbase that either owns or is a member of, and spars. Each of a gang is counted for
  themself. The block is off while the weaker one attacks that pilot, and once they are more
  than half as strong. Saved with the pilot (`prey`, `peak`); it follows a change of callsign.
- **What hostiles are out for** (`temper.py`): when a fight with a sector's hostiles
  begins, the pilot's points in hand are weighed: 1.25 × diplomacy − combat. The further
  that is from 0, the likelier (x / (x + 4), at most 90 %) the fight is not an ordinary one.
  A diplomat's: they aim at weapons and shields and keep off the bridge, and break off
  once the ship is beaten (no weapon left and shields under 25 %, or hull at 35 %, or the keel
  or bridge at half). The sector's hostiles then leave the pilot alone for 5 minutes,
  unless fired at. A fighter's: they aim at the bridge and reactors, or the weakest section.
  One roll holds for all of them. Bosses, Ghosts and mission raiders too; the
  Time-shifters never, nor drones. Points spent no longer count.
- Patrols cover **every post but Pluto's** (its champion is a boss, not a
  patrol). A new pilot's first is the nearest, easiest post (distance
  weighted by level: the Moon). After that the post is picked at random
  among those the pilot has earned: level up to 0.6 + 0.35 per patrol flown
  (so the outer planets open up after a few), never the one just flown.
  Patrols flown are saved with the pilot.
- **Pay follows the fight**: 1,500 cr × the level of each Vex destroyed
  there (a Moon raider is level 0.4, a Neptune one 2.7), at least 1,000 cr,
  and 25 % more for each ring out.
- Only kills from that garrison count. Training drones never count.

## Planet missions

`errands.py`. Besides the patrol a pilot may fly **one planet mission** at a
time. Every planet, dwarf planet and moon of 1,000 km radius or more (Pluto,
where a boss lives, excepted) offers **three a day**, picked by the date, the
sector and the planet: the same for every pilot, and after a restart. They are
taken in orbit, on the chart's Missions page (`panel.py`, PANEL 4). The same
offer may be taken by several pilots, each with their own ships and progress.
A pilot takes each offer once a day. Giving up is free, but that planet has
nothing more for them until the next day (UTC). The mission and what is done
of it are saved with the pilot (`Errand.to_json`).

| Kind | What is to be done |
|---|---|
| Gas run | Collect gas and bring it |
| Supplies | Bring plates |
| Freight | Take crates (250 kg each) to another planet; lost with the ship |
| Urgent delivery | Orbit another planet in time |
| Survey | Orbit another planet for a while |
| Relay tour | Visit several places, in any order |
| Time trial | Reach another planet in time (1.25 × what the autopilot needs) |
| Hunt | Destroy so many of the sector's hostiles |
| Bounty | Destroy one strong, named hostile |
| Convoy strike | Destroy a hauler and deal with its guard |
| Hold off a raid | Three waves over the planet (below) |
| Escort | A freighter flies along. Halfway a gravity trap stops them: no warp until the raider is gone (or 250 km behind). Two more wait at the far end |
| Rescue | Find a drifting ship before its air runs out, take the crew off (within 3 km), bring them back |
| Salvage | The same with crates from a wreck, which somebody guards |
| Reconnaissance | Stay near a hostile post for a while without firing |
| Star reading | Hold still close to the star |

- **Hold off a raid**: waves of 1, 2 and 3 of the sector's hostiles, at 0.8,
  1.0 and 1.25 of its level, 25 s apart. A pilot who is destroyed, or leaves,
  is paid for the waves they beat; one who beats all three is paid for all of
  them and a bonus of 60 %.
- **Pay** (`Errands._pay`): 350 cr for each minute of the way (at most 20), and
  what the work is worth: a fight by the level and might of the hostiles, as
  patrols pay. 6,000 cr more where a boss lives, and 25 % more for each ring.
  In the home sector that is about 1,200 cr for a short freight run and up to
  43,000 cr for the hardest raid.
- **Intel** (`clues.py`): 8 % of the offers pay a clue and no credits; the list says
  Intel where the pay would be. One such mission a day for each pilot, counted when it
  is taken: after that, or with nothing left to learn about any open sector, the same
  offers pay credits. The clue is drawn when the mission is done, never one the pilot
  has: 65 % about the sector it was flown in, 28 % about another open one (those with a
  boss eight times as likely, those with nothing in them never), 7 % about the Time-shifters. It may tell what the sector is, its
  environment, its hostiles, its boss, the technology there or what helps. A pilot's
  file has the clue's number only; the words are made when the PDA (PANEL 6, the chart's fourth page)
  shows them. Those about the Time-shifters only hint. A raid cut short pays credits
  for the waves beaten, as always.
- Time limits are reckoned from the warp the pilot's ship can hold when they
  take the mission, so a slow ship gets longer.
- **Where to go** (`guide.py`): a line in the HUD says what the mission needs
  next ("Helium-3 at Jupiter: 402 ls, 12/60", "Wave 2/3: 2 left"), and a cyan
  bracket in the view, or an arrow at its edge, marks the place or the ship:
  the gas to collect, the station that sells the plates, the wreck, the raider.
  The patrol's mark is yellow, and its line shows when there is no planet
  mission. The chart and Tactical color the same body and ship.
- A mission's ships (`Ship.errand`) are there for one pilot: they leave when
  the pilot goes 250 km away or signs off, and are there again when the pilot
  comes back. Kills pay the usual bounties.

## What a ring opens

Some things are first sold a way out: Auto-repair, the Antimatter core and the Large hold (ring 1), the Induction core
(ring 2), the Quantum drive and the Freight hold (ring 3), the Gravity reactor (ring 4), the Bulk hold (ring 6), Advanced training I and II (rings 3 and 6), Advanced starbases (ring 4)
and electrum plate (ring 6). A pilot gets them by docking at any
station in that ring once, or by owning a finished starbase there. From then on
**every** station sells them to that pilot, in every ring (`advanced.reached`,
`PlayerState.reach`, saved). It is each pilot's own, and is told in a message.

The two **heavy ships** (Heavy Cruiser, Heavy Corvette) are stricter: only the
shipyard of a Waypoint in ring 4 or further out builds them, every time. The
shipyard lists them everywhere and says where to go. Each brings a blueprint that
is the buyer's alone, never shared (SHIPS.md, Advanced shields and emitters).

## Player stations

A pilot can build a station of their own (`stations.py`, `panel.py`):

- **Founding**: [y=] in empty space opens the station screen; "Found a
  station here" (a name, up to 12 characters) costs **50,000 cr**, 25,000 more for
  each one the pilot has already (`STATION_COST_MORE`), and puts a
  construction site 3 km ahead. The site must be 100 km from any other
  station and off any surface. A pilot can have five (`MAX_OWNED`),
  building sites included, and one in a sector.
- **Harsh places** (`site_needs`): a finished station feels where it stands,
  for good. It is founded with the modules that takes, in slots of its own;
  the price has them, the slots past the fourth and all their steel. At most
  seven (`MAX_KIT`), else the place is refused.

  | Place | What it does | Needs |
  |---|---|---|
  | Near a star | heats the side facing it, as a ship | radiators (8 heat/s each) for 1.25 x the heat, less the 3 a hull sheds |
  | A pull over 2 m/s² (low over a planet, by a star or black hole) | strains the frame: 2 structure/s in every section per m/s² not held | fusion drives: 4.5 MN on 2,500 t holds 1.8 m/s² each, at 1 PU/s |
  | An asteroid field's core | a rock every 30 s or so, 10-40 kinetic (a dust cloud: 60 s, 2-8) | 3 armor plates (dust: 1) |
  | Void space | its guns can't aim: with one array half the time, with none never | 2 sensor arrays |
  | A magnetar's sector | its flares knock every module offline for seconds | 2 capacitor banks |
  | A black hole's own sector | its gamma-ray bursts burn the side facing it | 2 radiators |

  By the Sun: 1 radiator from 76 ls in, 2 from 39, a drive too from 27, and
  nothing stands closer than about 15 ls. Over Earth: 1 drive at 2 radii, 4 just
  above the air. What a place calls for can't be detached (or, a radiator,
  downgraded). Shot away, it is missed until the crew has mended it (30 s
  after the last hit), so a harsh place makes a siege quicker. Friends hear
  of it once. Fusion drives take no upgrades here.
- **[y=] by a planet** orbits; pressed again it leaves orbit, and within 10 s
  after that it opens the station screen. Within 20 km of the pilot's own
  unfinished site it always does.
- **Building**: the site shows in space (contacts, the view) but not on the
  chart, the World Map or the waypoint list. The owner brings **250 steel
  plates** (24.5 t: three loads of a cargo hold) and delivers them from
  within 20 km ([y=] in space again). With the last plate it is finished
  **30 minutes** later (real time: a restart does not lose it), comes with a
  fission reactor and goes on the chart, the waypoint list and the World Map.
- **Docking**: its owner and the **members** the owner names (Base Inv tab,
  "Add a member") dock there; everyone else is refused. Docked, [y=] shows
  **Vault | Refit | Base Inv | Base Build** (a member: no Vault). Base Inv has its name, its
  inventory with the pool ("Give credits"), the supply orders and the members. Base Build has
  "Build in the shipyard", its modules section by section (one row each; [stat] opens a
  module's page: health, upgrades, better alloys, a fabricator's orders) with "Add a module"
  in each section that has room, the frame and the tests.
- **Sections**: like a ship it has six, with room for 3 modules aft and to port and 2 in
  each of the others (fore beside the control bridge). A module stays in the place it was put
  in. Where it is matters for shields (a section with an emitter covers its side), armor plates
  (only their own section) and damage and heat (shared by a section); guns fire all round from
  anywhere. **Build in the shipyard** (`yard.py`) is a ship's refit screen for the station:
  every change in one order, paid from the pool. Moving is free and keeps levels, alloy and a
  fabricator's orders; what is taken off gives half back; members add and move, only the owner
  takes off.
- **The pool**: a station has its own credits. Members give credits and
  steel to it; slots, modules and upgrades are paid from the pool and its
  stores, never from the pilot.
- **Modules**: 4 slots to start, up to 12 (the k-th bought costs 8,000 cr ×
  k and 20 steel × k). Modules are generators, shields, every ship weapon,
  sensors, capacitors, radiators, armour and cargo holds and
  fusion drives (to hold it, not to travel), each its part's price in credits and its build plates in
  steel. Every upgradeable stat of a module takes **10 levels** (the part's
  factor per level, the same as on a ship; each level costs 35 % of the
  part's price × the level). A station needs a generator: the last one
  cannot be detached, but its owner can replace it with another kind in the
  same slot, on its page ("Replace with").
- **Its weapons** do 1.5 times their damage aboard a ship (`STATION_MIGHT`), and its
  shields (pool and recharge) and armor plates are worth 1.5 times as much
  (`STATION_WARD`; not the Time-shifters' bases, which have their own strength).
  A torpedo tube waits until its magazine is full (or the stock is out of its rounds),
  then launches all of it at once.
  Launchers load from the station's stock, homing rounds first, and turn onto
  the target; their rounds go off only at those the station fights. A
  blueprint weapon (the solar pulse) is offered to pilots who may build it, and so are
  the Advanced shields and the Advanced emitter: only who has unlocked one can fit it,
  but it works for the whole station, and any member can upgrade it.
- **Its shields turn by themselves** (`shields.station`; not the Time-shifters'
  either): charge flows from the other facets to those that face its attackers
  within 30 km, at half the whole pool a second as with a ship's `)`, but never
  over 100 %. With no attacker about it evens out. It takes emitters in at least
  two sections.
- **Advanced starbases** (`stations.buy_advanced`): 100,000 cr of the pilot's own, on the
  Refit tab once they have docked in ring 4. For good, for every station they own, now
  or later: 1.75 instead of 1.5 for weapons, shields and armor plates
  (`ADVANCED_POWER`), and up to 14 module slots instead of 12, bought like the others.
- **Power** comes only from its generators: the first is free, and none need
  gas.
- **An unfinished site** is on no chart. Its owner has a green mark on it in
  the view, and [y=] in space has "Fly to" it, from any distance.
- **Who may**: members give, buy slots, fit and upgrade. Only the owner
  downgrades (half the level's cost back), detaches (half the module's
  price and its levels' back), edits the members and renames it.
- **The inventory**: what is kept in the station itself (its *stock*, and the steel its
  slots and modules are built from; plates count toward its room until they are built in). [+] puts in anything from the
  hold, [−] takes out; only the owner takes steel out. It is lost with the station.
  Under "Supply orders" the owner sets a **daily supply** budget (500 cr steps, up to
  100,000): once a day (real time; the first run as soon as it is set)
  the pool spends up to that at the nearest Waypoint's prices, split
  evenly over the kinds of round on its buy list (whatever is left buys one more of
  each in turn; a **supply discount** row, for the owner: a diplomacy point takes
  15 % off, three times at most (45 %), for good and at every station they own,
  now or later), into the stock: 75 t, plus what its cargo-hold modules
  carry. The owner takes from it free; members pay
  for it, into the pool.
- **The supply list** (the owner's, in the supply orders): each kind of round is on Buy,
  Hold or Sell. Buy has a number to keep in stock (or "any", as at first); the run
  buys only what is short of it. Sell sells all of it on the next run for 90 % of
  what it **cost the station**, on average, not of its list price: with the supply
  discount that would make money from nothing. Anything else in the stock can be
  sold too, but not bought. What was put in or made there counts as costing half its
  list price (what a Waypoint pays for it).
- **What members pay**: what it cost the station and 10 %, less up to 30 points by
  their share of all that was ever given to the pool, the owner's gifts too (steel
  at its list price). No more than 90 % of the Waypoint price, so that it is
  the cheaper place, unless it cost the station more than that (no supply discount:
  100 %): a member who gave nothing never pays less than it cost, and that floor sinks
  by the same 30 points for those who gave. Never less than half the Waypoint price,
  so that it is not bought to be sold.
- **The Fabricator** (`fabricator.py`; a blueprint the Magnar Dynamo drops, for
  starbases only: 12,000 cr and 80 steel to fit) makes goods into the stock from the
  steel in the stores and what is in the stock, day and night. Its page ([stat])
  has *what it makes* and *how many to keep in stock*, both the owner's to set.
  It can make whatever the owner has access to: all that stations sell them, and what
  they have had in their hold once (durasteel, the rarer gases, a temporal charge;
  electrum plate from their first piece of electrum). What a recipe lacks in titanium
  it makes first, from steel. It works off 0.5 cr worth a second (a titanium plate in
  5 min, a torpedo in 13) for 6 PU/s, only from the upper half of the capacitor, so
  the guns come first. Upgrades: Efficiency (4 % less material and power a level) and
  Speed (+20 %), ten levels each. Several work side by side. Recipes: SHIPS.md.
- **Moving it** (`stations.move`): [y=] in space, where it is to go, has "Move ...
  here" for its owner, a row for each of theirs (never into a sector with another of theirs). It takes 10 % of what the station has cost so far (founding,
  slots, modules, levels), credits from its pool and steel from its stores, and comes
  with everything in it. The place must be one where a station could be founded, and
  it must have the modules a harsh one calls for. It is out of action for 30 minutes
  (no guns, shields or docking, and on no chart), though it can be shot. Not within 10
  minutes of an attack, not while Time-shifters are on their way to it or somebody is
  docked, and once a day at most.
- **A siege**: a station is built to last: 3,000 structure a section
  (a corvette has 60), a 15,000-point keel and 120 armour, and only the
  keel brings it down (the hub can be shot out; it fights on). A lone
  Lancer needs about four minutes to destroy a bare one, four Lancers
  three, before its shields, emitters and repairs.
- **Attack**: other pilots may attack a station (PvE worlds too); the Vex
  leave it alone. Its weapons turn all round onto whoever hit it in the
  last 60 s and it repairs itself after 30 s unhurt. Its owner and members
  are alerted when it comes under attack (again every 30 s while it lasts)
  and as its hull falls past 75, 50 and 25 %; those not on are told when
  they next launch (the latest news of each station, up to six lines).
- **Testing the defenses** (`drill.py`): on the Base Build tab
  ("Test defenses, AI waves", for its owner and members) sends waves of ships at it:
  2 AI skiffs, 2 AI corvettes, 3 Raider corvettes (beam and burst lasers and
  a dart rack, guns two levels up) and 4 Siege corvettes (two plasma cannons
  and a torpedo tube, guns three levels up, two heavy shields, titanium
  hulls); `ships.py ATTACK_SHIPS`. The pilot stays docked and watches in third person: the
  arrows turn the view, and the HUD shows the station's hull, shields,
  weapons and rounds. After each wave a panel lists how it stands, and
  [enter] brings the next; one that has not won within 2 minutes gives up.
  The test starts with the station fully repaired; half of what a wave did to
  each module, section, armor plate and the keel is repaired before the next (a destroyed
  module works again, at half), the rest and the rounds spent carry over, and at the end (the last wave, the station's
  fall, [y=], undocking or signing off) it is all put back as it was. The attackers pay
  nothing and only the station and they can hurt each other. One test at a
  time for a station, none while it is under attack; a real attack ends it.
- **Attacking it oneself** ("Test defenses, self", the next row): the pilot's ship is put
  7 km out and the station, fully repaired, fights it as it does any attacker: once it
  has been hit, for a minute after each hit. It ends when either is destroyed,
  with [y=], at warp, 50 km away or after 2 minutes without a hit; a panel lists how both
  stood. Then the station and the ship, its hold, rounds and gas are as before, docked
  where it was. Nobody else's hits count for the pilot meanwhile, nor theirs on anyone else.
- **Spoils**: destroyed, a station drops **half its pool, its stock and its
  steel** to those who fought there: the killer, everyone who attacked it
  in the last minute, and its defenders (its owner and members who hit
  one of its attackers in that minute, were docked there or were within
  30 km). The credits are shared evenly; the rounds and plates go one at a
  time in turn into whichever holds have room, and what none can carry is
  lost in the wreck. Destroyed by no pilot, it drops nothing. The rest of
  it is gone, with its inventory (vaults are safe); ships docked there are
  put out.
- Stations are saved in `stations.json` in the data dir (damage and place
  every 30 s and on shutdown).

## Client assets

Players can bring their own art in an AppVar **EXPASSET** ("ExpanCEASSETS"
magic + TLV entries; see PROTOCOL.md "Assets"):

- tag 0: **your ship** as a low-res 3-D model: a solid mesh (≤ 64 vertices,
  ≤ 96 triangles, ≤ 64 detail edges) or a wireframe (≤ 128 edges). It is
  uploaded during the handshake. The server scales it to your
  hull and renders it, for you and for everyone who sees you.
- tags 1–6 (star, planet, asteroid, station, Vex, nebula): a model *or* a
  texture (up to 64 × 64 palette pixels). Everything is uploaded in ASSET
  chunks during the handshake.

**Split rendering.** The server does the graphics work per client and the
calculator only blits (`raster.py`, `sprites.py`):

- A mesh is projected, culled (two-sided faces such as wings excepted),
  z-buffered and lit per pixel with numpy: smooth normals under the crease
  angle, a key light with a specular highlight, emissive parts (engines,
  windows), 2 × 2 supersampled edges. Planets are textured spheres lit
  from their system's star, with an atmosphere rim; stars glow; asteroids
  are lumpy rocks. Large objects are rendered at half, quarter or eighth
  resolution and scaled up by the calculator.
- Each sprite gets its own 16 colours (median cut, then the nearest
  entries of the 236-colour art palette) and is sent at 4 bits per pixel,
  run-length encoded, into the calculator's 16 KB sprite pool. The server
  manages the pool layout per client, de-duplicates sprites by content and
  keys them by what they look like on screen. A model that holds still
  relative to the camera (your ship in the chase view) is rendered and
  sent once. Station spin is stepped (64 steps a turn).
- Sprites of stars, planets and nebulae carry the **cache flag**: their
  look depends only on their quantised size (about 6 % steps) and, for a
  planet, the camera and light direction rounded to a few degrees, so they
  stay resident and are evicted last. The calculator redraws them from its
  pool every frame; the network carries only what changes.
- New sprite data is limited to about 2.4 KB per VIEW. Over that, an object
  keeps its previous sprite for a frame or two; with none, it falls back to
  lines.

**Default art and custom assets.** `defaults.py` generates the whole
default art set from code: the art palette (16 colour ramps and greys), the
Skiff, Corvette, Vex raider and Waypoint station meshes, six planet types,
four star colours, asteroids and nebulae. It is original to ExpanCE and
dedicated to the public domain (CC0, `DEFAULT_ART.md`). Players customise
only their own ship (tag 0) and their colours (tag 7, own view only); the
scenery and the Vex are always the default art (`sim.CUSTOM_ASSETS`). A
player's custom ship is shown to the other players near them
(`Sim._model_for`). Uploads
live in memory for the connection only. `--stock-only` withholds every
custom ship from other players (for recording or streaming).
`policy.py` keeps takedown strikes per callsign in
`/data/asset_policy.json`: one strike hides the callsign's ship from
others, three refuse its pack (repeat infringer). The operator applies
strikes with `python -m expance_server.policy`, and the file is re-read
while the server runs.

**Website.** `web.py` is a small stdlib HTTP/1.1 server (port 8080 in the
container, published on 80): the home page, the "User-Generated Content and
Intellectual Property" policy at `/assets`, and a contact form for notices,
counter-notices and questions. Submissions are appended to
`/data/notices.jsonl`. It is hardened for the open internet: 8 KiB
headers, 16 KiB bodies with Content-Length only, 10 s per request, 64
connections, 5 posts per IP per hour, an 8 MiB cap on stored notices, a
strict CSP and escaped output.
- Each sprite costs one 6-byte VIEW primitive. Thrust flames, brackets,
  stars and dust stay primitives.
- Weapons fire and explosions are sprites too (`fx.py`): laser bolts are
  a white-hot core in a coloured glow (amber for players, magenta for the
  Vex), quantised by screen angle and length; rockets are a glowing motor
  with a trail of smoke puffs; hits play a noise-textured fireball that
  fades to smoke, and a hit on shields composites it over an electric-blue
  flare. Glow is faked with dithered 1-bit alpha. Frames are cached by
  key, so the client reuses them across views; if the budget runs out a
  bolt falls back to a line and a blast to a disc.

Without the AppVar everything falls back to geometry: discs and rings for
stars and planets, wireframes for ships and stations, dots for rocks.

A VIEW holds at most 120 primitives (and 1024 bytes). They are added in
priority order: crosshair and target marker, your own ship, other ships
nearest first, then the sector's bodies, dust and stars. Weapons fire and
explosions are rendered after the ships (so ships get the sprite budget
first) but inserted just after the crosshair, so they draw on top.
Before any ship is drawn, room is held for up to eight suns, planets and
nebulae (two primitives each), so a detailed custom model can lose edges but
never hides a planet.
(With sprites a model is one primitive, so this matters mostly for
wireframes.)

## Battle films

Fights are filmed for the website, never shown in game, when a pilot
asks or a starbase was in it. A shot fired by or at a pilot starts a battle at that spot.
Action involving a ship already in a battle joins that battle wherever it
is (a reinforcement opening fire from 30 km, a chase drifting off), other
action within 15 km of its centre joins it too, and two battles that come
to share a ship are merged into the one recorded longer. Other ships within
20 km are filmed too. Ten times a second the recorder (`battles.py`) writes the ships
(stock model number, position, orientation, thrust, wrecked and overheated
sections), bolts, rockets and new explosions to a temporary gzip file
(format 2: a ship's destruction names the ship and its killer; format 3:
each bolt and rocket names its target). Ten seconds without a shot or a
hit ends the battle, unless a ship hostile to one of its pilots (a Vex that
has chosen to fight them, or a player who shot at them in the last minute)
is still within their sensor range, both in space (`Sim.engaged`): a standoff
(circling, lining up, missing) lasts until the hostile is gone, docked or out
of range. The film keeps 3 s after the last action. A film is 5 minutes at
most: a battle that goes on closes one there ("Still fighting: [sto] within
30 s films the last 5 min.") and starts the next.
Not filmed: fights with a practice drone, tests of a station's defenses
(`drill.py`: the waves, or the pilot's own attack), and battles under 3 s or
with no hit at all. A real battle a starbase has a part in is queued at once,
asked for or not, and its pilots are told so instead of asked. A battle over is held for 30 s (`{id}.held.gz`) and its pilots
get a system message: "Battle over: press [sto] within 30 s to film it."
The first of them to press [sto->] (ACTION 11) in time queues it for the
compositor; otherwise it is deleted (as are offers open when the server
stops or restarts). On a
server with a nightly restart (`nightly.py`, README) the films are made then,
with nobody online; without one, as they are asked for.

The compositor (`battlefilm.py`) runs later, in a low-priority child
process, one film at a time and only while the server has CPU and memory to
spare. Its camera director rides with the **pilot in the action**: the player
firing, or being fired at, right now. The camera sits close behind that
pilot (4 ship radii + 25 m, a little to the side and above, about 80 m for
a starter), looking past them at the hostile they are engaged with, so the
pilot is large in the foreground and the enemy is out in the distance. The
engaged hostile is the one the pilot is shooting at, or the one opening
fire on them, by each round's target (recorded since format 3; older
recordings: the ship the round is aimed at) or a kill. An engagement holds
while it is busy, stays on a destroyed foe's explosion for 3 s, and after
1.5 s of quiet gives way to the busiest one starting in the next 1.5 s
(the same pilot's first; a pilot more than 2 km off is noticed 2.5 s
sooner, so the camera can get there). With nothing going on it stays with
a pilot still in the fight, facing the nearest hostile. It never cuts: the
framing is smoothed relative to the pilot (direction and distance apart,
so a new hostile, or two ships passing, swings it round the pilot at its
distance over about a second), and a change of pilot is a minimum-jerk
flight that starts and ends gently (near the camera speed; a long way in at
most 2.5 s). It then turns just enough to keep the pilot in frame, and the
hostile too wherever both fit. A blast right on the camera (a hit on the
pilot it rides with) fades so it never fills the frame. A hit on a shield
crackles over the struck ship's hull: blue arcs on the plating (the hull drawn
once more, 2 % larger) that run out from where the shot met it, further for a
bigger blast, with a small explosion there. Both stay at that place on the hull
as the ship turns. The recording keeps the side a shot came from (`Effect.way`):
the ship moves on within the tick, by more than its length at speed. Films are 1280x720, 30 fps, H.264, with the default art
only, callsigns over the ships and a title card (sector, nearest body,
pilots, Vex count, kills).

## Network cadence

16 ticks/s simulation (clock.py: every duration, rate and chance in the
game is written in seconds and converted to ticks there; `Sim.ticks`
counts these base ticks), and one VIEW
per tick, flow-controlled by VIEW_ACK (at most 3 in flight), so the
calculator gets as many frames as it can draw and the picture is never
stale. Each VIEW shows the world as that tick left it. Steering
replays the pilot's own key timeline (Sim.set_input): an INPUT's controls
turn the ship from the moment it arrives, and the next INPUT's client
timestamp says how long the pilot really held them, so the server turns
on or back by the difference. Network jitter (and the calculator's Nagle
delays) then changes when the ship turns, never how far, and the server's
heading stays the pilot's. `Ship.lead` bounds how far the client's clock
may run ahead (250 ms, forgiven at 1 ms/s), so timestamps cannot buy
extra turning. The VIEW carries the turn rate, how far each primitive slides
in a turn (`slide`: the camera swings round the ship, so a shot at its muzzle
hardly moves and the ship itself not at all), and the INPUT it reflects with how long that INPUT's controls
had turned the ship (`in_seq`, `in_age`); the client knows its own
orientation when it sent that INPUT, so it pans the last view by exactly
how far it has turned beyond what the view shows (turn prediction). Clients get 16 VIEWs a second (one a
tick) unless the container is short of memory or
CPU. The higher of the two (shares of its memory limit and CPU quota; CPU
averaged over about 5 s, read from the container's own cgroup once a
second) sets the rate:

| load | VIEWs a second | back up below |
|---|---|---|
| under 80 % | 16 (every tick) | |
| 80 % | 8 (every 2nd) | 75 % |
| 90 % | 4 (every 4th) | 85 % |
| 95 % | 1 (every 16th) | 90 % |

When a pilot leaves, the log has their views drawn a second and the delay from
sending a view to its VIEW_ACK (`player ... views:`, session.ViewDelays), the
numbers to set the views in flight by.

The rate drops at once to the lowest step the load reaches and climbs back
one step per reading (once a second), each when the load is 5 % under that
step. Changes are logged. Outside a container nothing is cut.

**Dynamic tick rate.** If a tick's work fills 90 % of the tick (averaged
over 2 s) the server drops from 16 to 14 ticks a second, then 12, then 10,
at most one step every 3 s; each drop is a WARNING in the log and an alert
to every pilot. It climbs back a step once the work has stayed under 65 %
of the faster rate's tick for 10 s (an INFO line and a system message).
Struggling at 10 it cannot go lower: it logs an overload ERROR every 10 s
and tells pilots once to expect lag. Game time does not change: each step
advances `Sim.n` base ticks (1 or 2, by an accumulator, averaging
16 / rate), counters count down by `n`, rates
use `Sim.dt` and chances `Sim.per_step`, and periodic work uses
`Sim.every`, so flight, weapons and timers keep real time at any rate.

Views are rendered on the other CPU cores (render_pool.py): worker
processes each hold a copy of the world, replaced after every tick, and
render the views of the players assigned to them, keeping those players'
sprite caches. The main process keeps the simulation and the network and
sends each worker only the view number and the viewer's controls; the worker returns the encoded frames. A player whose
worker still has two of their views queued skips the next one. If a
worker dies, views are rendered inline again (logged). The geometry
(vertex and normal transforms, back-face tests, the starfield) is numpy
throughout. New sprites are rasterised on the GPU where there is one
(gpu.py: OpenGL 3.3 shaders over EGL, the mesh and sphere maths of
raster.py plus the supersampling box filter; each worker opens its own
context). Without a GPU, numba-compiled loops (accel.py) do the meshes and
the 4-bit encoder, and failing that numpy. A software OpenGL driver is
refused: it would be the CPU again. Picking each sprite's 16 colours
(Pillow) and the scene walk stay on the CPU. A client on a menu screen may stop acking; it then
gets one VIEW per second. STATUS is sent on change (at most every 2 ticks)
and at least once a second. CONTACTS and POWER twice a second. The server
drops clients that are silent for 10 s or exceed a 48-frame burst /
30 frames/s sustained.

## The end of the map

Nine rings open with the map's age. In the ninth stands **the Relic**, with the last
conventional boss. Its first defeat starts a countdown of 7 days, which every pilot
is told of (and again 3 days, 1 day and 1 hour before the end); then **ring 10**
opens, under the running game, and with it the invasion of the **Time-shifters**:
five sectors with a base in each, and raids on pilots' stations that grow with every
station they take (SHIPS.md, "The Time-shifters"; `endgame.py`). They fight with what
they can pay for: a day's credits from each base buy the ships for the next raids
and for the defense of their space (`fleet.py`), so every ship destroyed counts. When the five bases
are destroyed the invasion is over. The state is in `endgame.json`. Pilots are not
told how to win: announcements, two tactical summaries and a daily report on the PDA, and
the Missions screen's "The invasion" only hint. The World Map leaves the bases out, and
the website says nothing of the invasion at all: it is to be found out in the game.

**Treaties** (`treaty.py`) are how diplomacy points count here. While the invasion is
on, whoever holds a sector (the Vex near their posts and the Sun, Shades in void space, Magnars at a magnetar, Baryx at a black hole,
the Relic's machines) swarms a pilot who comes, and locks weapons. Without a diplomacy
point they open fire after 5 s, and pay nothing. With one they wait: 30 s without a shot
and the sector's boss hails. [y=] answers, a point buys the treaty, and the boss tells
what it knows of the Time-shifters. From then on, for that pilot alone, that sector's
hostiles are passive (and cannot be harmed by them), its boss does not come, and the
boss flies with them instead: it launches, docks and warps with them, fights what they
fight, and is back 30 min after it is shot down. One treaty a sector: at Home it is the
Corona by the Sun and the Champion elsewhere, and it covers all Vex there. Treaties are
in the pilot's record.

**The white hole.** The victory starts a month's countdown (`Endgame.until`), with
reminders a week, a day, an hour and 5 minutes before. From the next start a white hole
stands over the centre of the map. When its time comes the server starts again, and
`reality.py` renews the data before anything reads it: the map 1 x 1 and its age 0, no
stations, no shared blueprints, no invasion, and of each account's record only the
callsign. Sign-ins, bans, takedown strikes, chat, messages, news and films stay. The old
files are kept in `realities/<date>/`.

## The PDA

`/pda` on the website is the game's radio without a ship (`pda.py`): chat and private
messages as oneself, with what was said before, and the **news** (`news.py`): the map
grown, blueprints shared, bosses destroyed, the invasion, what an admin says. It can
be installed on a phone or a computer, and the news is an RSS feed too (`/news.xml`).
A pilot signs in with the account they play with; that puts nothing in space and
takes no seat.

## Roadmap

| Milestone | Scope | State |
|---|---|---|
| M0 | Protocol, server, Docker, fake client, CEbox harness | done |
| M1 | Calculator connects over lwIP, flies, HUD | done |
| M2 | 3-D flight, server-side rendering, shipyard, section damage, lasers + rockets | done |
| M2.5 | Continuous space, engine ratings + warp factor, power management, credits, client assets | done (this, protocol 1.3) |
| M3 | Refit at stations, more weapons, firing arcs, wingmen/AI escorts | next |
| M4 | OIDC login (cagscalclabs.net), persistent pilot records | |
| M5 | Trade and a market for credits; orbits | |
