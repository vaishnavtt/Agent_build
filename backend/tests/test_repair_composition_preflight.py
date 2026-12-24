from dataclasses import replace
from types import SimpleNamespace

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
    placeholders = replace(declared, graph_authority=object(), structural=object(), history=object())
    assert set(production_composition_blockers(placeholders)) == missing

    def never_call(*args, **kwargs):
        raise AssertionError("Offline preflight must not invoke adapters.")

    shaped = replace(
        declared,
        graph_authority=SimpleNamespace(permit=never_call, working_snapshot=never_call),
        structural=SimpleNamespace(check=never_call, inspect_candidate=never_call),
        history=SimpleNamespace(read=never_call),
    )
    assert production_composition_blockers(shaped) == ()

    class HistoryWithSideEffect:
        @property
        def read(self):
            never_call()

    assert production_composition_blockers(replace(shaped, history=HistoryWithSideEffect())) == (
        "history_reader",
    )
    assert Dependency.AUTHORIZATION.value in production_composition_blockers(replace(shaped, access=None))


def test_empty_bindings_report_all_production_dependencies():
    blockers = set(production_composition_blockers(RepairBindings()))
    assert {item.value for item in Dependency if item is not Dependency.RECOVERY_RUNTIME} <= blockers


def test_unconfigured_routes_never_call_legacy_verifier_or_lifecycle(monkeypatch):
    from app.services.repair.receipt_verification import ReceiptBackedRecoveryVerification
    from app.services.workflow_service import WorkflowService

    calls = []
    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Unconfigured production must not invoke recovery evidence or lifecycle")

    monkeypatch.setattr(ReceiptBackedRecoveryVerification, "verify", forbidden)
    monkeypatch.setattr(WorkflowService, "promote_revision", forbidden)
    monkeypatch.setattr(WorkflowService, "restore_revision", forbidden)
    app = create_app()
    assert not hasattr(app.state, "repair_service")
    assert not hasattr(app.state, "reliability_orchestrator")
    scope = DemoTeam().scope.model_dump()
    with TestClient(app) as client:
        readiness = client.get("/api/v1/repair/readiness").json()
        assert sum(value == "not_configured" for value in readiness["dependencies"].values()) == 12
        assert readiness["diagnosis_available"] is False
        assert readiness["recovery_available"] is False
        for endpoint in ("diagnose", "recover"):
            response = client.post(f"/api/v1/repair/{endpoint}", json=scope)
            assert response.status_code == 503
            assert response.json()["promotion"] is None
            assert response.json()["restored_revision"] is None
        assert client.get("/api/v1/repair/history", params=scope).status_code == 503
    assert calls == []
    assert not any("promot" in path.lower() or "rollback" in path.lower()
                   or "restore" in path.lower() for path in app.openapi()["paths"])


def test_composition_rejects_declared_placeholders_for_core_dependencies():
    def never_call(*args, **kwargs):
        raise AssertionError("Offline preflight must not invoke adapters.")

    bindings = replace(
        DemoTeam().bindings(),
        availability={item: Availability.AVAILABLE for item in Dependency},
        graph_authority=SimpleNamespace(permit=never_call, working_snapshot=never_call),
        structural=SimpleNamespace(check=never_call, inspect_candidate=never_call),
        history=SimpleNamespace(read=never_call),
    )
    for slot, methods, expected in (
        ("access", {}, {Dependency.AUTHORIZATION}),
        ("failures", {"get_failure": 0}, {Dependency.FAILURE_EVIDENCE}),
        ("snapshots", {}, {Dependency.SNAPSHOT}),
        ("replacements", {}, {Dependency.REPLACEMENT}),
        ("requirements", {}, {Dependency.ORIGINAL_REQUIREMENTS}),
        ("attempts", {"begin": never_call, "reserve": never_call}, {Dependency.ATTEMPT_RESERVATION}),
        ("verifier", {"get_baseline": never_call},
         {Dependency.CANDIDATE_EXECUTION, Dependency.REGRESSION_VERIFICATION}),
        ("verifier", {"verify": never_call}, {Dependency.REGRESSION_VERIFICATION}),
        ("lifecycle", {"promote_candidate": never_call}, {Dependency.REVISION_LIFECYCLE}),
        ("recorder", {"record_attempt": never_call}, {Dependency.REPAIR_RECORDING}),
    ):
        malformed = replace(bindings, **{slot: SimpleNamespace(**methods)})
        assert set(production_composition_blockers(malformed)) == expected
