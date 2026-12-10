"""Synthetic receipts using actual pinned Member 4, 5 and 6 types."""

import importlib.util
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from app.schemas.repair import CandidateExecution, FailureInformation, TestVerification as Rerun
from app.schemas.repair import VerificationResult, VerificationStatus
from app.services.repair.diagnosis import DiagnosisContext, DiagnosticNode, DiagnosticCode
from app.services.repair.recovery_contracts import BaselineTest, VerificationBaseline, context_issue
from app.services.repair.recovery_graph import _matched_verification


def load_module(monkeypatch, name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def published(monkeypatch):
    m4_root = os.environ.get("MEMBER6_PREP_M4_BACKEND")
    m5_root = os.environ.get("MEMBER6_PREP_M5_BACKEND")
    if not m4_root or not m5_root:
        pytest.skip("Exact Member 4 and 5 source archives are required for compatibility checks")
    m4, m5 = Path(m4_root), Path(m5_root)
    # Resolve the real Member 5 schema imports from the pinned test archive.
    # No Member 5 application modules are vendored in the publication candidate.
    from app import schemas
    monkeypatch.setattr(schemas, "__path__", [*schemas.__path__, str(m5 / "app/schemas")])
    m4_schema = load_module(monkeypatch, "app.schemas.execution", m4 / "app/schemas/execution.py")
    m4_types = load_module(monkeypatch, "member4_published_types", m4 / "app/engine/types.py")
    load_module(monkeypatch, "app.schemas.testing", m5 / "app/schemas/testing.py")
    m5_adapter = load_module(
        monkeypatch, "member5_published_adapter", m5 / "app/services/reliability/execution_adapter.py"
    )
    definitions = load_module(
        monkeypatch, "member5_published_definition_digest", m5 / "app/services/testing/definition_digest.py"
    )
    return m4_schema, m4_types, m5_adapter, definitions


def test_published_failed_receipt_scope_and_non_equivalent_code(published):
    m4, types, _, _ = published
    receipt = m4.ExecutionReportResponse(
        execution_id="original-run", workflow_id="echo", workflow_revision_id="original-revision",
        status="FAILED", start_time="2026-12-04T00:00:00Z", failed_node_id="output",
        error_code=types.ExecutionErrorCode.CONFIG_ERROR.value, error_message="Synthetic configuration failure.",
        metrics={"execution_id": "original-run"},
    )
    failure = FailureInformation(
        workflow_id=receipt.workflow_id, workflow_revision_id=receipt.workflow_revision_id,
        execution_run_id=receipt.execution_id, failed_node_id=receipt.failed_node_id,
        error_code=receipt.error_code, error_message=receipt.error_message,
    )
    context = DiagnosisContext(
        "echo", "original-revision", "original-run", (DiagnosticNode("output", "Output", {}),)
    )
    assert context_issue(failure, context) is None
    for key in ("workflow_id", "workflow_revision_id", "execution_run_id"):
        assert context_issue(failure, replace(context, **{key: "other"}))
    assert context_issue(failure, replace(context, nodes=()))
    assert context_issue(failure, replace(context, nodes=context.nodes * 2))
    assert failure.error_code == "CONFIG_ERROR"
    assert failure.error_code != DiagnosticCode.MISSING_REQUIRED_CONFIGURATION
    assert m4.ExecutionReportResponse.model_fields["workflow_revision_id"].default is None


def test_published_rerun_evidence_requires_exact_snapshot_case_and_definition(published):
    _, _, m5, definitions = published
    definition = {"case_id": "failed-case", "sample_input": {"message": "echo"}, "expected": "echo"}
    digest = definitions.compute_definition_digest(definition)
    altered_digest = definitions.compute_definition_digest({**definition, "expected": "different"})
    assert digest != altered_digest
    expected = m5.ExecutionEvidenceExpectation("failed-case", digest, "candidate-revision", [])
    receipt = m5.ExecutionResult(
        status="COMPLETED", output_data={"result": "fixture"}, execution_id="candidate-run",
        snapshot_id="candidate-revision", duration_ms=1.0, case_id="failed-case",
        definition_digest=digest, evidence_source="injected_fixture",
    )
    assert m5.validate_execution_evidence(receipt, expected) is None
    for field, value in {
        "snapshot_id": "original-revision", "case_id": "regression-case",
        "definition_digest": altered_digest, "execution_id": None,
        "output_data": None, "evidence_source": "none",
    }.items():
        assert m5.validate_execution_evidence(receipt.model_copy(update={field: value}), expected)


def test_member6_requires_exact_candidate_and_both_rerun_groups():
    baseline = VerificationBaseline(
        workflow_id="echo", workflow_revision_id="original-revision", execution_run_id="original-run",
        failed_tests=(BaselineTest(test_id="failed-case", definition_revision_id="failed-definition"),),
        regression_tests=(BaselineTest(test_id="regression-case", definition_revision_id="regression-definition"),),
    )
    result = VerificationResult(
        candidate_revision_id="candidate-revision", structural_validation="passed",
        required_failed_test_ids=("failed-case",), required_regression_test_ids=("regression-case",),
        execution=CandidateExecution(run_id="candidate-run", status="passed"),
        failed_test_reruns=(Rerun(test_id="failed-case", status="passed"),),
        regression_test_reruns=(Rerun(test_id="regression-case", status="passed"),),
    )
    matched = _matched_verification(result, "candidate-revision", baseline)
    assert matched is not None and matched.status == VerificationStatus.PASSED
    assert _matched_verification(result, "wrong-revision", baseline) is None
    duplicate = result.model_copy(update={"execution": CandidateExecution(run_id="original-run", status="passed")})
    assert _matched_verification(duplicate, "candidate-revision", baseline) is None
    absent = result.model_copy(update={"regression_test_reruns": ()})
    assert _matched_verification(absent, "candidate-revision", baseline).status == VerificationStatus.NOT_RUN
    for field, test_id in (("failed_test_reruns", "failed-case"), ("regression_test_reruns", "regression-case")):
        failed = result.model_copy(update={field: (Rerun(test_id=test_id, status="failed"),)})
        assert _matched_verification(failed, "candidate-revision", baseline).status == VerificationStatus.FAILED
