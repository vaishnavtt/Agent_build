from copy import deepcopy

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.migration_runner import run_migrations
from app.models.workflow import WorkflowRevisionModel
from app.schemas.workflow import WorkflowCandidateRevisionCreate, WorkflowCreate
from app.services.repair.graph_policy import fingerprint
from app.services.workflow_service import WorkflowService
from tests.conftest import make_test_principal


def test_registered_graph_and_candidate_survive_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'candidate.db').as_posix()}"
    run_migrations(target_url=url)
    owner, outsider = make_test_principal("owner"), make_test_principal("outsider")
    engine = create_engine(url)
    with Session(engine) as db:
        service = WorkflowService(db)
        workflow = service.create_workflow(WorkflowCreate(name="Unicode \u0d2e \U0001f680"), creator_id=owner.principal_id)
        workflow_id, original_id = workflow.id, workflow.active_revision_id
        original = service.get_authorized_revision(workflow_id, original_id, owner, require_graph_digest=True)
        assert original.graph_digest == fingerprint(original.snapshot)
        graph = deepcopy(original.snapshot)
        graph["metadata"]["review_note"] = "\u0d2e \U0001f680"
        request = WorkflowCandidateRevisionCreate(
            source_revision_id=original_id, snapshot=graph, expected_graph_digest=fingerprint(graph),
        )
        with pytest.raises(HTTPException) as denied:
            service.register_candidate_revision(workflow_id, request, principal=outsider)
        assert denied.value.status_code == 403
        wrong = request.model_copy(update={"expected_graph_digest": "0" * 64})
        with pytest.raises(HTTPException) as mismatch:
            service.register_candidate_revision(workflow_id, wrong, principal=owner)
        assert mismatch.value.status_code == 409
        edited = deepcopy(graph)
        edited["metadata"]["requirements_baseline"] = {"baseline_id": "client-supplied"}
        wrong_baseline = request.model_copy(update={"snapshot": edited, "expected_graph_digest": fingerprint(edited)})
        with pytest.raises(HTTPException) as baseline_mismatch:
            service.register_candidate_revision(workflow_id, wrong_baseline, principal=owner)
        assert baseline_mismatch.value.status_code == 409
        candidate = service.register_candidate_revision(workflow_id, request, principal=owner)
        candidate_id = candidate.id
        assert candidate.source_revision_id == original_id
        assert candidate.is_candidate and not candidate.is_active and not candidate.is_verified
        assert service.get_workflow(workflow_id).active_revision_id == original_id

        # A candidate may never be used as the source of another candidate.
        derived = deepcopy(graph)
        derived["metadata"]["review_note"] = "derived"
        with pytest.raises(HTTPException) as candidate_source:
            service.register_candidate_revision(
                workflow_id,
                WorkflowCandidateRevisionCreate(
                    source_revision_id=candidate_id,
                    snapshot=derived,
                    expected_graph_digest=fingerprint(derived),
                ),
                principal=owner,
            )
        assert candidate_source.value.status_code == 409
    engine.dispose()

    engine = create_engine(url)
    with Session(engine) as db:
        service = WorkflowService(db)
        candidate = service.get_authorized_revision(workflow_id, candidate_id, owner, require_graph_digest=True)
        assert candidate.graph_digest == request.expected_graph_digest
        assert candidate.source_revision_id == original_id
        assert service.get_workflow(workflow_id).active_revision_id == original_id
        with pytest.raises(HTTPException) as denied:
            service.get_authorized_revision(workflow_id, candidate_id, outsider, require_graph_digest=True)
        assert denied.value.status_code == 403
        row = db.get(WorkflowRevisionModel, candidate_id)
        row.snapshot = {**row.snapshot, "metadata": {"name": "tampered"}}
        db.commit()
        with pytest.raises(HTTPException) as mismatch:
            service.get_authorized_revision(workflow_id, candidate_id, owner, require_graph_digest=True)
        assert mismatch.value.status_code == 409
    engine.dispose()
