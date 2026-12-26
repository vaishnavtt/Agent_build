"""Focused tests for production baseline registration and reader wiring."""

from app.core.security import get_current_principal
from app.models.requirement_baseline import RequirementBaselineModel
from app.services.requirement_baseline_service import RequirementBaselineService
from app.services.authorized_plan_reader import M1AuthorizedPlanReader
from tests.conftest import make_test_principal

BASE = "/api/v1/workflows"


def _offline_plan():
    from app.services.requirement_analysis_service import RequirementAnalysisService

    return RequirementAnalysisService().analyze_requirements(
        "Translate the supplied Malayalam product reviews into English summaries and flag toxic reviews.",
        {"output_language": "English"},
        offline=True,
    )


def _plan_pieces(plan):
    data = plan.model_dump(mode="json")
    return dict(
        original_text=data.get("original_text") or data.get("project_objective") or "",
        project_objective=data.get("project_objective") or "",
        clarification_answers=data.get("clarification_answers") or {},
        requirements=data.get("requirements") or {},
        acceptance_criteria=data.get("acceptance_criteria") or [],
        edge_cases=data.get("edge_cases") or [],
        test_scenarios=data.get("test_scenarios") or [],
        plan_snapshot=data,
    )


def test_production_authorized_plan_reader_is_wired(client):
    reader = client.app.state.authorized_plan_reader
    assert reader is not None
    assert isinstance(reader, M1AuthorizedPlanReader)
    assert callable(getattr(reader, "read", None))


def test_authorized_plan_reader_readback_authorized(client, db_session):
    owner = make_test_principal("phase6-owner")
    client.app.dependency_overrides[get_current_principal] = lambda: owner

    plan = _offline_plan()
    pieces = _plan_pieces(plan)
    record = RequirementBaselineService(db_session).register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()

    from fastapi import Request
    from types import SimpleNamespace

    request = SimpleNamespace(
        state=SimpleNamespace(verified_principal=owner),
        headers={"Authorization": None},
    )
    reader = client.app.state.authorized_plan_reader
    approved = reader.read(request, record.baseline_id, record.baseline_digest)
    assert approved is not None
    assert approved.baseline_id == record.baseline_id
    assert approved.status == plan.status


def test_duplicate_baseline_registration_is_safe(client, db_session):
    owner = make_test_principal("phase6-duplicate-owner")
    plan = _offline_plan()
    pieces = _plan_pieces(plan)
    service = RequirementBaselineService(db_session)

    first = service.register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()

    second = service.register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()

    assert first.baseline_id == second.baseline_id
    assert first.baseline_digest == second.baseline_digest

    count = (
        db_session.query(RequirementBaselineModel)
        .filter_by(baseline_id=first.baseline_id)
        .count()
    )
    assert count == 1


def test_invalid_baseline_reference_fails_closed(client, db_session):
    owner = make_test_principal("phase6-invalid-owner")
    plan = _offline_plan()
    pieces = _plan_pieces(plan)
    record = RequirementBaselineService(db_session).register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()

    from fastapi import Request
    from types import SimpleNamespace

    request = SimpleNamespace(
        state=SimpleNamespace(verified_principal=owner),
        headers={"Authorization": None},
    )
    reader = client.app.state.authorized_plan_reader
    assert reader.read(request, record.baseline_id, "0" * 64) is None
    assert reader.read(request, "bad-id", record.baseline_digest) is None


def test_cross_user_baseline_readback_denied(client, db_session):
    owner = make_test_principal("phase6-cross-owner")
    intruder = make_test_principal("phase6-cross-intruder")
    plan = _offline_plan()
    pieces = _plan_pieces(plan)
    record = RequirementBaselineService(db_session).register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()

    from types import SimpleNamespace

    request = SimpleNamespace(
        state=SimpleNamespace(verified_principal=intruder),
        headers={"Authorization": None},
    )
    reader = client.app.state.authorized_plan_reader
    with __import__("pytest").raises(PermissionError):
        reader.read(request, record.baseline_id, record.baseline_digest)


def test_baseline_persistence_across_session_reinitialization(client, db_session):
    owner = make_test_principal("phase6-persist-owner")
    plan = _offline_plan()
    pieces = _plan_pieces(plan)
    record = RequirementBaselineService(db_session).register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()
    baseline_id = record.baseline_id
    baseline_digest = record.baseline_digest

    from tests.conftest import TestingSessionLocal

    session = TestingSessionLocal()
    try:
        stored = session.query(RequirementBaselineModel).filter_by(baseline_id=baseline_id).one()
        assert stored.baseline_digest == baseline_digest
    finally:
        session.close()
