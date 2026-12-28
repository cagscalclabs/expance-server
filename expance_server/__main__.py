"""CLI entry point: ``python -m expance_server``."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import time
import urllib.parse

from . import __version__
from . import nightly as N
from . import web as W
from .commands import parse_admins
from .battles import DEFAULT_QUOTA, FILM_BACKENDS
from .galaxy import WORLDS
from .growth import parse_schedule, size
from .oidc import AUTH_METHODS, DEFAULT_SCOPE, OidcClient
from .protocol import DEFAULT_PORT, MAX_STR, is_valid_text
from .raster import BACKENDS
from .render_pool import MAX_WORKERS, cpu_limit, default_workers, memory_limit
from .session import DEFAULT_MOTD, GameServer
from .webmap import DELAY as MAP_DELAY, MapFeed
from .gallery import Gallery


# Every flag but --host/--port/--http-port can also come from the environment
# (EXPANCE_<FLAG>, e.g. EXPANCE_DATA_DIR); a flag on the command line wins.
def parse_args(argv=None, environ=None) -> argparse.Namespace:
    env = os.environ if environ is None else environ

    def dflt(name: str, default):
        v = env.get("EXPANCE_" + name)
        return default if v is None or v == "" else v

    # On CagsCalcLabs hosting only the platform's own proxy reaches the website,
    # and it always writes X-Real-IP itself: no setting needed there.
    hosted = bool(env.get("CCL_APP_ID"))

    p = argparse.ArgumentParser(prog="expance-server", description="ExpanCE game server",
                                epilog="Flags may also be set as EXPANCE_<FLAG> environment "
                                       "variables (e.g. EXPANCE_DATA_DIR); flags win.")
    p.add_argument("--host", default="0.0.0.0", help="bind address (default 0.0.0.0)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP port (default {DEFAULT_PORT})")
    p.add_argument("--seed", type=int, default=dflt("SEED", 7470), help="galaxy seed (default 7470)")
    p.add_argument("--max-players", type=int, default=dflt("MAX_PLAYERS", 16),
                   help="player cap (default 16)")
    p.add_argument("--motd", default=dflt("MOTD", DEFAULT_MOTD),
                   help="message of the day (printable ASCII, <=255)")
    p.add_argument("--world", choices=WORLDS, default=dflt("WORLD", "alpha"),
                   help="alpha: one sector, Earth + Waypoint station at the centre, PvP on "
                        "(default); galaxy: the full generated galaxy, PvE")
    p.add_argument("--training-drones", type=int, nargs="?", const=1,
                   default=dflt("TRAINING_DRONES", 0), choices=(0, 1),
                   help="1 (or bare flag): spawn a hostile Vex training drone near every "
                        "newly launched ship (dev/harness only)")
    p.add_argument("--fresh-pilots", type=int, nargs="?", const=1,
                   default=dflt("FRESH_PILOTS", 0), choices=(0, 1),
                   help="1 (or bare flag): every join starts a new pilot (saved design, "
                        "credits and cargo dropped; dev/test only)")
    p.add_argument("--data-dir", default=dflt("DATA_DIR", None),
                   help="directory for persistent data (ship designs); default: memory only")
    p.add_argument("--render-workers", type=int, default=dflt("RENDER_WORKERS", -1),
                   help="processes that render views on the other CPU cores (0: render in "
                        "the main process; default -1: one per spare core, "
                        f"at most {MAX_WORKERS}, fewer if the memory limit is low)")
    p.add_argument("--raster", choices=BACKENDS, default=dflt("RASTER", "auto"),
                   help="how sprites are rasterised: gpu (OpenGL), numba (compiled CPU "
                        "code), numpy; default auto: the first of those that works")
    p.add_argument("--stock-only", action="store_true",
                   help="never show one player's custom assets to another (use while "
                        "recording or streaming)")
    p.add_argument("--battle-films", choices=FILM_BACKENDS, default=dflt("BATTLE_FILMS", "auto"),
                   help="record every fight and render it into a video for the website's "
                        "World Map page (needs --data-dir, ffmpeg and OpenGL): gpu, software "
                        "(Mesa on the CPU), off; default auto: the GPU, else software")
    p.add_argument("--battle-films-quota-mb", type=int,
                   default=dflt("BATTLE_FILMS_QUOTA_MB", DEFAULT_QUOTA >> 20),
                   help="disk space the films may fill; the oldest go first "
                        f"(default {DEFAULT_QUOTA >> 20} MiB)")
    p.add_argument("--nightly-at", default=dflt("NIGHTLY_AT", "off"),
                   help="restart once a day at this time on the local clock (TZ): HH:MM, or "
                        "daily for midnight. Pilots are warned and saved, and the "
                        "battle films asked for that day are rendered (without this "
                        "they are rendered as they are asked for). Default off; the Docker "
                        "image: daily")
    p.add_argument("--growth", default=dflt("GROWTH", "7,30"),
                   help="alpha world: the map's age in days when each ring of sectors opens round "
                        "the solar system; past the last, one more ring every 30 days "
                        "(default 7,30: then 60, 90, 120 ...). off: only an admin's /expand "
                        "opens one")
    p.add_argument("--admins", default=dflt("ADMINS", ""),
                   help="account ids of the pilots who may use the admin chat commands, "
                        "separated by commas (type /id in the game's chat for yours). Needs "
                        "sign-in; default: nobody")
    w = p.add_argument_group("website (game info, content & IP policy, contact form)")
    w.add_argument("--http-port", type=int, default=8080,
                   help="HTTP port for the website (default 8080; compose maps 80 to it)")
    w.add_argument("--no-http", action="store_true", help="do not serve the website")
    w.add_argument("--web-chat", choices=("on", "off"), default=dflt("WEB_CHAT", "on"),
                   help="let World Map visitors post to the game's chat as WEB (default on; "
                        "pilots' lines still show on the map when off)")
    w.add_argument("--trusted-proxies", default=dflt("TRUSTED_PROXIES", "private" if hosted else ""),
                   help="who may name the visitor's address in an X-Real-IP header: the "
                        "addresses or networks (a.b.c.d/n) of the proxies in front of the "
                        "website, separated by commas, or 'private' for any private address. "
                        "Default: private on CagsCalcLabs hosting; elsewhere nobody, so "
                        "behind a proxy all visitors look like one")
    w.add_argument("--gallery-url", default=dflt("GALLERY_URL", W.GALLERY_URL),
                   help="imgs.json listing the home page's gallery images (they must be on "
                        f"{W.MEDIA}); empty: keep the page's built-in image")
    w.add_argument("--site-url", default=dflt("SITE_URL", ""),
                   help="public URL of the website, quoted in the in-game asset notice")
    w.add_argument("--game-host", default=dflt("GAME_HOST", ""),
                   help="public host name players connect to, shown on the site "
                        "(default: the --site-url host)")
    w.add_argument("--game-port", type=int, default=dflt("GAME_PORT", 0),
                   help="public game port shown on the site, when a proxy or port mapping "
                        "differs from --port (default: --port)")
    w.add_argument("--site-operator", default=dflt("SITE_OPERATOR", ""),
                   help="who runs this server (shown on the site)")
    w.add_argument("--contact-email", default=dflt("CONTACT_EMAIL", ""),
                   help="general contact address shown on the site")
    w.add_argument("--dmca-agent", default=dflt("DMCA_AGENT", ""),
                   help="designated DMCA agent; '|' separates lines (name|address|phone|email)")
    o = p.add_argument_group(
        "sign-in (OpenID Connect device flow; required for every player when an issuer is "
        "set). The client secret is read only from EXPANCE_OIDC_CLIENT_SECRET")
    o.add_argument("--oidc-issuer", default=dflt("OIDC_ISSUER", ""),
                   help="issuer URL, e.g. https://auth.example/realms/name (empty: no sign-in)")
    o.add_argument("--oidc-client-id", default=dflt("OIDC_CLIENT_ID", ""))
    o.add_argument("--oidc-token-auth-method",
                   default=dflt("OIDC_TOKEN_AUTH_METHOD", "client_secret_basic"),
                   choices=AUTH_METHODS)
    o.add_argument("--oidc-scope", default=dflt("OIDC_SCOPE", DEFAULT_SCOPE),
                   help="scopes requested (default %(default)s); staying signed in is "
                        "the server's own saved sign-in, so no refresh token is needed. "
                        "The client secret also protects saved sign-ins: changing it "
                        "signs every calculator out")
    p.add_argument("--log-level", default=dflt("LOG_LEVEL", "INFO"),
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = p.parse_args(argv)
    # argparse checks choices only on the command line, not on defaults (env)
    args.oidc_client_secret = env.get("EXPANCE_OIDC_CLIENT_SECRET", "")
    if args.oidc_issuer and not args.oidc_client_id:
        p.error("--oidc-issuer needs --oidc-client-id (or EXPANCE_OIDC_CLIENT_ID)")
    if args.oidc_issuer:
        try:
            args.oidc = OidcClient(args.oidc_issuer, args.oidc_client_id,
                                   args.oidc_client_secret, args.oidc_token_auth_method,
                                   args.oidc_scope)
        except ValueError as e:
            p.error(str(e))
    else:
        args.oidc = None
    for flag, ok in (("world", WORLDS), ("oidc_token_auth_method", AUTH_METHODS), ("log_level", ("DEBUG", "INFO", "WARNING", "ERROR")),
                     ("training_drones", (0, 1)), ("fresh_pilots", (0, 1)),
                     ("raster", BACKENDS), ("web_chat", ("on", "off"))):
        if getattr(args, flag) not in ok:
            p.error(f"--{flag.replace('_', '-')} (or EXPANCE_{flag.upper()}) must be one of "
                    + ", ".join(map(str, ok)))
    if not -1 <= args.render_workers <= MAX_WORKERS:
        p.error(f"--render-workers must be -1 (auto) or 0-{MAX_WORKERS}")
    args.render_auto = args.render_workers < 0
    if args.render_auto:
        args.render_workers = default_workers()
    if not 16 <= args.battle_films_quota_mb <= 1 << 20:
        p.error("--battle-films-quota-mb must be 16-1048576")
    try:
        args.nightly = N.parse_at(args.nightly_at)
    except ValueError as e:
        p.error(f"--nightly-at (or EXPANCE_NIGHTLY_AT): {e}")
    try:
        args.growth_days = parse_schedule(args.growth)
    except ValueError as e:
        p.error(f"--growth (or EXPANCE_GROWTH): {e}")
    args.admin_keys = parse_admins(args.admins)
    try:
        args.proxies = W.parse_proxies(args.trusted_proxies)
    except ValueError as e:
        p.error(f"--trusted-proxies (or EXPANCE_TRUSTED_PROXIES): {e}")
    if not 0 <= args.game_port <= 65535:
        p.error("--game-port must be 0-65535")
    if args.gallery_url and not args.gallery_url.startswith(W.MEDIA + "/"):
        p.error(f"--gallery-url must be on {W.MEDIA}")
    for flag in ("site_url", "game_host", "site_operator", "contact_email", "dmca_agent",
                 "gallery_url"):
        if len(getattr(args, flag)) > 400:
            p.error(f"--{flag.replace('_', '-')} is too long")
    if not is_valid_text(args.motd) or len(args.motd) > MAX_STR:
        p.error("--motd must be printable ASCII (0x20-0x7E), at most 255 chars")
    return args


async def amain(args: argparse.Namespace) -> bool:
    """Serve until told to stop. True if the server should re-exec immediately
    (an admin's /restart); False if the deployer handles the restart (nightly)."""
    log = logging.getLogger("expance")
    if getattr(args, "render_auto", False):
        mem, cpus = memory_limit(), cpu_limit()
        log.info("%d render workers for %d CPU%s and %s memory (set --render-workers "
                 "to override)", args.render_workers, cpus, "" if cpus == 1 else "s",
                 f"{mem // (1 << 20)} MiB of" if mem is not None else "unknown")
    server = GameServer(seed=args.seed, max_players=args.max_players, motd=args.motd,
                        training_drones=bool(args.training_drones), data_dir=args.data_dir,
                        world=args.world, fresh_pilots=bool(args.fresh_pilots),
                        stock_only=args.stock_only, site_url=args.site_url,
                        oidc=args.oidc, render_workers=args.render_workers,
                        raster=args.raster, battle_films=args.battle_films,
                        battle_quota=args.battle_films_quota_mb << 20,
                        web_chat=args.web_chat == "on" and not args.no_http,
                        nightly_films=args.nightly is not None, admins=args.admin_keys, growth=args.growth_days,
                        start=time.time())      # the planets where they are today
    if server.films is not None:
        loop = asyncio.get_running_loop()
        log.info("rendering queued battle films before opening...")
        try:
            made, waiting = await loop.run_in_executor(None, server.films.render_queue,
                                                       N.FILM_WINDOW)
            log.info("startup films: %d rendered, %d left", made, waiting)
        except Exception:
            log.exception("startup film render failed")
    port = await server.start(args.host, args.port)
    log.info("ExpanCE server %s listening on %s:%d (%s world, seed %d, max %d players%s)",
             __version__, args.host, port, args.world, args.seed, args.max_players,
             ", stock art only" if args.stock_only else "")
    if args.world == "alpha":
        at = server.growth.due_at()
        log.info("the map is %s sectors; next ring: %s", size(server.growth.rings),
                 time.strftime("%Y-%m-%d", time.localtime(at)) if at else "when an admin asks")
    if args.oidc is not None:
        log.info("sign-in required: %s (client %s)", args.oidc.issuer, args.oidc.client_id)
    else:
        log.warning("sign-in is OFF (no EXPANCE_OIDC_ISSUER): anyone can play as any "
                    "callsign. Use this only for local development.")
    if args.admin_keys:
        if args.oidc is not None:
            log.info("%d admin account%s", len(args.admin_keys),
                     "" if len(args.admin_keys) == 1 else "s")
        else:
            log.warning("--admins is ignored: it needs sign-in")
    web = map_task = gallery_task = None
    if not args.no_http:
        info = W.SiteInfo(operator=args.site_operator, contact_email=args.contact_email,
                          dmca_agent=args.dmca_agent, game_port=args.game_port or port,
                          game_host=(args.game_host
                                     or urllib.parse.urlsplit(args.site_url).hostname or ""))
        feed = MapFeed(server.sim, args.world)
        map_task = asyncio.create_task(feed.run())
        gallery = None
        if args.gallery_url:
            gallery = Gallery(args.gallery_url, urllib.parse.urlsplit(W.MEDIA).hostname)
            gallery_task = asyncio.create_task(gallery.run())
        web = W.WebServer(W.Site(info, args.data_dir, server.web_status,
                                 world_map=feed.body, films=server.film_library,
                                 chat_post=server.web_talk.post,
                                 chat_name=server.web_talk.name,
                                 chat_feed=server.chat_json, pda=server.pda,
                                 gallery=(lambda: gallery.images) if gallery else None),
                          args.proxies)
        hport = await web.start(args.host, args.http_port)
        log.info("website on %s:%d (world map %d s behind the game)", args.host, hport,
                 MAP_DELAY)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover
            pass
    stopped = asyncio.create_task(stop.wait())
    again = False
    asked = asyncio.create_task(server.restart_asked.wait())       # an admin's /restart
    due = asyncio.create_task(N.wait(server, args.nightly)) if args.nightly is not None else None
    await asyncio.wait({stopped, asked} | ({due} if due else set()),
                       return_when=asyncio.FIRST_COMPLETED)
    nightly_restart = due is not None and due.done()
    if not stop.is_set():
        if nightly_restart:
            due.result()
            work = asyncio.create_task(N.work(server))
        else:
            work = asyncio.create_task(N.work(server, server.restart_text))
        await asyncio.wait({stopped, work}, return_when=asyncio.FIRST_COMPLETED)
        # nightly: exit cleanly so the deployer can back up then restart the container
        # /restart: re-exec immediately (no backup needed)
        again = not stop.is_set() and not nightly_restart
        if not again and server.films is not None:
            await loop.run_in_executor(None, server.films.close)
        await work
    for task in (stopped, asked, due):
        if task is not None:
            task.cancel()
    log.info("restarting" if again else "shutting down")
    if map_task is not None:
        map_task.cancel()
    if gallery_task is not None:
        gallery_task.cancel()
    if web is not None:
        await web.stop()
    await server.stop()
    return again and not stop.is_set()


def reap() -> None:
    """Collect children that ended after the server before this one, in this
    same process, had started again (as PID 1 of a container nobody else will)."""
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except (ChildProcessError, AttributeError):
        pass


def main(argv=None) -> None:
    reap()
    args = parse_args(argv)
    logging.basicConfig(level=args.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if asyncio.run(amain(args)):
        # /restart only: re-exec in place (nightly exits so the deployer restarts)
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


if __name__ == "__main__":
    main()
