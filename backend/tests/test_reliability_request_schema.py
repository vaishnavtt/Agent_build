import pytest
from pydantic import ValidationError

from app.schemas.reliability import ReliabilityRevisionRequest, ReliabilityRunRequest


def test_reliability_requests_require_a_nonblank_server_revision_id():
    assert ReliabilityRevisionRequest(workflow_revision_id="revision-123").workflow_revision_id == "revision-123"
    assert ReliabilityRunRequest(workflow_revision_id="revision-123").workflow_revision_id == "revision-123"
    for value in ("", " ", " revision", "revision "):
        with pytest.raises(ValidationError):
            ReliabilityRevisionRequest(workflow_revision_id=value)


def test_reliability_run_rejects_client_supplied_evidence_fields():
    with pytest.raises(ValidationError):
        ReliabilityRunRequest(
            workflow_revision_id="revision-123",
            scenario_results=[],
        )
