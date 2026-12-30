# expance-server

Authoritative game server for **ExpanCE**, a multiplayer space combat /
exploration game for the TI-84 Plus CE. The calculator client is a separate
project, [expance-client](https://github.com/cagscalclabs/expance-client).

- `PROTOCOL.md` — wire protocol 1.3 (X.Y: X = release, Y = private revision;
  TCP 7470, little-endian framing). Source of truth; the client carries a
  byte-identical copy.
- `DESIGN.md` — game design: continuous space, flight and warp, power,
  sensors, combat, credits, client assets, roadmap.
- `SHIPS.md` — ship design system (templates + slot refit, prices), power,
  damage model, balance numbers.

Python 3.12+ with numpy and Pillow (the sprite renderer, `expance_server/raster.py`); tests also need pytest.

## Layout

```
expance_server/
  protocol.py   framing + encode/decode for every message
  galaxy.py     lazy, deterministic 256x256 galaxy of continuous sectors; bodies on orbits
  systems.py    the star systems beyond Home: kinds of star, and what each has round it
  physics.py    G, masses, orbits, gravity wells, starlight and tides
  vec.py        3-D vectors and ship orientation frames
  ships.py      sections, parts, frames, templates, design validation, derived stats
  combat.py     section damage model: heat, armor, blast, modules, keel
  view.py       server-side renderer: camera, projection, clipping, VIEW lists
  raster.py     sprite rendering: meshes, lit spheres, billboards -> 4-bit RLE
  sprites.py    per-client mirror of the calculator's sprite pool
  render_pool.py  worker processes that render views on the other CPU cores
  gpu.py        sprite rasterising on the GPU (OpenGL 3.3 shaders, headless)
  accel.py      numba-compiled rasteriser and encoder (no GPU)
  defaults.py   the default art set (palette, ships, station, planets...), CC0
  clock.py      the game clock: 16 ticks/s, seconds to ticks and per-second chances
  sim.py        16 Hz simulation: flight, gravity, warp, autopilot, power, weapons, hazards,
                docking, orbit, Vex AI, missions, credits, client assets
  store.py      per-pilot records: saved design, credits, points (designs.json);
                blueprints shared with everyone (shared.json)
  stations.py   player stations: founding, building, pool, modules, members, turrets (stations.json)
  drill.py      a station's defense tests: waves of ships watched from outside, or the pilot's own attack; all undone after
  panel.py      station screens (PANEL): Buy / Sell / Vault / Refit / Base Inv / Base Build tabs, founding
  yard.py       a player station in the shipyard screen: its modules, section by section
  fairplay.py   a pilot who keeps destroying the same weaker one can't lock or harm them for a week
  clues.py      intel: what some planet missions pay, and the words of each clue for the PDA page
  treaty.py     old enemies as allies: the stand-off, the hail, the bosses that fly along
  reality.py    the reset a month after the victory (old data in realities/)
  endgame.py    the invasion: countdown, ring 10, the Time-shifters' bases and raids (endgame.json)
  fleet.py      ... what the Time-shifters can afford: credits, ships, repairs
  relic.py      the Relic's boss and its Sentinels
  magnetar.py   magnetar sectors: flares that knock modules offline, Magnars and their Dynamo
  singularity.py  black hole sectors: gamma-ray bursts, Baryx, their Maw and the fall
  qi.py         the QI Drive's jump
  news.py       what happened in the world, for the PDA and the RSS feed (news.json)
  mail.py       private messages and station alerts, kept 30 days (mail.json)
  pda.py        the pilots' web app: its API, sign-in (pda_sessions.json) and the RSS feed
  commands.py   chat commands (/msg, /spar, and the admins' /kick, /ban, /grant ...); bans.json
  policy.py     takedown strikes / repeat-infringer records + operator CLI
  web.py        website on HTTP: serves site/ (home, world map, pilot's guide, legal) and
                the contact form
  webmap.py     /map.json: the world map feed, two minutes behind the game
  battles.py    battle films: records each fight, offers it to its pilots, films those asked for
  battlefilm.py the film compositor: camera director, OpenGL renderer, ffmpeg encode
  helptables.py the guide's stat tables, built from the game data
  site/         the website's pages, styles, scripts and backdrops
  session.py    per-connection state machine, shipyard, VIEW flow control, rate limit,
                idle drop; GameServer + tick loop
  __main__.py   CLI
tools/fakeclient.py   debugging client (current protocol; PANEL screens too)
tools/balance.py      headless duels for combat balance
tools/viewpreview.py  render VIEW lists to PNG (dev only)
tools/combat_report.py  totals the log's per-fight lines (weapons, accuracy, outcomes)
tests/                pytest suite
```

## Run

```sh
python3 -m expance_server --host 0.0.0.0 --port 7470 --seed 7470 --max-players 16 \
    --data-dir ./data --world alpha
```

`--data-dir` keeps pilot records: saved design, credits, cargo and the ship as
the pilot left it (where it is, its damage and magazines) (`designs.json`,
rewritten atomically on every change, so records survive restarts and
redeploys as long as the directory is on a persistent volume; the startup log
prints the path and pilot count; records from 1.2 that hold only a design
still load). Blueprints shared with every pilot are kept beside it in
`shared.json`; delete that file to lock them again. Without `--data-dir`, records live
in memory only. `--world alpha` (the default) is the one-sector alpha test
world: the solar system (the Sun at the centre, the planets where they really
are on 2026-12-20), the Waypoint station over Earth, Vex posts from the Moon
(weakest) out to Pluto (strongest), PvP on (no PvP within 20 km of the station); `--world
galaxy` is the full generated galaxy. `--training-drones 1` gives each newly
launched ship a weak Vex drone to practise on (dev only; compose reads
`EXPANCE_TRAINING_DRONES`, default 0, and `EXPANCE_WORLD`, default alpha).
`--fresh-pilots 1` starts every join as a new pilot (no saved design, starting
credits), so scripted test clients that reuse a callsign start clean (dev
only; compose `EXPANCE_FRESH_PILOTS`). A test server for the client's emulator
harness: `EXPANCE_TRAINING_DRONES=1 EXPANCE_FRESH_PILOTS=1 docker compose up -d`.

Every flag except `--host`, `--port` and `--http-port` can also come from an
`EXPANCE_<FLAG>` environment variable (`EXPANCE_DATA_DIR`, `EXPANCE_SITE_URL`,
`EXPANCE_MAX_PLAYERS`, ...); a flag on the command line wins. The image
listens on 7470 (game) and 8080 (website) and keeps data in
`EXPANCE_DATA_DIR` (default `/data`). Behind a port mapping or proxy, set
`EXPANCE_GAME_HOST` and `EXPANCE_GAME_PORT` to the public address so the site
tells players where to connect.

Views are rendered by worker processes on the spare CPU cores, one per
core beyond the first (at most 8). `--render-workers N`
(`EXPANCE_RENDER_WORKERS`) sets the count; 0 renders in the main process.
On a 4-core box (ZimaBoard 2) the default is 3; a container limited to
fewer CPUs (`docker run --cpus` or `--cpuset-cpus`) gets fewer, and one
limited to a single CPU renders in the main process.

The default also fits the memory limit (the container's cgroup limit, else
the machine's RAM): 256 MiB for the main process plus 128 MiB per worker.

| memory limit | workers (default) |
|---|---|
| 256 MiB | 0 (renders in the main process; the minimum) |
| 512 MiB | 2 |
| 768 MiB+ | 3 on 4 cores (one per spare core) |

The count is the lower of the CPU and memory figures. With a 1-CPU limit
it is always 0: a worker on the same core as the main process adds no
parallelism, only the cost of copying the world to it every tick.

Below 256 MiB the server is likely to be killed for running out of memory.
Setting `--render-workers` by hand skips the memory check.

New sprites are rasterised on the GPU when there is one, else by
numba-compiled code on the CPU (`--raster auto|gpu|numba|numpy`,
`EXPANCE_RASTER`, default auto). The image carries the OpenGL (Mesa,
Intel/AMD) and numba libraries; in Docker the GPU has to be passed in:

```sh
export EXPANCE_RENDER_GID=$(stat -c %g /dev/dri/renderD128)
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build
```

The log says what each render worker uses ("rasterises sprites with the
GPU (Mesa Intel(R) Graphics ...)" or "with numba"), and why when the GPU
is not used: no render node in the container, one it may not open (the
group is missing), or one mounted without being passed in as a device. A
software OpenGL driver (llvmpipe) is not used: it would
run on the CPU. Outside Docker: `pip install .[fast]`.

Docker:

```sh
docker build -t expance-server:dev .
docker run --rm -p 7470:7470 -p 80:8080 expance-server:dev
# or
docker compose up --build server
```

## Website, custom assets and takedowns

The server also serves a small website (`--http-port`, default 8080; compose
publishes it on host port 80, or `EXPANCE_HTTP_PORT`; `--no-http` turns it
off):

- `/`: what ExpanCE is, with gameplay footage and download links.
- `/map`: a live chart of the star system and every pilot in flight, fed by
  `/map.json` (`webmap.py`). It runs two minutes behind the game, so it can't
  be used to hunt players.
- `/help`: the pilot's guide: installing the game and lwIP-CE, every key,
  the map, and the stat tables for frames, parts, weapons, rounds, shields,
  alloys and items. The tables are built from the game data when the server
  starts (`helptables.py`), so they always match the server.
- `/pda`: the pilots' PDA, a web app that can be installed (see *The PDA*), and
  `/news.xml`, its news as RSS.
- `/legal`: terms of service, privacy policy, and the "User-Generated Content
  and Intellectual Property" policy (`/assets` and `/dmca` redirect there).
- `/contact`: a form for copyright notices (the 17 U.S.C. §512(c)(3)
  elements), counter-notices and questions. Submissions go to
  `{data-dir}/notices.jsonl`.

The pages are files in `expance_server/site/`, read once at start-up and
served from a fixed table. The CSP allows scripts, styles and fetches from
the site itself only (no inline code), plus images from cagscalclabs.net.
`{{contact}}`, `{{agent}}`, `{{game_host}}` and `{{game_port}}` in a page
are filled in from the settings below (the contact address defaults to
info@cagscalclabs.net).

Operator details shown on the site: `--site-operator`, `--contact-email`,
`--dmca-agent "Name|Address|Phone|Email"` (compose: `EXPANCE_SITE_OPERATOR`,
`EXPANCE_CONTACT_EMAIL`, `EXPANCE_DMCA_AGENT`). `--site-url` (compose:
`EXPANCE_SITE_URL`) is quoted in the in-game asset notice. US safe-harbor
protection under §512(c) also requires registering a designated agent with
the US Copyright Office (dmca.copyright.gov); put the same details in
`--dmca-agent`.

Players customise only their own ship (and their colours, which change only
their own view). The scenery and the Vex are always the default art. A
player's custom ship is shown to the other players near them, and uploads are
never written to disk. Use
`--stock-only` while recording or streaming: other players' custom ships then
appear as default art. To act on a notice:

```sh
docker compose exec server python -m expance_server.policy strike ACE --note "N20261220-..."
docker compose exec server python -m expance_server.policy list
docker compose exec server python -m expance_server.policy clear ACE   # after a counter-notice
```

One strike hides that callsign's ship from everyone else, effective within a
second. Three strikes, or `suspend`, refuse the callsign's pack outright
(repeat infringer). A strike is on the callsign, and follows its account when
that changes it.

## Battle films

A fight is filmed when one of its pilots asks for it: the server records
every fight (who was where, every bolt, rocket and explosion, ten times a
second) to a temporary file in `{data-dir}/battles/rec/`. When it is over
(10 s without a shot or a hit, with no hostile left in its pilots' sensor
range; or after 5 minutes, and the next film starts) its pilots are told "Battle over: press [sto]
within 30 s to film it." If one of them presses [sto->] (ACTION 11) in
time, it is queued for the nightly restart (below; an admin's `/vidgennow` makes the queue sooner), or, on a server without
one, composed at once by a background thread, into a third-person video for the
World Map page ("Battle films", under the map; `/battles.json`,
`/battles/<id>.mp4` with byte ranges for seeking, `/battles/<id>.jpg`);
if nobody does, the recording is deleted. Offers left open when the server
stops are deleted too.

- A virtual camera director rides with the pilot in the action (firing,
  or being fired at): close behind them, looking past them at the hostile
  they are engaged with, so the pilot is large in the foreground and the
  enemy in the distance. When the action moves to another hostile it swings
  round the pilot; to another pilot, it flies there. It never cuts.
- Action involving a ship already in a battle is part of that battle,
  however far off (reinforcements, chases); battles that come to share a
  ship are merged.
- Hits on shields flare blue across the struck ship's shield bubble
  (hexagonal cells lit around the impact, a ripple running over it).
- The compositor (`python -m expance_server.battlefilm`) runs as a child
  process at low priority, one film at a time, and waits while the
  container is above 80% of its CPU or memory, so it never slows the game.
  It renders 1280x720 at 30 fps with OpenGL on the GPU and encodes H.264
  with ffmpeg (both in the image). A 30 s fight is about 3 MB.
- Films show the default art only (never a custom ship), and callsigns.
  Practice-drone fights, tests of a starbase's defenses, and scraps under 3 s
  or without a hit, are not filmed.
- A real fight at a starbase is queued without anyone asking; its pilots are told so.
- Finished films are kept in `{data-dir}/battles/` up to
  `--battle-films-quota-mb` (default 4096); the oldest are deleted first.
- `--battle-films auto|gpu|software|off` (`EXPANCE_BATTLE_FILMS`, default
  auto): auto uses the GPU and falls back to Mesa's software renderer at
  854x480 when there is none (the log says which); gpu refuses to fall back.
  Films need `--data-dir`. In Docker the GPU is passed in with
  `compose.gpu.yaml`, as for sprites.

## A map that grows

The alpha world starts as one sector, Home, and grows by up to 9 rings of
sectors around it (3 × 3 with one, 19 × 19 with nine). `--growth DAYS,DAYS`
(`EXPANCE_GROWTH`, default `7,30`) is the map's age in days at each ring; past
the last number one more opens every 30 days:

| Ring | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|
| Map age, days | 7 | 30 | 60 | 90 | 120 | 150 | 180 | 210 | 240 |

The age counts from the first start that wrote `world.json` in the data
directory (`born`, unix time). `off` turns the schedule off; an admin can open
the next ring early with `/expand` either way. A ring opens only as the server
starts, so the nightly restart does it. Rings don't close again.

Ring 10 is another matter: it opens only 7 days after pilots have beaten the boss
of the Relic, in ring 9, and brings the invasion of the Time-shifters (DESIGN.md,
"The end of the map"). It opens while the server runs. An admin can start,
skip or call off the countdown with `/invasion`. The state is in `endgame.json`.

**The reset.** 30 days after pilots win, the server restarts by itself and the game
begins anew: a 1 x 1 map, and every pilot's ship, credits, points and stations gone.
Callsigns, sign-ins, bans, strikes, chat, messages, news and films stay. The old
`designs.json`, `stations.json`, `shared.json`, `world.json` and `endgame.json` are
moved to `realities/<date>/` in the data directory and are never deleted; to go back,
stop the server and copy them over the new ones, with `until` in `endgame.json` set
to 0 (else it resets again). `/invasion cancel` after the victory stops the clock.

What a ring holds is dealt out at random when it opens, and then stays: a
Waypoint in one of every four sectors in a row, one sector of **void space**
(SHIPS.md, "Void space"), one with a **magnetar** (SHIPS.md, "Magnetars"), one round a **black hole** (SHIPS.md, "Black holes"; neither in rings that
were open before there were any), and of the rest about 40 % with nothing in them (a third
of those have a lone gas cloud), in ring 9 the Relic, and 60 % with a random mix of star or black hole, planets, asteroid fields and
nebula. Inside the sectors only void space, magnetars, black holes and the Relic have enemies so far; between them, at
warp, there are Ghosts. Enemies get stronger with each ring, and toward a sector's
centre (SHIPS.md, "How strong an enemy is"). A few borders have a stray planet,
comet, asteroid or black hole by them. Pilots see none of it on their charts until
they have been there.

## Nightly restart

Once a day the server restarts itself: `--nightly-at HH:MM`
(`EXPANCE_NIGHTLY_AT`; `daily` is midnight, `off` turns it off). It is off by
default and `daily` in the Docker image. The time is the container's local
time, which is **UTC unless `TZ` is set** (compose: `EXPANCE_TZ`, for example
`EXPANCE_TZ=America/New_York`). What happens (`nightly.py`):

1. Pilots are warned 10, 5 and 1 minutes ahead.
2. Everyone is saved and disconnected. The game port stays open and tells
   whoever connects that the server is restarting; the website stays up.
3. The battle films asked for since the last restart are rendered, for at most
   60 minutes; the rest wait for the next night (at most 40 can wait).
4. The server starts again in place: same process, command and settings. It
   needs no restart policy, but does not pick up a new image either.

A failed film is logged and never keeps the server down. Stopping the
container meanwhile (`docker stop`) is safe: films not made yet stay queued.

**Backups** are not the server's job. On CagsCalcLabs hosting the platform makes
them every day: see the app's Backups tab in the portal. Elsewhere, back up the
data directory (`/data` in compose) yourself; it holds saved sign-ins and
contact-form messages, so keep copies private. `battles/` holds a `.nobackup`
file, which tells the platform to leave the films out.

## Home page gallery

The home page's gallery is built from `imgs.json` beside the screenshots on
the media host (`https://cagscalclabs.net/projects/content/expance/demo/imgs.json`,
or `--gallery-url` / `EXPANCE_GALLERY_URL`). The server fetches it every 5
minutes, so a new image appears without a restart:

```json
{"images": [{"file": "00-combat-demo.png", "title": "Combat demo"},
            {"file": "01-dogfight.png"}]}
```

A plain list of file names works too. `file` is relative to `imgs.json`; a
missing title comes from the file name (`01-dogfight.png` is "Dogfight").
Images must be on the media host (png, jpg, webp or gif), and at most 40
are shown, in the list's order. If the list can't be fetched or read, the
last good gallery stays (the log says why once); until one loads, the page
shows its built-in combat demo.

## Chat

Pilots press [ln] to chat; a line goes to everyone on the server under
their callsign. The World Map page shows pilots' lines as bubbles beside
their markers (the map's two-minute delay applies to the markers, so a
bubble never gives away where a pilot is now), and has a box for visitors
to send a line to every pilot, as `WEB` or under a handle.

- Lines are printable ASCII, at most 64 characters, 128 from the website (a
  calculator gets a long one as two or three lines). A pilot may send one
  every 2 s (after a burst of 3); the website takes 3 a second from each
  address, and 12 a second in total.
- **Handles**: a visitor who types `/handle NAME` in the box is NAME from then
  on, at that network address (IPv6: its /64). `/handle` tells it, `/handle off`
  drops it. Pilots' callsigns and handles in use are refused; one not used for
  90 days is free again. They are kept in `web_handles.json`.
- **Spam**: within a minute, 30 lines, 10 tries over the limit or the same line
  6 times in a row block the address from web chat (not from the game): for an
  hour, then a day, then 7 days each time. `/bans` lists the blocks, and
  `/webchat unblock WHO` (a handle or address) ends one.
- Both need visitors' addresses. Behind a proxy that is not trusted (below) all
  visitors look like one: they share one limit, and there are no handles or
  blocks. The log warns about it.
- Every line is logged at INFO: `chat CALLSIGN: text`, and
  `chat WEB (web ADDRESS): text`, or the handle, for the website's.
- `--web-chat on|off` (`EXPANCE_WEB_CHAT`, default on): off closes the
  website's box (pilots' lines still show on the map).

- What was said is kept for a week (500 lines, `chat.json`), for the PDA. The
  World Map's History shows the last 6 hours of it.

## The PDA

`/pda` on the website is for pilots who are not at their calculator. On a phone it
installs like an app (Android: Install; iPhone: Share, Add to Home Screen).

- **Comms**: the chat. **Messages**: private ones, `/msg`. **Alerts**: the news (a
  bigger map, a blueprint shared with everyone, a boss destroyed, the invasion,
  `/say`) and what happened to the pilot's own station. The countdown to the
  invasion shows on top.
- **Commands** work in Comms as in the game chat (*Chat commands*, below), admins'
  too: the answer is shown to that pilot alone and is not kept. An admin's PDA that
  is signed in can do all an admin can, so sign out of a device others may use.
- Reading chat and news takes no account; both are public. To write, and for private
  messages, a pilot signs in with the account they play with, through the same device
  flow and client as the calculator's, so the provider needs no new settings. They
  must have played once, for that is where the account gets its callsign. It puts no
  ship in space and takes no player slot.
- Messages to a pilot who is away wait for them, on the PDA and, at the next launch,
  in the game (the newest 5). They are kept 30 days in `mail.json`, **readable to
  whoever can read the data directory**, and are not logged.
- Bans, IP bans and mutes hold there too, and its lines count as the pilot's: one
  every 2 s after a burst of 3.
- A PDA stays signed in for 30 days after its last use, by a cookie for `/pda` alone
  (HttpOnly, SameSite=Strict, and Secure if `--site-url` is https). The server keeps
  only a hash of it (`pda_sessions.json`).
- It refreshes every 3 s while it is on screen. There are no push notifications: for
  those, point an RSS reader at `/news.xml`, which is public and has the news only.
  Set `--site-url`, or its links lead nowhere.
- Without sign-in on the server the PDA only listens.

## Callsigns

With sign-in on, the first account to use a callsign owns it. To change theirs,
a pilot connects under the new one and signs in with the code again (a saved
sign-in is not enough). It must not belong to another account. Everything filed
under the old callsign moves to the new one: stations and memberships, shared
blueprints, waiting news, takedown strikes, bans. Everyone online is told, and
the old callsign is free for anyone.

## Chat commands

A chat line that starts with `/` is a command. It never reaches the chat, and
its answer goes only to whoever typed it. NAME is a callsign or an account id,
and the pilot need not be online unless it says so. TIME is `30m` (or just
`30`), `2h`, `7d` or `1w`; without one it is for good.

| Everyone | |
|---|---|
| `/help [COMMAND]` | The commands you may use |
| `/id` | Your account id |
| `/who` | Who is online |
| `/msg NAME TEXT` | A private message to a pilot. One who is away gets it later (without sign-in on the server, only to who is online) |
| `/spar NAME` | Ask a pilot for a dogfight. They answer `/spar accept` or `/spar reject` (within 2 minutes) |
| `/spar reject` | Also takes your own request back, and calls off a dogfight agreed or under way |

| Admins | |
|---|---|
| `/id NAME` | That pilot's account id |
| `/say TEXT` | Announce something to every pilot and on the World Map page, as `SERVER`; it is in the news too |
| `/kick NAME [TIME]` | Disconnect them and, with a TIME, keep them out that long |
| `/ban NAME [TIME]` | Ban the account, whatever callsign it uses |
| `/ip-ban NAME [TIME]` | Ban the address they play from (IPv6: its /64), in the game and in web chat |
| `/mute NAME [TIME]`, `/unmute NAME` | No chat and no `/msg` |
| `/pardon NAME` | End their kick, ban and IP ban |
| `/bans` | Everyone kicked, banned or muted now |
| `/grant NAME credits N` | Credits. N may be negative, to take back a mistake |
| `/grant NAME points diplomacy\|combat\|stealth N` | Points, likewise |
| `/grant NAME material steel\|titanium\|durasteel\|electrum\|ore N` | Plates (`ore`: the mineral electrum) into the hold: they must be flying or docked, with room |
| `/grant NAME tech ID` | Unlock a blueprint in their shipyard, by number or name (24 Advanced drive, 25 Corona drive, 26 Solar pulse, 27 Cloaking device, 28 Slipstream drive, 30 QI Drive, 31 Arc cannon, 33 Advanced shields, 34 Advanced emitter, 146 Grav torpedo) |
| `/webchat on\|off` | Open or close the website's chat box, until the next restart |
| `/webchat unblock WHO` | Let a web visitor blocked for spam chat again: their handle or address, as `/bans` shows it |
| `/expand`, `/expand cancel` | One more ring of sectors at the next start, or not after all |
| `/invasion` | Where the invasion stands |
| `/invasion start`, `/invasion cancel` | Start the week's countdown without the Relic's boss, or call it off. The map must have 9 rings. After the victory: `cancel` stops the white hole's clock, so nothing is reset; `start` begins its month again |
| `/invasion open` | Open ring 10 now. This can't be undone |
| `/vidgennow` | Make the battle films waiting for the nightly restart now, in the background with the game open. You are told when they are done |
| `/restart [MINUTES]`, `/restart cancel` | Warn the pilots, save and start again (default: 1 minute; no films are made) |

- **A dogfight** (`/spar`): once accepted, the challenger's autopilot flies to
  the other pilot, from any distance. It begins when they are 10 km apart (or
  one hits the other), and ends when either ship is destroyed. That pilot
  respawns, and both ships and holds are as they were when it began. It works
  anywhere, near a Waypoint too, and gives no points. Docking, warp, more than
  50 km between them, 2 minutes without a hit, or anyone else joining in calls
  it off, with both ships put back the same way.
- **Admins** are listed by account id in `--admins` (`EXPANCE_ADMINS`),
  separated by commas: type `/id` in the game for yours. This needs sign-in;
  without it anyone can use any callsign, so nobody is an admin. Admins
  can't be kicked, banned or muted.
- Bans, kicks and mutes are kept in `bans.json` in the data directory.
- An IP ban reaches everybody behind that address (a household, a school), so
  prefer `/ban`. It is refused for a private address (that is a proxy or
  Docker's gateway, not the pilot) and for one an admin is playing from. The
  server remembers addresses only until it restarts, so it works on pilots
  who have been on since then. An IP ban does not close the website or its
  contact form.
- Behind a proxy the website sees only the proxy's address. Have the proxy set
  `X-Real-IP` and name it in `--trusted-proxies` (`EXPANCE_TRUSTED_PROXIES`):
  its address or network, or `private` for any private address. On CagsCalcLabs
  hosting that is the default. Without it web chat has no handles. Visitors on
  the server's own network may have a private address there; they can have
  handles, but are never blocked for spam. The website's
  rate limits then count per visitor too.
- Admin commands are logged with who gave them. For a private message the log
  says who wrote to whom, not what.

## Combat report

Every fight a pilot has ends with a `fight ...` line in the log (INFO).
To see how weapons and the Vex are doing:

```sh
python3 tools/combat_report.py server.log
docker compose logs expance | python3 tools/combat_report.py
```

Per weapon: rounds fired, hits, accuracy; per opponent; how fights end;
damage dealt against taken. Practice fights are reported separately.

## Fake client

```sh
python3 tools/fakeclient.py --duration 5
python3 tools/fakeclient.py --template 3 --quiet-view --script "target; weapon; fire; wait 3; stop; bye"
python3 tools/fakeclient.py --template 2 --quiet-view --script "course 128 128 3; wait 60; bye"
python3 tools/fakeclient.py --interactive --quiet-view   # type: +, fire+left, warp, power sensors 4, bye
python3 tools/fakeclient.py --assets                     # upload a test ship model
python3 tools/fakeclient.py --no-ack --duration 3        # watch VIEW flow control (~1 VIEW/s)
```

## Tests

```sh
python3 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest -q
```

## Behaviour notes (choices within the protocol)

- Before WELCOME only HELLO, PING and BYE are acted on; other known client
  types are ignored, unknown/server-direction types close the connection.
- Trailing bytes after a message's defined fields are ignored.
- HELLO checks in order: version → name (1–16 printable ASCII, no leading or
  trailing space) → name in use (case-insensitive) → server full.
- A truncated payload of a known type closes the connection (no REJECT).
- Before launch (in the shipyard) flight messages are ignored; DESIGN after
  launch is refused with a DESIGN_RESULT.
- A pilot's training drone is removed when the pilot disconnects.
- WARP, COURSE and design refusals are reported as MESSAGE channel 0 /
  DESIGN_RESULT text. POWER_SET for life support or an unknown system is
  ignored.
- ASSET and ASSET_MANIFEST are accepted any time after WELCOME (normally right
  after it, before DESIGN). A model with an out-of-range edge gets ASSET_RESULT
  ok=0; one over the size limits is malformed and closes the connection.
- EVENT docked `a` is the station's index in the current SECTOR body list.
- LONGSCAN lists the sectors the pilot has entered (`sensors.py`), first those
  in a (2r+1)² block around the ship (own sector included), then the nearest others; r = 1, 2 with sensors at ≥ 50 %, 3 with a sensor
  array; 1 s cooldown.
