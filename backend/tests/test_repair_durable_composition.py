from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.models.workflow import WorkflowRevisionModel
from app.schemas.repair import FailureInformation, RepairOperation, VerificationStatus
from app.services.repair.diagnosis import DiagnosticNode, DiagnosisContext, OriginalRequirements, RuleBasedDiagnoser
from app.services.repair.diagnosis_router import DiagnosisRouter
from app.services.repair.durable_composition import (
    DurableCandidateProof, ScopedCandidateRegistrar, ScopedDurableVerifier, ScopedRecoveryHistory, ScopedRecoveryLedger,
    ScopedRevisionLifecycle,
)
from app.services.repair.graph_policy import canonical, fingerprint, read_graph
from app.services.repair.provider_composition import ScopedRepairReads
from app.services.repair.recovery_contracts import (
    AttemptReservation, ProposalReference, RecoveryAttempt, RecoveryRequest, RecoveryResult, RecoveryScope,
    RecoveryStatus, RevisionReference, RevisionUpdate,
)
from app.services.repair.recovery_graph import RecoveryGraph
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation
from app.services.validation import WorkflowValidator
from tests.test_repair_production_providers import fixture_binding, seed
from tests.test_repair_recovery_graph import FixtureGemini, FixtureRevisions, FixtureVerifier
from tests.test_repair_planning import make_case


def _scope(failure):
    return RecoveryScope(workflow_id=failure.workflow_id, workflow_revision_id=failure.workflow_revision_id,
                         execution_run_id=failure.execution_run_id)


def _ledger(scope, *, authorize=lambda scope, require_active: True):
    calls = []
    def note(name, result=None):
        def record(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result
        return record
    attempts = SimpleNamespace(
        begin=note("begin", AttemptReservation.RESERVED), reserve=note("reserve", AttemptReservation.RESERVED),
        finish=note("finish"),
    )
    recorder = SimpleNamespace(record_attempt=note("record_attempt"), record_outcome=note("record_outcome"))
    return ScopedRecoveryLedger(scope, authorize, attempts, recorder), calls


def test_ledger_guards_scope_budget_and_recording():
    scope = RecoveryScope(workflow_id="w", workflow_revision_id="r", execution_run_id="run")
    ledger, calls = _ledger(scope)
    original = RevisionReference("w", "r")
    attempt = RecoveryAttempt(1, ProposalReference("n", "field", RepairOperation.SET_CONFIGURATION_FIELD, "old"))
    result = RecoveryResult(original, "run", RecoveryStatus.REPAIR_FAILED, "Failed", attempts=(attempt,))
    with pytest.raises(PermissionError):
        ledger.record_attempt(original, "run", attempt)
    assert ledger.begin(scope.model_copy(update={"execution_run_id": "wrong"})) is AttemptReservation.UNAVAILABLE
    assert calls == []
    assert ledger.begin(scope) is AttemptReservation.RESERVED
    assert ledger.begin(scope) is AttemptReservation.CONFLICT
    assert ledger.reserve(scope, 1, limit=3) is AttemptReservation.UNAVAILABLE
    assert ledger.reserve(scope, 3, limit=2) is AttemptReservation.LIMIT_REACHED
    assert ledger.reserve(scope, 2, limit=2) is AttemptReservation.CONFLICT
    assert ledger.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED
    assert ledger.reserve(scope, 1, limit=2) is AttemptReservation.CONFLICT
    with pytest.raises(PermissionError):
        ledger.record_outcome(replace(result, attempts=()))
    ledger.record_attempt(original, "run", attempt)
    ledger.record_outcome(result)
    ledger.finish(scope, result)
    assert ledger.last_reservation is None
    assert [call[0] for call in calls] == ["begin", "reserve", "record_attempt", "record_outcome", "finish"]


def test_actual_m1_candidate_registration_uses_durable_id_and_keeps_active_revision(db_session):
    workflows, principal, scope, prior, current, receipt = seed(db_session, graph_repair=True)
    reads = ScopedRepairReads(workflows, principal, scope)
    ledger, _ = _ledger(scope, authorize=reads.can_write)
    registrar = ScopedCandidateRegistrar(
        workflows, principal, ledger, reads.can_write, Member5StructuralValidation(WorkflowValidator()),
        read_baseline_binding=fixture_binding,
    )
    proposal = WorkflowSnapshot(scope.workflow_id, "temporary", canonical(prior.snapshot))
    assert registrar.register(proposal) is None
    assert ledger.begin(scope) is AttemptReservation.RESERVED
    assert ledger.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED
    registered = registrar.register(proposal)
    assert registered is not None and registered.revision_id != proposal.revision_id
    db_session.expire_all()
    row = workflows.get_authorized_revision(scope.workflow_id, registered.revision_id, principal, require_graph_digest=True)
    assert row.is_candidate and not row.is_active and row.source_revision_id == current.id
    assert row.requirements_baseline == current.requirements_baseline
    assert workflows.get_workflow(scope.workflow_id).active_revision_id == current.id
    assert registrar.register(proposal) is None
    assert db_session.query(WorkflowRevisionModel).count() == 3
    receipt.is_trusted = False
    db_session.commit()
    assert ledger.reserve(scope, 2, limit=2) is AttemptReservation.UNAVAILABLE


@pytest.mark.parametrize("bad_proof", ["missing", "digest", "partial", "duplicate", "substituted_definition", "revoked"])
def test_durable_verifier_and_lifecycle_reject_unbound_assertions(bad_proof):
    case = make_case()
    failure, original = case.failure, case.snapshot
    scope = _scope(failure)
    snapshot = replace(original, revision_id="durable-candidate")
    underlying = FixtureVerifier(failure)
    baseline = underlying.baseline
    evidence = underlying.verify(snapshot, baseline)
    ids = ((baseline.failed_tests[0], "assertion-row-1"), (baseline.regression_tests[0], "assertion-row-2"))
    proof = DurableCandidateProof(scope, fingerprint(read_graph(snapshot)), evidence, ids)
    proofs = {
        "missing": None,
        "digest": replace(proof, candidate_graph_digest="0" * 64),
        "partial": replace(proof, assertion_records=ids[:1]),
        "duplicate": replace(proof, assertion_records=(ids[0], (ids[1][0], ids[0][1]))),
        "substituted_definition": replace(proof, assertion_records=(
            ids[0], (ids[1][0].model_copy(update={"definition_revision_id": "substituted"}), ids[1][1]),
        )),
        "revoked": proof,
    }
    returned = [proofs[bad_proof]]
    verifier = ScopedDurableVerifier(scope, SimpleNamespace(
        get_baseline=underlying.get_baseline, verify=lambda *args: evidence,
    ), lambda *args: returned[0])
    calls = []
    lifecycle = ScopedRevisionLifecycle(
        verifier, lambda scope, require_active: True,
        SimpleNamespace(
            promote_candidate=lambda *args, **kwargs: calls.append(args) or RevisionUpdate.CONFIRMED,
            find_last_working_snapshot=lambda *args: snapshot,
            restore_snapshot=lambda *args, **kwargs: calls.append(args) or RevisionUpdate.CONFIRMED,
        ),
        authorize_restore=lambda *args: False,
    )
    if bad_proof == "revoked":
        assert verifier.verify(snapshot, baseline) == evidence
        assert lifecycle.promote_candidate(snapshot, expected_revision_id=scope.workflow_revision_id) is RevisionUpdate.CONFIRMED
        returned[0] = None
        calls.clear()
    else:
        assert verifier.verify(snapshot, baseline) is None
    assert lifecycle.promote_candidate(snapshot, expected_revision_id=scope.workflow_revision_id) is RevisionUpdate.FAILED
    assert lifecycle.restore_snapshot(snapshot, expected_revision_id=scope.workflow_revision_id) is RevisionUpdate.FAILED
    assert calls == []


def test_actual_m4_input_code_has_deterministic_manual_diagnosis():
    scope = RecoveryScope(workflow_id="w", workflow_revision_id="r", execution_run_id="run")
    failure = FailureInformation(**scope.model_dump(), failed_node_id="input", error_code="INPUT_VALIDATION_ERROR",
                                 error_message="Rejected input.")
    context = DiagnosisContext(**scope.model_dump(), nodes=(DiagnosticNode("input", "Input", {}),))
    diagnosis = RuleBasedDiagnoser({}).diagnose(failure, OriginalRequirements("", ()), context=context)
    assert diagnosis.category.value == "execution"
    assert diagnosis.requires_human_intervention and not diagnosis.repairable

def test_recovery_graph_uses_registrar_identity_for_verification():
    case = make_case()
    verifier = FixtureVerifier(case.failure)
    workflow = FixtureRevisions(case.snapshot)
    graph = RecoveryGraph(
        DiagnosisRouter({"Output": (case.policy.definition,)}, FixtureGemini()),
        case.planner, workflow, verifier=verifier,
        candidate_registrar=SimpleNamespace(register=lambda snapshot: replace(snapshot, revision_id="persisted-candidate")),
    )
    result = graph.recover(RecoveryRequest(case.failure, case.context, OriginalRequirements("", ())))
    assert result.status is RecoveryStatus.VERIFIED_PENDING_PROMOTION
    assert verifier.candidates[0][0].revision_id == "persisted-candidate"
    assert result.attempts[0].candidate.revision_id == "persisted-candidate"
    assert workflow.active == case.snapshot


def test_failed_regression_never_reads_a_passing_proof():
    case = make_case()
    scope = _scope(case.failure)
    host = FixtureVerifier(case.failure)
    host.check = "regression"
    def unexpected(*args):
        pytest.fail("A failed regression must not ask for promotion proof.")
    verifier = ScopedDurableVerifier(scope, host, unexpected)
    result = verifier.verify(replace(case.snapshot, revision_id="candidate"), host.baseline)
    assert result.result.status is VerificationStatus.FAILED


def test_verified_history_requires_protected_durable_assertion_readback():
    from app.services.repair.history import HistoryPage, StoredRecovery
    from app.services.repair.recovery_contracts import AttemptStatus

    case = make_case()
    scope = _scope(case.failure)
    host = FixtureVerifier(case.failure)
    snapshot = replace(case.snapshot, revision_id="stored-candidate")
    evidence = host.verify(snapshot, host.baseline)
    records = tuple((test, f"row-{i}") for i, test in enumerate(host.baseline.failed_tests + host.baseline.regression_tests))
    proof = DurableCandidateProof(scope, fingerprint(read_graph(snapshot)), evidence, records)
    actual = [None]
    verifier = ScopedDurableVerifier(scope, host, lambda *args: actual[0])
    attempt = RecoveryAttempt(
        1, ProposalReference("node", "outputFormat", RepairOperation.SET_CONFIGURATION_FIELD, "working"),
        status=AttemptStatus.VERIFIED,
        candidate=RevisionReference(scope.workflow_id, snapshot.revision_id), verification=evidence.result,
    )
    result = RecoveryResult(
        RevisionReference(scope.workflow_id, scope.workflow_revision_id), scope.execution_run_id,
        RecoveryStatus.VERIFIED_PENDING_PROMOTION, "Verified.", attempts=(attempt,),
    )
    page = HistoryPage(scope, (StoredRecovery("recovery", result),))
    history = ScopedRecoveryHistory(SimpleNamespace(read=lambda *args: page), verifier)
    with pytest.raises(ValueError, match="no durable assertion proof"):
        history.read(None, scope, 0, 1)
    actual[0] = proof
    assert history.read(None, scope, 0, 1) is page


def test_invalid_wrapped_persistence_fails_at_composition():
    scope = RecoveryScope(workflow_id="w", workflow_revision_id="r", execution_run_id="run")
    with pytest.raises(ValueError, match="missing required callable methods"):
        ScopedRecoveryLedger(scope, lambda *args, **kwargs: True, object(), object())
    with pytest.raises(ValueError, match="durable verification reader"):
        ScopedDurableVerifier(scope, object(), None)


def test_definition_revision_drift_invalidates_previously_read_baseline():
    case = make_case()
    scope = _scope(case.failure)
    host = FixtureVerifier(case.failure)
    verifier = ScopedDurableVerifier(scope, host, lambda *args: None)
    ids = (scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id)
    baseline = verifier.get_baseline(*ids)
    assert baseline is not None
    host.baseline = baseline.model_copy(update={"regression_tests": (
        baseline.regression_tests[0].model_copy(update={"definition_revision_id": "other-revision"}),
    )})
    assert verifier.get_baseline(*ids) is None
    assert host.candidates == []


def test_ledger_rejects_passing_summary_without_durable_proof():
    from app.services.repair.recovery_contracts import AttemptStatus
    case = make_case()
    scope = _scope(case.failure)
    ledger, calls = _ledger(scope)
    assert ledger.begin(scope) is AttemptReservation.RESERVED
    assert ledger.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED
    candidate = replace(case.snapshot, revision_id="candidate")
    host = FixtureVerifier(case.failure)
    result = host.verify(candidate, host.baseline).result
    attempt = RecoveryAttempt(
        1, ProposalReference("node", "outputFormat", RepairOperation.SET_CONFIGURATION_FIELD, "working"),
        status=AttemptStatus.VERIFIED, candidate=RevisionReference(scope.workflow_id, candidate.revision_id),
        verification=result,
    )
    original = RevisionReference(scope.workflow_id, scope.workflow_revision_id)
    with pytest.raises(PermissionError, match="durable assertion proof"):
        ledger.record_attempt(original, scope.execution_run_id, attempt)
    outcome = RecoveryResult(
        original, scope.execution_run_id, RecoveryStatus.PROMOTED, "Claimed promoted.", attempts=(attempt,),
    )
    with pytest.raises(PermissionError, match="durable assertion proof"):
        ledger.finish(scope, outcome)
    assert [event[0] for event in calls] == ["begin", "reserve"]
