"""Public contract regressions. Set MEMBER2_HANDOFF_DIR to replay supplied bodies."""

from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.main as main
from app.api.v1.endpoints import workflows
from app.api.v1.endpoints.workflows import workflow_generator, workflow_validator
from app.services.workflow.member2_ingress import prepare_official_plan
from app.models.workflow import WorkflowModel
from tests.test_member2_official_preflight import published_body


def producer_body(ready=True):
    directory = os.environ.get("MEMBER2_HANDOFF_DIR")
    if directory:
        filename = "MEMBER2_READY.json" if ready else "MEMBER2_NEEDS_CLARIFICATION.json"
        return (Path(directory) / filename).read_bytes()
    return published_body("ready_summary_json" if ready else "needs_clarification")


@pytest.fixture
def isolated_client(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    monkeypatch.setattr(main, "engine", engine)

    def snapshot():
        with Session(engine) as db:
            return db.execute(select(WorkflowModel.__table__).order_by(WorkflowModel.id)).all()

    with TestClient(main.app) as client:
        with Session(engine) as db:
            db.add(WorkflowModel(id="existing", name="Existing active workflow", version="2.0.0"))
            db.commit()
        with patch.object(workflow_generator, "generate", wraps=workflow_generator.generate) as spy:
            before = snapshot()
            yield client, spy
            assert snapshot() == before
    engine.dispose()


def test_ready_body_fails_closed_without_persistence(isolated_client):
    client, generate = isolated_client
    response = client.post("/api/v1/workflows/generate", content=producer_body(),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "BASELINE_VERIFICATION_UNAVAILABLE"
    generate.assert_not_called()


def test_verification_denial_stops_generation(isolated_client, monkeypatch):
    from fastapi import HTTPException

    def deny():
        raise HTTPException(status_code=403, detail="Test-only authorization denial")

    monkeypatch.setattr(workflows, "_require_authoritative_baseline_verification", deny)
    client, generate = isolated_client
    response = client.post("/api/v1/workflows/generate", content=producer_body(),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 403
    generate.assert_not_called()


def test_prompt_cannot_bypass_baseline_verification(isolated_client, monkeypatch):
    from unittest.mock import Mock

    architect = Mock()
    monkeypatch.setattr(workflows, "HAS_MEMBER_2", True)
    monkeypatch.setattr(workflows, "agent_architect", architect)
    client, generate = isolated_client
    response = client.post("/api/v1/workflows/generate-from-prompt", json={"prompt": "Create a workflow."})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "BASELINE_VERIFICATION_UNAVAILABLE"
    architect.analyze_requirement.assert_not_called()
    generate.assert_not_called()


def test_independent_generation_preserves_exact_baseline_and_edges():
    prepared, connections = prepare_official_plan(json.loads(producer_body()))
    with patch.object(workflow_validator, "validate", wraps=workflow_validator.validate) as validate:
        graph = workflow_generator.generate(prepared, explicit_connections=connections).model_dump()
    assert validate.call_count == 1
    plan = json.loads(producer_body())
    assert graph["requirements_baseline"] == {key: plan[key] for key in ("baseline_id", "baseline_digest")}
    assert [node["type"] for node in graph["nodes"]] == ["Input", "LLM", "Output"]
    assert graph["nodes"][-1]["config"]["outputFormat"] == "json"
    assert graph["edges"] == [
        {"id": "conn_T1_T2", "source": "node_T1", "target": "node_T2",
         "sourceHandle": "output", "targetHandle": "prompt", "condition": None},
        {"id": "conn_T2_T3", "source": "node_T2", "target": "node_T3",
         "sourceHandle": "response", "targetHandle": "input", "condition": None},
    ]


def test_clarification_body_returns_safe_diagnostics_without_generation(isolated_client):
    client, generate = isolated_client
    response = client.post("/api/v1/workflows/generate", content=producer_body(False),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "EXECUTION_PLAN_NOT_READY"
    assert detail["clarification_count"] == len(json.loads(producer_body(False))["clarification_questions"])
    assert {tuple(error["loc"]) for error in detail["errors"]} == {
        ("body", "status"), ("body", "plan_state"), ("body", "is_valid"),
    }
    generate.assert_not_called()


@pytest.mark.parametrize(("field", "value"), [
    ("schema_version", "2.0.0"), ("contract_version", "2.0.0"),
    ("plan_state", "needs_clarification"), ("is_valid", False), ("is_valid", "true"), ("is_valid", 1),
    ("tasks", [None]), ("connections", [{"id": "bad", "source": "T1", "target": "missing"}]),
    ("contradictions", ["private diagnostic"]),
])
def test_bad_official_field_rejected_without_generation(isolated_client, field, value):
    client, generate = isolated_client
    body = json.loads(producer_body())
    body[field] = value
    response = client.post("/api/v1/workflows/generate", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["code"]
    assert "private diagnostic" not in response.text
    generate.assert_not_called()


@pytest.mark.parametrize("field", ["schema_version", "contract_version", "status", "plan_state", "is_valid"])
def test_missing_gate_field_rejected(isolated_client, field):
    client, generate = isolated_client
    body = json.loads(producer_body())
    del body[field]
    response = client.post("/api/v1/workflows/generate", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "INVALID_EXECUTION_PLAN_SCHEMA"
    generate.assert_not_called()


@pytest.mark.parametrize("field", ["steps", "tasks"])
def test_legacy_body_cannot_bypass_public_gate(isolated_client, field):
    client, generate = isolated_client
    assert client.post("/api/v1/workflows/generate", json={field: [{"component_type": "Input"}]}).status_code == 422
    generate.assert_not_called()


@pytest.mark.parametrize(("field", "value"), [
    ("source_handle", "unknown"), ("target_handle", "unknown"), ("target", "T2"), ("id", "conn_T1_T2"),
])
def test_invalid_explicit_mapping_rejected(isolated_client, field, value):
    client, generate = isolated_client
    body = json.loads(producer_body())
    body["connections"][1][field] = value
    response = client.post("/api/v1/workflows/generate", json=body)
    assert response.status_code == 422
    generate.assert_not_called()


def test_synthetic_condition_edge_preserves_label():
    body = json.loads(producer_body())
    task = body["tasks"][1]
    task.update(component="Condition", component_type="Condition", required_component="Condition",
                inputs=["input"], outputs=["true", "false"], branch_conditions={"true": "T3"},
                config={"operator": "equals"}, component_config_hints={"operator": "equals"})
    body["steps"] = deepcopy(body["tasks"])
    body["execution_plan"] = deepcopy(body["tasks"])
    body["required_components"] = ["Input", "Condition", "Output"]
    body["connections"][0]["target_handle"] = "input"
    body["connections"][1].update(source_handle="true", condition="true")
    prepared, connections = prepare_official_plan(body)
    graph = workflow_generator.generate(prepared, explicit_connections=connections)
    assert graph.edges[1].condition == graph.edges[1].sourceHandle == "true"


@pytest.mark.parametrize(("field", "value"), [
    (field, value)
    for field in ("baseline_id", "baseline_digest")
    for value in (None, "", "invalid", 123, True)
])
def test_invalid_baseline_stops_generation(isolated_client, field, value):
    client, generate = isolated_client
    body = json.loads(producer_body())
    body[field] = value
    response = client.post("/api/v1/workflows/generate", json=body)
    assert response.status_code == 422
    generate.assert_not_called()


@pytest.mark.parametrize("fields", [("baseline_id",), ("baseline_digest",), ("baseline_id", "baseline_digest")])
def test_missing_baseline_stops_generation(isolated_client, fields):
    client, generate = isolated_client
    body = json.loads(producer_body())
    for field in fields:
        del body[field]
    response = client.post("/api/v1/workflows/generate", json=body)
    assert response.status_code == 422
    generate.assert_not_called()
