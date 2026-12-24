import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import Request

from app.services.baseline_payload import to_member6_original_requirements
from app.services.member4_execution_adapter import Member4AuthorizedExecutionAdapter, RegisteredClaimProvenance
from app.models.workflow import WorkflowExecutionModel, WorkflowRevisionModel
from app.schemas.repair import DiagnosisResult, FailureCategory, FailureInformation, VerificationStatus
from app.schemas.workflow import WorkflowCreate
from app.services.repair.diagnosis import ConfigurationEvidence, DiagnosisContext, DiagnosticNode
from app.services.repair.graph_policy import GraphOperation, GraphPermit, apply, canonical, fingerprint, prepare
from app.services.repair.integration import RepairBindings
from app.services.repair.planning import ConfigurationLayout, RepairPlanner, RepairTarget
from app.services.repair.provider_composition import ScopedOriginalRequirements, ScopedRepairReads, compose_production_repair
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.repair.revision_policies import SCALAR_POLICIES, RevisionRepairPolicies
from app.services.repair.service import WorkflowSnapshot
from app.services.official_plan_assembly import analyze_offline
from app.services.workflow_service import WorkflowService, compute_input_digest
from tests.conftest import make_test_principal

BASELINE = {"baseline_id": "bl-0123456789abcdef", "baseline_digest": "a" * 64}
PORTS = {"source": "message", "target": "reply", "sourceHandle": "output", "targetHandle": "input"}


def seed(db, *, output_format="markdown", graph_repair=False):
    principal = make_test_principal()
    service = WorkflowService(db)
    workflow = service.create_workflow(WorkflowCreate(name="Echo"), creator_id=principal.principal_id)
    prior = service.get_revision(workflow.id, workflow.active_revision_id)
    graph = {
        "id": workflow.id, "name": "Echo", "metadata": {"id": workflow.id, "name": "Echo", "requirements_baseline": BASELINE},
        "nodes": [
            {"id": "message", "type": "Input", "name": "Message", "position": {"x": 0, "y": 0},
             "config": {"inputType": "text"}, "outputHandles": ["output"]},
            {"id": "reply", "type": "Output", "name": "Reply", "position": {"x": 1, "y": 1},
             "config": {"outputFormat": output_format}, "inputHandles": ["input"]},
        ],
        "edges": [{"id": "wire", **PORTS}],
    }
    broken = deepcopy(graph)
    if graph_repair:
        broken["edges"][0]["targetHandle"] = "missing"
    else:
        broken["nodes"][1]["config"].pop("outputFormat")
    prior.snapshot, prior.graph_digest = graph, fingerprint(graph)
    prior.requirements_baseline, prior.is_verified, prior.is_active = BASELINE, True, False
    current = WorkflowRevisionModel(
        workflow_id=workflow.id, revision_number=2, created_by=principal.principal_id,
        snapshot=broken, graph_digest=fingerprint(broken), requirements_baseline=BASELINE, is_active=True,
    )
    db.add(current)
    db.flush()
    workflow.active_revision_id = current.id
    workflow.current_revision_number = 2
    receipt = WorkflowExecutionModel(
        workflow_id=workflow.id, revision_id=current.id, idempotency_key="failed-case",
        input_data={}, input_digest=compute_input_digest({}), is_trusted=True, status="FAILED", metrics={},
        error_code="CONFIG_ERROR", failed_node_id="reply", error_message="private fixture content",
    )
    db.add(receipt)
    db.commit()
    return service, principal, RecoveryScope(
        workflow_id=workflow.id, workflow_revision_id=current.id, execution_run_id=receipt.id,
    ), prior, current, receipt


def fixture_binding(principal, workflow_id, revision_id):
    return BASELINE["baseline_id"], BASELINE["baseline_digest"]


def target_for(scope, schema="member3-named-handles-v1"):
    return RepairTarget(scope.workflow_id, scope.workflow_revision_id, "reply", "Output", "outputFormat",
                        schema, ConfigurationLayout.NODE_CONFIG)


def test_persisted_source_replacement_is_exact_and_read_only(db_session):
    service, principal, scope, prior, current, _ = seed(db_session)
    before = canonical(current.snapshot)
    adapter = RevisionRepairPolicies(service, principal, scope, read_baseline_binding=fixture_binding)
    target = target_for(scope)
    replacement = adapter.get_replacement(target)
    assert replacement is not None and replacement.value == "markdown"
    assert replacement.provenance.source_revision_id == prior.id
    assert adapter.get_replacement(target) == replacement
    failure = FailureInformation(
        **scope.model_dump(), failed_node_id="reply",
        error_code="MISSING_REQUIRED_CONFIGURATION", error_message="Missing configuration.",
    )
    diagnosis = DiagnosisResult(
        category=FailureCategory.CONFIGURATION, affected_node_id="reply",
        affected_configuration_field="outputFormat", root_cause="Missing output format.",
        repairable=True, requires_human_intervention=False,
    )
    context = DiagnosisContext(
        **scope.model_dump(), nodes=(DiagnosticNode("reply", "Output", {}),),
        configuration_evidence=ConfigurationEvidence("reply", "outputFormat", has_trusted_replacement=True),
    )
    snapshot = WorkflowSnapshot(scope.workflow_id, current.id, before)
    planner = RepairPlanner(SCALAR_POLICIES, adapter)
    plan = planner.plan(failure, diagnosis, context, snapshot)
    candidate = planner.apply(plan, failure, diagnosis, context, snapshot)
    assert candidate.graph == prior.snapshot
    assert candidate.execution_status is VerificationStatus.NOT_RUN
    assert candidate.verification_status is VerificationStatus.NOT_RUN
    assert adapter.get_replacement(target_for(scope, "unsupported")) is None
    denied = RevisionRepairPolicies(service, make_test_principal("other"), scope, read_baseline_binding=fixture_binding)
    assert denied.get_replacement(target) is None
    db_session.expire_all()
    assert canonical(current.snapshot) == before
    assert current.requirements_baseline == BASELINE
    assert service.get_workflow(scope.workflow_id).active_revision_id == current.id
    assert db_session.query(WorkflowRevisionModel).count() == 2


@pytest.mark.parametrize("problem", ["missing_binding", "contradictory_binding", "drift", "unverified", "unsafe_output", "unnamed_ports"])
def test_replacement_withholds_incompatible_authority_or_value(db_session, problem):
    service, principal, scope, prior, current, _ = seed(
        db_session, output_format="file_download" if problem == "unsafe_output" else "markdown",
    )
    binding = fixture_binding
    if problem == "missing_binding":
        binding = lambda principal, workflow_id, revision_id: None
    if problem == "contradictory_binding":
        binding = lambda principal, workflow_id, revision_id: ("another-baseline", "c" * 64)
    if problem == "drift":
        current.snapshot = {**current.snapshot, "name": "Drift"}
        current.graph_digest = fingerprint(current.snapshot)
    if problem == "unnamed_ports":
        for revision in (prior, current):
            graph = deepcopy(revision.snapshot)
            graph["edges"][0].pop("targetHandle")
            revision.snapshot = graph
            revision.graph_digest = fingerprint(graph)
    if problem == "unverified":
        prior.is_verified = False
    db_session.commit()
    provider = RevisionRepairPolicies(service, principal, scope, read_baseline_binding=binding)
    assert provider.get_replacement(target_for(scope)) is None


def test_graph_restoration_requires_issued_permit_and_keeps_source_immutable(db_session):
    service, principal, scope, prior, current, _ = seed(db_session, graph_repair=True)
    failure = FailureInformation(
        **scope.model_dump(), failed_node_id="reply", error_code="INVALID_TARGET_HANDLE",
        error_message="Invalid handle.",
    )
    permit = GraphPermit(
        **scope.model_dump(), failed_node_id="reply", error_code=failure.error_code, edge_id="wire",
        operation="restore_mapping", policy_id="approved-echo", schema_id="member3-named-handles-v1",
        fingerprint=current.graph_digest, source_revision_id=prior.id, ports=PORTS,
        source_type="string", target_type="string", classification="public_data",
        verification="structure_execution_failed_and_regression_tests",
    )
    source = WorkflowSnapshot(scope.workflow_id, current.id, canonical(current.snapshot))
    unavailable = RevisionRepairPolicies(service, principal, scope, read_baseline_binding=fixture_binding)
    assert unavailable.permit(failure, "wire") is None
    provider = RevisionRepairPolicies(
        service, principal, scope, read_baseline_binding=fixture_binding, read_graph_permit=lambda *args: permit,
    )
    assert provider.working_snapshot(permit) is None
    assert provider.permit(failure, "other-edge") is None
    wrong_operation = RevisionRepairPolicies(
        service, principal, scope, read_baseline_binding=fixture_binding,
        read_graph_permit=lambda *args: permit.model_copy(update={"operation": GraphOperation.CONNECTION}),
    )
    assert wrong_operation.permit(failure, "wire") is None
    plan = prepare(provider, failure, "wire", source)
    candidate = apply(provider, plan, failure, "wire", source)
    assert candidate == prior.snapshot
    assert json.loads(source.graph_json)["edges"][0]["targetHandle"] == "missing"
    assert candidate["metadata"]["requirements_baseline"] == BASELINE
    assert db_session.query(WorkflowRevisionModel).count() == 2


def test_scoped_reads_use_protected_receipt_and_sanitize_fixture_text(db_session):
    service, principal, scope, _, current, receipt = seed(db_session)
    reader = ScopedRepairReads(service, principal, scope)
    failure, context = reader.get_failure(scope)
    assert failure.error_code == "CONFIG_ERROR"
    assert "private" not in failure.error_message
    assert not failure.safe_diagnostic_evidence and context.configuration_evidence is None
    assert reader.save_snapshot(scope.workflow_id, current.id) is not None
    denied = ScopedRepairReads(service, make_test_principal("other"), scope)
    assert denied.get_failure(scope) is None
    receipt.is_trusted = False
    db_session.commit()
    assert reader.get_failure(scope) is None
    assert reader.save_snapshot(scope.workflow_id, current.id) is None


@pytest.mark.parametrize("defect", ["public_projection", "mutation", "workflow", "revision", "execution", "owner"])
def test_scoped_reads_reject_substituted_protected_evidence(db_session, monkeypatch, defect):
    service, principal, scope, _, _, _ = seed(db_session)
    reader = ScopedRepairReads(service, principal, scope)
    evidence = Member4AuthorizedExecutionAdapter.read_terminal_evidence(
        reader._receipts, principal=principal, execution_id=scope.execution_run_id,
    )
    replacements = {
        "mutation": "evidence_digest", "workflow": "workflow_id", "revision": "workflow_revision_id",
        "execution": "execution_id", "owner": "owner_id",
    }
    if defect == "public_projection":
        evidence = evidence.receipt_snapshot()
    else:
        object.__setattr__(evidence, replacements[defect], "substituted")
    monkeypatch.setattr(Member4AuthorizedExecutionAdapter, "read_terminal_evidence", lambda *a, **kw: evidence)
    assert reader.get_failure(scope) is None
    assert reader.save_snapshot(scope.workflow_id, scope.workflow_revision_id) is None


@pytest.mark.parametrize("defect", ["revision", "digest"])
def test_scoped_reads_cross_check_immutable_revision(db_session, monkeypatch, defect):
    service, principal, scope, _, current, _ = seed(db_session)
    revision = SimpleNamespace(
        id="other" if defect == "revision" else current.id, workflow_id=current.workflow_id,
        is_candidate=False, snapshot=current.snapshot,
        graph_digest="0" * 64 if defect == "digest" else current.graph_digest,
    )
    monkeypatch.setattr(service, "get_authorized_revision", lambda *a, **kw: revision)
    assert ScopedRepairReads(service, principal, scope).get_failure(scope) is None


@pytest.mark.parametrize("mode", ["valid", "missing_provenance", "wrong_baseline"])
def test_scoped_reads_require_protected_registered_claim_and_exact_baseline(db_session, mode):
    service, principal, scope, _, _, _ = seed(db_session)
    reader = ScopedRepairReads(service, principal, scope)
    receipt = replace(
        reader._receipts.get_authorized_receipt(principal, scope.execution_run_id),
        case_id="case-1", definition_digest="c" * 64,
    )
    provenance = RegisteredClaimProvenance(
        execution_id=receipt.execution_id, owner_id=receipt.owner_id, workflow_id=receipt.workflow_id,
        workflow_revision_id=receipt.workflow_revision_id, baseline_id=BASELINE["baseline_id"],
        baseline_digest="d" * 64 if mode == "wrong_baseline" else BASELINE["baseline_digest"],
        case_id=receipt.case_id, definition_revision_id="definition-1", definition_digest=receipt.definition_digest,
        input_digest=receipt.input_digest, idempotency_key=receipt.idempotency_key, claim_id=receipt.idempotency_key,
    )

    class ControlledReceiptReader:
        def get_authorized_receipt(self, principal, execution_id):
            return receipt

        def get_registered_case_provenance(self, principal, execution_id):
            return None if mode == "missing_provenance" else provenance

    reader._receipts = ControlledReceiptReader()
    result = reader.get_failure(scope)
    if mode == "valid":
        assert result is not None
        failure, context = result
        assert failure.error_code == "CONFIG_ERROR"
        assert context.affected_connection_id is None
    else:
        assert result is None


def test_production_factory_refuses_unaccepted_bindings():
    with pytest.raises(ValueError, match="Incomplete repair composition"):
        compose_production_repair(RepairBindings())

def test_requirements_adapter_reads_exact_plan_and_preserves_criteria(db_session, monkeypatch):
    service, principal, scope, _, current, _ = seed(db_session)
    plan = analyze_offline(
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
        "no LLM, no tools, no Human Approval, and no external effects."
    )
    baseline = {"baseline_id": plan.baseline_id, "baseline_digest": plan.baseline_digest}
    current.snapshot = {**current.snapshot, "metadata": {**current.snapshot["metadata"], "requirements_baseline": baseline}}
    current.requirements_baseline = baseline
    current.graph_digest = fingerprint(current.snapshot)
    db_session.commit()

    pair = plan.baseline_id, plan.baseline_digest
    request = Request({"type": "http", "headers": [(b"authorization", b"Bearer fixture")]})
    monkeypatch.setattr("app.services.repair.provider_composition.get_current_principal", lambda **kwargs: principal)

    def read(request_arg, baseline_id, digest):
        assert request_arg is request and (baseline_id, digest) == pair
        return plan

    source = SimpleNamespace(read=read)
    provider = ScopedOriginalRequirements(
        service, principal, scope, request, source, read_baseline_binding=lambda *args: pair,
    )
    original = provider.get_original_requirements(scope.workflow_id, current.id)
    assert original == to_member6_original_requirements(plan)
    assert [criterion.criterion_id for criterion in original.acceptance_criteria] == ["AC1", "AC2"]
    denied_binding = ScopedOriginalRequirements(
        service, principal, scope, request, source, read_baseline_binding=lambda *args: None,
    )
    assert denied_binding.get_original_requirements(scope.workflow_id, current.id) is None
    source.read = lambda *args: plan.model_copy(update={"original_text": "Different requirements"})
    assert provider.get_original_requirements(scope.workflow_id, current.id) is None
