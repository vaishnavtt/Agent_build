"""Member 1 authoritative baseline persistence, revision binding, and Member 3 reader tests."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models.requirement_baseline import (
    RequirementBaselineModel,
    WorkflowBaselineBindingModel,
)
from app.models.workflow import WorkflowModel, WorkflowRevisionModel
from app.schemas.workflow import (
    WorkflowCandidateRevisionCreate,
    WorkflowCreate,
    WorkflowUpdate,
)
from app.services.authorized_plan_reader import M1AuthorizedPlanReader
from app.services.requirement_baseline_service import (
    BaselineAuthorizationError,
    BaselineMutationError,
    RequirementBaselineService,
)
from app.schemas.canonical_workflow import RequirementsBaselineReference
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.workflow_service import (
    RevisionConflictError,
    RevisionEligibilityError,
    WorkflowService,
    canonical_graph_digest,
)
from tests.conftest import make_test_principal


def _setup_file_db(tmp_path, name: str = "baselines.db"):
    db_file = tmp_path / name
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return db_url, engine, SessionFactory


def _offline_plan():
    plan = RequirementAnalysisService().analyze_requirements(
        "Translate the supplied Malayalam product reviews into English summaries and flag toxic reviews.",
        {"output_language": "English"},
        offline=True,
    )
    return plan


def _plan_pieces(plan):
    data = plan.model_dump(mode="json")
    return dict(
        original_text=data.get("original_text") or data.get("project_objective") or "",
        project_objective=data.get("project_objective") or "",
        clarification_answers=data.get("clarification_answers") or {},
        requirements=data.get("requirements") or {},
        acceptance_criteria=data.get("acceptance_criteria") or [],
        edge_cases=data.get("edge_cases") or [],
        test_scenarios=data.get("test_scenarios") or [],
        plan_snapshot=data,
    )


def _register(SessionFactory, plan, principal=None, **overrides):
    pieces = _plan_pieces(plan)
    pieces.update(overrides)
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


def test_authorized_baseline_registration_and_ownership(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "register.db")
    owner = make_test_principal("base-owner")
    other = make_test_principal("base-other")
    plan = _offline_plan()

    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)

    # Idempotent re-registration by the verified owner returns the same identity.
    again_id, again_digest = _register(SessionFactory, plan, principal=owner)
    assert (again_id, again_digest) == (baseline_id, baseline_digest)

    with SessionFactory() as db:
        row = db.query(RequirementBaselineModel).filter_by(baseline_id=baseline_id).one()
        assert row.owner_principal_id == owner.principal_id
        assert row.plan_snapshot_json.get("baseline_id") == baseline_id

        # Unauthenticated or untrusted registration is denied.
        with pytest.raises(BaselineAuthorizationError):
            RequirementBaselineService(db).register_baseline(
                original_text="x", project_objective="x",
                clarification_answers={}, requirements={},
                acceptance_criteria=[], edge_cases=[], test_scenarios=[],
            )

    # Another verified principal cannot take over the immutable baseline.
    with SessionFactory() as db:
        pieces = _plan_pieces(plan)
        with pytest.raises(BaselineAuthorizationError):
            RequirementBaselineService(db).register_baseline(
                original_text=pieces["original_text"],
                project_objective=pieces["project_objective"],
                clarification_answers=pieces["clarification_answers"],
                requirements=pieces["requirements"],
                acceptance_criteria=pieces["acceptance_criteria"],
                edge_cases=pieces["edge_cases"],
                test_scenarios=pieces["test_scenarios"],
                plan_snapshot=pieces["plan_snapshot"],
                principal=other,
            )

    # Member 2 parity: identity assertion rejects stale digests.
    with SessionFactory() as db:
        with pytest.raises(BaselineMutationError):
            RequirementBaselineService(db).assert_immutable_identity(baseline_id, "0" * 64)
    engine.dispose()


def test_owner_scoped_lookup_digest_and_tamper_failures(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "lookup.db")
    owner = make_test_principal("base-owner")
    intruder = make_test_principal("base-intruder")
    plan = _offline_plan()
    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)

    with SessionFactory() as db:
        svc = RequirementBaselineService(db)
        found = svc.authoritative_baseline_lookup(
            baseline_id=baseline_id, baseline_digest=baseline_digest, principal=owner
        )
        assert found is not None and found.baseline_id == baseline_id
        assert found.original_text and found.project_objective
        assert found.clarification_answers == (plan.clarification_answers or {})
        assert found.requirements

        # Preservation of acceptance criteria and test definitions is proven on an
        # augmented baseline registered with explicit criteria/scenarios.
        pieces = _plan_pieces(plan)
        criteria_payload = [
            {
                "id": "AC1",
                "criterion_id": "AC1",
                "requirement_id": "REQ-01",
                "criteria": "Summaries are written in English",
                "assertion": "Summaries are written in English",
                "pass_condition": "output_language == 'English'",
            }
        ]
        scenario_payload = [
            {
                "test_id": "TS1",
                "requirement_id": "AC1",
                "test_description": "Translate a Malayalam review",
                "test_input": {"review": "α┤¿α┤▓α╡ìα┤▓ α┤ëα┤▓α╡ìα┤¬α┤¿α╡ìα┤¿α┤é"},
                "expected_output": "English summary",
                "pass_fail_condition": "summary_language == 'English'",
            }
        ]
        with SessionFactory() as db:
            augmented = RequirementBaselineService(db).register_baseline(
                original_text=pieces["original_text"],
                project_objective=pieces["project_objective"],
                clarification_answers=pieces["clarification_answers"],
                requirements=pieces["requirements"],
                acceptance_criteria=criteria_payload,
                edge_cases=pieces["edge_cases"],
                test_scenarios=scenario_payload,
                principal=owner,
            )
            preserved = RequirementBaselineService(db).authoritative_baseline_lookup(
                baseline_id=augmented.baseline_id,
                baseline_digest=augmented.baseline_digest,
                principal=owner,
            )
            assert [c.criterion_id for c in preserved.acceptance_criteria] == ["AC1"]
            assert [t.test_id for t in preserved.test_scenarios] == ["TS1"]

        # Cross-user access is denied.
        with pytest.raises(BaselineAuthorizationError):
            svc.authoritative_baseline_lookup(
                baseline_id=baseline_id, baseline_digest=baseline_digest, principal=intruder
            )

        # Unauthenticated lookup without a trusted service context is denied.
        with pytest.raises(BaselineAuthorizationError):
            svc.authoritative_baseline_lookup(
                baseline_id=baseline_id, baseline_digest=baseline_digest
            )

        # Unknown ids, malformed references, and digest mismatches fail closed.
        assert svc.authoritative_baseline_lookup(
            baseline_id="bl-" + "a" * 16, baseline_digest=baseline_digest, principal=owner
        ) is None
        assert svc.authoritative_baseline_lookup(
            baseline_id="not-a-baseline", baseline_digest=baseline_digest, principal=owner
        ) is None
        assert svc.authoritative_baseline_lookup(
            baseline_id=baseline_id, baseline_digest="b" * 64, principal=owner
        ) is None

        # A tampered persisted record fails independent digest verification.
        row = db.query(RequirementBaselineModel).filter_by(baseline_id=baseline_id).one()
        stored_requirements = row.requirements_json
        row.requirements_json = dict(stored_requirements, tampered=True)
        db.commit()
        assert svc.authoritative_baseline_lookup(
            baseline_id=baseline_id, baseline_digest=baseline_digest, principal=owner
        ) is None
        row.requirements_json = stored_requirements
        db.commit()
        assert svc.authoritative_baseline_lookup(
            baseline_id=baseline_id, baseline_digest=baseline_digest, principal=owner
        ) is not None
    engine.dispose()


def test_atomic_baseline_revision_binding_across_create_update_candidate(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "binding.db")
    owner = make_test_principal("base-owner")
    plan = _offline_plan()
    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)

    with SessionFactory() as db:
        svc = WorkflowService(db)
        wf = svc.create_workflow(
            WorkflowCreate(
                name="Baseline WF",
                nodes=[{"id": "n1", "type": "Input"}],
                edges=[],
                requirements_baseline=RequirementsBaselineReference(
                    baseline_id=baseline_id,
                    baseline_digest=baseline_digest,
                ),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        wf_id = wf.id
        rev1_id = wf.active_revision_id

        rev1 = svc.get_revision(wf_id, rev1_id)
        assert rev1.baseline_id == baseline_id and rev1.baseline_digest == baseline_digest
        assert rev1.requirements_baseline == {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        }
        assert rev1.snapshot["metadata"]["requirements_baseline"] == {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        }
        assert rev1.graph_digest == canonical_graph_digest(rev1.snapshot)
        assert svc.verify_revision_graph_digest(rev1) == rev1.graph_digest

        binding = (
            db.query(WorkflowBaselineBindingModel)
            .filter_by(workflow_id=wf_id, revision_id=rev1_id)
            .one()
        )
        assert binding.baseline_id == baseline_id

        # Ordinary revision updates inherit the baseline binding atomically.
        svc.update_workflow(
            wf_id,
            WorkflowUpdate(name="Baseline WF v2"),
            modifier_id=owner.principal_id,
            principal=owner,
        )
        rev2_id = db.query(WorkflowModel).filter_by(id=wf_id).one().active_revision_id
        rev2 = svc.get_revision(wf_id, rev2_id)
        assert rev2.baseline_id == baseline_id and rev2.baseline_digest == baseline_digest
        assert rev2.snapshot["metadata"]["requirements_baseline"]["baseline_id"] == baseline_id
        assert (
            db.query(WorkflowBaselineBindingModel)
            .filter_by(workflow_id=wf_id, revision_id=rev2_id)
            .one()
            .baseline_digest
            == baseline_digest
        )

        # Silent baseline replacement during an ordinary update is not possible
        # because WorkflowUpdate carries no baseline fields (baseline is immutable).
        # Verify that supplying a requirements_baseline on a candidate with a
        # different pair is still rejected (must come after cand_snap is built below).

        # Candidate revisions inherit the authoritative baseline binding.
        cand_snap = dict(rev2.snapshot)
        cand_snap["nodes"] = list(cand_snap["nodes"]) + [{"id": "n2", "type": "Output"}]
        candidate = svc.register_candidate_revision(
            wf_id,
            WorkflowCandidateRevisionCreate(
                snapshot=cand_snap,
                expected_graph_digest=canonical_graph_digest(cand_snap),
                source_revision_id=rev2_id,
            ),
            principal=owner,
        )
        assert candidate.baseline_id == baseline_id
        assert candidate.requirements_baseline == {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        }
        assert (
            RequirementBaselineService(db).get_revision_bound_pair(wf_id, candidate.id)
            == (baseline_id, baseline_digest)
        )

        # Supplying a conflicting baseline pair on candidate registration is rejected.
        with pytest.raises(RevisionEligibilityError):
            svc.register_candidate_revision(
                wf_id,
                WorkflowCandidateRevisionCreate(
                    snapshot=cand_snap,
                    expected_graph_digest=canonical_graph_digest(cand_snap),
                    source_revision_id=rev2_id,
                    requirements_baseline=RequirementsBaselineReference(
                        baseline_id="bl-" + "c" * 16,
                        baseline_digest="d" * 64,
                    ),
                ),
                principal=owner,
            )

        # An unregistered baseline pair keeps optional-baseline behavior:
        # creation succeeds, the identity is advisory metadata only, and no
        # authoritative binding or revision columns are fabricated.
        ghost_pair = {"baseline_id": "bl-" + "9" * 16, "baseline_digest": "8" * 64}
        ghost = svc.create_workflow(
            WorkflowCreate(
                name="Ghost Baseline WF",
                nodes=[{"id": "n1", "type": "Input"}],
                edges=[],
                requirements_baseline=RequirementsBaselineReference(**ghost_pair),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        ghost_rev = svc.get_revision(ghost.id, ghost.active_revision_id)
        assert ghost_rev.baseline_id is None and ghost_rev.baseline_digest is None
        assert ghost_rev.requirements_baseline == ghost_pair
        assert ghost_rev.snapshot["metadata"]["requirements_baseline"] == ghost_pair
        assert db.query(WorkflowBaselineBindingModel).filter_by(workflow_id=ghost.id).count() == 0
        assert svc._revision_baseline_pair(ghost.id, ghost.active_revision_id) is None

        # A genuinely registered baseline still verifies its digest and owner.
        with pytest.raises(RevisionEligibilityError):
            svc.create_workflow(
                WorkflowCreate(
                    name="Bad Digest WF",
                    nodes=[{"id": "n1", "type": "Input"}],
                    edges=[],
                    requirements_baseline=RequirementsBaselineReference(
                        baseline_id=baseline_id,
                        baseline_digest="0" * 64,
                    ),
                ),
                creator_id=owner.principal_id,
                principal=owner,
            )
        intruder = make_test_principal("base-intruder")
        with pytest.raises(Exception) as denied:
            svc.create_workflow(
                WorkflowCreate(
                    name="Foreign Baseline WF",
                    nodes=[{"id": "n1", "type": "Input"}],
                    edges=[],
                    requirements_baseline=RequirementsBaselineReference(
                        baseline_id=baseline_id,
                        baseline_digest=baseline_digest,
                    ),
                ),
                creator_id=intruder.principal_id,
                principal=intruder,
            )
        assert getattr(denied.value, "status_code", None) == 403
    engine.dispose()


def test_restore_inherits_authoritative_baseline_binding(tmp_path):
    """Restoring a verified revision must preserve its authoritative baseline binding."""
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "restore_binding.db")
    owner = make_test_principal("base-owner")
    plan = _offline_plan()
    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)

    with SessionFactory() as db:
        from app.schemas.workflow import WorkflowExecutionCreate

        svc = WorkflowService(db)
        wf = svc.create_workflow(
            WorkflowCreate(
                name="Restore Baseline WF",
                nodes=[{"id": "n1", "type": "Input"}],
                edges=[],
                requirements_baseline=RequirementsBaselineReference(
                    baseline_id=baseline_id,
                    baseline_digest=baseline_digest,
                ),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        wf_id = wf.id
        rev1_id = wf.active_revision_id
        passing = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf_id, revision_id=rev1_id, status="COMPLETED"
            ),
            trusted_runner=True,
        )
        svc.promote_revision(
            wf_id,
            rev1_id,
            expected_active_revision_id=rev1_id,
            execution_id=passing.id,
        )
        svc.update_workflow(
            wf_id,
            WorkflowUpdate(name="Restore Baseline WF v2"),
            modifier_id=owner.principal_id,
            principal=owner,
        )
        db.expire_all()
        rev2_id = svc.get_workflow(wf_id).active_revision_id

        restored = svc.restore_revision(
            wf_id,
            rev1_id,
            modifier_id=owner.principal_id,
            expected_active_revision_id=rev2_id,
        )
        assert restored.baseline_id == baseline_id
        assert restored.baseline_digest == baseline_digest
        assert restored.requirements_baseline == {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        }
        assert (
            RequirementBaselineService(db).get_revision_bound_pair(wf_id, restored.id)
            == (baseline_id, baseline_digest)
        )
    engine.dispose()


def test_authorized_plan_reader_restart_cross_user_and_m3_contract(tmp_path):
    db_url, engine, SessionFactory = _setup_file_db(tmp_path, "reader.db")
    owner = make_test_principal("base-owner")
    intruder = make_test_principal("base-intruder")
    plan = _offline_plan()
    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)

    request = SimpleNamespace(
        state=SimpleNamespace(verified_principal=owner),
        headers={"Authorization": None},
    )
    reader = M1AuthorizedPlanReader(SessionFactory)

    approved = reader.read(request, baseline_id, baseline_digest)
    assert approved is not None
    assert approved.baseline_id == baseline_id
    assert approved.status == plan.status
    assert approved.project_objective == plan.project_objective

    # Exact Member 3 contract shape.
    assert callable(reader.read)
    import inspect

    parameters = list(inspect.signature(reader.read).parameters)
    assert parameters[:3] == ["request", "baseline_id", "baseline_digest"]

    # Digest mismatch, malformed pair, and unknown identity return None.
    assert reader.read(request, baseline_id, "0" * 64) is None
    assert reader.read(request, "bad-id", baseline_digest) is None
    assert reader.read(request, "bl-" + "7" * 16, baseline_digest) is None

    # Cross-user readback is denied with PermissionError.
    denied_request = SimpleNamespace(
        state=SimpleNamespace(verified_principal=intruder),
        headers={"Authorization": None},
    )
    with pytest.raises(PermissionError):
        reader.read(denied_request, baseline_id, baseline_digest)

    # Missing plan snapshot fails closed without mutating the baseline.
    with SessionFactory() as db:
        row = db.query(RequirementBaselineModel).filter_by(baseline_id=baseline_id).one()
        stored_snapshot = row.plan_snapshot_json
        row.plan_snapshot_json = {}
        db.commit()
    assert reader.read(request, baseline_id, baseline_digest) is None
    with SessionFactory() as db:
        db.query(RequirementBaselineModel).filter_by(baseline_id=baseline_id).update(
            {"plan_snapshot_json": stored_snapshot}
        )
        db.commit()
    engine.dispose()

    # Restart-safe readback through a fresh engine and session.
    eng2 = create_engine(db_url, connect_args={"check_same_thread": False})
    Session2 = sessionmaker(autocommit=False, autoflush=False, bind=eng2)
    restarted = M1AuthorizedPlanReader(Session2).read(request, baseline_id, baseline_digest)
    assert restarted is not None and restarted.baseline_id == baseline_id
    assert restarted.model_dump(mode="json") == plan.model_dump(mode="json")
    eng2.dispose()


def test_stale_revision_conflict_detection_deterministic(tmp_path):
    """Deterministically verify the optimistic-concurrency guard in update_workflow.

    The production guard is:
        UPDATE workflows SET active_revision_id=new_rev
        WHERE id=wf_id AND active_revision_id=<observed>

    When a concurrent writer advances the pointer between a caller's read and
    its conditional UPDATE, that UPDATE matches zero rows and the service raises
    RevisionConflictError.

    Two deterministic paths are exercised without relying on thread scheduling:

    Path 1 ΓÇö explicit pre-flight guard:
        Call update_workflow with expected_active_revision_id pointing to a
        revision that is already stale.  The service detects the mismatch in
        its pre-read check and raises RevisionConflictError immediately.

    Path 2 ΓÇö rows_updated==0 SQL guard:
        Monkeypatch get_workflow on a service instance to return a snapshot
        with an *old* active_revision_id, then commit the real pointer forward
        in a separate session before the patched service issues its conditional
        UPDATE.  The UPDATE matches zero rows and must raise RevisionConflictError.

    Path 3 ΓÇö sequential integrity:
        Two fully sequential updates must land exactly one active revision each
        and leave the database with the correct linear revision chain.

    NOTE ON SQLITE CONCURRENT TRANSACTIONS:
    SQLite WAL mode does not issue row-level write locks at transaction-start;
    it serializes at COMMIT time.  Two Python threads sharing a file-based
    engine may both read the same active_revision_id and both commit their
    conditional UPDATE before the other's commit is visible ΓÇö giving
    rows_updated==1 for both and no conflict signal.  The rows_updated==0 guard
    is fully reliable on PostgreSQL (advisory/row locks at transaction boundary)
    and partially reliable on SQLite only when the second writer's COMMIT follows
    the first's.  The production guarantee therefore requires a PostgreSQL
    integration test for true concurrent validation.  These tests cover the guard
    logic under deterministically coordinated access.
    """
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "conflict.db")
    owner = make_test_principal("base-owner")

    with SessionFactory() as db:
        wf = WorkflowService(db).create_workflow(
            WorkflowCreate(name="Guard WF", nodes=[{"id": "n1", "type": "Input"}], edges=[]),
            creator_id=owner.principal_id,
        )
        wf_id = wf.id
        rev1_id = wf.active_revision_id

    # ΓöÇΓöÇ Path 1: pre-flight guard ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
    with SessionFactory() as db:
        wf2 = WorkflowService(db).update_workflow(
            wf_id,
            WorkflowUpdate(name="Guard WF v2"),
            modifier_id=owner.principal_id,
            expected_active_revision_id=rev1_id,
        )
        rev2_id = wf2.active_revision_id

    # Supplying the stale rev1 must be rejected immediately.
    with SessionFactory() as db:
        with pytest.raises(RevisionConflictError):
            WorkflowService(db).update_workflow(
                wf_id,
                WorkflowUpdate(name="Guard WF stale"),
                modifier_id=owner.principal_id,
                expected_active_revision_id=rev1_id,
            )

    # ΓöÇΓöÇ Path 2: rows_updated==0 SQL guard ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
    # Simulate a concurrent commit by advancing the pointer in a separate
    # session while the patched service instance still holds the old snapshot.
    with SessionFactory() as db:
        svc = WorkflowService(db)
        real_get_workflow = svc.get_workflow

        # Capture the real workflow object so we can freeze the observed pointer.
        frozen_wf = real_get_workflow(wf_id)
        stale_rev_id = frozen_wf.active_revision_id  # currently rev2_id

        # Plant a fake old active_revision_id on the in-memory object so the
        # service's conditional UPDATE will search for stale_rev_id.
        frozen_wf.active_revision_id = rev1_id  # <- stale snapshot

        # Advance the pointer in the database to rev2_id from a separate session
        # (simulating the concurrent committer finishing before our UPDATE runs).
        with SessionFactory() as db2:
            from sqlalchemy import text as sa_text
            db2.execute(
                sa_text("UPDATE workflows SET active_revision_id=:v WHERE id=:w"),
                {"v": rev2_id, "w": wf_id},
            )
            db2.commit()

        # Now patch get_workflow to return the frozen stale snapshot.
        svc.get_workflow = lambda wf_id_arg, **kw: frozen_wf if wf_id_arg == wf_id else real_get_workflow(wf_id_arg, **kw)

        # The service will build a new revision, then:
        #   UPDATE workflows WHERE active_revision_id = rev1_id  (stale)
        # The database holds rev2_id ΓåÆ rows_updated == 0 ΓåÆ RevisionConflictError.
        with pytest.raises(RevisionConflictError):
            svc.update_workflow(
                wf_id,
                WorkflowUpdate(name="Guard WF concurrent"),
                modifier_id=owner.principal_id,
            )

    # ΓöÇΓöÇ Path 3: sequential integrity ΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇΓöÇ
    with SessionFactory() as db:
        WorkflowService(db).update_workflow(
            wf_id,
            WorkflowUpdate(name="Guard WF final"),
            modifier_id=owner.principal_id,
            expected_active_revision_id=rev2_id,
        )

    with SessionFactory() as db:
        revisions = (
            db.query(WorkflowRevisionModel)
            .filter_by(workflow_id=wf_id)
            .order_by(WorkflowRevisionModel.revision_number)
            .all()
        )
        numbers = [r.revision_number for r in revisions]
        assert numbers == list(range(1, len(numbers) + 1)), (
            "Revision numbers must be consecutive from 1."
        )
        active = [r for r in revisions if r.is_active]
        assert len(active) == 1, "Exactly one revision must be active."
        assert active[0].revision_number == max(numbers), (
            "The highest revision must be active."
        )

    engine.dispose()


def test_migration_009_baseline_storage_and_revision_columns(tmp_path):
    db_file = tmp_path / "mig009.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    tables = set(inspect(eng).get_table_names())
    assert {"requirement_baselines", "workflow_baseline_bindings"}.issubset(tables)
    baseline_cols = {c["name"] for c in inspect(eng).get_columns("requirement_baselines")}
    binding_cols = {c["name"] for c in inspect(eng).get_columns("workflow_baseline_bindings")}
    assert {"baseline_id", "baseline_digest", "plan_snapshot_json", "owner_principal_id"}.issubset(
        baseline_cols
    )
    assert {"workflow_id", "revision_id", "baseline_digest", "owner_principal_id"}.issubset(
        binding_cols
    )
    revision_cols = {c["name"] for c in inspect(eng).get_columns("workflow_revisions")}
    assert {"baseline_id", "baseline_digest"}.issubset(revision_cols)
    with eng.connect() as conn:
        head = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert head == "009_baseline_authoritative_binding"
    eng.dispose()

    # Downgrade removes only what 009 added; a pre-existing store is never destroyed.
    command.downgrade(cfg, "008_recovery_verification_bindings")
    eng2 = create_engine(db_url)
    tables_after = set(inspect(eng2).get_table_names())
    assert "requirement_baselines" not in tables_after
    revision_cols_after = {c["name"] for c in inspect(eng2).get_columns("workflow_revisions")}
    assert "baseline_id" not in revision_cols_after
    eng2.dispose()


def test_canonical_m2_digest_parity_and_metadata_reload(tmp_path):
    """M1 registration must match M2 canonical plan identity and survive reload."""
    db_url, engine, SessionFactory = _setup_file_db(tmp_path, "parity.db")
    owner = make_test_principal("base-owner")
    plan = _offline_plan()
    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)
    assert baseline_id == plan.baseline_id
    assert baseline_digest == plan.baseline_digest

    with SessionFactory() as db:
        wf = WorkflowService(db).create_workflow(
            WorkflowCreate(
                name="Parity WF",
                nodes=[{"id": "n1", "type": "Input"}],
                edges=[],
                requirements_baseline=RequirementsBaselineReference(
                    baseline_id=baseline_id, baseline_digest=baseline_digest
                ),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        wf_id, rev_id = wf.id, wf.active_revision_id
    engine.dispose()

    eng2 = create_engine(db_url, connect_args={"check_same_thread": False})
    Session2 = sessionmaker(autocommit=False, autoflush=False, bind=eng2)
    with Session2() as db:
        stored = WorkflowService(db).get_workflow(wf_id)
        expected = {"baseline_id": baseline_id, "baseline_digest": baseline_digest}
        assert stored.workflow_json["metadata"]["requirements_baseline"] == expected
        rev = db.query(WorkflowRevisionModel).filter_by(id=rev_id).one()
        assert rev.snapshot["metadata"]["requirements_baseline"] == expected
        assert (rev.baseline_id, rev.baseline_digest) == (baseline_id, baseline_digest)
    eng2.dispose()


def test_atomic_create_rolls_back_on_binding_failure(tmp_path, monkeypatch):
    """A failure while binding must leave no partial workflow, revision, or binding."""
    from sqlalchemy.exc import IntegrityError

    _url, engine, SessionFactory = _setup_file_db(tmp_path, "rollback.db")
    owner = make_test_principal("base-owner")
    plan = _offline_plan()
    baseline_id, baseline_digest = _register(SessionFactory, plan, principal=owner)

    def fail_bind(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("forced binding failure"))

    monkeypatch.setattr(
        RequirementBaselineService, "bind_revision_baseline_tx", fail_bind
    )
    with SessionFactory() as db:
        with pytest.raises(IntegrityError):
            WorkflowService(db).create_workflow(
                WorkflowCreate(
                    name="Rollback WF",
                    nodes=[{"id": "n1", "type": "Input"}],
                    edges=[],
                    requirements_baseline=RequirementsBaselineReference(
                        baseline_id=baseline_id, baseline_digest=baseline_digest
                    ),
                ),
                creator_id=owner.principal_id,
                principal=owner,
            )
    with SessionFactory() as db:
        assert db.query(WorkflowModel).count() == 0
        assert db.query(WorkflowRevisionModel).count() == 0
        assert db.query(WorkflowBaselineBindingModel).count() == 0
        assert db.query(RequirementBaselineModel).count() == 1
    engine.dispose()
