import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from fastapi.testclient import TestClient

from dashboard.app import create_app


def make_artifacts(tmp_path):
    artifact_dir = tmp_path / "leaderboard"
    item_dir = artifact_dir / "items"
    item_dir.mkdir(parents=True)
    leaderboard = {
        "horizon_ticks": 5,
        "sell_tax_pct": 0.0125,
        "items": [{"rank": 1, "product_id": "ITEM_A"}],
    }
    detail = {
        "rank": 1,
        "product_id": "ITEM_A",
        "prices": [],
        "predictions": [],
        "strategies": {},
    }
    (artifact_dir / "leaderboard.json").write_text(json.dumps(leaderboard))
    (item_dir / "ITEM_A.json").write_text(json.dumps(detail))
    return artifact_dir


def test_dashboard_serves_index_and_artifacts(tmp_path):
    client = TestClient(create_app(make_artifacts(tmp_path)))

    assert client.get("/").status_code == 200
    assert client.get("/health").json() == {"status": "ok"}
    assert "Bazaar ML Console" in client.get("/").text
    assert client.get("/api/leaderboard").json()["items"][0]["product_id"] == "ITEM_A"
    assert client.get("/api/items/ITEM_A").json()["product_id"] == "ITEM_A"


def test_dashboard_rejects_unknown_or_traversal_product(tmp_path):
    client = TestClient(create_app(make_artifacts(tmp_path)))

    assert client.get("/api/items/NOT_CONFIGURED").status_code == 404
    assert client.get("/api/items/..%2Fleaderboard").status_code in {404, 422}


def test_missing_leaderboard_is_service_unavailable(tmp_path):
    client = TestClient(create_app(tmp_path / "missing"))

    response = client.get("/api/leaderboard")

    assert response.status_code == 503
