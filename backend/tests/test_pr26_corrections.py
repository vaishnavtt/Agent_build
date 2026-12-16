"""Correction tests for the four PR #26 acceptance defects.

Covers:
1. safe upgrade of populated 007 recovery duplicates (see also test_migrations);
2. exact candidate baseline inheritance with caller metadata rejection;
3. complete rollback for binding-domain and SQL integrity failures;
4. internal binding integrity validation and SQLite referential constraints.
"""

import copy

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models.requirement_baseline import (
    RequirementBaselineModel,
    WorkflowBaselineBindingModel,
)
from app.models.workflow import WorkflowModel, WorkflowRevisionModel
from app.schemas.canonical_workflow import RequirementsBaselineReference
from app.schemas.workflow import WorkflowCandidateRevisionCreate, WorkflowCreate, WorkflowUpdate
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.requirement_baseline_service import (
    BaselineAuthorizationError,
    BaselineMutationError,
    BaselineNotFoundError,
    RequirementBaselineService,
)
from app.services.workflow_service import (
    RevisionEligibilityError,
    WorkflowService,
    canonical_graph_digest,
)
from tests.conftest import make_test_principal


def _setup_db(tmp_path, name):
    db_file = tmp_path / name
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, SessionFactory


def _plan_pieces(prompt=None, **overrides):
    prompt = prompt or (
        "Translate the supplied Malayalam product reviews into English summaries "
        "and flag toxic reviews."
    )
    plan = RequirementAnalysisService().analyze_requirements(
        prompt, {"output_language": "English"}, offline=True
    )
    data = plan.model_dump(mode="json")
    pieces = dict(
        original_text=data.get("original_text") or data.get("project_objective") or "",
        project_objective=data.get("project_objective") or "",
        clarification_answers=data.get("clarification_answers") or {},
        requirements=data.get("requirements") or {},
        acceptance_criteria=data.get("acceptance_criteria") or [],
        edge_cases=data.get("edge_cases") or [],
        test_scenarios=data.get("test_scenarios") or [],
        plan_snapshot=data,
    )
    pieces.update(overrides)
    return pieces


def _register(SessionFactory, principal, **overrides):
    pieces = _plan_pieces(**overrides)
    with SessionFactory() as db:
        record = RequirementBaselineService(db).register_baseline(
            original_text=pieces["original_text"],
            project_objective=pieces["project_objective"],
            clarification_answers=pieces["clarification_answers"],
            requirements=pieces["requirements"],
            acceptance_criteria=pieces["acceptance_criteria"],
            edge_cases=pieces["edge_cases"],
            test_scenarios=pieces["test_scenarios"],
            plan_snapshot=pieces["plan_snapshot"],
            principal=principal,
        )
        return record.baseline_id, record.baseline_digest


def _nodes():
    return [
        {"id": "n1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {}},
        {"id": "n2", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
    ]


# --- Correction 2: exact candidate baseline inheritance -----------------------


def test_correction2_candidate_inherits_exact_binding_or_stays_unbound(tmp_path):
    engine, SessionFactory = _setup_db(tmp_path, "candidate_inheritance.db")
    owner = make_test_principal("owner-c2")
    baseline_id, baseline_digest = _register(SessionFactory, owner)
    baseline_ref = RequirementsBaselineReference(
        baseline_id=baseline_id, baseline_digest=baseline_digest
    )

    with SessionFactory() as db:
        svc = WorkflowService(db)
        bound_wf = svc.create_workflow(
            WorkflowCreate(
                name="Bound WF",
                nodes=_nodes(),
                edges=[],
                requirements_baseline=baseline_ref,
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        bound_wf_id = bound_wf.id
        source_id = bound_wf.active_revision_id
        source = svc.get_revision(bound_wf_id, source_id)
        cand_snapshot = copy.deepcopy(source.snapshot)
        cand_snapshot["nodes"].append({"id": "n3", "type": "Output", "name": "Out2"})
        candidate = svc.register_candidate_revision(
            bound_wf_id,
            WorkflowCandidateRevisionCreate(
                snapshot=cand_snapshot,
                source_revision_id=source_id,
                expected_graph_digest=canonical_graph_digest(cand_snapshot),
            ),
            principal=owner,
        )
        assert candidate.baseline_id == baseline_id
        assert candidate.baseline_digest == baseline_digest
        assert candidate.requirements_baseline == {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        }
        assert (
            RequirementBaselineService(db).get_revision_bound_pair(bound_wf_id, candidate.id)
            == (baseline_id, baseline_digest)
        )
        # Active production revision is preserved.
        assert svc.get_workflow(bound_wf_id).active_revision_id == source_id
        rev_count = db.query(WorkflowRevisionModel).filter_by(workflow_id=bound_wf_id).count()

        # Caller snapshot metadata cannot remove, replace, or introduce baseline refs.
        removed = copy.deepcopy(source.snapshot)
        removed["metadata"].pop("requirements_baseline", None)
        with pytest.raises(HTTPException) as changed:
            svc.register_candidate_revision(
                bound_wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=removed,
                    source_revision_id=source_id,
                    expected_graph_digest=canonical_graph_digest(removed),
                ),
                principal=owner,
            )
        assert changed.value.status_code == 409

        replaced = copy.deepcopy(source.snapshot)
        replaced["metadata"]["requirements_baseline"] = {
            "baseline_id": "bl-" + "1" * 16,
            "baseline_digest": "2" * 64,
        }
        with pytest.raises(HTTPException) as changed_meta:
            svc.register_candidate_revision(
                bound_wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=replaced,
                    source_revision_id=source_id,
                    expected_graph_digest=canonical_graph_digest(replaced),
                ),
                principal=owner,
            )
        assert changed_meta.value.status_code == 409

        # Caller-supplied typed field cannot replace the inherited pair.
        with pytest.raises(RevisionEligibilityError):
            svc.register_candidate_revision(
                bound_wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=cand_snapshot,
                    source_revision_id=source_id,
                    expected_graph_digest=canonical_graph_digest(cand_snapshot),
                    requirements_baseline=RequirementsBaselineReference(
                        baseline_id="bl-" + "3" * 16,
                        baseline_digest="4" * 64,
                    ),
                ),
                principal=owner,
            )
        assert db.query(WorkflowRevisionModel).filter_by(workflow_id=bound_wf_id).count() == rev_count

        # Unbound source stays unbound and rejects any caller-introduced baseline.
        unbound_wf = svc.create_workflow(
            WorkflowCreate(name="Unbound WF", nodes=_nodes(), edges=[]),
            creator_id=owner.principal_id,
            principal=owner,
        )
        unbound_wf_id = unbound_wf.id
        unbound_source_id = unbound_wf.active_revision_id
        unbound_source = svc.get_revision(unbound_wf_id, unbound_source_id)
        unbound_snapshot = copy.deepcopy(unbound_source.snapshot)
        unbound_snapshot["nodes"].append({"id": "n3", "type": "Output", "name": "Out2"})
        unbound_candidate = svc.register_candidate_revision(
            unbound_wf_id,
            WorkflowCandidateRevisionCreate(
                snapshot=unbound_snapshot,
                source_revision_id=unbound_source_id,
                expected_graph_digest=canonical_graph_digest(unbound_snapshot),
            ),
            principal=owner,
        )
        assert unbound_candidate.baseline_id is None
        assert unbound_candidate.baseline_digest is None
        assert unbound_candidate.requirements_baseline is None
        assert (
            db.query(WorkflowBaselineBindingModel)
            .filter_by(workflow_id=unbound_wf_id)
            .count()
            == 0
        )
        assert svc.get_workflow(unbound_wf_id).active_revision_id == unbound_source_id

        # Introducing a baseline through snapshot metadata is rejected.
        introduced = copy.deepcopy(unbound_source.snapshot)
        introduced.setdefault("metadata", {})["requirements_baseline"] = {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        }
        with pytest.raises(HTTPException) as introduced_err:
            svc.register_candidate_revision(
                unbound_wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=introduced,
                    source_revision_id=unbound_source_id,
                    expected_graph_digest=canonical_graph_digest(introduced),
                ),
                principal=owner,
            )
        assert introduced_err.value.status_code == 409

        # Introducing a registered baseline through the typed caller field is rejected.
        unbound_rev_count = (
            db.query(WorkflowRevisionModel).filter_by(workflow_id=unbound_wf_id).count()
        )
        with pytest.raises(RevisionEligibilityError):
            svc.register_candidate_revision(
                unbound_wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=unbound_snapshot,
                    source_revision_id=unbound_source_id,
                    expected_graph_digest=canonical_graph_digest(unbound_snapshot),
                    requirements_baseline=baseline_ref,
                ),
                principal=owner,
            )
        assert (
            db.query(WorkflowRevisionModel).filter_by(workflow_id=unbound_wf_id).count()
            == unbound_rev_count
        )
        assert (
            db.query(WorkflowBaselineBindingModel)
            .filter_by(workflow_id=unbound_wf_id)
            .count()
            == 0
        )
        assert svc.get_workflow(unbound_wf_id).active_revision_id == unbound_source_id
    engine.dispose()


# --- Correction 3: complete rollback for binding-domain failures --------------


def test_correction3_create_rolls_back_domain_and_sql_failures_on_same_session(
    tmp_path, monkeypatch
):
    engine, SessionFactory = _setup_db(tmp_path, "rollback_create.db")
    owner = make_test_principal("owner-c3")
    baseline_id, baseline_digest = _register(SessionFactory, owner)
    baseline_ref = RequirementsBaselineReference(
        baseline_id=baseline_id, baseline_digest=baseline_digest
    )

    def fail_domain(*args, **kwargs):
        raise BaselineMutationError("forced binding domain failure")

    monkeypatch.setattr(
        RequirementBaselineService, "bind_revision_baseline_tx", fail_domain
    )
    with SessionFactory() as db:
        with pytest.raises(BaselineMutationError):
            WorkflowService(db).create_workflow(
                WorkflowCreate(
                    name="Rollback Create",
                    nodes=_nodes(),
                    edges=[],
                    requirements_baseline=baseline_ref,
                ),
                creator_id=owner.principal_id,
                principal=owner,
            )
        # Reusing and committing the same session must not persist partial state.
        db.commit()
        assert db.query(WorkflowModel).count() == 0
        assert db.query(WorkflowRevisionModel).count() == 0
        assert db.query(WorkflowBaselineBindingModel).count() == 0
        assert db.query(RequirementBaselineModel).count() == 1

    def fail_sql(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("forced SQL integrity failure"))

    monkeypatch.setattr(
        RequirementBaselineService, "bind_revision_baseline_tx", fail_sql
    )
    with SessionFactory() as db:
        with pytest.raises(IntegrityError):
            WorkflowService(db).create_workflow(
                WorkflowCreate(
                    name="Rollback Create SQL",
                    nodes=_nodes(),
                    edges=[],
                    requirements_baseline=baseline_ref,
                ),
                creator_id=owner.principal_id,
                principal=owner,
            )
        db.commit()
        assert db.query(WorkflowModel).count() == 0
        assert db.query(WorkflowRevisionModel).count() == 0
        assert db.query(WorkflowBaselineBindingModel).count() == 0
    engine.dispose()


def test_correction3_update_candidate_restore_rollback_and_preserve_active(
    tmp_path, monkeypatch
):
    engine, SessionFactory = _setup_db(tmp_path, "rollback_mutations.db")
    owner = make_test_principal("owner-c3b")
    baseline_id, baseline_digest = _register(SessionFactory, owner)
    baseline_ref = RequirementsBaselineReference(
        baseline_id=baseline_id, baseline_digest=baseline_digest
    )

    with SessionFactory() as db:
        wf = WorkflowService(db).create_workflow(
            WorkflowCreate(
                name="Mutation WF",
                nodes=_nodes(),
                edges=[],
                requirements_baseline=baseline_ref,
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        wf_id = wf.id
        rev1_id = wf.active_revision_id
    engine.dispose()

    def fail_bind(*args, **kwargs):
        raise BaselineMutationError("forced binding domain failure")

    monkeypatch.setattr(RequirementBaselineService, "bind_revision_baseline_tx", fail_bind)

    # Update rollback on the same session.
    engine2, SessionFactory2 = _setup_db(tmp_path, "rollback_mutations.db")
    with SessionFactory2() as db:
        before = db.query(WorkflowModel).filter_by(id=wf_id).one()
        before_name = before.name
        before_rev_count = db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count()
        with pytest.raises(BaselineMutationError):
            WorkflowService(db).update_workflow(
                wf_id,
                WorkflowUpdate(name="Should Not Persist"),
                modifier_id=owner.principal_id,
                principal=owner,
                expected_active_revision_id=rev1_id,
            )
        db.commit()
        wf_after = db.query(WorkflowModel).filter_by(id=wf_id).one()
        assert wf_after.name == before_name
        assert wf_after.active_revision_id == rev1_id
        assert db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count() == before_rev_count
        assert db.query(WorkflowBaselineBindingModel).filter_by(workflow_id=wf_id).count() == 1

    # Candidate rollback on the same session.
    with SessionFactory2() as db:
        source = WorkflowService(db).get_revision(wf_id, rev1_id)
        cand_snapshot = copy.deepcopy(source.snapshot)
        cand_snapshot["nodes"].append({"id": "n3", "type": "Output", "name": "Out2"})
        before_rev_count = db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count()
        before_current = db.query(WorkflowModel).filter_by(id=wf_id).one().current_revision_number
        with pytest.raises(BaselineMutationError):
            WorkflowService(db).register_candidate_revision(
                wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=cand_snapshot,
                    source_revision_id=rev1_id,
                    expected_graph_digest=canonical_graph_digest(cand_snapshot),
                ),
                principal=owner,
            )
        db.commit()
        wf_after = db.query(WorkflowModel).filter_by(id=wf_id).one()
        assert wf_after.active_revision_id == rev1_id
        assert wf_after.current_revision_number == before_current
        assert db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count() == before_rev_count
        assert db.query(WorkflowBaselineBindingModel).filter_by(workflow_id=wf_id).count() == 1

    # Restore rollback on the same session: make rev1 verified, add rev2, then fail restore.
    monkeypatch.undo()
    with SessionFactory2() as db:
        rev1 = db.query(WorkflowRevisionModel).filter_by(id=rev1_id).one()
        rev1.is_verified = True
        db.commit()
        WorkflowService(db).update_workflow(
            wf_id,
            WorkflowUpdate(name="Second WF"),
            modifier_id=owner.principal_id,
            principal=owner,
            expected_active_revision_id=rev1_id,
        )
        wf = WorkflowService(db).get_workflow(wf_id)
        rev2_id = wf.active_revision_id
        assert rev2_id != rev1_id

    monkeypatch.setattr(RequirementBaselineService, "bind_revision_baseline_tx", fail_bind)
    with SessionFactory2() as db:
        before_rev_count = db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count()
        with pytest.raises(BaselineMutationError):
            WorkflowService(db).restore_revision(
                wf_id,
                rev1_id,
                modifier_id=owner.principal_id,
                expected_active_revision_id=rev2_id,
            )
        db.commit()
        wf_after = db.query(WorkflowModel).filter_by(id=wf_id).one()
        assert wf_after.active_revision_id == rev2_id
        assert db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count() == before_rev_count
        assert db.query(WorkflowBaselineBindingModel).filter_by(workflow_id=wf_id).count() == 2

    # Successful operation commits the complete association.
    monkeypatch.undo()
    with SessionFactory2() as db:
        restored = WorkflowService(db).restore_revision(
            wf_id,
            rev1_id,
            modifier_id=owner.principal_id,
            expected_active_revision_id=rev2_id,
        )
        assert restored.baseline_id == baseline_id
        assert (
            RequirementBaselineService(db).get_revision_bound_pair(wf_id, restored.id)
            == (baseline_id, baseline_digest)
        )
        assert WorkflowService(db).get_workflow(wf_id).active_revision_id == restored.id
    engine2.dispose()


# --- Correction 4: internal binding integrity ---------------------------------


def test_correction4_internal_binding_helper_validates_all_invariants(tmp_path):
    engine, SessionFactory = _setup_db(tmp_path, "binding_integrity.db")
    owner_a = make_test_principal("binding-owner-a")
    owner_b = make_test_principal("binding-owner-b")
    baseline_a_id, baseline_a_digest = _register(SessionFactory, owner_a)
    # Distinct digest and owner for cross-owner tests.
    baseline_b_id, baseline_b_digest = _register(
        SessionFactory,
        owner_b,
        clarification_answers={"output_language": "English", "tone": "neutral"},
    )
    assert baseline_a_id != baseline_b_id

    with SessionFactory() as db:
        svc = WorkflowService(db)
        wf_a = svc.create_workflow(
            WorkflowCreate(name="Owner A WF", nodes=_nodes(), edges=[]),
            creator_id=owner_a.principal_id,
            principal=owner_a,
        )
        wf_b = svc.create_workflow(
            WorkflowCreate(name="Owner B WF", nodes=_nodes(), edges=[]),
            creator_id=owner_b.principal_id,
            principal=owner_b,
        )
        wf_a_id, rev_a_id = wf_a.id, wf_a.active_revision_id
        wf_b_id, rev_b_id = wf_b.id, wf_b.active_revision_id

        # Valid internal helper association persists consistent ownership.
        binding = RequirementBaselineService(db).bind_workflow_revision(
            baseline_a_id,
            wf_a_id,
            rev_a_id,
            expected_digest=baseline_a_digest,
            owner_principal_id=owner_a.principal_id,
        )
        assert binding.owner_principal_id == owner_a.principal_id
        assert binding.baseline_digest == baseline_a_digest

        def assert_no_extra_binding():
            assert db.query(WorkflowBaselineBindingModel).count() == 1

        service = RequirementBaselineService(db)
        with pytest.raises(BaselineNotFoundError):
            service.bind_workflow_revision(baseline_a_id, "missing-wf", rev_a_id, commit=False)
        with pytest.raises(BaselineNotFoundError):
            service.bind_workflow_revision(baseline_a_id, wf_a_id, "missing-rev", commit=False)
        with pytest.raises(BaselineMutationError):
            service.bind_workflow_revision(baseline_a_id, wf_a_id, rev_b_id, commit=False)
        with pytest.raises(BaselineNotFoundError):
            service.bind_workflow_revision("bl-" + "0" * 16, wf_a_id, rev_a_id, commit=False)
        with pytest.raises(BaselineMutationError):
            service.bind_workflow_revision(
                baseline_a_id,
                wf_a_id,
                rev_a_id,
                expected_digest="0" * 64,
                commit=False,
            )
        with pytest.raises(BaselineAuthorizationError):
            service.bind_workflow_revision(
                baseline_a_id,
                wf_a_id,
                rev_a_id,
                owner_principal_id=owner_b.principal_id,
                commit=False,
            )
        with pytest.raises(BaselineAuthorizationError):
            service.bind_workflow_revision(
                baseline_b_id, wf_a_id, rev_a_id, commit=False
            )

        # Unowned baseline / legacy M2 record cannot form an authoritative binding.
        unowned_id, unowned_digest = _register(
            SessionFactory,
            owner_a,
            clarification_answers={"output_language": "French", "tone": "brief"},
        )
        unowned = db.query(RequirementBaselineModel).filter_by(baseline_id=unowned_id).one()
        unowned.owner_principal_id = None
        db.commit()
        with pytest.raises(BaselineAuthorizationError):
            service.bind_workflow_revision(unowned_id, wf_a_id, rev_a_id, commit=False)

        # Tampered canonical digest fails before persistence.
        row_a = db.query(RequirementBaselineModel).filter_by(baseline_id=baseline_a_id).one()
        original_requirements = row_a.requirements_json
        row_a.requirements_json = dict(original_requirements, tampered=True)
        db.commit()
        with pytest.raises(BaselineMutationError):
            service.bind_workflow_revision(baseline_a_id, wf_b_id, rev_b_id, commit=False)
        row_a.requirements_json = original_requirements
        db.commit()
        db.rollback()
        assert_no_extra_binding()

        # SQLite constraints reject orphan, cross-workflow, cross-baseline, and duplicate rows.
        binding_row = db.query(WorkflowBaselineBindingModel).one()
        base_values = {
            "id": "bad-bind",
            "workflow_id": wf_a_id,
            "revision_id": rev_a_id,
            "baseline_id": baseline_a_id,
            "baseline_digest": baseline_a_digest,
            "owner_principal_id": owner_a.principal_id,
            "bound_at": binding_row.bound_at,
        }

        def attempt_insert(**overrides):
            values = dict(base_values, **overrides)
            with pytest.raises(IntegrityError):
                db.execute(
                    text(
                        "INSERT INTO workflow_baseline_bindings "
                        "(id, workflow_id, revision_id, baseline_id, baseline_digest, owner_principal_id, bound_at) "
                        "VALUES (:id, :workflow_id, :revision_id, :baseline_id, :baseline_digest, :owner_principal_id, :bound_at)"
                    ),
                    values,
                )
                db.commit()
            db.rollback()

        attempt_insert(id="bad-wf", workflow_id="missing-wf")
        attempt_insert(id="bad-rev", revision_id="missing-rev")
        attempt_insert(id="bad-rev-pair", workflow_id=wf_a_id, revision_id=rev_b_id)
        attempt_insert(id="bad-baseline", baseline_id="bl-" + "9" * 16)
        attempt_insert(id="bad-duplicate", workflow_id=wf_a_id, revision_id=rev_a_id)
    engine.dispose()
