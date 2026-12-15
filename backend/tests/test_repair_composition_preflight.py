from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.repair.composition_preflight import production_composition_blockers
from app.services.repair.integration import Availability, Dependency, RepairBindings
from examples.member6_demo import DemoTeam


def test_default_production_is_fail_closed(monkeypatch):
    def no_provider_http(*args, **kwargs):
        raise AssertionError("The unconfigured repair service must not contact a provider.")

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", no_provider_http)
    app = create_app()
    scope = DemoTeam().scope.model_dump()
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        readiness = client.get("/api/v1/repair/readiness").json()
        assert readiness["diagnosis_available"] is False
        assert readiness["recovery_available"] is False
        assert readiness["max_attempts"] == 2
        assert set(readiness["dependencies"].values()) == {"not_configured", "available"}
        assert sum(state == "not_configured" for state in readiness["dependencies"].values()) == 12
        for endpoint in ("diagnose", "recover"):
            result = client.post(f"/api/v1/repair/{endpoint}", json=scope)
            assert result.status_code == 503
            assert result.json()["attempts"] == []
            assert result.json()["promotion"] is None
            assert result.json()["restored_revision"] is None
        assert client.get("/api/v1/repair/history", params=scope).status_code == 503


def test_composition_requires_explicit_availability_and_separate_slots():
    bindings = DemoTeam().bindings()
    assert Dependency.CANDIDATE_EXECUTION.value in production_composition_blockers(bindings)
    declared = replace(bindings, availability={item: Availability.AVAILABLE for item in Dependency})
    missing = {"graph_authority", "structural_validator", "history_reader"}
    assert set(production_composition_blockers(declared)) == missing
    # Check presence only. These objects are never mounted or called.
    shaped = replace(declared, graph_authority=object(), structural=object(), history=object())
    assert production_composition_blockers(shaped) == ()
    assert Dependency.AUTHORIZATION.value in production_composition_blockers(replace(shaped, access=None))


def test_empty_bindings_report_all_production_dependencies():
    blockers = set(production_composition_blockers(RepairBindings()))
    assert {item.value for item in Dependency if item is not Dependency.RECOVERY_RUNTIME} <= blockers
