# ExpanCE wire protocol, version 1.42

This file is the source of truth. `expance-client/PROTOCOL.md` must be a
byte-identical copy (the client repo has a check for this).

## Versioning

The version is **X.Y**. X is the formal release number. Y is the revision and
goes up with every private (pre-release) change. X changes only on a formal
release. Revisions may be incompatible, so until a release the server accepts
only an exact X.Y match (otherwise REJECT reason 1). A protocol change bumps Y
here and lands in both repos together.

| Version | Summary |
|---|---|
| 1.0 | 2-D sector view: SNAPSHOT entity lists, 8-bit INPUT |
| 1.1 | 3-D flight and server-side rendering (VIEW, CONTACTS), shipyard (PARTS, FRAMES, TEMPLATES, DESIGN, DESIGN_RESULT), section damage in STATUS, ACTION, 16-bit INPUT. SNAPSHOT removed |
| 1.2 | VIEW_ACK: VIEW flow control, so a slow client gets fewer frames instead of a growing delay |
| 1.3 | Continuous space (256 × 256 sectors of 65 536 light-seconds, no sector walls), real-scale bodies, variable speed and warp 2^N c (WARP message removed; ACTION speed/warp codes, COURSE autopilot), credits, generator/power management (POWER, POWER_SET), shields and sensors, client assets (ASSET in chunks, ASSET_MANIFEST, ASSET_RESULT; models, solid meshes and textures), server-rendered 4-bit sprites (SPRITE, VIEW op SPRITE), a server-set art palette (PALETTE), NOTICE, cargo and supplies (TRADE, MARKET), pilot-initiated docking and planetary orbit (ACTION 9, STATUS flag 0x40), refit while docked (DESIGN after launch), credit caches (CONTACTS kind 7, credits reason 4). New layouts for SECTOR, STATUS, CONTACTS, PARTS, FRAMES, DESIGN_RESULT |
| 1.4 | Sign-in: on a server with accounts, HELLO is answered with LOGIN (a code to enter on another device) before WELCOME; REJECT reasons 5 (sign-in failed) and 6 (callsign bound to another account) |
| 1.5 | Tactical sensors: TARGET (lock a contact, optionally intercept it); CONTACTS kinds are per viewer (ally / enemy / neutral) and list ships out to 20 sensor ranges; MESSAGE channel 3 (alert); EVENT 11 (your shot hit); station modules on MARKET (item ids 0x80 \| part, fitted on the spot); VIEW 16/s (numbered view slots, looking ahead between ticks), VIEW header `turn`, `own_at`, `own_n` for client turn prediction, VIEW_ACK window 3; MARKET 0xF0 practice drone; ALERT also for incoming rounds; red CROSS = firing solution |
| 1.6 | Steering takes effect when an INPUT arrives, not at the next tick; VIEW header `in_seq`, `in_age` (the INPUT a view reflects), so turn prediction needs no round-trip estimate |
| 1.7 | INPUT `u16 t` (the client's clock): steering replays the pilot's own key timeline, so network jitter no longer changes how far the ship turns; VIEW `in_age` counts how long `in_seq`'s controls had been applied |
| 1.8 | TARGET flag 0x02: follow mode (the autopilot stays on the locked ship at its own turn rate while sensors are above 50 %) |
| 1.9 | Saved sign-in: TOKENS (a session token and the provider's refresh token) after a sign-in; HELLO sends them back, so a calculator stays signed in across server restarts |
| 1.10 | Alloys and the ship's workshop: SYSTEMS_OP / SYSTEMS (repair a part from alloy plates in the hold, rebuild it in a better alloy); MARKET items 4–6 (steel, titanium and durasteel plates; durasteel is not sold). A destroyed Vex pays its bounty and salvage plates straight to the killer: credit caches (CONTACTS kind 7, credits reason 4) are no longer sent |
| 1.11 | SECTOR bodies carry a name (`str`, at most 12 chars; empty = the client names it). The alpha world is the solar system |
| 1.12 | The hull frame has an alloy too: SYSTEMS carries the hull row's `hull_alloy`, `hull_plates` and `hull_build_s` after `hull`, and SYSTEMS_OP op 2 (rebuild) takes section 0xFF. Hull repairs are paid in the frame's alloy |
| 1.13 | Weapons and the workshop queue: weapons fire from their section's mount within an arc; ACTION 10 fire at will; power failure (STATUS `flags2` after `credits`); MARKET rows carry a category (`cat` after `max_buy`, up to 24 rows) and sell salvo rockets, heavy torpedoes and hardpoint kits (items 7–9); PARTS may span several frames (`total`, `first` before `count`); SYSTEMS carries `queued`, `kits`, `slot_plates`, `slot_mask` after `hull_build_s`; SYSTEMS_OP ops 4–7 (part stats, upgrade, load a munition, fit a hardpoint) and the PART message (0xA7); a design row may be longer than the frame's slot count by the hardpoints fitted |
| 1.14 | Saved sign-in without sending secrets again: TOKENS carries a session ID (8 bytes) and a key (32 bytes); HELLO names the ID only, the server answers CHALLENGE (0x86, a nonce) and the client proves it holds the key with PROOF (0x04, an HMAC-SHA256). The provider's refresh token is no longer sent to the client |
| 1.15 | MARKET also answers TRADE in space: `station` 0xFF, the hold's capacity and mass, and one row per item in the hold (prices 0), for the client's hold view; station modules include the launchers (rocket pod, torpedo tube, dart rack) |
| 1.16 | ACTION 11 asks for the film of the battle the pilot was just in: a battle over is offered to its pilots (a MESSAGE) for 30 s, and filmed only if one of them asks |
| 1.17 | Engaging and combat modes: ACTION 2 engages (locks the next contact and follows it) or disengages; ACTIONs 12–14 pick the combat mode (ATK Z80, ATK eZ80, DEFENSE); steering and speed keys no longer end follow mode; STATUS `flags2` 0x04 engaged and bits 3–4 the mode; `weapon_sel` 0xFF while ATK eZ80 finds nothing bearing. Every weapon's arc is 45° (67.5° on a dorsal or ventral mount); each shield emitter's section is a facet covering the hits nearest it |
| 1.18 | Chat: CHAT (0x1A) sends a line to everyone on the server; CHAT (0x9C) delivers one, with the sender's callsign or WEB (the website's World Map page) |
| 1.19 | One clock: the server ticks **16 times a second** (was 10) and draws every VIEW on a tick (no more views looking ahead between ticks); WELCOME `tick_rate` = 16. No message changes |
| 1.20 | Moving bodies and gravity: bodies orbit, so SECTOR is also resent every 30 s with their current positions (the list and its order do not change); body kind 6 black hole; EVENT 8 (dropped out of warp) reason 5, a gravity well |
| 1.21 | Station screens the server lays out: PANEL (0xA8) and PANEL_OP (0x1B), replacing MARKET / TRADE on the client (both stay on the server); player stations: CONTACTS kind 8, and finished ones listed in SECTOR after the bodies (the list can change); EVENT 8 reason 6, star heat; the tick rate may drop under load (WELCOME `tick_rate` is the current rate) |
| 1.22 | Gravity on the sensors: STATUS `grav`, `grav_dir`, `grav_flat` after `flags2`; one weapon may go aft |
| 1.23 | The patrol mission on the sensors: STATUS `patrol_sx`, `patrol_sy`, `patrol_body`, `patrol_done`, `patrol_need` after `grav_flat`; collision warnings: STATUS `flags2` 0x20 |
| 1.24 | Blueprints: the PARTS catalog lists only what the pilot can have built, and is sent again when a blueprint is unlocked or shared; up to 32 parts (ids 24 Advanced drive, 25 Corona drive, 26 Solar pulse); shield charge by section: STATUS `shield` after `patrol_need` |
| 1.25 | Turning and what is near the ship: VIEW `slide` runs say how far each primitive moves when the client pans for the pilot's own turn; they replace `own_at` / `own_n` |
| 1.26 | The cloaking device: ACTION 15, STATUS `flags2` 0x40 / 0x80, part 27; part 28, the Slipstream drive; readings that fail in void space (255 in CONTACTS `hull`, STATUS `target_hull` and LONGSCAN `hostiles`); PART upgrades go past level 3, and `cost` may be stealth points. SYSTEMS tells hardpoints (`slot_jobs`, `slot_section`, `slot_left`; SYSTEMS_OP 8) from the other jobs. Reactor gas: STATUS `gas`, POWER `gas` and `gas_minutes`, items 11–14. LONGSCAN lists only the sectors the pilot has been in; weapons fire in warp at a ship in the same warp field. The light of what shines nearby: VIEW flag 0x08 and its glow block, ten palette entries kept for it; part 29, the Auto-repair module, stat 19 (repair rate) |
| 1.27 | The QI Drive: ACTION 16, part 30, stat 20 (precision). Sectors may be of ring 10, which opens while the server runs. The glow's rings are a sprite: VIEW's glow block is only colours (a 1.26 client shows it right too) |
| 1.28 | Planet missions: PANEL 4 (Missions), which the server also sends unasked while it is open; item 15, freight crates; HINT (0xA9) and the marks of missions in VIEW |
| 1.29 | A fourth alloy, electrum: SYSTEMS has its plates after durasteel's, and `alloy` goes to 3; items 16 (electrum, the mineral) and 17 (electrum plate). A player station may have a Buy tab, makes goods (Fabricator) and can move: PANEL only, no new messages |
| 1.30 | Scanning a locked ship: PANEL 5 (Intel), opened with PANEL_OP key 0 and sent unasked while it is open; upgrade stats 23, Intel, and 24, Intel resist |
| 1.31 | UI (0xAA) and UI_ACK (0x1C) replace PANEL and PANEL_OP |
| 1.32 | Several targets at once: ACTION 17, STATUS `multi` and `extra` at its end, upgrade stat 25, Targeting |
| 1.33 | ACTIONs 18 and 19 move charge between the shield facets |
| 1.34 | The heavy ships: a section of a design has up to 5 slots, SYSTEMS up to 30 rows, PARTS up to 40 parts; frames 3 Heavy Cruiser and 4 Heavy Corvette, parts 33 Advanced shields, 34 Advanced emitter and 35 Quantum drive, upgrade stat 26, Boost |
| 1.35 | Pages behind a panel row: UI_ACK key 10 (STAT) and UI flag 0x08 (a page is open: STAT and CLEAR go back). Station screens: Store is now Vault, one for each pilot; a station's inventory is on its Station tab |
| 1.36 | The PDA, the chart's fourth page: UI class 2, sub 3. A planet mission may pay in intel (its row says Intel for the credits) |
| 1.37 | The quantum teleporter: part 39, upgrade stats 27 Scramble, 28 Intrusion, 29 Efficiency and 30 Beam range; its screen, the chart's fifth page: UI class 7, UI_ACK key 11 (ALPHA) |
| 1.38 | Building on a player station in the shipyard: DESIGN of frame 200, with the station's PARTS, FRAMES and TEMPLATES sent first (below, TEMPLATES). Its Station tab is now two, Base Inv and Base Build; no new messages |
| 1.39 | Point defense: ACTION 20 |
| 1.40 | CONTACTS kinds 9 (ally) and 10 (a pilot who attacked you); kind 1 is any other pilot. CHAT flag 0x04: a note, "KAI signed in". Panel 7: ALPHA sends cargo to a pilot (a page), in place of the trade |
| 1.41 | STATUS weapon states 4 (switched off by the pilot) and 5 (scrambled); 2 is now only a weapon knocked out. STATUS `orders` at its end. Palette entries 47, 103, 159 and 215 are the client's. PARTS up to 48 parts; parts 41 Large hold, 42 Freight hold and 43 Bulk hold |
| 1.42 | Two endgame alloys: neutronium (`alloy` 4, item 20) and voidsteel (`alloy` 5, item 21), plus item 19 (exotic particle, harvested in void dark-energy clouds); SYSTEMS `plates` carries all six alloys (`steel..voidsteel`). STATUS `orders` 0x80: a black hole has the ship |

## Transport

- TCP, default port **7470**. Plain TCP for now; TLS (lwIP-CE altcp_tls) is a
  later option that does not change framing.
- All integers are **little-endian** (eZ80 native). `i8`/`u8` are 1 byte,
  `i16`/`u16` 2, `u24` 3, `i32`/`u32` 4.
- Strings are `u8 length` + bytes, ASCII 0x20–0x7E only, no terminator.
- `fix32` is an `i32` fixed-point value in **light-seconds with 16 fraction
  bits** (1 unit = 1/65536 ls ≈ 4.57 km), so ±32768 ls.

## Framing

```
u16 length   // number of bytes that follow (type + payload), 1..1024
u8  type
...payload
```

A receiver that sees `length == 0` or `length > 1024`, or an unknown `type` before
WELCOME, closes the connection. Unknown types after WELCOME are skipped (forward
compatibility). Types `0x01–0x7F` go client→server, `0x80–0xFF` server→client.
Trailing bytes after a known message's fields are ignored.

## World, units and axes

- Space is continuous. The galaxy is a flat grid of **256 × 256 sectors**
  addressed `(sx, sy)`, each `u8`. Each sector spans the full `i16` range of
  light-seconds on x and y (65 536 ls ≈ 131 AU) around its centre, and the
  galaxy is one sector thick (z within ±32 768 ls). Flying past a sector's edge
  moves the ship into the next sector on that axis (the server sends a new
  SECTOR); only the outer rim of the galaxy stops a ship.
- The server simulates in metres and never sends raw positions of other
  entities. The client gets pre-projected draw lists (VIEW), radar/bearing
  data (CONTACTS) and its own ship state (STATUS).
- Chart positions (SECTOR bodies, own position in STATUS) are `fix32`
  light-seconds from the sector centre: +x is chart right, +y is chart up,
  +z is out of the chart. Headings and bearings are `u8` angles on the chart:
  0 = +x, 64 = +y, 128 = −x, 192 = −y.
- Speed: sublight up to the engine's rating (a fraction of c, c = 299 792 458
  m/s); warp factor N (0.1 steps) moves at **2^N c**. Warp is just speed:
  no jumps, no special travel.
- Ship sections, in this order everywhere: **0 fore, 1 aft, 2 port,
  3 starboard, 4 dorsal, 5 ventral**.
- The server simulates at **16 ticks/s**; `tick` is a free-running `u16`.

## Client → server

| type | name   | payload |
|------|--------|---------|
| 0x01 | HELLO  | `u8 major` (=1), `u8 minor` (=23), `str name` (1–16 chars), `u8 n` (0 or 8), `n` bytes session ID: the saved sign-in this client holds for this server, or none (below) |
| 0x02 | PING   | `u16 token` |
| 0x03 | BYE    | — |
| 0x04 | PROOF  | `32 bytes mac`: the answer to CHALLENGE (below) |
| 0x10 | INPUT  | `u8 seq`, `u16 controls` (bitfield below), `u16 t`: the client's clock when it sent this (ms, wrapping) |
| 0x12 | SCAN   | — (request LONGSCAN of the surrounding sectors) |
| 0x13 | ACTION | `u8 action` (below), one-shot |
| 0x14 | VIEW_ACK | `u16 tick`: the number of the newest VIEW the client has consumed |
| 0x15 | POWER_SET | `u8 system`, `u8 level` (0–10, ×10 %) |
| 0x16 | COURSE | `u8 sx`, `u8 sy`, `u8 body` (index into that sector's SECTOR list, 0xFF = the sector centre). A body of a sector the pilot has never entered is refused; its centre is not |
| 0x17 | TRADE | `u8 item`, `i16 count`: buy (> 0) or sell (< 0) at the station the ship is docked at; 0 asks for the MARKET. Answered with MARKET (legacy since 1.21: clients use PANEL_OP) |
| 0x18 | TARGET | `u16 id` (a CONTACTS ship id, 0 = clear the lock), `u8 flags` (`0x01` also set an intercept course, `0x02` follow it; other bits 0) |
| 0x19 | SYSTEMS_OP | `u8 op` (0 query, 1 repair, 2 rebuild, 3 stop the current job, 4 part stats, 5 upgrade a stat, 6 load a munition, 7 fit a hardpoint, 8 stop the first hardpoint (1.26), 9 switch a module off or on), `u8 section` (0–5, 0xFF = the hull), `u8 slot`, `u8 alloy` (op 2: 0 steel, 1 titanium, 2 durasteel; op 5: the stat; op 6: the MARKET item; op 9: 0 off, 1 on; else 0). Ops 0–3 and 7–9 are answered with SYSTEMS, ops 4–6 with PART (below) |
| 0x1A | CHAT | `str text` (1–64 chars): a chat line for everyone on the server (below) |
| 0x1B | PANEL_OP | `u8 panel`, `u8 tab`, `u8 row` (absolute index in the list), `u8 key`, `str text` (≤ 16 chars, key 8 only; else ""): a key on a PANEL screen. Answered with PANEL (below) |
| 0x20 | DESIGN | `u8 mode` (0 check, 1 commission), `design` (below) |
| 0x21 | ASSET  | `u8 tag`, `u16 total`, `u16 at`, bytes: one chunk of an asset value (below) |
| 0x22 | ASSET_MANIFEST | `u8 count` (≤ 32), `count` × `{u8 tag, u8 format}` |

Type 0x11 (WARP in 1.1–1.2) is retired; warp is now an ACTION.

`controls` bits: `0x0001` pitch up (nose up), `0x0002` pitch down, `0x0004` yaw
left, `0x0008` yaw right, `0x0010` roll left, `0x0020` roll right, `0x0100`
fire selected weapon group. Other bits (including `0x0040`/`0x0080`, the old
throttle bits) must be 0. The latest INPUT holds until a new one arrives
(held-key semantics). Steering (pitch, yaw, roll) replays the pilot's own
timeline: an INPUT's controls start turning the ship the moment it
arrives, not at the next tick, and when the next INPUT arrives the server
makes the old controls' turn last exactly as long as the client held them
(the difference of the two `t`), turning on or back by the difference.
Network jitter thus changes when the ship turns, never how far. The
server bounds how far the client's clock may run ahead of its own (250 ms,
forgiven at 1 ms/s), so `t` cannot buy extra turning. Everything else
(firing included) takes effect at the next tick. The client sends INPUT when `controls`
changes and at least every 2 s as a keepalive. The server drops a client that
is silent for 10 s.

ACTION codes:

| code | action |
|---|---|
| 1 | next weapon group |
| 2 | engage: lock the next contact and follow it, or (engaged) disengage (below) |
| 3 | toggle camera (first / third person) |
| 4 | all stop: set speed 0, drop out of warp, cancel the course |
| 5 | speed up: next step of the sublight speed ladder, or warp factor +0.1 while in warp |
| 6 | speed down: previous ladder step, or warp factor −0.1 (not below 1.0) |
| 7 | warp toggle: engage at the warp setting, or drop to sublight |
| 8 | cancel the autopilot course |
| 9 | dock / orbit: dock at a station in range, else orbit a planet in range; in orbit, leave it; with nothing in range, the server answers with a PANEL to show (panel 3, below) |
| 10 | fire at will at the locked target (below) |
| 11 | film the battle just over (below) |
| 12 | combat mode ATK Z80 (below) |
| 13 | combat mode ATK eZ80 |
| 14 | combat mode DEFENSE |
| 15 | cloaking device on / off (1.26, below) |
| 16 | QI Drive: jump to the course's mark (1.27, below) |
| 17 | multi-target: one lock, or as many as the sensors keep (below, 1.32) |
| 18 | shields: share the charge equally between the facets (below, 1.33) |
| 19 | shields: keep the charge on the facets facing the locked ships (below, 1.33) |
| 20 | point defense on / off (below, 1.39) |

**Cloak** (ACTION 15). A ship with a working cloaking device is hidden: no
other pilot's VIEW draws it, and CONTACTS lists it only for a ship whose
sensors have found it. Those are tried against its cloak every 8 s, and what
they find they keep until the next try. A lock on a ship that is lost to the
sensors is dropped (a MESSAGE). Firing drops the cloak; it is back 6 s after the
last shot. It needs 25 % of the device's hit points and power, and does not
work in warp or docked. STATUS `flags2` says how it stands.

**QI Drive** (ACTION 16, 1.27). With one fitted (part 30), the ship is at once
near the mark of its COURSE, wherever on the map that is: at random within the
drive's radius (1,000 km, down to 50 km with its upgrades), at rest and clear of
every body. The client sends COURSE first, then ACTION 16. A jump takes 300 PU
at once, so it needs that much in the capacitor, and guns that have been cold
for 3 s. Done, the course is over (EVENT 9, and a SECTOR if it is another one);
refused, a system MESSAGE says why and the ship flies the course.

**Battle films** (where the server makes them): when a battle a pilot
fought in is over, each of its pilots gets a system MESSAGE, "Battle over:
press [sto] within 30 s to film it." ACTION 11 within those 30 s queues the
film (for the website's World Map page); the answer is a system MESSAGE
("Filming it: ...", "That battle is being filmed already.", "No battle to
film: ...", or "Battle films are off on this server."). A battle nobody asks
for is deleted, never filmed. The client sends ACTION 11 on [sto->].

Unknown codes are ignored. The sublight ladder is 0, 10, 25, 50, 100, 150,
200, 300, 500 m/s, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000 km/s, then 0.01c,
0.02c, 0.05c, 0.1c, 0.15c, … in 0.05c steps; the top step is the engine's
current maximum. Warp is refused without a working warp-capable engine, in
a weapons lock (firing in the last second) or while docked. No weapon fires
in warp, except at a ship in the same warp field: a Ghost riding the ship's
wake, and only from a mount that bears on it.

**Firing arcs.** A weapon fires out of its section's mount: fore along the
nose, aft behind, port to the left, starboard to the right, dorsal up and
ventral down. It engages a target only within its arc (half-angle about
that axis): 45° for every weapon (a 90° cone), and 67.5° (a 135° cone) on a
dorsal or ventral mount. Guided rounds turn toward their target after
launch.

**Shields.** Each section with a working shield emitter is a facet of the
shield; emitters in the same section pool into one. A hit is taken by the
facet whose section faces nearest the direction it came from: one emitter
covers the whole ship, two split it in half, and so on, up to six. Each
facet charges from its own emitters, and a hit drains only the facet it
struck (what it cannot soak reaches the hull). STATUS `shields` is all the
facets together.

**Fire at will** (ACTION 10) needs a locked hostile target and takes 5 PU
from the capacitor (refused with a MESSAGE otherwise). Every weapon that is
ready and has the target in its arc then empties: an energy weapon fires
its volley (its Volley stat, PART), a launcher its magazine, one shot per
weapon every 0.2 s while the target stays in its arc and the power holds.
STATUS `flags2` 0x02 is set while a volley is under way. Ordinary fire
(controls 0x0100) still works meanwhile.

COURSE engages the autopilot: the ship turns toward the target, picks its own
sublight speed or warp factor (never above what the engines and
power allow), drops out of warp near the target and stops
nearby: about 5 km from a ship-sized point, at docking range of a station,
or in high orbit of a planet or star. Pitch, yaw, roll, speed and warp
inputs cancel the course. EVENT 9 reports arrival.

TARGET locks a ship that CONTACTS lists (any range it is listed at); a ship
that is not listed is refused with a MESSAGE. With flag 0x01 it also sets an
intercept course: the autopilot follows the ship as it moves (warping on
long legs), and ends about 2.5 km from it matching its speed (EVENT 9 with
body 0xFF). A lost contact cancels the course with a MESSAGE. Intercept is
refused while docked. The lock drops when the ship leaves sensor range.

With flag 0x02 (it wins over 0x01) the ship follows the locked ship instead:
the autopilot keeps it in the firing arc of the selected weapon group (the
nose, for a fore mount; the ship turns its side or back to it for a side
or aft mount; a ship without weapons, the nose), leading it by its
velocity and turning no faster than the ship's own turn rate, and paces it at sublight (dropping out of warp)
inside the selected weapon's full-damage range: 80 % of it, 800 m to 2 km
(1.5 km with a launcher selected; it changes when the weapon group does).
It never arrives; it needs the ship's sensors above 50 % effectiveness
(refused with a MESSAGE otherwise). STATUS shows it as an autopilot course
(flag 0x04) and as engaged (`flags2` 0x04). Steering stays the pilot's:
held pitch, yaw or roll overrides the turn, and the autopilot turns back
when it is let go (VIEW `turn` is the pilot's rate). The speed keys and
ACTION 4 take the throttle (the ship stops pacing the target but stays
engaged). It ends, with a MESSAGE, on ACTION 2 again, warp, ACTION 8, a
COURSE, a lost or changed lock (TARGET without 0x02 included), or sensors
falling to 50 % or below; the lock stays.

**Engaging** (ACTION 2, the client's X,T,θ,n): not engaged, it locks the
next contact (the nearest first, then the next nearest after the current
lock) and follows it as TARGET 0x02 does; engaged, it disengages and keeps
the lock. The combat mode (ACTIONs 12–14, kept until changed; ATK Z80 to
start with) decides how the ship turns while engaged:

- **ATK Z80** (0): the selected weapon group's mount toward the target, as above.
- **ATK eZ80** (1): the pilot steers. Each tick the server selects the
  strongest weapon with the target in its arc and reach (bolt damage, or
  the loaded round's warhead), or none (`weapon_sel` 0xFF); fire (controls
  0x0100) fires every weapon that bears.
- **DEFENSE** (2): the shield facet with the most charge toward the target
  (with no shield up, the section with the most armour and structure
  left); it keeps a facing until another is a quarter stronger.

STATUS `flags2` bits 3–4 carry the mode.

**Multi-target** (ACTION 17, the client's [apps], 1.32) switches between one
lock and several, for a ship whose best working sensor array has the
Targeting upgrade (stat 25): 2 ships at once at level 1, 3 at level 2;
otherwise it is refused with a MESSAGE. While it is on, the server locks the
nearest ships that are hostile to the pilot (never a neutral one) within
30 km, beside the locked target, and keeps the list filled. With the target
gone the next one takes its place, and an engaged ship goes on to it. With
more than one locked, fire (controls 0x0100) fires every weapon that bears on
any of them, in every mode and engaged or not, each at the ship it bears on
(one that bears on several takes them in turn); so does fire at will. The autopilot and DEFENSE
follow the target. With more than one ship locked, ATK Z80 is not available:
the mode becomes ATK eZ80, and ACTION 12 is refused with a MESSAGE. STATUS
`multi` and `extra` show it; it is off after signing on.

**Shield orders** (1.33) move charge between the ship's shield facets; none is
made, and no facet takes more than it can hold. ACTION 18 (the client's `(`)
shares all of it equally, once and at once. ACTION 19 (`)`) keeps the charge on
the facets that face the locked ships (all of them, with several locked),
whether they have been hit or not: the server works out which facet faces each
from the emitters fitted. The others give in proportion to what they have, at
half the ship's whole pool a second, and it follows as ship and targets turn,
also to ships locked later, until ACTION 18 or docking ends it. A facet that
faces a locked ship charges up to 200 % of its capacity; each % over 100 heats
its section by 0.25 a second, and one that faces none sheds what is over. Both are
answered with a MESSAGE; STATUS `shield` shows the result. (Before
2026-12-28 ACTION 19 filled the facets hit in the last 5 s, once.)

**Point defense** (ACTION 20, the client's `.`, 1.39) is switched on and off,
answered with a MESSAGE; with no laser that can do it, it stays off and the
MESSAGE says so. While it is on, every laser (pulse, burst, beam) with the
Efficiency upgrade (stat 3) fires by itself at rounds on their way to the ship,
in its arc and within half its range, before the pilot's own fire. Each shot
costs 1 PU more than usual. A bolt flies straight to where the round would be if
it kept its course, and hits only if it passes through it: one that speeds up or
turns meanwhile is missed. A round has 30 (dart), 90 (rocket), 180 (torpedo) or
300 (heavy, temporal and grav torpedo) hit points. It holds its fire docked, at warp and
under cloak. The setting is kept with the ship. A player station always does it,
each laser on its own side. Its shots are ordinary bolts in VIEW.

ACTION 9 (the client's [y=]) is the only way to dock; nothing docks by
itself. Within a station's ring + 600 m and out of warp, it sets the speed to
0, cancels the course and docks (EVENT 5) once the ship is at 30 m/s or less;
throttle, a course, warp or leaving range first cancels it. Otherwise, within
6 radii of a planet's centre, the ship enters a circular orbit at its current
height (STATUS flag 0x40) at the planet's real orbital speed, which STATUS
reports as its speed. Steering and firing still work in orbit; ACTION 9
again, 4, 5, 6, 7 or a COURSE leave it. Each outcome is also explained in a
MESSAGE (system channel).

POWER_SET systems: 0 engines, 1 shields, 2 sensors, 3 weapons, 4 cooling,
5 maneuvering (RCS), 6 life support (fixed at 10, cannot be set). Unknown
systems and levels above 10 are ignored.

INPUT, ACTION, VIEW_ACK, POWER_SET, COURSE, SCAN, TRADE, TARGET and PANEL_OP are ignored until the
ship has launched (see Session flow).

VIEW_ACK is flow control. The client sends it after it has decoded a VIEW,
at most once per main-loop pass, for the newest VIEW it took in. The server
keeps at most **3** VIEWs unacknowledged; while three are in flight it skips
VIEW for that client. The frame rate follows how fast the client draws, and
the picture is never more than a couple of frames old. If no VIEW_ACK
arrives for 1 s the server sends one VIEW anyway, so a lost ack cannot stall
the view. An ack for a tick that was not sent is ignored. (A client showing
a full-screen menu may simply stop acking: it then gets 1 VIEW/s.)

**Chat.** CHAT (0x1A) is accepted any time after WELCOME, in the shipyard
too. The server keeps printable ASCII, turns each run of spaces into one,
trims the ends and cuts the line to 64 characters; a line left empty is
dropped. A pilot may send 3 lines at once, then one every 2 s; a line
over that is dropped with a system MESSAGE. Every line goes to every
player past WELCOME as CHAT (0x9C), the sender's own line included
(flag 0x02), so the sender's log shows what was sent. `from` is the
pilot's callsign. Lines typed on the website's World Map page come with
flag 0x01, `from` WEB or the handle the visitor chose; one longer than 64
characters comes as several CHATs. The website shows pilots' lines as bubbles at
their markers on its map (which runs two minutes behind the game). The
server logs every line.
With flag 0x04 (1.40) `text` is not said by `from` but of them: "signed in" or
"signed out", shown as `KAI signed in`, without the colon. A pilot who is back
within 30 s of a lost connection has done neither, and the very first time is an ALERT ("KAI has
joined the server!") in its place.

A line that starts with `/` is a command: it is not sent on, and the server
answers its sender with system MESSAGEs. A private message (`/msg`) reaches
its one recipient as a CHAT whose text starts with `[PM] `.

### design

```
u8 frame_id
6 × { u8 n (0..5, must equal the frame's slot count plus the hardpoints fitted
         to that section), n × u8 part_id (0 = empty) }
```

### Assets

A client may carry its own ship design (a mesh, model or texture) and its
own colours. Everything else in space, including stations, stars, planets,
asteroids, nebulae and the Vex, is always the server's default art. On the
calculator it lives in the AppVar **`EXPASSET`**: the ASCII magic
`ExpanCEASSETS` (13 bytes), then a TLV array to the end of the AppVar:

```
u8  tag
u16 len             // bytes of value
len × u8 value      // value[0] = format: 1 model, 2 texture, 3 mesh, 4 palette
```

| tag | object | usual format |
|---|---|---|
| 0 | the player's own ship | mesh, model or texture |
| 1–6 | retired (scenery in early 1.3 drafts); refused | |
| 7 | art palette | palette |
| 8–31 | reserved; refused | |

```
model:   u8 format (=1)
         u8 nverts (1..64), u8 nedges (1..128)
         nverts × { i8 fwd, i8 right, i8 up }      // body axes, any scale
         nedges × { u8 a, u8 b, u8 section, u8 color }
                  // a, b < nverts; section 0..5 or 255 (none);
                  // color 0 = the object's usual colour, else a palette index < 20
texture: u8 format (=2)
         u8 w (1..64), u8 h (1..64)
         w × h × u8 pixels, row by row   // palette indices 0..254, 255 = transparent
palette: u8 format (=4)
         u8 count (1..236)
         count × { u8 r, u8 g, u8 b }    // art palette entries 20 .. 20+count-1

mesh:    u8 format (=3)
         u8 nverts (1..64), u8 nfaces (1..96), u8 nedges (0..64)
         nverts × { i8 fwd, i8 right, i8 up }
         nfaces × { u8 a, u8 b, u8 c, u8 section, u8 color }
                  // a, b, c < nverts; section as for model edges;
                  // color bits 0-4: 0 = usual colour, else palette < 20;
                  // bit 7: two-sided; bits 5-6 must be 0
         nedges × { u8 a, u8 b, u8 section, u8 color }   // detail lines, as model edges
```

(The texture layout after the format byte is a graphx `gfx_sprite_t`.
Texture pixels index the pack's own palette: entries 0–19 are the UI
colours, 20 and up the pack's palette entry if it has one, else the
default art palette.)

A mesh face is seen from the side its normal (b − a) × (c − a) points to,
computed on the (fwd, right, up) triples: wind faces so the normal points
out of the solid. A two-sided face (a wing, a fin) is seen from both sides.
The server renders meshes into sprites (below): faces turned away are
culled, the rest are z-buffered, anti-aliased and lit per pixel by a fixed
key light, smoothly across edges under 35° and flat across sharper ones.
Detail edges are drawn over the faces they lie on. A face's colour,
like an edge's, turns orange/red when its section overheats and dim when
the section is destroyed.

After WELCOME the client sends ASSET_MANIFEST listing every tag it has, then
uploads every entry (models, meshes, textures, palette) as ASSET chunks:
`total` is the length of the whole value (format byte first, at most 4099
bytes), `at` where the chunk starts. A value's chunks are sent in order,
starting at `at` = 0, and each frame stays within 1024 bytes. The server
answers each finished value with ASSET_RESULT ("Asset accepted." or "Asset
rejected: why."); a chunk out of order discards that value. Values for
any other tag, or in a format the tag does not take, are not stored: the
server answers the last chunk with ASSET_RESULT ok=0. Models are
scaled to the hull's size (the longest vertex becomes the hull radius). An
accepted palette is answered with PALETTE (before its ASSET_RESULT), and
every sprite after it uses the new colours.

**Who sees custom assets.** A client's custom ship (tag 0) is drawn for
that client and for the other players near it. The palette (tag 7)
changes only that client's own view. Without them, the server draws its
**default art set** (original to ExpanCE, CC0). Uploads are held in memory for the connection
only. The server may withhold a custom ship from other players (stock-only
mode for recordings, or after a takedown), and may refuse a callsign's
assets entirely (repeat-infringer policy). A refused pack is answered with
NOTICE "Custom assets disabled", and its ASSET values with ASSET_RESULT
ok=0. Otherwise, when an ASSET_MANIFEST lists any assets, the server
answers once per connection with a NOTICE explaining this. A later
ASSET_MANIFEST replaces the earlier one; an asset is kept until replaced.

## Server → client

| type | name          | payload |
|------|---------------|---------|
| 0x81 | WELCOME       | `u8 major`, `u8 minor`, `u16 player_id`, `u8 tick_rate` (16; less while the server is overloaded, below), `u8 flags`, `str motd` |
| 0x82 | REJECT        | `u8 reason`, `str text`, then the server closes |
| 0x83 | PONG          | `u16 token` |
| 0x84 | LOGIN         | `u16 expires` (seconds), `str url` (≤ 96 chars), `str code` (≤ 16 chars): sign in before WELCOME (below) |
| 0x85 | TOKENS        | `8 bytes id`, `32 bytes key`: a saved sign-in; keep both for this server (below) |
| 0x86 | CHALLENGE     | `16 bytes nonce`: HELLO's session ID is known; prove the key with PROOF (below) |
| 0x90 | SECTOR        | sector chart, on launch, whenever the ship enters another sector, and every 30 s while the bodies move (below) |
| 0x92 | STATUS        | own ship (below), on change (≤ 5/s) and at least 1/s |
| 0x93 | EVENT         | `u8 kind`, `u16 a`, `u16 b` (below) |
| 0x94 | MESSAGE       | `u8 channel`, `str text` (0 = system, 1 = mission, 2 = hail, 3 = alert: a contact turned hostile, a round homing on you within 4 km) |
| 0x95 | LONGSCAN      | `u8 count` (≤ 49), then `count` × `{u8 sx, u8 sy, u8 hostiles, u8 stations, u8 stars}`; `hostiles` 255 = the reading fails (void space). Only sectors the pilot has entered are listed: those in scan range first, then the nearest of the rest |
| 0x96 | VIEW          | draw list for the viewport, 16 per second (below) |
| 0x97 | CONTACTS      | sensor contacts, 2/s (below) |
| 0x98 | POWER         | power state, 2/s while launched (below) |
| 0x99 | SPRITE        | a chunk of sprite data for the client's sprite pool (below) |
| 0x9A | PALETTE       | `u8 first` (≥ 20), `u8 count` (≥ 1, first + count ≤ 256), `count × {u8 r, u8 g, u8 b}`: art palette entries |
| 0x9B | NOTICE        | `u8 flags` (0), `str title`, `u16 len` (≤ 600), `len × u8 text` (printable ASCII and `\n`): a message box the player dismisses |
| 0x9C | CHAT          | `u8 flags`, `str from` (≤ 16 chars), `str text` (≤ 64 chars): a chat line (see **Chat** above) |
| 0xA0 | PARTS         | shipyard parts catalog (below) |
| 0xA1 | DESIGN_RESULT | answer to DESIGN (below) |
| 0xA2 | FRAMES        | the pilot's credits and the hull frames (below) |
| 0xA3 | TEMPLATES     | starter designs + the player's saved design (below) |
| 0xA4 | ASSET_RESULT  | `u8 tag`, `u8 ok` (1 accepted), `str text` |
| 0xA5 | MARKET        | the docked station's supplies and the ship's hold, answer to TRADE (below) |
| 0xA6 | SYSTEMS       | every part's alloy and health, the plates in the hold and the workshop jobs, answer to SYSTEMS_OP (below) |
| 0xA7 | PART          | one part's stats, upgrades and munitions, answer to SYSTEMS_OP ops 4–6 (below) |
| 0xA8 | PANEL         | a list screen laid out by the server (station tabs, the hold, founding a station), answer to PANEL_OP and to ACTION 9 with nothing in range (below) |
| 0xA9 | HINT          | what the pilot's mission needs next: `u8 color, u8 sx, u8 sy, u8 body, u16 ship, str text` (1.28, below) |

WELCOME flags: `0x01` the player has a saved design (TEMPLATES carries it).

**Tick rate.** The server runs at 16 ticks a second. When a tick's work
fills 90 % of the tick (averaged over 2 s) it drops to 14, then 12, then
10 (at most one step every 3 s), and climbs back a step once the work has
stayed under 65 % of the faster rate's tick for 10 s. Game time is the
same at every rate (a second of flight is a second; each tick covers more
of it), so nothing on the wire changes meaning; VIEWs simply come less
often. Each drop is told to every pilot as an alert MESSAGE, each climb as
a system MESSAGE. WELCOME `tick_rate` is the rate when the pilot joined.
The server sends PALETTE right after WELCOME, before any sprite.
REJECT reasons: 1 bad version, 2 bad name, 3 server full, 4 name in use,
5 sign-in failed (denied, expired, too many in progress, or the login service
failed), 6 the callsign belongs to another account. Reason 7: the
server's nightly restart, sent to everyone in the game when it begins and to
whoever connects until it is over (a few minutes). Reason 8: an admin has
kicked or banned the pilot, or banned their address; also sent mid-game. A
client that does not know a reason shows the text.

### LOGIN

A server with player accounts answers HELLO with LOGIN instead of WELCOME.
The player opens `url` (no scheme; https) on a phone or computer, signs in,
and enters `code`. Meanwhile the client shows both, keeps sending PING (the
10 s idle timeout still applies), and may cancel with BYE. Everything else it
sends is ignored. When the player approves, the server sends WELCOME as
usual; if they deny it, the code expires after `expires` seconds, or the
callsign is bound to another account, it sends REJECT (5 or 6) and closes.

The first account to sign in with a callsign owns it: later sign-ins with
that callsign from other accounts are refused (REJECT 6). An account that
signs in with the code under another callsign, one that nobody owns, changes
to it, and its old one is free again. Pilot records (design, credits, cargo)
belong to the account. A server without accounts (development) sends
WELCOME straight away and callsigns are not authenticated (and ignores
HELLO's tokens).

**Saved sign-in.** After a sign-in with the code, the server follows
WELCOME and the catalog with TOKENS: a session ID (8 random bytes, not a
secret) and a key (32 random bytes, a secret). The client keeps both with
that server's entry, replacing any earlier ones. The key crosses the wire
only that once: the connection is plain TCP, so later sign-ins prove the
key instead of sending it.

The client names the ID in every later HELLO to that server. If the server
knows it, it answers CHALLENGE with a fresh random nonce, and the client
answers PROOF:

    mac = HMAC-SHA256(key, "EXPANCE-PROOF" | nonce | id | u8 len | name)

where `"EXPANCE-PROOF"` is those 13 ASCII bytes, `|` is concatenation and
`name` is the callsign exactly as sent in HELLO, after its length byte. A
right proof signs the player in at once (WELCOME, no LOGIN; no TOKENS: the
client keeps what it has). Meanwhile the client may only send PING and BYE,
and must answer within the handshake timeout.

The server sends LOGIN instead (the code, as above) when HELLO names no
ID, an ID it does not know, or one that expired, and after a wrong proof. It
also does after a right proof for another callsign than the account's: a
saved sign-in cannot change the callsign, a new one with the code does (if
the callsign is another account's, REJECT 6 comes at once).
A wrong proof does not cancel the saved sign-in (anyone can see the ID, so
it must not let them sign its owner out). A proof is good for its nonce
only, so a recorded login cannot be replayed, and for its callsign only.

Saved sign-ins survive server restarts and expire after 30 days unused; an
account keeps its 8 most recently used. The server stores each key masked
with a secret that is not kept with its data. A client that forgets a
server forgets its saved sign-in too.

Test vector: key = bytes 0x00..0x1F, nonce = 0xA0..0xAF, id = 0xC0..0xC7,
name `Kai` give mac
`f705224476ac2e34734eb3b5e6dc278e28eb41d984fcf9d6641518ef33e580d4`.

### SECTOR

```
u8  sx, u8 sy
u16 seed
u8  count           // bodies, at most 32
count × { u8 kind, fix32 x, fix32 y, fix32 z, u32 radius_km, str name }
```

Body kinds: 1 star, 2 planet, 3 station, 4 asteroid field, 5 nebula,
6 black hole. A client shows an unknown kind as a generic body.

**Player stations** (1.21): finished stations that pilots built are listed
after the sector's bodies, as kind 3 with their names (a station being
built is not listed: it shows only in CONTACTS). Their indices work like a
body's for COURSE and EVENT 5 (docked). This part of the list changes when
a station is finished or destroyed; the server then sends SECTOR at once,
and a ship docked at one is renumbered (the next EVENT 5 or STATUS carries
on as before).

Bodies orbit (a planet its star, a moon its planet; stations keep their
place beside their planet), so positions are where the bodies are when the
message is sent. The server sends SECTOR again every 30 s with the same
bodies in the same order at their new positions; a client replaces its
chart (and keeps a selected body or course by index).
`name` is at most 12 printable ASCII chars ("Earth", "Waypoint", "Main belt");
empty means the body has no proper name and the client calls it by kind
("Planet 2"). A longer name is a protocol error.
A body's index in this list is what COURSE refers to.

### STATUS

```
u16   id
u8    sx, u8 sy
fix32 x, fix32 y, fix32 z   // own position in the sector
u8    heading       // chart heading of the nose (0 = +x, 64 = +y)
u8    flags         // 0x01 in warp, 0x02 docked, 0x04 autopilot course set,
                    // 0x08 third-person camera, 0x10 a section is overheating,
                    // 0x20 brownout (demand > supply, capacitor empty),
                    // 0x40 in orbit around a planet, 0x80 destroyed
u32   speed         // m/s, saturating at 0xFFFFFFFF (about 14.3c; in warp
                    // the speed is 2^(warp_now/10) c)
u32   set_speed     // sublight set speed, m/s
u32   max_speed     // current sublight limit, m/s (rating x engine health x power)
u8    warp_set      // warp factor x10 (engaging by hand sets it to 1.0)
u8    warp_max      // x10, 0 = no working warp engine
u8    warp_now      // x10, the factor actually flown while in warp (brownout
                    // lowers it below warp_set), 0 when not in warp
u8    capacitor     // 0..100 % of capacity
u8    shields       // 0..100 % of the shield pool, 255 = no shield emitter
u8    hull          // overall integrity 0..100 (keel + section structure); 0 = destroyed
6 × { u8 structure, u8 armor, u8 heat }   // per section: structure % and armor %
                    // of design maximum; heat 0..250, above 100 = overheating
u8    weapon_sel    // index into weapons of the selected group, 0xFF = none (no
                    // weapons, or ATK eZ80 with nothing bearing)
u8    nweapons      // at most 8
nweapons × { u8 part_id, u8 section, u8 state, u8 ammo, u8 ready, u16 reserve }
                    // state 0 ok, 1 damaged, 2 offline (knocked out), 3 overheated,
                    // 4 switched off (SYSTEMS_OP 9), 5 scrambled (1.41);
                    // ammo: ready rounds in the launcher's magazine, 255 = n/a;
                    // ready 0..100 (cooldown progress);
                    // reserve: rounds of its ammo in the cargo hold, 0xFFFF = n/a
u16   target_id     // 0 = no target
u32   target_range  // m
u8    target_hull   // 0..100, 255 = the reading fails (void space, 1.26)
u32   credits
u8    flags2        // 0x01 power failure (everything down, below), 0x02 a fire-at-will
                    // volley is under way, 0x04 engaged (ACTION 2), bits 3-4 the
                    // combat mode (0 ATK Z80, 1 ATK eZ80, 2 DEFENSE), 0x20 on
                    // course into a planet, moon or star (1.23: Collision, below),
                    // 0x40 cloaked, 0x80 cloak on but shown until the guns are cold (1.26)
u8    grav          // the pull on the ship as a % of what its drive can hold
                    // against (1.22): 0 = no meaningful gravity (also in warp,
                    // docked or in orbit), 255 = 255 % or more (or no drive)
u8    grav_dir      // its chart angle, as `heading`
u8    grav_flat     // 0..100: how much of the pull lies in the chart's plane
u8    patrol_sx     // the pilot's patrol mission (1.23): its sector,
u8    patrol_sy
u8    patrol_body   // the body index there (as in SECTOR); 0xFF = no patrol
u8    patrol_done   // Vex destroyed for it so far
u8    patrol_need   // of how many
6 × u8 shield       // per section (1.24): 0..200 % charge of the shield facet that
                    // covers it, 255 = no shield emitter fitted
u8    gas           // (1.26) 0..100 % of the reactor tank, + 0x80 while collecting;
                    // 255 = no reactor that burns gas
u8    multi         // (1.32) multi-target on: ships it can lock at once; 0 = off
2 × u16 extra       // (1.32) ids of the ships locked besides target_id, 0 = none
u8    orders        // (1.41) 0x01 the shields keep their charge toward the locked ships
                    // (ACTION 19; else shared equally), 0x02 point defense on, 0x80 with STATUS 0x80 (destroyed): a
                    // black hole's centre has the ship (1.42)
```

**Shield sections** (1.24). Each section with a working emitter is a facet,
and a hit is taken by the facet nearest its direction. `shield` gives, for
each section, the facet that takes a hit square on it: a single emitter's
charge shows in all six. Over 100 it is overcharged (ACTION 19); a client may show
that as 100. A lost emitter's facet is replaced by whichever
covers for it; with none working all six are 0. The client draws a ring
round the damage diagram: fore at the top, port and starboard at the sides,
aft at the bottom, dorsal the upper corners, ventral the lower ones.

**Collision** (1.23). `flags2` 0x20 is set while the ship's velocity
runs into the surface of a planet, moon or star and full braking would
stop it short of that with less than 5 s in hand (with no drive to brake:
less than 30 s to impact); it clears with 8 s in hand or off that course.
Not on an autopilot course to a place or an intercept (the autopilot slows
near surfaces itself). The client shows a warning sign on the HUD; the
server also sends an ALERT ("Collision: Earth ahead! Slow down."), again
every 10 s while it lasts.

**Patrol** (1.23). The orders still come as a MESSAGE on channel 1; these
fields keep the chart's sensor panel showing the current patrol ("Patrol
0/2 Mars", or the sector when it is elsewhere) and its body marked in the
body list, until it is done (`patrol_body` back to 0xFF).

**Gravity** (1.22). The client draws a line on the chart from the ship
toward the pull (`grav_dir`; shorter as less of it lies in the chart's
plane, `grav_flat`), none when `grav` is 0: green under 66, yellow from 66
to 89, red at 90 or more. A drive holds the ship against a pull up to its
tolerance (its acceleration at the engines' power level; the rest of it
is left to manoeuvre with); past 100 the ship falls. The server sends no
`grav` below 0.05 m/s² or 5 % of the tolerance. At 90 or more it also
sends an ALERT ("Gravity: Earth at 93%. [graph]", "Gravity: Earth pulls
you in! [graph]"), again every 15 s while it stays there, and once more
only after it has dropped below 80.

Selecting a weapon group selects every weapon with the same `part_id`. Fire
fires all of them (rocket pods take turns). A launcher fires from its own
magazine (4 rounds for a rocket pod) and reloads one round every 3 s from the
cargo hold while the hold has its ammo.

### EVENT kinds

| kind | meaning | a | b |
|------|---------|---|---|
| 1 | hit | target id | low byte section, high byte damage flags: `0x01` thermal, `0x02` kinetic, `0x04` explosive, `0x08` absorbed by shields, `0x10` electric, `0x80` a module was knocked out |
| 2 | destroyed | entity id | killer id |
| 3 | warp engaged | warp factor x10 | — |
| 4 | entered sector | sx<<8 \| sy | — |
| 5 | docked | station index | — |
| 6 | respawn | — | — |
| 7 | launched | — | — |
| 8 | dropped out of warp | reason: 0 pilot, 1 power, 2 engine damage, 3 autopilot, 4 galactic rim, 5 gravity well, 6 star heat (no longer sent) | — |
| 9 | course complete | body index or 0xFF | — |
| 10 | credits | amount gained (saturating) | reason: 1 bounty, 2 mission, 3 refit refund (4 was a credit cache, no longer sent), 5 daily pay |
| 11 | your shot hit | target id | as kind 1 (section, damage flags); only to the pilot who fired |

Kind 1 goes to every pilot near the ship that was hit; a client logs the ones
on its own ship (damage taken). Kind 11 goes only to the shooter (damage dealt).

### VIEW

The server renders. The viewport is **320 × 192** pixels at the top of the
screen (x right, y down). The client draws the primitives in **reverse order**
(the last one first, so the first ones end up on top), clipped to the
viewport. Coordinates may lie outside the viewport.

```
u16 tick            // view number: counts the server's view slots (16/s)
u8  flags           // 0x01 third-person, 0x02 target on screen, 0x04 in warp,
                    // 0x08 a glow block follows (1.26)
u8  turn            // deg/s the pilot's own steering turns the ship at now;
                    // 0 = not steering (docked, orbit, autopilot, destroyed)
u8  in_seq          // seq of the newest INPUT the server had when it drew this
u16 in_age          // ms that INPUT's controls had turned the ship by this view
u8  nslides         // at most 24
u8  count           // at most 120; the frame stays within 1024 bytes
[glow]              // 14 bytes, only with flag 0x08 (1.26, below)
nslides × { u8 n, i8 share }    // the next n primitives slide share / 32 (1.25)
count × { u8 op, fields }
```

The server sends **16 VIEWs a second**, one every tick, each showing the
world as that tick left it, with the pilot's own ship turned by the INPUTs
that arrived up to then. `tick` numbers the VIEWs sent (+1 each, wrapping);
the client only echoes it in VIEW_ACK. A server short of CPU or memory
sends one every 2, 4 or 16 ticks (8, 4 or 1 a second) until it recovers.

**Turn prediction** (client, optional): between VIEWs the client may pan
the last VIEW by how far its own steering has turned the ship since the
orientation that VIEW shows: the client's own orientation when it sent
INPUT `in_seq`, turned on by `in_seq`'s controls for `in_age` ms (every
earlier INPUT is in the view with exactly the client's timing; see INPUT).
The pan is the difference between that and where its steering has the
ship now, so it needs no estimate of the network delay. A point at infinity moves 277 px per radian of yaw (right: the
world slides left) or pitch (up: the world slides down), at `turn` deg/s.
CROSS and ARROW primitives stay where they are. A new VIEW replaces the
panned one.

**Slides** (1.25). The camera swings round the ship, so what is near it moves
less than the stars. The `nslides` runs cover the primitives from the first
one on: the next `n` of them move `share` / 32 of the pan (0: the pilot's own
ship, which stays put; negative: behind the ship, the other way; −64..64).
Primitives past the last run move the whole pan (32). The `n` add up to at
most `count`. There are none while `turn` is 0.

**Glow** (1.26). Near something that gives off light (a star, a black hole's
disc, a nebula) space itself is lit. With flag 0x08 the view has this block:

```
u8  reserved[8]     // 0. (Until 1.27: i16 x, y, u16 r0, r, rings for the client
                    // to paint, r <= 800 and |x|, |y| <= 1600)
u8  core[3]         // r, g, b at the source
u8  ambient[3]      // r, g, b of space everywhere else
```

The client paints the view's background in `ambient` instead of colour 0. Round
the source there is a halo of 9 rings, an ordinary SPRITE under everything else.
It is drawn in palette entries the client sets itself from this block: **33** is
`ambient`, and **61, 75, 89, 117, 131, 145, 173, 187, 201** (the rings, innermost
first) are `ambient + (core - ambient) × w[i] / 256`, w = 234, 191, 152, 116, 84,
56, 33, 15, 3. The server uses these entries in no other sprite, so a change of
light needs no new sprite and nothing repainted.

| op | name    | fields |
|----|---------|--------|
| 1  | LINE    | `u8 color, i16 x0, i16 y0, i16 x1, i16 y1` |
| 2  | DOT     | `u8 color, i16 x, i16 y, u8 size` (size×size square, 1..4) |
| 3  | DISC    | `u8 color, i16 x, i16 y, u16 r` (filled circle, r ≤ 600) |
| 4  | RING    | `u8 color, i16 x, i16 y, u16 r` (circle outline, r ≤ 600) |
| 5  | BRACKET | `u8 color, i16 x, i16 y, u8 half` (target box corners) |
| 6  | ARROW   | `u8 color, u8 angle` (off-screen target: screen angle, 0 = right, 64 = down; client places it on the view edge) |
| 7  | CROSS   | `u8 color, i16 x, i16 y, u8 size` (aim point: green, red while the selected weapon has a firing solution: the lasers can swivel onto the locked target, or a launcher has a hostile in its lock range and cone) |
| 8  | SPRITE  | `u8 slot, i16 x, i16 y` (sprite `slot` from the pool, its top-left pixel at (x, y)) |

An unknown op, a colour ≥ 20 or a SPRITE slot ≥ 64 makes the frame
malformed. A SPRITE whose slot is not loaded (see SPRITE below) is skipped.

Colours are palette indices: 0 space, 1 white, 2 dim, 3 grey, 4 yellow,
5 orange, 6 red, 7 green, 8 cyan, 9 blue, 10 purple, 11 panel, 12 dark red,
13 dark green, 14 brown, 15 pink, 16 dark blue, 17 dark cyan, 18 light blue,
19 dark purple. Primitives use only these 20, which are fixed:

| index | colour |
|---|---|
| 0–19 | (0,0,10), (255,255,255), (70,74,96), (150,156,176), (255,224,72), (255,140,24), (240,48,48), (72,224,104), (96,208,255), (48,96,220), (150,72,220), (12,20,48), (110,16,24), (24,96,48), (140,96,56), (230,96,200), (16,36,88), (24,96,128), (150,200,255), (60,24,96) |
| 20–255 | the **art palette**, set by PALETTE; 33, 61, 75, 89, 117, 131, 145, 173, 187 and 201 are the glow's (VIEW): the client sets them, and only the halo's sprite uses them. 47, 103, 159 and 215 are the client's too (1.41), for its HUD: no sprite uses them, and it ignores what PALETTE says of them |

Sprite pixels use the art palette. The server sends its default art
palette after WELCOME (16 ramps of 14 shades plus 12 greys), or the
client's own if its asset pack has one. Until the first PALETTE the
client may show anything for 20–255.

### SPRITE

The server renders meshes and textures into sprites and the client keeps
them in a **16 384-byte sprite pool** with **64 slots**. The server manages
the pool: it decides which slot holds which sprite and where its bytes go,
and it sends a sprite's data before the first VIEW that uses it. The client
only stores, checks and blits.

```
u8  slot            // 0..63
u8  flags           // 0x01 cache, bits 1-2 scale log2 (blit 1, 2, 4 or 8 times
                    // larger), other bits 0
u8  w, u8 h         // sprite size in its own pixels, 1..255
u16 base            // where the sprite's data lives in the pool
u16 len             // total data length; base + len <= 16384
u16 at              // where this chunk goes within the data; at + n <= len
n × u8 data         // the rest of the frame (n >= 1)
```

A sprite larger than one frame comes in chunks, in order, back to back
(the server never interleaves two sprites). On every chunk the client
marks `slot` unloaded and also every other slot whose bytes overlap the
bytes this chunk writes, then copies the data to `pool[base + at ...]`.
When the last chunk is in (`at + n = len`) the client checks the data
(below) and marks the slot loaded if it is well formed. An invalid header
makes the frame malformed.

Data: a colour table, then `h` rows. Pixels are 4-bit indices into the
colour table, which maps them to palette indices.

```
u8 ncolors          // 1..16
ncolors × u8 color  // palette index of pixel value 0, 1, ...
h × {
  u8 nseg
  nseg × { u8 skip, u8 code, ... }
        // skip: transparent pixels before this segment
        // code 1..127: that many literal pixels follow, two per byte,
        //   the first in the high nibble (ceil(code / 2) bytes; the low
        //   nibble of an odd count's last byte is 0)
        // code 0x81..0xFF: (code & 0x7F) pixels of the value in the low
        //   nibble of the one byte that follows (high nibble 0)
}
```

A row's skips and segment lengths add up to at most `w`; the data is
exactly `len` bytes. Code 0 and 0x80 are invalid, and so is a pixel value
≥ `ncolors`. Pixels not covered by a segment are transparent.

The client draws SPRITE ops at scale 2^k (each sprite pixel covers a
2^k × 2^k square) with the top-left at (x, y), clipped to the viewport.

**Cache flag.** The server sets flag 0x01 on sprites whose look is stable
(stars, planets and nebulae: their sprite depends only on their size on
screen and, for planets, the quantised camera and light direction). It keeps them resident and evicts unflagged sprites first,
so the client redraws these from its pool frame after frame while the
network only carries what changes (a ship turning, a station rotating).
A sprite looks the same wherever it is drawn: VIEW positions it every
frame, and the server reuses a slot whenever the rendered pixels match.

The pool is per connection. A new session starts with every slot unloaded.
After a PALETTE the server stops using the slots it filled before (their
pixels were chosen for the old colours) and refills them as needed.

### CONTACTS

```
u8 count            // at most 16, nearest first
count × { u16 id, u8 kind, i8 rx, i8 ry, i8 rz, u32 range, u8 bearing, u8 hull }
```

Kinds: 1 a pilot, 2 enemy (hostile to you), 3 neutral, 4
rocket, 6 station (id 0), 8 a player's station (a ship id: it can be
locked, approached and attacked). 9 an ally, 10 a pilot who attacked you (both 1.40). (Kind 7, a credit cache, is no longer sent.) The kind is per viewer: a Vex is 2 while
it is hostile to you and 3 otherwise; a pilot's ship is 10 for 10 minutes after it
attacked you (a spar is no attack; also for 60 s after you noticed it scan
you), else 9 if you made its pilot a member of a station of yours, and 1
otherwise; a Vex that flies with a pilot by treaty is 9 to that pilot, and to others what
its pilot is; a player's station is 2 while it is shooting at
you (for 60 s after you hit it) and 8 otherwise.
`rx, ry, rz` (−63..63) form a radar plot in the ship's frame: right, forward,
up, on a square-root range scale (63 = 12 km and beyond). `range` is in
metres. `bearing` is the chart direction from the ship to the contact (same
convention as headings). Ships are listed out to 20 times the current sensor
range (their drives show from afar; at least 30 km); rockets out to the
sensor range; stations in the sector are always listed. `hull` is 0..100; 255
means the reading fails (void space, 1.26): show ERR for it and the range.

A Vex that notices a ship (within 60 km, not in warp) closes in to look at
it, then either turns hostile (an alert MESSAGE on channel 3 tells the pilot)
or withdraws. Hitting a Vex makes it, and other Vex within 15 km of it,
hostile to the shooter at once.

### POWER

```
u16 gen             // generator output now, tenths of PU/s
u16 gen_max         // rated output of the installed generators, tenths
u16 demand          // what the systems ask for now, tenths of PU/s
u16 cap, u16 cap_max  // capacitor charge and capacity, tenths of PU
u8  n               // systems, at most 8
n × { u8 system, u8 level, u16 draw, u8 supplied }
                    // level 0..10; draw = tenths of PU/s requested now;
                    // supplied 0..100 = % of that request being met
u16 gas             // (1.26) kg of reactor gas aboard, hold included; 0xFFFF = no
                    // reactor that burns it
u16 gas_minutes     // how long it lasts at the present draw; 0xFFFF = none is burning
```

Generators produce power (PU/s, falling with damage; an overheated generator
section produces nothing). Systems draw it continuously in proportion to
their level: life support, sensors (range ∝ level), shields (while
recharging), weapons (fire rate ∝ level), cooling (radiator effect ∝ level),
maneuvering (RCS turn bonus ∝ level), engines (∝ speed, and the level caps
the speed). Lasers also take a charge from the capacitor for every shot.
Surplus charges the capacitor; a deficit drains it. When it is empty every
system gets supply/demand of its request (brownout) until the pilot lowers
levels or the generator is repaired.

**Power failure.** When the systems ask for more than the generators and
the capacitor together can give, the ship loses power: STATUS `flags2`
0x01, an alert MESSAGE, and every system but life support goes down. The
shields collapse, no weapon fires (a fire-at-will volley ends), the ship
cannot turn or thrust and drops out of warp, coasting at no more than its
sublight rating. The generators recharge the capacitor meanwhile; when it is
back at 25 % of capacity power returns (a system MESSAGE) at the levels
the pilot set, so the pilot should shed load first or it fails again.

### PARTS

```
u8 total            // parts in the whole catalog
u8 first            // index of this frame's first part
u8 count            // parts in this frame (first + count <= total)
count × { u8 id, str name (≤16), str abbr (≤4), u8 category, u16 cost, u8 mass_t,
          i16 power, u8 section_mask, str blurb (≤30) }
```

`cost` is in credits. `power` is in tenths of PU/s: > 0 a generator's output,
< 0 the part's draw at full level (engines: at full speed). `section_mask`
bit n = allowed in section n. Categories: 1 command, 2 power, 3 engine,
4 maneuver, 5 weapon, 6 armor, 7 thermal, 8 utility, 9 shield, 10 sensor.

The catalog takes as many PARTS frames as it needs, in order, `first`
counting up from 0; it is complete once `first + count` reaches `total`.
The client keeps the rows of each frame at `first`.

The catalog is the pilot's own: parts that need a blueprint are left out until
the pilot has unlocked it or any pilot has shared it at a Waypoint, and DESIGN
refuses them until then. When it grows the
server sends all of PARTS again, mid-game, from `first` 0. It holds at most 48
parts (40 before 1.41, 32 before 1.34). The blueprints of parts 33 and 34 come with a heavy ship
and unlock the part for that pilot only, at a Waypoint too.

### FRAMES

```
u32 credits         // the pilot's wallet
u8  count
count × { u8 id, str name (≤16), 6 × u8 slots, u16 structure, u16 keel, u16 mass_t, u16 cost }
```

Every frame a pilot can fly is listed. Frames 3 and 4 (1.34) are sold only at a
Waypoint in ring 4 or further out: a DESIGN that changes to one anywhere else is
answered with a DESIGN_RESULT that says so. A pilot who has one refits it at any
station.

### TEMPLATES

```
u8 count
count × { str name (≤16), str blurb (≤30), design }
u8 has_current
[design]            // the player's saved design, if has_current
```

Sent at join, and again during play whenever the server changes the ship's
design itself (a hardpoint fitted, a module bought or sold at Supplies), so
the shipyard starts a refit from the ship as it is. The client replaces its
templates and saved design with the new ones.

**A station in the shipyard** (1.38). ENTER on "Build in the shipyard" (a player
station's Base Build tab) is answered with the station's own catalog and then a UI with
flag 0x02: PARTS are the modules the pilot may fit there (`cost` is paid from the
station's pool, with steel on top), FRAMES is frame **200** alone, and TEMPLATES has one
template, the station as it stands, which is also the current design. The client opens
the shipyard as for a refit and sends DESIGN with frame 200, mode 0 to check and 1 to
build. A part listed with `sections` 0 (the control bridge) stays where it is. The frame
has more slots than the station may have modules; DESIGN_RESULT `text` says how many are
open, the steel, and the shields (`shields` is 0), `credits` is the pool and `charge`
what it pays. After a mode 1 that is `ok`, or to leave, the client opens the panel again
(UI_ACK key 0): the server first sends the ship's PARTS, FRAMES and TEMPLATES
again, as it does if the pilot leaves the dock meanwhile.

### DESIGN_RESULT

```
u8  mode            // echo of DESIGN mode
u8  ok              // 1 valid (and, for mode 1, commissioned)
u32 price           // value of the whole design, credits
i32 charge          // what commissioning costs now: > 0 pay, < 0 refund
                    // (a refit pays for added parts and refunds half of removed ones)
u32 credits         // the pilot's wallet (after the charge, for a commission)
u16 mass_t
u16 gen             // generator output, tenths of PU/s
u16 draw            // full-load draw (every system at 10, engines at full sublight), tenths
u32 max_speed       // sublight rating, m/s
u8  warp_max        // x10, 0 = sublight only
u8  accel           // m/s^2
u8  turn            // deg/s
u8  rockets         // ready rounds in the launchers' magazines
u8  shields         // shield pool, points
u16 capacitor       // capacity, tenths of PU
u32 hold_kg         // cargo capacity, kg
6 × u8 armor        // per section
str text            // "Design OK." or the first problem found (≤ 60 chars)
```

Stats are filled in whenever the design's shape is valid, even if `ok` = 0.

### PANEL

A list screen the server lays out and the client draws (1.21). One
renderer covers every station screen; the client sends the keys pressed
as PANEL_OP and the server answers each with a new PANEL.

```
u8  panel           // 1 station (docked), 2 cargo hold, 3 space (nothing in range), 4 missions, 5 intel, 6 PDA, 7 transporter
u8  tab             // the tab shown
u8  ntabs           // <= 6
ntabs × str tab     // tab names (<= 10 chars)
u8  sel             // the selected row (absolute)
u8  flags           // 0x01 select row `sel`, 0x02 open the shipyard (a refit), 0x04 show it now
str title (<= 26), str corner (<= 18), str info (<= 52)
u8  ncols           // <= 4
ncols × u8 col      // x / 2 of cells 1.. (0: right-aligned at the edge)
str heads (<= 52)   // column headings, '|'-separated like a row
u8  total           // rows in the whole list
u8  first           // index of the first row sent
u8  nrows           // <= 16
nrows × { u8 flags, str cells (<= 40) }   // cells '|'-separated
str detail (<= 104) // about the selected row: lines '|'-separated
str note (<= 52)    // the last result; a leading '!' marks a refusal
str keys (<= 120)   // key hints, lines '|'-separated
```

Row flags: `0x01` a heading (not selectable), `0x02` dim, `0x04` green
(in a cart, upgraded), `0x08` orange, `0x10` a text row: ENTER types a
line, sent as PANEL_OP key 8. The rows sent are a window of the list
around `sel` (the server sends 16; the encoder drops rows that would not
fit the frame, those farthest from `sel` first). A client moves its cursor
at once within the window it has and asks for another by selecting a row
(key 1). An answer to an earlier key may carry an older `sel`: the client
counts its keys and takes `sel` only from the answer to its last one.
The server also sends a screen that changed by itself; one whose `sel` is not
the row last selected is not the answer to that key.

PANEL_OP keys: 0 open (`panel`; `tab` 0xFF starts on the first tab), 1
select `row`, 2 show tab `tab`, 3 + (add / more / upgrade), 4 − (remove /
less / downgrade), 5 ENTER (do it: buy, sell, move, give, fit), 6 DEL
(empty the cart, detach, remove), 7 2nd, 8 text (`text`: the line typed
for a text row), 9 close. A key on a row acts on the row at that index as
the list stands; (1.35) 10 STAT: open the page behind the row (a station's module), or go back from it. A key for a panel that is not open is answered with the
open one (or nothing).

Panel 1, docked at a **Waypoint** (the server's stations; unaligned, open
to every pilot): tabs Buy, Sell, Vault, Refit. Buy and Sell are carts: +
and − put items (and station modules, fitted on the spot) in and out, and
nothing is charged or paid until ENTER. Vault moves items between the hold
and the pilot's vault (+ into it, − back aboard, ENTER moves them): one vault of
50,000 kg, the same at every Waypoint and every station of the pilot's own, kept when
the ship is lost. Refit:
ENTER answers with flag 0x02 (the client opens its shipyard and sends
DESIGN as before). Docked at a **player station** (its owner and members
only): tabs Vault (its owner's only), Refit and Station (with Buy before Station, for a pilot who has
reached goods sold only far out). Station lists its name, its inventory (what is kept in
the station: + puts goods in, − marks them to take aboard, ENTER moves them; free for the
owner, at a price for members; only the owner takes steel out), the credit pool and the supply orders, its modules, one
row each, with "Add a module" under them, the members, the frame and the tests.
STAT or ENTER on a module opens its page: health, each upgradeable stat's level (up to
10), better alloys, a fabricator's orders, its numbers. ENTER opens the supply orders and
the modules to add. While a page is open UI has flag 0x08: STAT and CLEAR both send STAT,
which goes back to the row it was opened from. Members give, buy
slots, fit and upgrade; only the owner downgrades, detaches, edits the
members or renames. The supply orders are the daily supply budget (the owner's
+ / − and ENTER), which the server spends on rounds once a day,
the owner's supply discount (ENTER spends a diplomacy point), and the owner's
supply list (ENTER: buy, hold or sell; + / − how many a buy keeps in stock). A Fabricator's page has what it makes and how many to
keep in stock (+ / −, the owner's), and how it is getting on.

The Base Build tab's "Test defenses, AI waves" (server only, no new messages): while a
wave attacks, STATUS has flag 0x02 (docked) clear and shows the station's
hull, shields, weapons and power for the ship's, and VIEW is of the station from outside; the
left and right / up and down keys of INPUT turn it, and ACTION 9 ends the
test. After each wave comes a STATUS with the flag set again, then panel 1
with flag 0x04: how the station stands; ENTER on its rows goes on or ends it.
"Test defenses, self" undocks the pilot to attack it; ACTION 9 ends that too, and the
same STATUS and panel follow.

Panel 2 is the cargo hold (tabs Systems, Cargo; the client shows its own
Systems screen for tab 0). Panel 3 comes with flag 0x04 as the answer to
ACTION 9 with nothing in range: found a station there (a text row: its
name; from 50,000 credits) or deliver steel plates to one being built, or have the pilot's
finished station move here (ENTER twice). While somebody
hails the pilot, ACTION 9 is answered with that talk instead, wherever the ship is.

Panel 5 (1.30) is the ship the pilot has locked, scanned. PANEL_OP key 0 for
it ([math]) scans the locked ship: the server rolls and answers with a MESSAGE,
no PANEL. Once the ship has been read, key 0 is answered with the panel, flag
0x04: its hull and shields, and each module by section with its state (no tabs;
the only keys that do anything are 1 and 9). While it is open the server also sends
it unasked, without the flag, when something on it has changed.

Panel 4 (1.28) is the chart's third page (tabs Sector, Tactical, Missions, PDA;
the client draws the first two itself, and sends key 9 when it goes to
them). It lists the patrol, the pilot's planet mission, and what the planet
the ship is in orbit of offers, or else the planets of the sector that have
work. ENTER takes an offer; on the patrol, the mission or a planet it sets
the course. DEL on the mission, twice, gives it up. While it is open the
server sends it again, unasked and without flag 0x04, when what it says has
changed (every 2 s at most).

Panel 6 (1.36) is the chart's fourth page, the PDA: the intel the pilot has, one row for
each clue (what about, of what, the sector), the newest first. `detail` is the selected
clue (up to three lines), so SELECT turns from one to the next; no other key does
anything but CLOSE. The client turns the pages: it closes one and opens the next.

Panel 7 (1.37) is the chart's fifth page, the transporter: UI class 7 (UI_ACK sub 0 or 1),
for a ship with a working quantum teleporter; with the ship's own shields up it opens with
a note to lower them. One row for each ship in beam range (its name, distance, and whether its shields are
up). Key 7 (SECOND) starts an intrusion on the selected ship if its shields are down; key 11
(ALPHA) on a pilot opens a page (UI flag 0x08, left with STAT) of what the hold has to send them (1.40):
there ENTER sends 1 and SECOND 10. ALPHA has no bit in `keymask`.

Within 20 km of a Waypoint there is no combat: no damage is done to or by
a ship there (training and practice drones excepted), and the Vex leave
ships there alone.

### HINT

What the pilot's planet mission needs next, or else their patrol (1.28).
Sent when it changes, once a second at most. `text` (≤ 38 characters, ""
for nothing to show) goes in the flight HUD in `color`: 8 (cyan) for a planet
mission, 4 (yellow) for a patrol. `sx`, `sy`, `body` (0xFF: none) is the place
and `ship` (0: none) the CONTACTS id of the ship to go to: the client shows
them in that color in the chart's and the tactical lists.

The server marks the same places in the VIEW, with a BRACKET or an ARROW in
those colors. A BRACKET or ARROW in red or green is the locked target's: only
that one gets the target's label. A VIEW has at most one mark of each mission.
The other ships locked (multi-target) have one each in color 5 (orange).

### MARKET (legacy)

Since 1.21 the client uses PANEL; the server still answers TRADE.

```
u8  station         // index in the sector's SECTOR list, 0xFF = not docked
u32 credits         // the pilot's wallet
u32 hold_kg         // capacity of the working cargo holds, kg
u32 cargo_kg        // mass of everything in the hold, kg
u8  count           // <= 24
count × { u8 item, str name (≤16), u16 mass_kg, u16 price, u16 sell,
          u16 have, u16 max_buy, u8 cat }
str text            // result of the last TRADE, or "" (≤ 60 chars)
```

`mass_kg` is per unit; cargo counts toward the ship's mass (slower
acceleration and turning). `price` is what the station charges per unit and
`sell` what it pays back. `have` is the count in the hold; `max_buy` how many
fit in the hold and the wallet now. `cat` groups the rows, which come
sorted by it: 1 ship materials, 2 ship modules, 3 ammunition, 4 upgrades,
5 services. Items: 1 homing rocket (60 kg) and 8 salvo rocket (30 kg,
unguided), for rocket pods; 2 torpedo (500 kg) and 9 heavy torpedo
(1200 kg), for torpedo tubes; 3 dart (15 kg), for dart racks; 4 steel plate
(98 kg), 5 titanium plate (55 kg) and 6 durasteel plate (100 kg), the alloys
of SYSTEMS; 16 electrum (10 kg), a mineral, and 17 electrum plate (75 kg),
the fourth alloy; 7 hardpoint kit (1200 kg), a slot for SYSTEMS op 7. Durasteel
is not sold (`max_buy` 0, buying it is refused): it comes only from Vex
salvage, and stations buy it back. Electrum plate is sold only to a pilot who has
docked in ring 6 (then at every station), the mineral to nobody. A trade that cannot happen (not
docked, hold full, no credits) changes nothing and says why in `text`.

**In space** (not docked) MARKET still answers a TRADE: `station` is 0xFF,
`hold_kg` and `cargo_kg` are the ship's, and the rows are only the items in
the hold (`have` > 0), with `price`, `sell` and `max_buy` 0; `text` says to
dock. TRADE with count 0 there is how the client views its hold.

**Station modules** have item id `0x80 | part id` (a PARTS id), for example
`0x95` the light shield. Buying one fits it into the first free slot that
takes it (one per TRADE, whatever the count); selling one takes one out and
pays back `sell`. For a module `mass_kg` is the part's mass, `have` the
number fitted and `max_buy` 1 if there is a free slot and the credits, else
0. Modules do not use the cargo hold. The modules are the light shield,
radiator, sensor, capacitor, RCS thrusters, armor plate and the launchers:
rocket pod, torpedo tube and dart rack (aft only if no weapon is there). A launcher fitted here
starts empty and loads its rounds from the hold.

Item **0xF0** is a **practice drone**: free (`price`, `sell` and `mass_kg`
0), `have` 1 while one is booked or flying, `max_buy` 1 if none is. Buying
books it; it launches about 3.5 km ahead (and is locked as the target) once
the pilot is 3 km clear of the station. Selling cancels it. When the
practice ends (drone destroyed, the pilot beaten by it, docked, 30 km away,
in warp, or 60 s without a shot or hit) the ship is put back exactly as it
launched: hull, shields, power, magazines and hold. Beaten by the drone, the
pilot is not destroyed. Killed by anything else, they are, as usual.

### SYSTEMS

```
u8  flags           // 0x01 in a fight, 0x02 near a station (or docked), 0x04 docked
u16 steel, titanium, durasteel, electrum, neutronium, voidsteel  // plates in the hold (1.29, 1.42)
u8  job             // the current job, hardpoints aside: 0 none, 1 repair,
                    // 2 rebuild, 3 upgrade (job_alloy: the stat)
u8  job_section, job_slot, job_alloy   // what it works on (section 0xFF: the hull)
u16 job_left        // s until it is done, estimate
u8  hull            // 0..100 %: section structure and keel together
u8  hull_alloy      // the frame's alloy (0 steel, 1 titanium, 2 durasteel, 3 electrum, 4 neutronium, 5 voidsteel)
u16 hull_plates     // plates of the new alloy a frame rebuild takes
u16 hull_build_s    // s a frame rebuild would take from here
u8  queued          // jobs waiting behind it, hardpoints aside
u16 kits            // hardpoint kits in the hold
u16 slot_plates     // plates of the frame's alloy a hardpoint takes
u8  slot_mask       // bit n: section n can take another slot
u8  slot_jobs       // hardpoints ordered (1.26, with the two below)
u8  slot_section    // where the first of them goes
u16 slot_left       // s until it is done, estimate
u8  count           // <= 30 (24 before 1.34)
count × { u8 section, u8 slot, u8 part, u8 alloy, u8 health, u8 plates,
          u16 build_s }
str text            // result of the last SYSTEMS_OP, or "" (≤ 60 chars)
```

Each part is built from an **alloy**: 0 steel, 1 titanium, 2 durasteel,
3 electrum (weakest to strongest). A new ship is all steel. A part's alloy sets its hit
points (and an armor plate's armor) and how much of each kind of damage
(thermal, kinetic, explosive) reaches it; the alloys and their numbers are in
SHIPS.md. A row is one fitted part: its `part` id (PARTS), `alloy`, `health`
(%, an armor plate: its section's armor), `plates` (how many plates of the
new alloy a rebuild takes; bit 7: the pilot has switched it off) and `build_s` (how long a rebuild would take from
here). Refitting keeps the alloy of every part that stays in its slot, and
the server remembers that of one that comes off for the next of its kind.

SYSTEMS_OP 9 switches a module off or on, also in a fight. Only weapons, shield
emitters, the cloaking device and the quantum teleporter can be switched off;
for any other part the answer's `text` says so. A module that is off does nothing
and draws no power: an emitter's facet is gone with its charge, a cloak drops.
The server keeps the switches through a login and a restart.

The **hull frame** (section structure and keel) has an alloy of its own,
`hull_alloy`, and is the hull row, section 0xFF (`slot` is ignored). Its
strength scales every section's structure and the keel, and its resistances
scale what structure and keel lose to each kind of damage. Its density
changes the frame's mass. `hull_plates` and `hull_build_s` are what a frame
rebuild takes. Refitting keeps the frame's alloy if the frame stays the
same; a new frame is steel.

The ship works through a **queue** of up to 6 jobs, one at a time, in the
background: the pilot flies on and may leave the screen, and finishing,
pausing and the next job starting are reported on MESSAGE channel 0. An
order joins the end of the queue (the same job twice is refused). `job`
and `queued` leave the hardpoints out: a client shows those (`slot_jobs`,
`slot_section`, `slot_left`) in its shipyard. Both times count the work that
goes first. A job that has to
wait for a dock or a station (below) lets the first one that does not go
ahead of it. Op 3 stops the current job, op 8 the first hardpoint,
giving back what it took, and the next one starts. A refit empties the queue the
same way, except for hardpoints if the frame stays. The queue outlives
the session: docked, the work goes on while the pilot is signed off (the
TEMPLATES design at the next sign-in has the finished work in it), and
elsewhere it waits.

* **Repair** (op 1) mends the part 1 hit point (or armor point) per 5 s,
  paid in plates of the part's own alloy as it goes (a plate's worth of
  repair, once paid, stays paid for that part, even if the job is stopped); the hull row (section
  0xFF) mends structure and keel 1 point/s, paid in plates of the frame's
  alloy, 10 points per plate times the alloy's strength. It stops when the part is whole or the plates run out. Docked,
  repair is refused: the station repairs the ship itself.
* **Rebuild** (op 2) remakes the part, or the hull frame (section 0xFF), in
  a better alloy (a higher number only). The plates come out of the hold when it starts and go back if the
  job is stopped (op 3) before it finishes. It takes 20 s per tonne of the
  part (of the empty frame), 4 times faster docked or within 50 km of a
  station. The part keeps working meanwhile and comes back whole in its new
  alloy, which is saved with the ship's design. A rebuilt frame comes back
  with every section's structure and the keel whole.
* **Upgrade** (op 5, PART) raises one stat of a module a level (up to 3);
  docked only. It is paid in credits when ordered (refunded if stopped) and
  takes 15 s per tonne of the part times the new level, at the station
  rate. It pauses if the ship undocks.
* **Hardpoint** (op 7, `section` 0–5) fits a hardpoint kit from the hold
  to the section: one more slot (a section holds at most 4,
  5 on a heavy ship: `slot_mask`), for
  `slot_plates` plates of the frame's alloy taken when ordered (kit and
  plates come back if stopped). Docked or within 50 km of a station; it
  takes 60 s there and pauses elsewhere. The new slot is empty: the pilot
  fills it with a refit. Each hardpoint adds 1.2 t to the frame. Hardpoints
  are part of the design: its row for that section is longer than the
  frame's slot count by the hardpoints fitted, and they stay through refits
  of the same frame.

During a fight (`flags` 0x01) jobs pause and new orders are refused.
A refused or finished order says why in `text`; the server also reports
finishing, pausing and running out of plates on MESSAGE channel 0. A client
showing this screen sends op 0 about once a second to refresh it.

### PART

The stats of one fitted part, answer to SYSTEMS_OP ops 4–6 (`section`,
`slot` as in SYSTEMS):

```
u8  section, slot, part, alloy
u8  health          // 0..100 %
u16 hp, max_hp      // hit points now and at full (an armor plate: its section's armor)
3 × u8 resist       // % of thermal, kinetic, explosive damage that reaches it
u8  n               // <= 12
n × { str label (≤12), str value (≤16) }       // stat lines, to show as they are
u8  m               // <= 4
m × { u8 stat, str name (≤12), u8 level, u8 max_level, u32 cost, u16 seconds }
                    // upgradable stats; cost and seconds of the next level
                    // (0 and 0 at the top), seconds at the station rate;
                    // cost bit 31 set: the rest is stealth points, not credits
u8  munition        // the MARKET item a launcher is loaded with, 0 = not a launcher
u8  k               // <= 4
k × { u8 item, str name (≤16), u16 have }      // the rounds it can fire, and the hold's
str text            // result of op 5 or 6, or "" (≤ 60 chars)
```

Upgradable stats (each +1 level up to `max_level`: 3, and up to 7 with the
pilot's Advanced training; per level): 1 damage (+10 %), 2 fire
rate (−10 % cooldown), 3 efficiency (−10 % energy a shot, +25 % range), 4 volley (+1 shot
at will) for energy weapons; 5 magazine (+1 round; a
torpedo tube's goes to 2 rounds, one more per rank of Advanced Combat), 6 reload (−15 % time),
16 round speed (+15 %, homing turn rate too) for launchers; 7 shield pool (+15 %), 8 recharge (+15 %) for shields; 9
thrust (+10 %) for engines; 10 output (+10 %) for generators; 11 cooling
(+15 %) for radiators; 12 range (+15 %) for sensors; 13 capacity (+20 %)
for capacitors and cargo holds; 14 turning (+10 %) for RCS; 17 cloak
(harder to find, 1 stealth point a level) for the cloaking device; 20 precision
(1,000 km, then 500, 200 and 50) for the QI Drive; 26 boost (2 levels: 2, then 3 free levels
for what the part feeds) for the Advanced shields and the Advanced emitter. Any other level costs
35 % of the part's price times the level (at least 50 credits). Upgrades
are part of the design and stay with the part through refits; those of a
part that comes off go into the next of its kind the pilot fits.

**Weapon families.** A launcher fires only rounds of its own family:
rocket pods homing and salvo rockets, torpedo tubes torpedoes and heavy
torpedoes, dart racks darts. Op 6 loads the launcher with `alloy` (a MARKET
item of its family; anything else is refused): the rounds in its magazine go
back to the hold and it reloads with the new ones. The choice is saved with
the ship. Energy weapons need no rounds: lasers (thermal), the plasma
cannon (thermal and explosive, and heats the section it hits), the
disruptor bank (kinetic; half of it passes through shields, and it jolts
the modules of the section it hits), the solar pulse (mostly heat,
stronger near a star) and the arc cannon (part 31; mostly electric, which
takes modules offline for some seconds: their weapons are in state 5, and
MESSAGE says which).

When a pilot's fight goes quiet (10 s without a shot fired or taken), the
server sends a summary on MESSAGE channel 0, e.g. "Fight over, 42s: 31
shots, 12 hits (38%), dealt 240, took 85, 1 kill."

## Session flow

```
C: HELLO        S: [LOGIN ... player signs in elsewhere ...]   (servers with accounts;
                   meanwhile C: PING / BYE only)
                S: WELCOME, PALETTE, PARTS..., FRAMES, TEMPLATES   (or REJECT + close)
                   [TOKENS]   (after a sign-in with the code)
C: ASSET_MANIFEST, ASSET...  S: NOTICE, [PALETTE], ASSET_RESULT...   (optional, any time)
C: DESIGN(0)... S: DESIGN_RESULT                          (shipyard, any number)
C: DESIGN(1)    S: DESIGN_RESULT(ok), EVENT(launched), SECTOR, MESSAGE..., STATUS
                   then VIEW 16/s (flow-controlled), CONTACTS 2/s, POWER 2/s,
                   STATUS on change
C: INPUT/ACTION S: VIEW / STATUS / EVENT / MESSAGE as they happen
C: VIEW_ACK     (after each VIEW the client takes in)
C: COURSE       S: ... EVENT(entered sector), SECTOR ... EVENT(course complete)
C: SYSTEMS_OP   S: SYSTEMS or PART                        (any time in flight)
C: PANEL_OP     S: PANEL                                  (station screens, the hold)
C: ACTION 9     S: EVENT(docked) / MESSAGE, or PANEL(show) with nothing in range
C: DESIGN(0/1)  S: DESIGN_RESULT                  (docked only: refit in place; mode 1
                   rebuilds the ship where it is docked, no EVENT(launched); in
                   flight it is refused with "Dock at a station to refit.")
C: BYE          S: closes
```

The server skips VIEW frames while three are unacknowledged (see VIEW_ACK) or
while its send buffer for that client is backed up, so a slow client gets a
lower frame rate rather than a growing delay.

New pilots start with 15 000 credits. Destroyed ships are replaced free
(insurance); repairs at a station are free. Vex kills pay a bounty, missions
pay on completion.
