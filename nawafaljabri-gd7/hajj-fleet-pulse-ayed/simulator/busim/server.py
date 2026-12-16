"""FastAPI app: REST API + /ws/positions stream."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from .config import Config, ConfigError, apply_patch, masked
from .engine import TICK_MS, Engine, NoMatch


_TOKEN_RE = re.compile(r"(token=)[^&\s\"']+")


class _RedactTokens(logging.Filter):
    """Keep ?token=... out of uvicorn's access and websocket logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "token=" in msg:
            record.msg, record.args = _TOKEN_RE.sub(r"\1***", msg), None
        return True


def create_app(cfg: Config, sources: dict[str, str] | None = None, run_loop: bool = True) -> FastAPI:
    engine = Engine(cfg)
    engine.load_data()
    state: dict[str, Any] = {"cfg": cfg, "sources": dict(sources or {}), "clients": set()}

    async def broadcast(text: str) -> None:
        dead = []
        for ws in list(state["clients"]):
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001 - a broken client must not stop the loop
                dead.append(ws)
        for ws in dead:
            state["clients"].discard(ws)

    async def loop() -> None:
        next_t = time.monotonic()
        while True:
            next_t += TICK_MS / 1000
            records = engine.tick()
            if state["clients"]:
                payload = {"manifests": {}, "events": {}, "positions": {str(r["bId"]): r for r in records}}
                await broadcast(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            delay = next_t - time.monotonic()
            if delay < -1:  # fell far behind; resync instead of bursting
                next_t = time.monotonic()
            await asyncio.sleep(max(0.0, delay))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        for name in ("uvicorn.access", "uvicorn.error"):
            logging.getLogger(name).addFilter(_RedactTokens())
        if cfg.simulation.autostart:
            with contextlib.suppress(NoMatch):
                engine.start_run()
        task = asyncio.create_task(loop()) if run_loop else None
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        engine.faults.close()

    app = FastAPI(title="Hajj Fleet Pulse bus simulator", version="1.0.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.sim = state

    def _presented(header: str | None, query: str | None) -> set[str]:
        got = {query} if query else set()
        if header and header.startswith("Bearer "):
            got.add(header[7:])
        return got

    def _role(header: str | None, query: str | None) -> str | None:
        """'admin', 'read' or None (rejected).

        No tokens configured (local development): everyone is admin.
        Only API_TOKEN configured (shared instance): read-only; write endpoints are disabled.
        """
        srv = state["cfg"].server
        if not srv.api_token and not srv.admin_token:
            return "admin"
        got = _presented(header, query)
        if srv.admin_token and srv.admin_token in got:
            return "admin"
        if not srv.api_token or srv.api_token in got:
            return "read"
        return None

    def _req_role(request: Request) -> str | None:
        return _role(request.headers.get("authorization"), request.query_params.get("token"))

    def auth(request: Request) -> str:
        role = _req_role(request)
        if role is None:
            raise HTTPException(401, "missing or invalid token")
        return role

    def admin(request: Request) -> None:
        role = auth(request)
        if role != "admin":
            if not state["cfg"].server.admin_token:
                raise HTTPException(403, "write endpoints are disabled on this instance (no ADMIN_TOKEN set)")
            raise HTTPException(403, "admin token required")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/status")
    def status(role: str = Depends(auth)) -> dict:
        s = {**engine.status(), "wsClients": len(state["clients"])}
        if role != "admin":
            s.pop("faults", None)  # injected-fault counts are the grading key
        return s

    @app.get("/buses", dependencies=[Depends(auth)])
    def buses(planId: str | None = None, company: str | None = None, carrier: str | None = None,
              office: str | None = None, limit: int = Query(100, ge=1, le=5000), offset: int = Query(0, ge=0)) -> dict:
        items = [b for b in engine.fleet
                 if (planId is None or b.plan.plan_id == planId)
                 and (company is None or b.plan.company == company)
                 and (carrier is None or b.carrier == carrier)
                 and (office is None or b.plan.office == office)]
        return {"total": len(items), "offset": offset, "limit": limit,
                "items": [b.as_api() for b in items[offset:offset + limit]]}

    @app.get("/buses/{bus_id}", dependencies=[Depends(auth)])
    def bus(bus_id: str) -> dict:
        b = engine.by_key.get(bus_id)
        if b is None and bus_id.isdigit():
            b = engine.by_bid.get(int(bus_id))
        if b is None:
            raise HTTPException(404, "bus not found")
        return b.as_api()

    @app.get("/config", dependencies=[Depends(admin)])
    def get_config() -> dict:
        return {"config": masked(state["cfg"]), "sources": state["sources"]}

    @app.put("/config", dependencies=[Depends(admin)])
    def put_config(patch: dict = Body(...)) -> JSONResponse:
        try:
            new, impact = apply_patch(state["cfg"], patch)
        except ConfigError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        old = state["cfg"]
        state["cfg"] = new
        engine.cfg = new
        for section, vals in patch.items():
            if isinstance(vals, dict):
                for k in vals:
                    state["sources"][f"{section}.{k}"] = "runtime"
        if "reload data" in impact:
            engine.load_data()
        elif (new.simulation.avg_speed_kmh, new.simulation.route_mode) != (old.simulation.avg_speed_kmh, old.simulation.route_mode):
            engine.build_journeys()
        if "reload data" in impact or "restart run" in impact:
            if engine.run.running or not engine.manually_stopped:
                with contextlib.suppress(NoMatch):
                    engine.start_run()
        elif "reset report schedule" in impact:
            engine.reporter = type(engine.reporter)(new.reporting)
        engine.faults.update(new.faults, new.reporting.mean_sec)
        return JSONResponse({"config": masked(new), "impact": impact})

    @app.get("/data", dependencies=[Depends(auth)])
    def data() -> dict:
        return engine.data_summary()

    @app.post("/data/reload", dependencies=[Depends(admin)])
    def reload() -> dict:
        engine.load_data()
        with contextlib.suppress(NoMatch):
            engine.start_run()
        return engine.data_summary()

    @app.post("/simulator/start", dependencies=[Depends(admin)])
    def start(body: dict | None = Body(None)) -> JSONResponse:
        body = body or {}
        patch: dict = {"simulation": {}}
        if "filter" in body:
            patch["simulation"]["filter"] = body["filter"]
        if "speedFactor" in body:
            patch["simulation"]["speed_factor"] = body["speedFactor"]
        if "avgSpeedKmh" in body:
            patch["simulation"]["avg_speed_kmh"] = body["avgSpeedKmh"]
        try:
            new, _ = apply_patch(state["cfg"], patch)
        except ConfigError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        old = state["cfg"]
        state["cfg"] = engine.cfg = new
        if (new.simulation.avg_speed_kmh, new.simulation.route_mode) != (old.simulation.avg_speed_kmh, old.simulation.route_mode):
            engine.build_journeys()
        try:
            engine.start_run()
        except NoMatch as e:
            return JSONResponse({"error": str(e)}, status_code=422)
        return JSONResponse(engine.status())

    @app.post("/simulator/stop", dependencies=[Depends(admin)])
    def stop() -> dict:
        engine.stop()
        return engine.status()

    @app.websocket("/ws/positions")
    async def ws_positions(ws: WebSocket) -> None:
        if _role(ws.headers.get("authorization"), ws.query_params.get("token")) is None:
            await ws.close(code=1008)
            return
        await ws.accept()
        state["clients"].add(ws)
        try:
            while True:
                await ws.receive_text()  # ignore client messages; detect disconnects
        except WebSocketDisconnect:
            pass
        finally:
            state["clients"].discard(ws)

    return app
