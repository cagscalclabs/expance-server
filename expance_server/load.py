"""The container's own memory and CPU use, from its cgroup (v2), for load
shedding (GameServer.track_load). Outside a container with cgroup v2 files
(a Mac in development) there is nothing to read and nothing is shed."""
from __future__ import annotations

import os
import time
from collections import deque
from pathlib import Path

CGROUP = Path("/sys/fs/cgroup")
CPU_WINDOW_S = 5.0          # CPU use is averaged over about this long


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _field(text: str, key: str) -> int | None:
    for line in text.splitlines():
        k, _, v = line.partition(" ")
        if k == key and v.strip().isdigit():
            return int(v)
    return None


class ContainerLoad:
    """Samples memory (share of memory.max) and CPU (share of the cpu.max
    quota, or of the machine's cores without one)."""

    def __init__(self, root: Path = CGROUP, clock=time.monotonic) -> None:
        self.root = root
        self.clock = clock
        self.memory: float | None = None     # 0..1, None: unknown
        self.cpu: float | None = None        # 0..1, None: unknown (or not enough samples yet)
        self._cpu_samples: deque[tuple[float, int]] = deque()

    def _cpu_quota(self) -> float:
        quota, _, period = _read(self.root / "cpu.max").strip().partition(" ")
        if quota.isdigit() and period.strip().isdigit() and int(period):
            return int(quota) / int(period)
        try:
            return float(len(os.sched_getaffinity(0)))
        except AttributeError:               # pragma: no cover - macOS
            return float(os.cpu_count() or 1)

    def sample(self) -> None:
        now = self.clock()
        current = _read(self.root / "memory.current").strip()
        limit = _read(self.root / "memory.max").strip()
        if current.isdigit() and limit.isdigit() and int(limit):
            # like `docker stats`: page cache the kernel can drop doesn't count
            inactive = _field(_read(self.root / "memory.stat"), "inactive_file") or 0
            self.memory = max(0, int(current) - inactive) / int(limit)
        else:
            self.memory = None                # no limit, or not in a cgroup
        usage = _field(_read(self.root / "cpu.stat"), "usage_usec")
        if usage is None:
            self.cpu = None
            return
        q = self._cpu_samples
        q.append((now, usage))
        while len(q) > 2 and now - q[1][0] >= CPU_WINDOW_S:
            q.popleft()
        t0, u0 = q[0]
        if now - t0 >= 1.0:
            self.cpu = min(1.0, (usage - u0) / 1e6 / (now - t0) / self._cpu_quota())
