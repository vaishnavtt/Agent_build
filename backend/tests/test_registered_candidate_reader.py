from types import SimpleNamespace

import pytest

from app.services.repair.graph_policy import fingerprint
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.repair.registered_candidate_reader import RegisteredCandidateReader
from tests.conftest import make_test_principal


@pytest.mark.parametrize("defect", [None, "no-baseline", "untrusted", "wrong-owner", "wrong-source", "wrong-digest"])
def test_candidate_registration_reader_requires_complete_authority(defect):
    owner = make_test_principal("owner")
    baseline = {"baseline_id": "baseline", "baseline_digest": "a" * 64}
    original_graph = {"nodes": [], "edges": [], "metadata": {"requirements_baseline": baseline}}
    candidate_graph = {**original_graph, "nodes": [{"id": "changed"}]}
    original = SimpleNamespace(
        id="old", is_candidate=False, snapshot=original_graph, graph_digest=fingerprint(original_graph),
        requirements_baseline=None if defect == "no-baseline" else baseline,
    )
    candidate = SimpleNamespace(
        id="new", is_candidate=True, is_active=False, is_verified=False,
        source_revision_id="other" if defect == "wrong-source" else "old",
        snapshot=candidate_graph, graph_digest="0" * 64 if defect == "wrong-digest" else fingerprint(candidate_graph),
        requirements_baseline=baseline,
    )

    def revision(workflow_id, revision_id, principal, *, require_graph_digest):
        assert workflow_id == "workflow" and principal == owner and require_graph_digest
        return {"old": original, "new": candidate}[revision_id]

    receipt = SimpleNamespace(
        execution_id="run", owner_id="other" if defect == "wrong-owner" else owner.principal_id,
        workflow_id="workflow", workflow_revision_id="old", idempotency_key="key",
        input_digest="b" * 64, status="FAILED", output_result=None, node_logs=[], metrics={},
        is_trusted=defect != "untrusted",
    )
    reader = RegisteredCandidateReader(
        SimpleNamespace(get_authorized_revision=revision),
        SimpleNamespace(get_authorized_receipt=lambda *_: receipt),
    )
    scope = RecoveryScope(workflow_id="workflow", workflow_revision_id="old", execution_run_id="run")
    result = reader(owner, scope, "new")
    if defect is None:
        assert result.candidate.graph_digest == candidate.graph_digest
        assert result.original.revision_id == "old"
        assert result.requirements_reference == ("baseline", "a" * 64)
    else:
        assert result is None
