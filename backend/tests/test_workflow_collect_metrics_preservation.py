"""Regression tests for configuration.collectMetrics preservation through FastAPI Create and Save."""


BASE = "/api/v1/workflows"


def test_create_preserves_collect_metrics_false(client):
    payload = {
        "name": "Collect Metrics Create",
        "configuration": {"collectMetrics": False},
    }
    response = client.post(BASE, json=payload)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["configuration"]["collectMetrics"] is False

    workflow_id = data["id"]
    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    assert readback.json()["configuration"]["collectMetrics"] is False


def test_save_preserves_collect_metrics_false(client):
    created = client.post(BASE, json={"name": "Collect Metrics Save"})
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    update_payload = {
        "configuration": {
            "timeoutSeconds": 300,
            "maxRetries": 2,
            "autoRepairEnabled": True,
            "executionMode": "langgraph",
            "collectMetrics": False,
        }
    }
    updated = client.put(f"{BASE}/{workflow_id}", json=update_payload)
    assert updated.status_code == 200, updated.text
    assert updated.json()["configuration"]["collectMetrics"] is False

    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    assert readback.json()["configuration"]["collectMetrics"] is False
