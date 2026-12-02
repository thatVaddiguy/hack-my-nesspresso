import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from extensions.common.hubclient import HubClient
from extensions.metrics.__main__ import Exporter, create_app as exporter_app
from extensions.metrics.render import render
from extensions.metrics.router import metrics_router
from nespresso_hub.server import Hub, create_app
from nespresso_hub.simulator import SimulatedMachine, seed_history
from nespresso_hub.store import Store

from hubfakes import FakeHub, make_state, make_usage


def test_render_exposition():
    text = render(make_state("brewing", water_tank_empty=True), make_usage())
    lines = text.splitlines()
    assert "nespresso_up 1" in lines
    assert 'nespresso_machine_state{state="brewing"} 1' in lines
    assert "nespresso_brewing 1" in lines
    assert 'nespresso_alert{alert="water_tank_empty"} 1' in lines
    assert 'nespresso_alert{alert="descaling_needed"} 0' in lines
    assert "nespresso_cups_logged_total 140" in lines
    assert 'nespresso_recipe_cups_window{recipe="espresso",window_days="30"} 40' in lines
    assert text.count("# TYPE nespresso_alert gauge") == 1
    assert text.endswith("\n")


def test_render_handles_missing_data_and_escapes():
    assert render(None, None).strip() == "# HELP nespresso_up 1 if the hub currently has a Bluetooth link to the machine\n" \
        "# TYPE nespresso_up gauge\nnespresso_up 0"
    s = make_state()
    s["machine"]["model"] = 'Ex"pert'
    assert 'model="Ex\\"pert"' in render(s, None)


def test_router_on_real_hub(tmp_path: Path):
    store = Store(tmp_path / "demo.db")
    seed_history(store)
    hub = Hub(SimulatedMachine("expert"), store, demo=True)
    app = create_app(hub, start_loop=False)
    app.include_router(metrics_router(hub))          # the one-line hook from the roadmap
    asyncio.run(hub.poll_once())
    with TestClient(app) as c:
        r = c.get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert "nespresso_up 1" in r.text and "nespresso_cups_logged_total" in r.text
    assert 'nespresso_machine_state{state="ready"} 1' in r.text


def test_exporter_follows_stream():
    hub = FakeHub(stream_events=[("state", make_state()), ("usage", make_usage(today=9))])
    ex = Exporter(HubClient("http://hub", transport=hub.transport))
    asyncio.run(ex.follow(max_reconnects=0))
    with TestClient(exporter_app(ex, follow=False)) as c:
        text = c.get("/metrics").text
        assert c.get("/healthz").json()["has_data"] is True
    assert "nespresso_cups_today 9" in text and "nespresso_exporter_has_data 1" in text


def test_grafana_dashboard_is_valid_json_and_uses_known_metrics():
    p = Path(__file__).resolve().parents[2] / "extensions" / "metrics" / "grafana-dashboard.json"
    d = json.loads(p.read_text())
    exprs = [t["expr"] for panel in d["panels"] for t in panel.get("targets", [])]
    assert exprs and all("nespresso_" in e for e in exprs)
    known = set(line.split()[2] for line in render(make_state(), make_usage()).splitlines()
                if line.startswith("# TYPE"))
    for e in exprs:
        assert any(k in e for k in known), e
