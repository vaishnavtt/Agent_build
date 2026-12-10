from copy import deepcopy

from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.services.official_plan_assembly import analyze_offline, generate_verified_plan

ECHO = (
    "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
    "no LLM, no tools, no Human Approval, and no external effects."
)


def test_official_plan_composes_existing_generator_and_validator(monkeypatch):
    def deny_provider(**kwargs):
        pytest.fail("The offline assembly must not call a provider")

    monkeypatch.setattr("app.services.requirement_analysis_service.call_gemini_json_with_provenance", deny_provider)
    plan = analyze_offline(ECHO)
    assert plan.status == "ready" and plan.source_mode == "deterministic_fallback"
    payload = plan.model_dump(mode="json")
    graph = generate_verified_plan(payload, authorized_plan=plan)
    assert [node.type for node in graph.nodes] == ["Input", "Output"]
    assert graph.nodes[1].config["outputFormat"] == "raw_text"
    assert [(edge.sourceHandle, edge.targetHandle) for edge in graph.edges] == [("output", "input")]
    assert graph.requirements_baseline.model_dump() == {
        "baseline_id": plan.baseline_id, "baseline_digest": plan.baseline_digest,
    }
    changed = deepcopy(payload)
    changed["original_text"] = "Different instructions"
    with pytest.raises(PermissionError):
        generate_verified_plan(changed, authorized_plan=plan)


def test_generation_preflight_is_fail_closed_without_owner_authority(monkeypatch):
    with TestClient(app) as client:
        before = client.get("/api/v1/workflows").json()
        for description in ("Help", "Echo user text without LLM and also use LLM to summarize it."):
            plan = analyze_offline(description)
            assert plan.status == "needs_clarification"
            reply = client.post("/api/v1/workflows/generate", json=plan.model_dump(mode="json"))
            assert reply.status_code == 422
        assert client.post("/api/v1/workflows/generate", json=analyze_offline(ECHO).model_dump(mode="json")).status_code == 503
        assert client.get("/api/v1/workflows").json() == before


def test_repair_router_is_present_but_unconfigured():
    scope = {"workflow_id": "fixture", "workflow_revision_id": "revision", "execution_run_id": "run"}
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        readiness = client.get("/api/v1/repair/readiness")
        assert readiness.status_code == 200
        assert len(readiness.json()["blockers"]) == 12
        for action in ("diagnose", "recover"):
            assert client.post(f"/api/v1/repair/{action}", json=scope).status_code == 503
        assert client.get("/api/v1/repair/history", params=scope).status_code == 503
