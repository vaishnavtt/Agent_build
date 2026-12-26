from types import SimpleNamespace
from unittest.mock import Mock

from app.services.reliability.orchestration import ReliabilityOrchestrator
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope


def test_registered_evaluation_uses_one_public_verified_evidence_object():
    reference = BaselineTest(test_id="case-1", definition_revision_id="definition-1")
    definition = SimpleNamespace(reference=reference, case=SimpleNamespace(test_case_id="case-1"))
    scope = RecoveryScope(workflow_id="workflow", workflow_revision_id="revision", execution_run_id="run")
    baseline = SimpleNamespace(subject_id="owner", baseline=scope,
        requirements_reference=("baseline", "a" * 64), definitions=(definition,))
    principal = SimpleNamespace(principal_id="owner", is_authenticated=True)
    source = SimpleNamespace(get_baseline=lambda *_: baseline)
    verified = SimpleNamespace(input_digest="b" * 64,
        provenance=SimpleNamespace(baseline_id="baseline", baseline_digest="a" * 64))
    result = SimpleNamespace(definition_digest="c" * 64, execution_id="run",
        test=reference, assertions=(("assertion-1", False),))
    assertions = SimpleNamespace(read_registered_evidence=Mock(return_value=verified),
        evaluate_registered_evidence=Mock(return_value=result))
    orchestrator = ReliabilityOrchestrator(source, assertions=assertions)
    orchestrator._lookup = SimpleNamespace(resolve_registered_case=lambda *_args, **_kw: SimpleNamespace(
        case_id="case-1", definition_revision_id="definition-1", definition_digest="c" * 64,
        input_digest="b" * 64, baseline_id="baseline", baseline_digest="a" * 64))
    assert orchestrator.evaluate_case(principal, scope, baseline_id="baseline", baseline_digest="a" * 64,
        case_id="case-1", definition_digest="c" * 64, execution_id="run") == (("assertion-1", False),)
    assertions.read_registered_evidence.assert_called_once_with(principal, scope, definition)
    assertions.evaluate_registered_evidence.assert_called_once_with(principal, scope, definition, verified)
