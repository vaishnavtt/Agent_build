"""Unwired M5 checks for durable registered assertion evidence.

The readback signature is proposed for provider coordination. This module neither
implements persistence nor authorizes production recovery or promotion.
"""
from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Protocol

from app.services.member4_execution_adapter import HostPrincipal, Member4AuthorizedExecutionAdapter, _input_digest, _status_value
from app.services.repair.receipt_verification import ImmutableTestDefinition, TerminalReceiptAssertions, TerminalAssertionEvidence
from app.services.repair.recovery_contracts import RecoveryScope, BaselineTest
from app.services.testing.registered_case_registry import RegisteredTestCaseContext
from app.services.testing.definition_digest import compute_test_definition_digest


@dataclass(frozen=True)
class ProductionCaseContext:
    registered: RegisteredTestCaseContext
    reference: BaselineTest


@dataclass(frozen=True)
class ProductionAssertionAcknowledgment:
    principal_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    case_id: str
    definition_revision_id: str
    definition_digest: str
    input_digest: str
    execution_id: str
    outcomes: tuple[tuple[str, bool], ...]
    committed: bool


class ProposedDurableAssertionProvider(Protocol):
    """Proposed extension: owner must confirm signature and authoritative implementation."""
    def persist(self, principal: HostPrincipal, context: RegisteredTestCaseContext,
        definition_revision_id: str, execution_id: str, outcomes: tuple[tuple[str, bool], ...]
        ) -> ProductionAssertionAcknowledgment | None: ...

    def read_assertion(self, principal: HostPrincipal, context: RegisteredTestCaseContext,
        definition_revision_id: str, execution_id: str
        ) -> ProductionAssertionAcknowledgment | None: ...


def _verified_snapshot(assertions, principal, scope):
    """Isolate provider-owned nested data and revalidate the isolated evidence."""
    receipt = deepcopy(assertions._read(principal, scope))
    isolated = SimpleNamespace(get_authorized_receipt=lambda *_: receipt)
    Member4AuthorizedExecutionAdapter.read_terminal_receipt(
        isolated, principal=principal, execution_id=scope.execution_run_id)
    if (receipt.workflow_id, receipt.workflow_revision_id) != (scope.workflow_id, scope.workflow_revision_id):
        raise ValueError("Receipt scope changed while isolating evidence")
    return receipt


def _matches_context(context, definition, scope, baseline_reference):
    case = definition.case
    ref = definition.reference
    return (
        isinstance(context, RegisteredTestCaseContext)
        and (context.workflow_id, context.workflow_revision_id) == (scope.workflow_id, scope.workflow_revision_id)
        and (context.baseline_id, context.baseline_digest) == baseline_reference
        and isinstance(context.baseline_id, str) and bool(context.baseline_id)
        and context.baseline_id == context.baseline_id.strip()
        and Member4AuthorizedExecutionAdapter._valid_digest(context.baseline_digest)
        and Member4AuthorizedExecutionAdapter._valid_digest(context.definition_digest)
        and Member4AuthorizedExecutionAdapter._valid_digest(context.input_digest)
        and isinstance(ref.definition_revision_id, str) and bool(ref.definition_revision_id)
        and ref.definition_revision_id == ref.definition_revision_id.strip()
        and context.case_id == ref.test_id == case.test_case_id
        and context.definition_digest == definition.digest == compute_test_definition_digest(case)
        and _same_evidence(context.input_payload, case.sample_input)
        and context.input_digest == _input_digest(context.input_payload) == _input_digest(case.sample_input)
        and _same_evidence(context.typed_assertions, tuple(case.typed_assertions))
    )


def confirm_durable_assertions(principal: HostPrincipal, scope: RecoveryScope,
        context: RegisteredTestCaseContext, definition: ImmutableTestDefinition,
        assertions: TerminalReceiptAssertions, provider: ProposedDurableAssertionProvider | None,
        *, case_context: ProductionCaseContext
        ) -> ProductionAssertionAcknowledgment | None:
    """Evaluate one authorized case-bound receipt and require exact committed readback."""
    if provider is None:
        return None
    try:
        receipt = _verified_snapshot(assertions, principal, scope)
        return _confirm_snapshot(principal, scope, context, definition, assertions, provider,
            case_context=case_context, receipt=receipt)
    except Exception:
        return None


def _same_evidence(left, right):
    """Compare nested evidence without Python's bool/int or int/float coercion."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        if len(left) != len(right):
            return False
        return all(any(_same_evidence(k, other) and _same_evidence(v, right[other])
                       for other in right) for k, v in left.items())
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(_same_evidence(a, b) for a, b in zip(left, right))
    if hasattr(left, "model_dump"):
        return _same_evidence(left.model_dump(mode="python"), right.model_dump(mode="python"))
    if hasattr(left, "__dict__"):
        return _same_evidence(vars(left), vars(right))
    return left == right


def _evaluate_protected(assertions, scope, definition, receipt):
    """Run the existing evaluator on isolated evidence, rejecting mutation or substituted outcomes."""
    try:
        inputs = (deepcopy(scope), deepcopy(definition), deepcopy(receipt))
        expected = deepcopy(inputs)
        evidence = assertions._evaluate(*inputs)
        if not _same_evidence(inputs, expected):
            return None
        # Reuse the canonical implementation over separate copies: the result supplied
        # by a wrapper must describe the same evidence and complete typed outcomes.
        canonical_inputs = deepcopy(expected)
        canonical_before = deepcopy(canonical_inputs)
        canonical = TerminalReceiptAssertions._evaluate(assertions, *canonical_inputs)
        if (not _same_evidence(canonical_inputs, canonical_before) or type(evidence) is not TerminalAssertionEvidence
                or not _same_evidence(evidence, canonical) or evidence.scope != scope
                or evidence.test != definition.reference or evidence.definition_digest != definition.digest
                or evidence.execution_id != scope.execution_run_id
                or evidence.execution_status != _status_value(receipt.status)
                or type(evidence.assertions) is not tuple
                or len(evidence.assertions) != len(definition.case.typed_assertions)
                or any(type(pair) is not tuple or len(pair) != 2
                       or pair[0] != f"assertion-{i}" or type(pair[1]) is not bool
                       for i, pair in enumerate(evidence.assertions, 1))):
            return None
        return evidence
    except Exception:
        return None


def _persist_protected(principal, context, definition, evidence, provider):
    """Pass isolated associations to each provider call and detect mutation."""
    try:
        original = deepcopy((principal, context, definition, evidence))
        principal_copy, context_copy, definition_copy, evidence_copy = deepcopy(original)
        revision = definition_copy.reference.definition_revision_id
        expected = ProductionAssertionAcknowledgment(principal_copy.principal_id, evidence_copy.scope.workflow_id,
            evidence_copy.scope.workflow_revision_id, context_copy.baseline_id, context_copy.baseline_digest,
            context_copy.case_id, revision, context_copy.definition_digest, context_copy.input_digest,
            evidence_copy.execution_id, evidence_copy.assertions, True)
        supplied = deepcopy((principal_copy, context_copy, revision, evidence_copy.execution_id, evidence_copy.assertions))
        before = deepcopy(supplied)
        acknowledgment = provider.persist(*supplied)
        if (not _same_evidence(supplied, before) or not _same_evidence((principal, context, definition, evidence), original)
                or type(acknowledgment) is not ProductionAssertionAcknowledgment
                or acknowledgment.committed is not True or acknowledgment != expected
                or type(acknowledgment.outcomes) is not tuple
                or any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
                       or type(pair[1]) is not bool for pair in acknowledgment.outcomes)):
            return None
        read_args = deepcopy((principal_copy, context_copy, revision, evidence_copy.execution_id))
        read_before = deepcopy(read_args)
        persisted = provider.read_assertion(*read_args)
        if (not _same_evidence(read_args, read_before) or not _same_evidence(supplied, before)
                or not _same_evidence((principal, context, definition, evidence), original)
                or type(persisted) is not ProductionAssertionAcknowledgment
                or persisted.committed is not True or persisted != expected
                or type(persisted.outcomes) is not tuple
                or any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
                       or type(pair[1]) is not bool for pair in persisted.outcomes)):
            return None
        return persisted
    except Exception:
        return None


def _confirm_snapshot(principal, scope, context, definition, assertions, provider, *, case_context, receipt):
    if provider is None:
        return None
    try:
        if (getattr(principal, "is_authenticated", False) is not True
                or not isinstance(principal.principal_id, str) or not principal.principal_id
                or principal.principal_id != principal.principal_id.strip()
                or case_context.registered != context or case_context.reference != definition.reference
                or not _matches_context(context, definition, scope, (context.baseline_id, context.baseline_digest))
                or getattr(receipt, "case_id", None) != context.case_id
                or getattr(receipt, "definition_digest", None) != context.definition_digest
                or getattr(receipt, "definition_revision_id", None) != definition.reference.definition_revision_id
                or receipt.input_digest != context.input_digest):
            return None
        protected = deepcopy((principal, scope, context, definition, receipt))
        evidence = _evaluate_protected(assertions, scope, definition, receipt)
        if evidence is None or not _same_evidence((principal, scope, context, definition, receipt), protected):
            return None
        return _persist_protected(principal, context, definition, evidence, provider)
    except Exception:
        return None


def validate_candidate_coverage(principal, scope, candidate, source, case_source, contexts, assertions, provider):
    """Unwired consumer check; return complete durable case outcomes or None.

    The host-owned sources and readback provider must be independently accepted.
    This result does not grant recovery or promotion authority.
    """
    from app.schemas.repair import VerificationStatus
    from app.services.repair.consumer_adapter import check_registered_candidate_run
    from app.services.repair.graph_policy import fingerprint, read_graph
    try:
        if (getattr(principal, "is_authenticated", False) is not True
                or any(value is None for value in (source, case_source, provider))):
            return None
        baseline = source.get_baseline(principal, scope)
        if (baseline is None or baseline.subject_id != principal.principal_id
                or any(getattr(baseline.baseline, key) != value for key, value in scope.model_dump().items())):
            return None
        failed = baseline.baseline.failed_tests
        regression = baseline.baseline.regression_tests
        expected = failed + regression
        if (not failed or not regression or len(set(expected)) != len(expected)
                or len({ref.test_id for ref in expected}) != len(expected)):
            return None
        definitions = {d.reference: d for d in baseline.definitions}
        if len(definitions) != len(baseline.definitions) or set(definitions) != set(expected):
            return None
        record = source.get_candidate_run(principal, scope, candidate.revision_id)
        if record is None or check_registered_candidate_run(scope, record.original, candidate,
                subject_id=principal.principal_id, lookup=lambda *_: record) is None:
            return None
        runs = case_source.get_case_runs(principal, scope, record)
        if runs is None or set(runs) != set(expected) or set(contexts) != set(expected):
            return None
        graph_digest = fingerprint(read_graph(record.original))
        protected_associations = deepcopy((principal, scope, candidate, baseline, contexts, definitions, runs, record))
        def associations_intact():
            return _same_evidence((principal, scope, candidate, baseline, contexts, definitions, runs, record),
                                  protected_associations)
        # Check the entire original association set before any evaluation or write.
        originals = {}
        candidates = {}
        original_ids = set()
        candidate_ids = set()
        for ref in expected:
            item = runs[ref]
            definition = definitions[ref]
            context, candidate_context = contexts[ref]
            original_scope = item.run.original_scope
            if (item.recovery_scope != scope or item.test != ref
                    or item.definition_digest != definition.digest
                    or item.requirements_reference != baseline.requirements_reference
                    or item.original_graph_digest != graph_digest
                    or item.run.candidate != record.candidate
                    or original_scope.workflow_id != scope.workflow_id
                    or original_scope.workflow_revision_id != scope.workflow_revision_id
                    or original_scope.execution_run_id in original_ids
                    or not _matches_context(context, definition, original_scope, baseline.requirements_reference)):
                return None
            original_ids.add(original_scope.execution_run_id)
            original = _verified_snapshot(assertions, principal, original_scope)
            if not associations_intact():
                return None
            if (getattr(original, "case_id", None) != ref.test_id
                    or getattr(original, "definition_digest", None) != definition.digest
                    or getattr(original, "definition_revision_id", None) != ref.definition_revision_id
                    or original.input_digest != context.input_digest):
                return None
            originals[ref] = original
        # All original associations have been validated before the first candidate read.
        for ref in expected:
            item = runs[ref]
            definition = definitions[ref]
            context, candidate_context = contexts[ref]
            original_scope = item.run.original_scope
            execution = check_registered_candidate_run(original_scope, record.original, candidate,
                subject_id=principal.principal_id, lookup=lambda *_: item.run)
            if (execution is None or execution.run_id in candidate_ids
                    or execution.run_id == scope.execution_run_id):
                return None
            candidate_ids.add(execution.run_id)
            candidate_scope = RecoveryScope(workflow_id=scope.workflow_id,
                workflow_revision_id=candidate.revision_id, execution_run_id=execution.run_id)
            if not _matches_context(candidate_context, definition, candidate_scope, baseline.requirements_reference):
                return None
            candidate_receipt = _verified_snapshot(assertions, principal, candidate_scope)
            if not associations_intact():
                return None
            if (_status_value(candidate_receipt.status) != "SUCCESS"
                    or getattr(candidate_receipt, "case_id", None) != ref.test_id
                    or getattr(candidate_receipt, "definition_digest", None) != definition.digest
                    or getattr(candidate_receipt, "definition_revision_id", None) != ref.definition_revision_id
                    or candidate_receipt.input_digest != candidate_context.input_digest):
                return None
            candidates[ref] = candidate_receipt
        # Protect the complete set before any evaluator or persistence provider can run.
        if not associations_intact():
            return None
        guarded = deepcopy((principal, scope, candidate, baseline, contexts, definitions, originals, candidates))
        def intact():
            return _same_evidence((principal, scope, candidate, baseline, contexts, definitions, originals, candidates), guarded)
        staged = []
        for ref in expected:
            item = runs[ref]
            definition = definitions[ref]
            context, candidate_context = contexts[ref]
            run = item.run
            original_scope = run.original_scope
            execution = check_registered_candidate_run(original_scope, record.original, candidate,
                subject_id=principal.principal_id, lookup=lambda *_: run)
            if execution is None or execution.status != VerificationStatus.PASSED:
                return None
            original_result = _evaluate_protected(assertions, original_scope, definition, originals[ref])
            if original_result is None or not intact():
                return None
            original_passed = original_result.execution_status == "SUCCESS" and original_result.passed
            if original_passed != (ref in regression):
                return None
            candidate_scope = RecoveryScope(workflow_id=scope.workflow_id,
                workflow_revision_id=candidate.revision_id, execution_run_id=execution.run_id)
            evidence = _evaluate_protected(assertions, candidate_scope, definition, candidates[ref])
            if (evidence is None or not intact() or evidence.execution_status != "SUCCESS"
                    or not evidence.passed):
                return None
            staged.append((candidate_context, definition, evidence))
        results = []
        for candidate_context, definition, evidence in staged:
            if not intact():
                return None
            result = _persist_protected(principal, candidate_context, definition, evidence, provider)
            if result is None or not intact():
                return None
            results.append(result)
        return tuple(results)
    except Exception:
        return None
