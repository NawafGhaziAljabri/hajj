"""Layered configuration: defaults < JSON file (SIM_CONFIG_FILE) < env vars < PUT /config."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

DEFAULT_DATA_DIR = Path(os.environ.get("BUSIM_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ServerCfg(_Strict):
    host: str = "127.0.0.1"
    port: int = Field(8080, ge=1, le=65535)
    api_token: str | None = None    # read access: REST GETs and the stream
    admin_token: str | None = None  # write access: PUT /config, /simulator/*, /data/reload
    dt_lag_ms: int = Field(500, ge=0)


class DataCfg(_Strict):
    plans_csv: str = str(DEFAULT_DATA_DIR / "plans.csv")
    buses_csv: str = str(DEFAULT_DATA_DIR / "buses.csv")
    routes_cache: str = str(DEFAULT_DATA_DIR / "directions-cache.json")


class DwellCfg(_Strict):
    boarding_sec: float = Field(60, ge=0)
    entrance_in_sec: float = Field(30, ge=0)
    entrance_out_sec: float = Field(15, ge=0)
    dropoff_sec: float = Field(60, ge=0)


class DepartureCfg(_Strict):
    mode: Literal["dynamic", "headway", "spread"] = "dynamic"
    headway_sec: float = Field(30, ge=0)
    spread_min: float = Field(15, ge=0)


class FilterCfg(_Strict):
    companies: list[str] = []
    plan_types: list[str] = []
    transport_types: list[str] = []
    plan_ids: list[str] = []


class SimulationCfg(_Strict):
    speed_factor: float = Field(10, gt=0, le=1000)
    avg_speed_kmh: float = Field(25, gt=0, le=150)
    # "approved": drive path_geom / internal_path where they fit a leg, Google road routes elsewhere.
    # "google": drive the Google road route for every leg (approved routes only as cache-miss fallback).
    route_mode: Literal["approved", "google"] = "approved"
    autostart: bool = True
    filter: FilterCfg = FilterCfg()


class NoiseCfg(_Strict):
    off_route_fraction: float = Field(0.10, ge=0, le=1)
    off_route_m: float = Field(80, ge=0)
    off_route_window: float = Field(0.05, ge=0, le=1)


class DeviationsCfg(_Strict):
    """How buses depart from their plan, so compliance analytics have something to find.

    Unlike faults these change what the buses do, not the data about it. Each one is chosen per run and logged
    to the faults log as ground truth. Congestion is emergent: it is not logged.
    """
    enabled: bool = True
    seed: int | None = 2901
    no_show_rate: float = Field(0.02, ge=0, le=1)          # bus never leaves its parking
    late_departure_rate: float = Field(0.06, ge=0, le=1)   # bus leaves late ...
    late_departure_min: float = Field(20, ge=0)            # ... by this many sim minutes
    late_departure_max: float = Field(150, ge=0)
    skipped_trip_rate: float = Field(0.08, ge=0, le=1)     # multi-trip bus stops early (fewer trips than planned)
    wrong_entrance_rate: float = Field(0.10, ge=0, le=1)   # bus of a plan with an alternative gate uses that gate
    speed_spread: float = Field(0.08, ge=0, le=0.5)        # sd of each bus's driving-speed multiplier
    congestion_radius_m: float = Field(1500, ge=0)         # 0 disables congestion
    congestion_capacity: float = Field(40, gt=0)           # driving buses near one gate at which speed halves
    congestion_min_rate: float = Field(0.2, gt=0, le=1)    # slowest speed, as a share of normal

    @model_validator(mode="after")
    def _range(self) -> "DeviationsCfg":
        if self.late_departure_max < self.late_departure_min:
            raise ValueError("late_departure_max must be >= late_departure_min")
        return self


class ReportingCfg(_Strict):
    distribution: Literal["poisson-gap", "exponential", "fixed", "every-tick"] = "poisson-gap"
    mean_sec: float = Field(5, gt=0)
    seed: int | None = None


class FaultsCfg(_Strict):
    seed: int | None = None
    log_file: str = "faults.jsonl"
    duplicate_rate: float = Field(0, ge=0, le=1)
    out_of_order_rate: float = Field(0, ge=0, le=1)
    late_rate: float = Field(0, ge=0, le=1)
    late_max_sec: float = Field(300, gt=0)
    gps_jump_rate: float = Field(0, ge=0, le=1)
    gps_jump_km: float = Field(5, gt=0)
    null_field_rate: float = Field(0, ge=0, le=1)
    zero_island_rate: float = Field(0, ge=0, le=1)
    dropout_rate: float = Field(0, ge=0, le=1)
    dropout_sec: float = Field(120, gt=0)
    clock_skew_buses: int = Field(0, ge=0)
    clock_skew_sec: float = Field(90, ge=0)
    unknown_bus_rate: float = Field(0, ge=0, le=1)


class Config(_Strict):
    server: ServerCfg = ServerCfg()
    data: DataCfg = DataCfg()
    dwell: DwellCfg = DwellCfg()
    departure: DepartureCfg = DepartureCfg()
    simulation: SimulationCfg = SimulationCfg()
    noise: NoiseCfg = NoiseCfg()
    deviations: DeviationsCfg = DeviationsCfg()
    reporting: ReportingCfg = ReportingCfg()
    faults: FaultsCfg = FaultsCfg()


# env var -> dotted config key
ENV_MAP: dict[str, str] = {
    "HOST": "server.host",
    "PORT": "server.port",
    "API_TOKEN": "server.api_token",
    "ADMIN_TOKEN": "server.admin_token",
    "POSITIONS_DT_LAG_MS": "server.dt_lag_ms",
    "PLANS_CSV": "data.plans_csv",
    "BUSES_CSV": "data.buses_csv",
    "ROUTES_CACHE": "data.routes_cache",
    "DWELL_BOARDING_SEC": "dwell.boarding_sec",
    "DWELL_ENTRANCE_IN_SEC": "dwell.entrance_in_sec",
    "DWELL_ENTRANCE_OUT_SEC": "dwell.entrance_out_sec",
    "DWELL_DROPOFF_SEC": "dwell.dropoff_sec",
    "DEPARTURE_MODE": "departure.mode",
    "DEPARTURE_HEADWAY_SEC": "departure.headway_sec",
    "DEPARTURE_SPREAD_MIN": "departure.spread_min",
    "SIM_SPEED_FACTOR": "simulation.speed_factor",
    "SIM_AVG_SPEED_KMH": "simulation.avg_speed_kmh",
    "SIM_ROUTE_MODE": "simulation.route_mode",
    "SIM_AUTOSTART": "simulation.autostart",
    "SIM_COMPANIES": "simulation.filter.companies",
    "SIM_PLAN_TYPES": "simulation.filter.plan_types",
    "SIM_TRANSPORT_TYPES": "simulation.filter.transport_types",
    "SIM_PLAN_IDS": "simulation.filter.plan_ids",
    "OFF_ROUTE_FRACTION": "noise.off_route_fraction",
    "OFF_ROUTE_M": "noise.off_route_m",
    "REPORT_DISTRIBUTION": "reporting.distribution",
    "REPORT_MEAN_SEC": "reporting.mean_sec",
    "REPORT_SEED": "reporting.seed",
    "FAULT_SEED": "faults.seed",
    "FAULTS_LOG": "faults.log_file",
    "SIM_DEVIATIONS": "deviations.enabled",
    "DEVIATION_SEED": "deviations.seed",
}
for _name in FaultsCfg.model_fields:
    if _name not in ("seed", "log_file"):
        ENV_MAP[f"FAULT_{_name.upper()}"] = f"faults.{_name}"
for _name in DeviationsCfg.model_fields:
    if _name not in ("enabled", "seed"):
        ENV_MAP[f"DEVIATION_{_name.upper()}"] = f"deviations.{_name}"

LIST_KEYS = {k for k in ENV_MAP.values() if k.startswith("simulation.filter.")}


class ConfigError(ValueError):
    pass


def deep_merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _set_dotted(d: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


def env_patch(env: dict[str, str]) -> tuple[dict, dict[str, str]]:
    patch: dict = {}
    sources: dict[str, str] = {}
    for name, key in ENV_MAP.items():
        raw = env.get(name)
        if raw is None or raw == "":
            continue
        if key in LIST_KEYS:
            value: Any = [s.strip() for s in raw.split(",") if s.strip()]
        elif raw.lower() in ("true", "false"):
            value = raw.lower() == "true"
        else:
            value = raw  # pydantic coerces numbers
        _set_dotted(patch, key, value)
        sources[key] = f"env:{name}"
    return patch, sources


def validate(raw: dict) -> Config:
    try:
        return Config.model_validate(raw)
    except ValidationError as e:
        msgs = []
        for err in e.errors():
            key = ".".join(str(p) for p in err["loc"])
            env = next((n for n, k in ENV_MAP.items() if k == key), None)
            msgs.append(f"{key}{f' ({env})' if env else ''}: {err['msg']}")
        raise ConfigError("; ".join(msgs)) from None


def load_config(env: dict[str, str] | None = None) -> tuple[Config, dict[str, str]]:
    env = dict(os.environ) if env is None else env
    raw: dict = {}
    sources: dict[str, str] = {}
    cfg_file = env.get("SIM_CONFIG_FILE")
    if cfg_file:
        try:
            file_data = json.loads(Path(cfg_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ConfigError(f"SIM_CONFIG_FILE: {e}") from None
        raw = deep_merge(raw, file_data)
        for section, vals in file_data.items():
            if isinstance(vals, dict):
                for k in vals:
                    sources[f"{section}.{k}"] = "file"
    patch, env_sources = env_patch(env)
    raw = deep_merge(raw, patch)
    sources.update(env_sources)
    return validate(raw), sources


# What a runtime change requires, by top-level section.
IMPACT = {
    "server": "restart service",
    "data": "reload data",
    "dwell": "reload data",
    "departure": "restart run",
    "simulation": "restart run",
    "noise": "restart run",
    "deviations": "restart run",
    "reporting": "reset report schedule",
    "faults": "live",
}


# Deploy-time only: file paths and server settings never change over HTTP.
RUNTIME_LOCKED = {"server", "data"}
RUNTIME_LOCKED_KEYS = {("faults", "log_file")}


def apply_patch(cfg: Config, patch: dict) -> tuple[Config, list[str]]:
    unknown = set(patch) - set(Config.model_fields)
    if unknown:
        raise ConfigError(f"unknown section(s): {', '.join(sorted(unknown))}")
    locked = sorted(set(patch) & RUNTIME_LOCKED) + sorted(
        f"{s}.{k}" for s, k in RUNTIME_LOCKED_KEYS if isinstance(patch.get(s), dict) and k in patch[s])
    if locked:
        raise ConfigError(f"not changeable at runtime (set them in the config file or env): {', '.join(locked)}")
    new = validate(deep_merge(cfg.model_dump(), patch))
    impact = sorted({IMPACT[s] for s in patch})
    return new, impact


def masked(cfg: Config) -> dict:
    d = cfg.model_dump()
    for k in ("api_token", "admin_token"):
        if d["server"][k]:
            d["server"][k] = "***"
    return d
