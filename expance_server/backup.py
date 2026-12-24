"""Backups of the data directory: one compressed archive a night.

``expance-YYYYMMDD-HHMMSS.tar.gz`` holds everything in the data directory
(pilots, player stations, shared blueprints, saved sign-ins, asset policy,
contact notices) but the battle films (``battles/``): gigabytes of video that
does not compress, and that the game does not need. The newest `keep`
archives stay. They belong on a volume of their own (``--backup-dir``), so they
neither fill the data volume nor go with it.

    python -m expance_server.backup            # one now (safe while the game runs)
    python -m expance_server.backup --list

To restore, stop the server and unpack one over the data directory (README,
Backups).
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import tarfile
import time
from pathlib import Path

log = logging.getLogger("expance.backup")

SKIP = frozenset({"battles", "lost+found"})      # top-level names left out
NAME = re.compile(r"^expance-\d{8}-\d{6}\.tar\.gz$")
DEFAULT_KEEP = 14


def backups(dest: str | os.PathLike) -> list[Path]:
    """The archives in `dest`, oldest first."""
    try:
        return sorted(p for p in Path(dest).iterdir() if NAME.match(p.name) and p.is_file())
    except OSError:
        return []


def create(data_dir: str | os.PathLike, dest: str | os.PathLike, keep: int = DEFAULT_KEEP,
           now: float | None = None) -> Path:
    """Archive `data_dir` into `dest`, check that the archive reads back, and
    delete all but the newest `keep`. Raises OSError or tarfile.TarError if it
    fails (nothing older is deleted then)."""
    data, dest = Path(data_dir), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    final = dest / f"expance-{stamp}.tar.gz"
    tmp = dest / f".{final.name}.part"
    try:
        # (0600: it holds saved sign-ins and what people wrote to the operator)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        names = set()
        with os.fdopen(fd, "wb") as fh:
            with tarfile.open(fileobj=fh, mode="w:gz") as tar:
                for p in sorted(data.iterdir()):
                    if p.name in SKIP or p.name.endswith(".tmp") or p.is_symlink():
                        continue
                    tar.add(p, arcname=p.name)
                    names.add(p.name)
            fh.flush()
            os.fsync(fh.fileno())
        with tarfile.open(tmp, "r:gz") as tar:
            got = set()
            for m in tar:                         # (reads it all: the gzip checksum too)
                got.add(m.name.split("/")[0])
        if got != names:
            raise tarfile.TarError(f"{final.name} does not read back whole")
        os.replace(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)
    for old in backups(dest)[:-max(1, keep)]:
        old.unlink(missing_ok=True)
    return final


def lost_with_container(dest: str | os.PathLike) -> bool:
    """In a container, is `dest` on its own disk rather than a mounted volume?
    (Then it counts toward the container's size and goes when it does.)"""
    try:
        return os.path.exists("/.dockerenv") and os.stat(dest).st_dev == os.stat("/").st_dev
    except OSError:
        return False


def main(argv=None) -> int:
    env = os.environ
    p = argparse.ArgumentParser(prog="python -m expance_server.backup",
                                description="Back up the server's data directory")
    p.add_argument("--data-dir", default=env.get("EXPANCE_DATA_DIR") or None)
    p.add_argument("--backup-dir", default=env.get("EXPANCE_BACKUP_DIR") or None)
    p.add_argument("--backup-keep", type=int,
                   default=env.get("EXPANCE_BACKUP_KEEP") or DEFAULT_KEEP)
    p.add_argument("--list", action="store_true", help="list the backups there are")
    a = p.parse_args(argv)
    if not a.backup_dir or not (a.data_dir or a.list):
        p.error("needs --data-dir and --backup-dir (or EXPANCE_DATA_DIR, EXPANCE_BACKUP_DIR)")
    if a.list:
        for b in backups(a.backup_dir):
            print(f"{b}  {b.stat().st_size:,} B")
        return 0
    try:
        print(create(a.data_dir, a.backup_dir, a.backup_keep))
    except (OSError, tarfile.TarError) as e:
        print(f"backup failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
