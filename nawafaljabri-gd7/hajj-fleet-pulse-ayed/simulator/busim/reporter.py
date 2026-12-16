"""Per-bus report cadence in wall-clock time (a port of the TS reporter)."""
from __future__ import annotations

import math
import random
import statistics
from collections import deque

from .config import ReportingCfg


class Reporter:
    def __init__(self, cfg: ReportingCfg):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.due: dict[int, float] = {}  # bId -> next report wall time (ms)
        self.last: dict[int, float] = {}
        self.gaps: deque[float] = deque(maxlen=5000)  # observed gaps (s)
        self.sent: deque[float] = deque()  # report times within the last minute

    # -- gap draws -------------------------------------------------------
    def _poisson(self, lam: float) -> int:
        if lam <= 30:
            limit, k, p = math.exp(-lam), 0, 1.0
            while True:
                p *= self.rng.random()
                if p <= limit:
                    return k
                k += 1
        return max(0, round(self.rng.gauss(lam, math.sqrt(lam))))

    def gap_sec(self) -> float:
        d, mean = self.cfg.distribution, self.cfg.mean_sec
        if d == "poisson-gap":
            return float(max(1, self._poisson(mean)))
        if d == "exponential":
            return -mean * math.log(1 - self.rng.random())
        if d == "fixed":
            return mean
        return 0.0

    def first_gap_sec(self) -> float:
        if self.cfg.distribution == "exponential":
            return self.gap_sec()
        return self.rng.random() * self.cfg.mean_sec

    # -- selection ---------------------------------------------------------
    def select(self, active: list[int], now_ms: float) -> list[int]:
        """Return the bus ids that report in this tick."""
        active_set = set(active)
        for gone in [b for b in self.due if b not in active_set]:
            del self.due[gone]
            self.last.pop(gone, None)
        out: list[int] = []
        if self.cfg.distribution == "every-tick":
            out = list(active)
        else:
            for b in active:
                due = self.due.get(b)
                if due is None:
                    self.due[b] = now_ms + self.first_gap_sec() * 1000
                    continue
                if due <= now_ms:
                    out.append(b)
                    due += self.gap_sec() * 1000
                    if due <= now_ms:
                        due = now_ms + self.gap_sec() * 1000
                    self.due[b] = due
        for b in out:
            prev = self.last.get(b)
            if prev is not None:
                self.gaps.append((now_ms - prev) / 1000)
            self.last[b] = now_ms
            self.sent.append(now_ms)
        while self.sent and self.sent[0] < now_ms - 60_000:
            self.sent.popleft()
        return out

    def stats(self) -> dict:
        g = list(self.gaps)
        return {
            "distribution": self.cfg.distribution,
            "meanSec": self.cfg.mean_sec,
            "trackedBuses": len(self.due),
            "reportsLastMinute": len(self.sent),
            "observedMeanGapSec": round(statistics.fmean(g), 2) if g else None,
            "observedGapStdSec": round(statistics.pstdev(g), 2) if len(g) > 1 else None,
        }
