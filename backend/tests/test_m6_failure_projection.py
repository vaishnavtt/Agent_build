from types import SimpleNamespace

import pytest

from app.engine import adapters


@pytest.fixture
def record(monkeypatch):
    run = SimpleNamespace(
        id="run", workflow_id="workflow", workflow_revision_id="revision", status="FAILED",
        failed_node_id="out", workflow_snapshot={"nodes": [
            {"id": "in", "type": "Input", "config": {"apiKey": "synthetic-credential-marker"}},
            {"id": "out", "type": "Output", "config": {"document": "synthetic-document-marker"}},
        ]}, error_message="synthetic-provider-marker",
        logs=[
            {"node_id": "in", "status": "FAILED", "error_code": "MAPPING_ERROR"},
            {"node_id": "out", "status": "FAILED", "error_code": "CONFIG_ERROR",
             "message": "synthetic-document-marker", "config_field": "outputFormat", "edge_id": "edge"},
        ],
    )
    monkeypatch.setattr(adapters, "ExecutionService", lambda _: SimpleNamespace(get_execution=lambda _: run))
    return run


def test_projection_uses_only_safe_facts_and_never_grants_repair_authority(record):
    evidence = adapters.Member4RepairIntegrationAdapter.get_failure_evidence(None, "workflow", "revision", "run")
    assert evidence["failure_information"]["error_code"] == "CONFIG_ERROR"
    assert evidence["failure_information"]["safe_diagnostic_evidence"] == []
    context = evidence["diagnosis_context"]
    assert context["configuration_evidence"] is None
    assert context["affected_connection_id"] is None
    assert all(node["configuration"] == {} for node in context["nodes"])
    assert "synthetic-" not in repr(evidence)


def test_unknown_and_ambiguous_codes_fall_back_to_unknown(record):
    record.logs[1]["error_code"] = "synthetic-private-marker"
    project = adapters.Member4RepairIntegrationAdapter.get_failure_evidence
    assert project(None, "workflow", "revision", "run")["failure_information"]["error_code"] == "UNKNOWN_ERROR"
    record.logs[1]["error_code"] = "CONFIG_ERROR"
    record.logs.append(record.logs[1])
    assert project(None, "workflow", "revision", "run")["failure_information"]["error_code"] == "UNKNOWN_ERROR"


@pytest.mark.parametrize("revision", ["", "other"])
def test_out_of_scope_revision_is_unavailable(record, revision):
    assert adapters.Member4RepairIntegrationAdapter.get_failure_evidence(None, "workflow", revision, "run") is None
