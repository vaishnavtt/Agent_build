"""Exercise the unbound preflight with unchanged published producer responses."""

import json
from pathlib import Path
import subprocess

import pytest

from app.services.workflow.member2_ingress import read_official_connections, validate_official_plan


PINNED_M2 = "ee3038d0eec31b9d9167ff9a05dc116aa4f68f82"
ROOT = Path(__file__).resolve().parents[2]


def published_body(name):
    path = f"contracts/member-2-published/examples/{name}.json"
    return subprocess.check_output(["git", "show", f"{PINNED_M2}:{path}"], cwd=ROOT)


@pytest.fixture
def ready():
    return json.loads(published_body("ready_summary_json"))


def test_published_ready_mapping_preserves_explicit_data(ready):
    body = published_body("ready_summary_json")
    assert read_official_connections(ready) == [
        {"id": "conn_T1_T2", "source": "T1", "target": "T2",
         "sourceHandle": "output", "targetHandle": "prompt", "condition": None},
        {"id": "conn_T2_T3", "source": "T2", "target": "T3",
         "sourceHandle": "response", "targetHandle": "input", "condition": None},
    ]
    assert ready["tasks"][-1]["config"]["outputFormat"] == "json"
    assert ready == json.loads(body)


def test_published_clarification_is_rejected_before_executable_payload():
    plan = json.loads(published_body("needs_clarification"))
    with pytest.raises(ValueError, match="not ready"):
        validate_official_plan(plan)


@pytest.mark.parametrize("field", ["schema_version", "contract_version", "status", "plan_state", "is_valid"])
def test_missing_readiness_field(ready, field):
    del ready[field]
    with pytest.raises(ValueError, match="not ready"):
        validate_official_plan(ready)


@pytest.mark.parametrize("fields", [
    {"schema_version": "2.0.0", "contract_version": "2.0.0"},
    {"contract_version": "1.0.0"},
    {"plan_state": "needs_clarification"},
    {"is_valid": False},
    {"is_valid": "true"},
    {"is_valid": 1},
])
def test_rejects_invalid_readiness(ready, fields):
    ready.update(fields)
    with pytest.raises(ValueError, match="not ready"):
        validate_official_plan(ready)


@pytest.mark.parametrize("collection, field, value, message", [
    ("tasks", "component_type", "Tool", "contradictory component"),
    ("tasks", "dependencies", ["missing"], "unknown or self-referencing"),
    ("tasks", "config", [], "invalid config"),
    ("connections", "source", "missing", "unknown source"),
    ("connections", "target", "missing", "unknown or self-referencing"),
    ("connections", "source_handle", "missing", "unknown source_handle"),
    ("connections", "target_handle", "missing", "unknown target_handle"),
])
def test_rejects_malformed_executable_data(ready, collection, field, value, message):
    ready[collection][0][field] = value
    with pytest.raises(ValueError, match=message):
        read_official_connections(ready)
