import json

import pytest
from fastapi.testclient import TestClient

from busim.config import load_config
from busim.server import create_app


@pytest.fixture
def client():
    cfg, src = load_config({"REPORT_SEED": "1", "FAULTS_LOG": "", "SIM_COMPANIES": "شركة أ"})
    with TestClient(create_app(cfg, src, run_loop=False)) as c:
        yield c


def test_health_and_status(client):
    assert client.get("/health").json() == {"ok": True}
    s = client.get("/status").json()
    for k in ("running", "simNow", "windowStart", "windowEnd", "speedFactor", "activeBuses", "runs", "reporting", "faults"):
        assert k in s
    assert s["running"] and s["runs"] == 1


def test_buses_paging_and_lookup(client):
    page = client.get("/buses", params={"limit": 5}).json()
    assert page["total"] > 5 and len(page["items"]) == 5
    item = page["items"][0]
    assert set(item) == {"busId", "bId", "plate", "seats", "category", "carrier", "company", "planId",
                         "ownerOfficeNumber", "planType", "phase", "transportType", "trips", "synthetic"}
    assert client.get(f"/buses/{item['bId']}").json()["busId"] == item["busId"]
    assert client.get(f"/buses/{item['busId']}").json()["bId"] == item["bId"]
    assert client.get("/buses/nope").status_code == 404


def test_config_patch_and_validation(client):
    r = client.put("/config", json={"faults": {"duplicate_rate": 0.1}})
    assert r.status_code == 200 and r.json()["impact"] == ["live"]
    assert client.get("/config").json()["config"]["faults"]["duplicate_rate"] == 0.1
    assert client.put("/config", json={"faults": {"duplicate_rate": 2}}).status_code == 400
    assert client.put("/config", json={"bogus": {}}).status_code == 400


def test_start_filter_and_422(client):
    assert client.post("/simulator/start", json={"filter": {"companies": ["nobody"]}}).status_code == 422
    r = client.post("/simulator/start", json={"filter": {"companies": []}, "speedFactor": 20})
    assert r.status_code == 200 and r.json()["speedFactor"] == 20
    assert client.post("/simulator/stop").json()["running"] is False


def test_data_summary(client):
    d = client.get("/data").json()
    assert d["plansLoaded"] == 57 and set(d["dropped"]) <= {"no_route"}
    assert "legSources" in d["routes"]


def test_token_required():
    cfg, _ = load_config({"API_TOKEN": "s3cret", "FAULTS_LOG": ""})
    with TestClient(create_app(cfg, run_loop=False)) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/status").status_code == 401
        assert c.get("/status", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        assert c.get("/status?token=s3cret").status_code == 200


def test_read_token_cannot_write_or_see_faults():
    cfg, _ = load_config({"API_TOKEN": "s3cret", "FAULTS_LOG": ""})
    with TestClient(create_app(cfg, run_loop=False)) as c:
        h = {"Authorization": "Bearer s3cret"}
        assert "faults" not in c.get("/status", headers=h).json()
        for method, path in [("get", "/config"), ("put", "/config"), ("post", "/simulator/stop"),
                             ("post", "/simulator/start"), ("post", "/data/reload")]:
            r = c.request(method.upper(), path, headers=h, json={"faults": {"duplicate_rate": 0}})
            assert r.status_code == 403, path
            assert "ADMIN_TOKEN" in r.json()["detail"]


def test_admin_token():
    cfg, _ = load_config({"API_TOKEN": "s3cret", "ADMIN_TOKEN": "b0ss", "FAULTS_LOG": "", "SIM_COMPANIES": "شركة أ"})
    with TestClient(create_app(cfg, run_loop=False)) as c:
        student, boss = {"Authorization": "Bearer s3cret"}, {"Authorization": "Bearer b0ss"}
        assert c.put("/config", headers=student, json={"faults": {"duplicate_rate": 0}}).status_code == 403
        assert c.put("/config", headers=boss, json={"faults": {"duplicate_rate": 0}}).status_code == 200
        assert "faults" in c.get("/status", headers=boss).json()
        body = json.dumps(c.get("/config", headers=boss).json())
        assert "s3cret" not in body and "b0ss" not in body


def test_paths_locked_at_runtime(client):
    for patch in ({"faults": {"log_file": "/etc/passwd"}}, {"data": {"plans_csv": "/etc/passwd"}},
                  {"server": {"api_token": None}}):
        r = client.put("/config", json=patch)
        assert r.status_code == 400 and "not changeable at runtime" in r.json()["error"]


def test_token_redacted_in_logs():
    import logging

    from busim.server import _RedactTokens
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s"', ("1.2.3.4", "GET", "/status?token=s3cret&x=1"), None)
    _RedactTokens().filter(rec)
    assert "s3cret" not in rec.getMessage() and "token=***&x=1" in rec.getMessage()


def test_ws_frame_shape():
    cfg, _ = load_config({"REPORT_DISTRIBUTION": "every-tick", "FAULTS_LOG": "", "SIM_COMPANIES": "شركة أ"})
    with TestClient(create_app(cfg)) as c, c.websocket_connect("/ws/positions") as ws:
        for _ in range(8):
            frame = json.loads(ws.receive_text())
            if frame["positions"]:
                break
        assert frame["manifests"] == {} and frame["events"] == {}
        key, rec = next(iter(frame["positions"].items()))
        assert key == str(rec["bId"])
        assert set(rec) == {"bId", "st", "dt", "lt", "ln", "sp", "ang"}
        assert rec["st"] - rec["dt"] == 500 and 0 <= rec["ang"] < 360
