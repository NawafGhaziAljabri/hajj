"""Configurable data-quality faults with a ground-truth log for grading.

Every injected fault is appended to `faults.log_file` (JSON lines). Records
are identified by their *original* (bId, dt) so a grader can match them
against what students quarantined.
"""
from __future__ import annotations

import json
import random
from collections import Counter
from pathlib import Path

from .config import FaultsCfg
from .geo import destination

UNKNOWN_BASE = 990_000_000
TICK_MS = 250


class FaultInjector:
    def __init__(self, cfg: FaultsCfg, report_mean_sec: float = 5.0):
        self.cfg = cfg
        self.report_mean_sec = report_mean_sec
        self.rng = random.Random(cfg.seed)
        self.pending: list[tuple[float, dict]] = []  # (release wall ms, record)
        self.silenced: dict[int, float] = {}  # bId -> silent until (ms)
        self.skew_ms: dict[int, int] = {}
        self.counts: Counter = Counter()
        self._log = None

    # -- lifecycle ---------------------------------------------------------
    def update(self, cfg: FaultsCfg, report_mean_sec: float) -> None:
        if cfg.log_file != self.cfg.log_file:
            self.close()
        if cfg.seed != self.cfg.seed:
            self.rng = random.Random(cfg.seed)
        self.cfg, self.report_mean_sec = cfg, report_mean_sec

    def close(self) -> None:
        if self._log:
            self._log.close()
            self._log = None

    def log(self, fault: str, rec: dict, now_ms: float, **extra) -> None:
        self.counts[fault] += 1
        if not self.cfg.log_file:
            return
        if self._log is None:
            Path(self.cfg.log_file).parent.mkdir(parents=True, exist_ok=True)
            self._log = open(self.cfg.log_file, "a", encoding="utf-8")
        entry = {"wall_ms": int(now_ms), "fault": fault, "bId": rec.get("bId"), "dt": rec.get("dt"), **extra}
        self._log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._log.flush()

    def start_run(self, run_no: int, bus_ids: list[int], now_ms: float) -> None:
        """Pick the clock-skewed buses for a new run."""
        self.pending.clear()
        self.silenced.clear()
        self.skew_ms = {}
        n = min(self.cfg.clock_skew_buses, len(bus_ids))
        if n and self.cfg.clock_skew_sec:
            for b in self.rng.sample(sorted(bus_ids), n):
                off = int(self.rng.choice((-1, 1)) * self.cfg.clock_skew_sec * 1000)
                self.skew_ms[b] = off
                self.log("clock_skew", {"bId": b, "dt": None}, now_ms, run=run_no, offset_ms=off)

    def active(self) -> bool:
        c = self.cfg
        return bool(self.pending or self.skew_ms or self.silenced or any(
            getattr(c, k) > 0 for k in (
                "duplicate_rate", "out_of_order_rate", "late_rate", "gps_jump_rate", "null_field_rate",
                "zero_island_rate", "dropout_rate", "unknown_bus_rate")))

    # -- per frame ---------------------------------------------------------
    def process(self, records: list[dict], now_ms: float) -> list[dict]:
        if not self.active():
            return records
        c, rng = self.cfg, self.rng
        out: list[dict] = []
        for rec in records:
            b = rec["bId"]
            until = self.silenced.get(b)
            if until is not None:
                if until > now_ms:
                    continue
                del self.silenced[b]
            if c.dropout_rate and rng.random() < c.dropout_rate:
                self.silenced[b] = now_ms + c.dropout_sec * 1000
                self.log("dropout", rec, now_ms, until_ms=int(self.silenced[b]))
                continue
            if b in self.skew_ms:
                rec["dt"] += self.skew_ms[b]
            if c.null_field_rate and rng.random() < c.null_field_rate:
                fld = rng.choice(("lt", "ln", "sp"))
                rec[fld] = None
                self.log("null_field", rec, now_ms, field=fld)
            if c.zero_island_rate and rng.random() < c.zero_island_rate:
                self.log("zero_island", rec, now_ms, lt=rec["lt"], ln=rec["ln"])
                rec["lt"], rec["ln"] = 0.0, 0.0
            if c.gps_jump_rate and rng.random() < c.gps_jump_rate and rec["lt"] and rec["ln"]:
                lon, lat = destination((rec["ln"], rec["lt"]), rng.uniform(0, 360), c.gps_jump_km * 1000)
                self.log("gps_jump", rec, now_ms, from_lt=rec["lt"], from_ln=rec["ln"], to_lt=round(lat, 6), to_ln=round(lon, 6))
                rec["lt"], rec["ln"] = round(lat, 6), round(lon, 6)
            if c.unknown_bus_rate and rng.random() < c.unknown_bus_rate:
                fake = UNKNOWN_BASE + rng.randrange(1_000_000)
                self.log("unknown_bus", rec, now_ms, real_bId=b, emitted_bId=fake)
                rec["bId"] = fake
            if c.late_rate and rng.random() < c.late_rate:
                delay = rng.uniform(min(60.0, c.late_max_sec), c.late_max_sec) * 1000
                self.pending.append((now_ms + delay, rec))
                self.log("late", rec, now_ms, delay_ms=int(delay))
                continue
            if c.out_of_order_rate and rng.random() < c.out_of_order_rate:
                delay = rng.uniform(1.5, 3.0) * self.report_mean_sec * 1000
                self.pending.append((now_ms + delay, rec))
                self.log("out_of_order", rec, now_ms, delay_ms=int(delay))
                continue
            if c.duplicate_rate and rng.random() < c.duplicate_rate:
                self.pending.append((now_ms + rng.randint(1, 4) * TICK_MS, {**rec, "_dup": True}))
                self.log("duplicate", rec, now_ms)
            out.append(rec)

        # release delayed records; one record per bus id per frame
        taken = {r["bId"] for r in out}
        keep: list[tuple[float, dict]] = []
        for release, rec in sorted(self.pending, key=lambda x: x[0]):
            if release <= now_ms and rec["bId"] not in taken:
                if not rec.pop("_dup", False):
                    rec["st"] = int(now_ms)  # re-sent now; dt keeps the device time
                taken.add(rec["bId"])
                out.append(rec)
            else:
                keep.append((release, rec))
        self.pending = keep
        return out

    def stats(self) -> dict:
        return {"injected": dict(self.counts), "pending": len(self.pending), "skewedBuses": len(self.skew_ms),
                "silencedBuses": len(self.silenced), "logFile": self.cfg.log_file or None}
