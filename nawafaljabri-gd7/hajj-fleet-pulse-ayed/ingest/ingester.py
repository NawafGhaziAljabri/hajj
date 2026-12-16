"""Hajj Fleet Pulse - WebSocket ingester (Milestone 1).

Reads the simulator's position stream and loads it into PostgreSQL (raw layer).

    python ingest/ingester.py                                   # local simulator
    python ingest/ingester.py --base http://HOST:8080 --token T # shared simulator

What it does
  * flattens every frame's "positions" map into one row per record
  * writes micro-batches with COPY (every --flush-sec seconds or --batch-rows rows)
  * keeps the original JSON of each record in raw.position.payload (jsonb)
  * reconnects to the WebSocket with exponential backoff and logs every disconnect
  * polls /status every --status-sec seconds into raw.sim_status
  * writes one row per batch to raw.load_audit
  * stops cleanly when the feed has finished (after a grace period for late records)

The WebSocket reader and the database writer are separate asyncio tasks joined by a
buffer, so a slow or failing database never blocks reading the stream. If a write
fails, the batch stays in memory and is retried; nothing is dropped.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlparse, urlunparse

import httpx
import psycopg
import websockets

log = logging.getLogger("ingester")

COPY_SQL = (
    "COPY raw.position (b_id, st, dt, lt, ln, sp, ang, frame_key, batch_id, payload) FROM STDIN"
)


# ----------------------------------------------------------------------------- helpers
def to_int(v):
    try:
        return None if v is None or isinstance(v, bool) else int(v)
    except (TypeError, ValueError):
        return None


def to_float(v):
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def to_row(key: str, rec) -> tuple:
    """One stream record -> the typed columns + the original JSON.

    Bad values never raise: they become NULL in the typed columns and stay
    visible in payload, so the data-quality step can see and reject them.
    """
    if not isinstance(rec, dict):
        return (None, None, None, None, None, None, None, key, json.dumps({"_raw": rec}))
    ang = to_int(rec.get("ang"))
    if ang is not None and not -32768 <= ang <= 32767:  # smallint
        ang = None
    return (
        to_int(rec.get("bId")),
        to_int(rec.get("st")),
        to_int(rec.get("dt")),
        to_float(rec.get("lt")),
        to_float(rec.get("ln")),
        to_float(rec.get("sp")),
        ang,
        key,
        json.dumps(rec, ensure_ascii=False, separators=(",", ":")),
    )


def with_token(url: str, token: str | None) -> str:
    if not token:
        return url
    u = urlparse(url)
    q = (u.query + "&" if u.query else "") + urlencode({"token": token})
    return urlunparse(u._replace(query=q))


@dataclass
class State:
    buffer: list = field(default_factory=list)   # rows waiting for the next batch
    frames_in_buffer: int = 0
    rows_total: int = 0
    frames_total: int = 0
    connection_no: int = 0
    last_status: dict | None = None
    finished_seen_at: float | None = None        # monotonic time when /status said finished
    stop: asyncio.Event = field(default_factory=asyncio.Event)


# ----------------------------------------------------------------------------- ingester
class Ingester:
    def __init__(self, a: argparse.Namespace):
        self.a = a
        self.s = State()
        base = a.base.rstrip("/")
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        self.ws_url = with_token(a.ws_url or f"{ws_base}/ws/positions", a.token)
        self.http = httpx.AsyncClient(
            base_url=base, timeout=15,
            headers={"Authorization": f"Bearer {a.token}"} if a.token else {})
        self.db: psycopg.AsyncConnection | None = None

    # -- database -----------------------------------------------------------------
    async def db_conn(self) -> psycopg.AsyncConnection:
        if self.db is None or self.db.closed or self.db.broken:
            self.db = await psycopg.AsyncConnection.connect(self.a.dsn, autocommit=False)
            await self.db.execute("SET client_encoding = 'UTF8'")
            await self.db.commit()
        return self.db

    async def event(self, event: str, detail: str = "") -> None:
        log.info("%s %s", event, detail)
        try:
            db = await self.db_conn()
            await db.execute(
                "INSERT INTO raw.ingest_event (event, connection_no, detail) VALUES (%s, %s, %s)",
                (event, self.s.connection_no, detail[:2000]))
            await db.commit()
        except Exception as e:  # logging must never kill the ingester
            log.warning("could not log event %s: %s", event, e)
            await self._reset_db()

    async def _reset_db(self) -> None:
        if self.db is not None:
            try:
                await self.db.close()
            except Exception:
                pass
        self.db = None

    async def write_batch(self, rows: list[tuple], frames: int) -> None:
        sts = [r[1] for r in rows if r[1] is not None]
        dts = [r[2] for r in rows if r[2] is not None]
        db = await self.db_conn()
        t0 = time.perf_counter()
        async with db.transaction():
            cur = await db.execute(
                """INSERT INTO raw.load_audit (rows_loaded, frames, first_st, last_st, min_dt, max_dt, connection_no)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING batch_id""",
                (len(rows), frames, min(sts, default=None), max(sts, default=None),
                 min(dts, default=None), max(dts, default=None), self.s.connection_no))
            batch_id = (await cur.fetchone())[0]
            async with db.cursor().copy(COPY_SQL) as cp:
                for r in rows:
                    await cp.write_row((*r[:8], batch_id, r[8]))
            await db.execute("UPDATE raw.load_audit SET write_ms = %s WHERE batch_id = %s",
                             ((time.perf_counter() - t0) * 1000, batch_id))
        log.debug("batch %s: %s rows", batch_id, len(rows))

    async def flusher(self) -> None:
        """Every --flush-sec (or sooner when --batch-rows is reached) write the buffer."""
        backoff = 1.0
        last = time.monotonic()
        while True:
            stopping = self.s.stop.is_set()
            due = time.monotonic() - last >= self.a.flush_sec or len(self.s.buffer) >= self.a.batch_rows
            if self.s.buffer and (due or stopping):
                rows, frames = self.s.buffer, self.s.frames_in_buffer
                self.s.buffer, self.s.frames_in_buffer = [], 0
                try:
                    await self.write_batch(rows, frames)
                    self.s.rows_total += len(rows)
                    last, backoff = time.monotonic(), 1.0
                except Exception as e:
                    # keep the rows: put them back in front of anything newer and retry
                    self.s.buffer = rows + self.s.buffer
                    self.s.frames_in_buffer += frames
                    log.error("database write failed (%s rows kept, retry in %.0fs): %s",
                              len(self.s.buffer), backoff, e)
                    await self._reset_db()
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
                    continue
            elif stopping:
                return
            else:
                last = last if self.s.buffer else time.monotonic()
            await asyncio.sleep(0.1)

    # -- status polling ---------------------------------------------------------------
    async def poll_status_once(self) -> dict | None:
        try:
            r = await self.http.get("/status")
            r.raise_for_status()
            st = r.json()
        except Exception as e:
            log.warning("GET /status failed: %s", e)
            return None
        self.s.last_status = st
        try:
            db = await self.db_conn()
            await db.execute(
                """INSERT INTO raw.sim_status (running, finished, runs, window_start, window_end, run_end,
                                               sim_now, speed_factor, active_buses, payload)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (st.get("running"), st.get("finished"), st.get("runs"), st.get("windowStart"),
                 st.get("windowEnd"), st.get("runEnd"), st.get("simNow"), st.get("speedFactor"),
                 st.get("activeBuses"), json.dumps(st, ensure_ascii=False)))
            await db.commit()
        except Exception as e:
            log.warning("could not store /status: %s", e)
            await self._reset_db()
        self.check_finished(st)
        return st

    def check_finished(self, st: dict) -> None:
        finished = bool(st.get("finished")) and not st.get("running")
        if finished and self.s.finished_seen_at is None and (st.get("runs") or 0) > 0:
            self.s.finished_seen_at = time.monotonic()
            log.info("feed finished (run %s); waiting %ss for late records", st.get("runs"), self.a.grace_sec)
            asyncio.ensure_future(self.event("feed_finished", json.dumps(
                {k: st.get(k) for k in ("runs", "windowStart", "windowEnd", "runEnd", "reportsSent")})))
        elif st.get("running") and self.s.finished_seen_at is not None:
            self.s.finished_seen_at = None   # a new run started (local simulator): keep going
            log.info("a new run started (run %s)", st.get("runs"))

    async def status_poller(self) -> None:
        while not self.s.stop.is_set():
            await self.poll_status_once()
            try:
                await asyncio.wait_for(self.s.stop.wait(), timeout=self.a.status_sec)
            except asyncio.TimeoutError:
                pass

    async def end_watcher(self) -> None:
        """Stop after the feed finished + grace period (unless --keep-waiting)."""
        while not self.s.stop.is_set():
            f = self.s.finished_seen_at
            if (f is not None and not self.a.keep_waiting and self.s.rows_total + len(self.s.buffer) > 0
                    and time.monotonic() - f >= self.a.grace_sec):
                await self.poll_status_once()            # last status row, and re-check
                if self.s.finished_seen_at is not None:
                    await self.event("stopped", f"feed finished; {self.s.rows_total + len(self.s.buffer)} rows")
                    self.s.stop.set()
                    return
            await asyncio.sleep(1)

    # -- websocket ----------------------------------------------------------------------
    async def reader(self) -> None:
        backoff = 1.0
        while not self.s.stop.is_set():
            self.s.connection_no += 1
            try:
                async with websockets.connect(self.ws_url, max_size=None, open_timeout=20,
                                              ping_interval=20, ping_timeout=30) as ws:
                    await self.event("connected", urlparse(self.ws_url)._replace(query="").geturl())
                    backoff = 1.0
                    asyncio.ensure_future(self.poll_status_once())  # windowStart right away
                    while not self.s.stop.is_set():
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        self.handle_frame(msg)
                    await ws.close()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if self.s.stop.is_set():
                    break
                await self.event("disconnected", f"{type(e).__name__}: {e}")
                await self.event("retry", f"reconnecting in {backoff:.0f}s")
                try:
                    await asyncio.wait_for(self.s.stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, self.a.max_backoff)

    def handle_frame(self, msg) -> None:
        self.s.frames_total += 1
        try:
            frame = json.loads(msg)
            positions = frame.get("positions") or {}
        except Exception as e:
            log.warning("bad frame skipped: %s", e)
            return
        if not isinstance(positions, dict):
            return
        for key, rec in positions.items():
            self.s.buffer.append(to_row(str(key), rec))
        self.s.frames_in_buffer += 1

    async def progress(self) -> None:
        prev = 0
        while not self.s.stop.is_set():
            await asyncio.sleep(60)
            st = self.s.last_status or {}
            expected = (st.get("activeBuses") or 0) / 5 * 60
            log.info("rows total=%s last minute=%s (activeBuses/5*60=%.0f) buffered=%s connection=%s",
                     self.s.rows_total, self.s.rows_total - prev, expected, len(self.s.buffer),
                     self.s.connection_no)
            prev = self.s.rows_total

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.s.stop.set)
            except NotImplementedError:   # Windows
                pass
        await self.event("started", f"pid={os.getpid()}")
        flusher = asyncio.create_task(self.flusher())
        others = [asyncio.create_task(c) for c in
                  (self.reader(), self.status_poller(), self.end_watcher(), self.progress())]
        await self.s.stop.wait()
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await flusher                     # writes whatever is left in the buffer
        log.info("done: %s rows in %s frames", self.s.rows_total, self.s.frames_total)
        await self.http.aclose()
        if self.db is not None:
            await self.db.close()


def parse_args(argv=None) -> argparse.Namespace:
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=env("SIM_BASE", "http://localhost:8080"), help="simulator REST base URL")
    ap.add_argument("--ws-url", default=env("SIM_WS_URL"), help="override the WebSocket URL")
    ap.add_argument("--token", default=env("SIM_TOKEN"), help="access token for the shared simulator")
    ap.add_argument("--dsn", default=env("DATABASE_URL", "postgresql://student:student@localhost:5432/transit"))
    ap.add_argument("--flush-sec", type=float, default=1.5, help="write a batch at least this often")
    ap.add_argument("--batch-rows", type=int, default=2000, help="... or when this many rows are waiting")
    ap.add_argument("--status-sec", type=float, default=60, help="poll /status this often")
    ap.add_argument("--grace-sec", type=float, default=360,
                    help="after the feed finishes, keep reading this long for late records")
    ap.add_argument("--keep-waiting", action="store_true", help="never stop on feed end (local development)")
    ap.add_argument("--max-backoff", type=float, default=60)
    ap.add_argument("--log-file", default=env("INGEST_LOG", "ingest.log"))
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap.parse_args(argv)


def main(argv=None) -> None:
    a = parse_args(argv)
    handlers = [logging.StreamHandler(sys.stdout)]
    if a.log_file:
        handlers.append(logging.FileHandler(a.log_file, encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    if sys.platform == "win32":
        asyncio.run(Ingester(a).run(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(Ingester(a).run())


if __name__ == "__main__":
    main() 
