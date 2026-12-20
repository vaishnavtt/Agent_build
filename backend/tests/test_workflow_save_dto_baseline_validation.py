"""Regression tests for invalid workflow Save DTO baseline references."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.workflow import WorkflowModel, WorkflowRevisionModel

BASE = "/api/v1/workflows"
VALID_BASELINE = {"baseline_id": "bl-test", "baseline_digest": "a" * 64}
CONFLICTING_BASELINE = {"baseline_id": "bl-other", "baseline_digest": "b" * 64}


def _workflow_count(db: Session) -> int:
    return db.query(WorkflowModel).count()


def _revision_count(db: Session) -> int:
    return db.query(WorkflowRevisionModel).count()


def test_nested_only_baseline_reference_returns_422_and_no_writes(client: TestClient, db_session: Session):
    before_workflows = _workflow_count(db_session)
    before_revisions = _revision_count(db_session)

    invalid_payloads = [
        {"name": "Nested Only", "metadata": {"requirements_baseline": VALID_BASELINE}},
        {"name": "Nested Only", "configuration": {"requirements_baseline": VALID_BASELINE}},
        {"name": "Nested Only", "nodes": [{"requirements_baseline": VALID_BASELINE}]},
        {"name": "Nested Only", "edges": [{"requirements_baseline": VALID_BASELINE}]},
        {"name": "Nested Only", "nodes": [{"id": "n1", "data": {"requirements_baseline": VALID_BASELINE}}]},
    ]

    for payload in invalid_payloads:
        response = client.post(BASE, json=payload)
        assert response.status_code == 422, response.text

    assert _workflow_count(db_session) == before_workflows
    assert _revision_count(db_session) == before_revisions


def test_identical_duplicate_baseline_reference_returns_422_and_no_writes(client: TestClient, db_session: Session):
    before_workflows = _workflow_count(db_session)
    before_revisions = _revision_count(db_session)

    payload = {
        "name": "Duplicate Baseline",
        "requirements_baseline": VALID_BASELINE,
        "metadata": {"requirements_baseline": VALID_BASELINE},
    }
    response = client.post(BASE, json=payload)
    assert response.status_code == 422, response.text

    assert _workflow_count(db_session) == before_workflows
    assert _revision_count(db_session) == before_revisions


def test_conflicting_baseline_reference_returns_422_and_no_writes(client: TestClient, db_session: Session):
    before_workflows = _workflow_count(db_session)
    before_revisions = _revision_count(db_session)

    payload = {
        "name": "Conflicting Baseline",
        "requirements_baseline": VALID_BASELINE,
        "metadata": {"requirements_baseline": CONFLICTING_BASELINE},
    }
    response = client.post(BASE, json=payload)
    assert response.status_code == 422, response.text

    assert _workflow_count(db_session) == before_workflows
    assert _revision_count(db_session) == before_revisions


def test_update_rejects_direct_baseline_reference(client: TestClient, db_session: Session):
    created = client.post(BASE, json={"name": "Update Target"})
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    before_revisions = _revision_count(db_session)

    response = client.put(
        f"{BASE}/{workflow_id}",
        json={"description": "Edited", "requirements_baseline": VALID_BASELINE},
    )
    assert response.status_code == 422, response.text
    assert _revision_count(db_session) == before_revisions
