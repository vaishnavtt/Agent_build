"""
Member 2 Final Shared Integration & Authorized Baseline Verification Tests.

Covers all Phase 6-10 integration requirements on integration/member2-fixes:
1. Official ready v1.1.0 plan & v1.0.0 baseline payload generation + canonical UTF-8 SHA-256 parity
2. Stable REQ-* and AC* ID preservation, constraints & exclusions
3. Contradiction & clarification blocking (status=needs_clarification, HTTP 422 on generation)
4. Fail-closed HTTP 503 when AuthorizedPlanReader/AuthorizedPlanSource is unconfigured
5. Agreed AuthorizedPlanSource.read(request, baseline_id, baseline_digest) integration with
   POST /api/v1/workflows/generate producing the exact two-node Echo (Input -> Output)
6. Repeat reads, restart-safe SQLite readback, unrelated-user denial (403), missing (404), tamper (409)
7. Member 5 & Member 6 original requirement & acceptance-criterion preservation without regeneration
"""

import copy
import json
import sqlite3
from types import SimpleNamespace
from typing import Optional

import jsonschema
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app.api.v1.endpoints.official_generation import AuthorizedPlanReader
from app.main import create_app
from app.schemas.requirement_analysis import (
    ExecutionPlanResponse,
    OriginalRequirementsBaselinePayload,
)
from app.services.baseline_payload import (
    AuthorizedPlanSource,
    BaselineMutationError,
    BaselineReferenceError,
    CanonicalSerializationError,
    Member1AuthorizedPlanAdapter,
    build_authoritative_registration_envelope,
    build_original_requirements_baseline_payload,
    canonical_json,
    compute_baseline_digests,
    compute_sha256,
    project_member5_structured_requirements,
    project_member6_original_requirements,
    to_member5_structured_requirements_input,
    to_member6_original_requirements,
    verify_authorized_plan_readback,
    verify_plan_digest_integrity,
)
from app.services.official_plan_assembly import analyze_offline
from app.services.repair.consumer_adapter import _baseline as m6_extract_canonical_baseline
from app.services.repair.diagnosis import OriginalRequirements as M6OriginalRequirements
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.workflow.generator import WorkflowGenerator
from tests.test_security import _sign_jwt, supabase_auth_env


ECHO_PROMPT = (
    "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
    "no LLM, no tools, no Human Approval, and no external effects."
)
CONTRADICTION_PROMPT = "Echo user text without LLM and also use LLM to summarize it."
AMBIGUOUS_PROMPT = "Build an AI workflow for us"


class SqliteBackedAuthorizedPlanSource:
    """
    Test harness simulating Member 1's persistent authoritative baseline store across restarts
    implementing the exact agreed AuthorizedPlanSource / AuthorizedPlanReader protocol.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_baselines (
                baseline_id TEXT PRIMARY KEY,
                baseline_digest TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                plan_json TEXT NOT NULL
            )
            """
        )
        conn.commit()
        conn.close()

    def register(self, plan: ExecutionPlanResponse, owner_id: str) -> dict:
        envelope = build_authoritative_registration_envelope(plan)
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT OR REPLACE INTO auth_baselines (baseline_id, baseline_digest, owner_id, plan_json) VALUES (?, ?, ?, ?)",
            (
                envelope["baseline_id"],
                envelope["baseline_digest"],
                owner_id,
                json.dumps(envelope["plan_snapshot"], sort_keys=True),
            ),
        )
        conn.commit()
        conn.close()
        return envelope

    def read(self, request: Request, baseline_id: str, baseline_digest: str) -> Optional[ExecutionPlanResponse]:
        principal = request.state.verified_principal.subject
        conn = sqlite3.connect(self.db_path)
        row = conn.execute(
            "SELECT baseline_digest, owner_id, plan_json FROM auth_baselines WHERE baseline_id = ?",
            (baseline_id,),
        ).fetchone()
        conn.close()
        if not row:
            return None
        stored_digest, owner_id, plan_json = row
        if principal != owner_id:
            raise PermissionError("Unauthorized baseline principal.")
        if stored_digest != baseline_digest:
            raise PermissionError("Digest mismatch.")
        return ExecutionPlanResponse.model_validate(json.loads(plan_json))


class _SqliteTestRegistrar:
    """Explicit test-only registrar over the SQLite harness (isolated injection, never automatic)."""

    def __init__(self, source: SqliteBackedAuthorizedPlanSource, owner_id: str):
        self._source = source
        self._owner_id = owner_id

    def register(self, envelope: dict) -> dict:
        conn = sqlite3.connect(self._source.db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO auth_baselines (baseline_id, baseline_digest, owner_id, plan_json) VALUES (?, ?, ?, ?)",
                (
                    envelope["baseline_id"],
                    envelope["baseline_digest"],
                    self._owner_id,
                    json.dumps(envelope["plan_snapshot"], sort_keys=True),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "baseline_id": envelope["baseline_id"],
            "baseline_digest": envelope["baseline_digest"],
        }


class _ReceiptOnlyTestRegistrar:
    """Explicit test-only registrar for readback-hardening tests (no persistence claims)."""

    def register(self, envelope: dict) -> dict:
        return {
            "baseline_id": envelope["baseline_id"],
            "baseline_digest": envelope["baseline_digest"],
        }


def test_1_official_ready_echo_plan_ids_exclusions_and_v1_payload():
    plan = analyze_offline(ECHO_PROMPT)
    assert plan.schema_version == "1.1.0"
    assert plan.contract_version == "1.1.0"
    assert plan.status == "ready"
    assert plan.plan_state == "ready"
    assert plan.is_valid is True
    assert plan.source_mode == "deterministic_fallback"
    assert [t.component for t in plan.tasks] == ["Input", "Output"]
    assert [(c.source, c.target, c.source_handle, c.target_handle) for c in plan.connections] == [
        ("T1", "T2", "output", "input")
    ]
    assert plan.tasks[1].config["outputFormat"] == "raw_text"

    req_ids = [r.requirement_id for r in plan.requirements.requirement_records]
    ac_ids = [ac.criterion_id or ac.id for ac in plan.acceptance_criteria]
    assert req_ids == ["REQ-01", "REQ-02"]
    assert ac_ids == ["AC1", "AC2"]
    assert all(ac.requirement_id in req_ids for ac in plan.acceptance_criteria)

    verified = verify_plan_digest_integrity(plan)
    assert verified["baseline_id"] == plan.baseline_id
    assert verified["baseline_digest"] == plan.baseline_digest

    baseline_v1 = build_original_requirements_baseline_payload(plan, authority="member1_authoritative")
    assert baseline_v1.baseline_schema_version == "1.0.0"
    assert baseline_v1.execution_plan_schema_version == "1.1.0"
    assert baseline_v1.baseline_id == plan.baseline_id
    assert baseline_v1.baseline_digest == plan.baseline_digest
    assert set(["llm", "document_reader", "human_approval", "tools"]).issubset(
        set(baseline_v1.original_requirements.exclusions)
    )
    jsonschema.validate(instance=baseline_v1.model_dump(), schema=OriginalRequirementsBaselinePayload.model_json_schema())


def test_2_canonical_sha256_determinism_and_tamper_rejection():
    a = {"z": [1, 2], "a": "café"}
    b = {"a": "café", "z": [1, 2]}
    assert canonical_json(a) == canonical_json(b)
    assert compute_sha256(a) == compute_sha256(b)

    with pytest.raises(CanonicalSerializationError):
        canonical_json({"nan": float("nan")})
    with pytest.raises(CanonicalSerializationError):
        canonical_json({1: "bad_key"})

    plan = analyze_offline(ECHO_PROMPT).model_dump(mode="json")
    tampered = copy.deepcopy(plan)
    tampered["original_text"] = "Tampered requirement"
    with pytest.raises(BaselineMutationError):
        verify_plan_digest_integrity(tampered)


def test_3_contradictions_and_clarifications_blocked_from_generation_and_registration():
    contradiction = analyze_offline(CONTRADICTION_PROMPT)
    assert contradiction.status == "needs_clarification"
    assert contradiction.plan_state == "needs_clarification"
    assert contradiction.is_valid is False
    assert contradiction.tasks == []
    assert contradiction.connections == []
    assert len(contradiction.contradictions) >= 1

    ambiguous = analyze_offline(AMBIGUOUS_PROMPT)
    assert ambiguous.status == "needs_clarification"
    assert ambiguous.tasks == []

    for blocked_plan in (contradiction, ambiguous):
        with pytest.raises(BaselineReferenceError):
            build_authoritative_registration_envelope(blocked_plan)

    with TestClient(create_app()) as client:
        for blocked_plan in (contradiction, ambiguous):
            resp = client.post("/api/v1/workflows/generate", json=blocked_plan.model_dump(mode="json"))
            assert resp.status_code == 422

        # Ready plan WITHOUT configured reader fails closed with 503
        ready = analyze_offline(ECHO_PROMPT)
        fail_closed = client.post("/api/v1/workflows/generate", json=ready.model_dump(mode="json"))
        assert fail_closed.status_code == 503
        assert fail_closed.json()["detail"]["code"] == "BASELINE_VERIFICATION_UNAVAILABLE"


def test_4_authorized_plan_source_end_to_end_echo_repeat_restart_and_denial(tmp_path, supabase_auth_env):
    db_file = str(tmp_path / "m1_authoritative_sim.db")
    plan = analyze_offline(ECHO_PROMPT)
    plan_json = plan.model_dump(mode="json")

    reader_boot1 = SqliteBackedAuthorizedPlanSource(db_file)
    assert isinstance(reader_boot1, AuthorizedPlanSource)
    envelope = reader_boot1.register(plan, owner_id="alice")
    assert envelope["baseline_id"] == plan.baseline_id
    assert envelope["baseline_digest"] == plan.baseline_digest

    # Boot 1: Authorized generation, repeat reads, and denials
    # Explicit test-provider injection is intentional here; automatic startup acceptance is separate.
    app1 = create_app(
        authorized_plan_reader=reader_boot1,
        authorized_baseline_registrar=_SqliteTestRegistrar(reader_boot1, owner_id="alice"),
    )
    with TestClient(app1) as client1:
        assert callable(getattr(client1.app.state.authorized_plan_reader, "read", None))

        unauthenticated = client1.post(
            "/api/v1/workflows/generate", json=plan_json, headers={"X-Principal-ID": "alice"}
        )
        assert unauthenticated.status_code == 401

        # Authorized principal generates 2-node Input -> Output workflow
        res1 = client1.post("/api/v1/workflows/generate", json=plan_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert res1.status_code == 201
        wf1 = res1.json()
        assert [n["type"] for n in wf1["nodes"]] == ["Input", "Output"]
        assert wf1["nodes"][1]["config"]["outputFormat"] == "raw_text"
        assert [(e["sourceHandle"], e["targetHandle"]) for e in wf1["edges"]] == [("output", "input")]
        assert wf1["requirements_baseline"] == {
            "baseline_id": plan.baseline_id,
            "baseline_digest": plan.baseline_digest,
        }

        # Repeat read consistency
        res2 = client1.post("/api/v1/workflows/generate", json=plan_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert res2.status_code == 201
        wf2 = res2.json()
        assert [n["type"] for n in wf2["nodes"]] == ["Input", "Output"]
        assert wf2["requirements_baseline"] == wf1["requirements_baseline"]

        # Unrelated user denied -> 403
        denied = client1.post("/api/v1/workflows/generate", json=plan_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="bob")})
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "PLAN_ACCESS_DENIED"

        wrong_digest = {**plan_json, "baseline_digest": "0" * 64}
        alice = {"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")}
        assert client1.post("/api/v1/workflows/generate", json=wrong_digest, headers=alice).status_code == 403
        listing = client1.get("/api/v1/workflows", headers=alice)
        assert listing.status_code == 200
        assert listing.json() == []

        # Tampered plan payload with registered baseline_id -> 409 mismatch
        tampered_plan = copy.deepcopy(plan_json)
        tampered_plan["original_text"] = "Silent override attempt"
        mismatch = client1.post("/api/v1/workflows/generate", json=tampered_plan, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert mismatch.status_code == 409

        # Unknown baseline_id -> 404
        missing_plan = copy.deepcopy(plan_json)
        missing_plan["baseline_id"] = "bl-ffffffffffffffff"
        missing = client1.post("/api/v1/workflows/generate", json=missing_plan, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert missing.status_code == 404

    # Boot 2 (simulated process restart using fresh FastAPI app and fresh reader over persisted SQLite DB)
    reader_boot2 = SqliteBackedAuthorizedPlanSource(db_file)
    app2 = create_app(
        authorized_plan_reader=reader_boot2,
        authorized_baseline_registrar=_SqliteTestRegistrar(reader_boot2, owner_id="alice"),
    )
    with TestClient(app2) as client2:
        readback = reader_boot2.read(
            SimpleNamespace(state=SimpleNamespace(verified_principal=SimpleNamespace(subject="alice"))),
            plan.baseline_id,
            plan.baseline_digest,
        )
        verified_readback = verify_authorized_plan_readback(plan, readback)
        assert verified_readback.model_dump(mode="json") == plan_json

        res_restart = client2.post("/api/v1/workflows/generate", json=plan_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert res_restart.status_code == 201
        assert res_restart.json()["requirements_baseline"] == wf1["requirements_baseline"]

        # Unrelated user still denied after restart
        assert client2.post("/api/v1/workflows/generate", json=plan_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="eve")}).status_code == 403


def test_5_member5_and_member6_criteria_preservation_without_regeneration():
    plan = analyze_offline(
        "Filter uploaded CSV rows where amount > 120 and require human approval before returning results."
    )
    assert plan.status == "ready"
    orig_req_ids = [r.requirement_id for r in plan.requirements.requirement_records]
    orig_ac_ids = [ac.criterion_id or ac.id for ac in plan.acceptance_criteria]

    # Member 5 projection
    m5_input = project_member5_structured_requirements(plan)
    assert m5_input["baseline_id"] == plan.baseline_id
    assert m5_input["baseline_digest"] == plan.baseline_digest
    assert [r["requirement_id"] for r in m5_input["requirements"]["requirement_records"]] == orig_req_ids
    assert [ac.get("criterion_id") or ac.get("id") for ac in m5_input["acceptance_criteria"]] == orig_ac_ids

    # Member 6 projection
    m6_orig = project_member6_original_requirements(plan)
    assert m6_orig.baseline_id == plan.baseline_id
    assert m6_orig.baseline_digest == plan.baseline_digest
    assert m6_orig.description == plan.original_text
    assert [c.criterion_id for c in m6_orig.acceptance_criteria] == orig_ac_ids


def test_6_default_offline_false_preserves_mocked_gemini_and_legacy_route_profile():
    # Ensure default RequirementAnalysisService.analyze_requirements() reaches mocked Gemini when offline=False
    svc = RequirementAnalysisService()
    mocked_payload = {
        "project_objective": "Summarize text via mocked Gemini",
        "inputs": ["text"],
        "processing": ["Summarize"],
        "outputs": ["summary"],
        "tasks": [
            {"task_id": "T1", "task_name": "In", "component": "Input", "dependencies": [], "input": "text", "expected_output": "text"},
            {"task_id": "T2", "task_name": "LLM", "component": "LLM", "dependencies": ["T1"], "input": "text", "expected_output": "summary"},
            {"task_id": "T3", "task_name": "Out", "component": "Output", "dependencies": ["T2"], "input": "summary", "expected_output": "summary"},
        ],
    }
    import unittest.mock as mock
    with mock.patch("app.services.requirement_analysis_service.call_gemini_json", return_value=mocked_payload) as m_gem:
        res = svc.analyze_requirements("Summarize pasted text concisely.")
        assert m_gem.called
        assert res.status == "ready"

    # Ensure assembly_routes=False keeps legacy route profile intact
    with TestClient(create_app(assembly_routes=False)) as client:
        assert "/api/v1/workflows/generate" not in client.get("/openapi.json").json()["paths"]


def test_7_real_m5_m6_models_and_m1_adapter_fail_closed():
    plan = analyze_offline(
        "Filter uploaded CSV rows where amount > 120 and require human approval before returning results."
    )
    v1_payload = build_original_requirements_baseline_payload(plan, authority="member1_authoritative")
    orig_ac_ids = [ac.criterion_id or ac.id for ac in plan.acceptance_criteria]
    orig_req_ids = [r.requirement_id for r in plan.requirements.requirement_records]

    # Real Member 5 StructuredRequirementsInput construction from both 1.1.0 plan & 1.0.0 baseline payload
    m5_from_plan = to_member5_structured_requirements_input(plan)
    m5_from_v1 = to_member5_structured_requirements_input(v1_payload)
    assert [ac.id for ac in m5_from_plan.acceptance_criteria] == orig_ac_ids
    assert [ac.id for ac in m5_from_v1.acceptance_criteria] == orig_ac_ids
    assert [r["requirement_id"] for r in m5_from_v1.requirements["requirement_records"]] == orig_req_ids

    # Real Member 6 OriginalRequirements dataclass + consumer_adapter._baseline verification
    m6_req = to_member6_original_requirements(plan)
    assert isinstance(m6_req, M6OriginalRequirements)
    assert m6_req.description == plan.original_text
    assert [c.criterion_id for c in m6_req.acceptance_criteria] == orig_ac_ids

    gen = WorkflowGenerator()
    canon_graph = gen.to_workflow_definition(
        gen.generate(
            {
                **plan.model_dump(mode="json"),
                "requirements_baseline": {"baseline_id": plan.baseline_id, "baseline_digest": plan.baseline_digest},
            },
            explicit_connections=[
                {
                    "id": c.id,
                    "source": c.source,
                    "target": c.target,
                    "sourceHandle": c.source_handle,
                    "targetHandle": c.target_handle,
                    "condition": c.condition,
                }
                for c in plan.connections
            ],
        )
    )
    assert m6_extract_canonical_baseline(canon_graph) == (plan.baseline_id, plan.baseline_digest)

    # Member1AuthorizedPlanAdapter fails closed when unconfigured (lookup_fn=None)
    unconfigured = Member1AuthorizedPlanAdapter(lookup_fn=None)
    assert isinstance(unconfigured, AuthorizedPlanSource)
    with pytest.raises(PermissionError):
        unconfigured.read(SimpleNamespace(headers={}), plan.baseline_id, plan.baseline_digest)

    # When wired to an authorized lookup, adapter enforces SHA-256 and identity integrity
    envelope = build_authoritative_registration_envelope(plan)
    wired = Member1AuthorizedPlanAdapter(lookup_fn=lambda req, bid, bdig: envelope)
    loaded = wired.read(SimpleNamespace(headers={"X-Principal-ID": "alice"}), plan.baseline_id, plan.baseline_digest)
    assert loaded.baseline_id == plan.baseline_id
    assert [ac.criterion_id or ac.id for ac in loaded.acceptance_criteria] == orig_ac_ids


from tests.test_security import _sign_jwt, supabase_auth_env


def test_8_real_common_app_db_save_and_missing_member1_baseline_gap(supabase_auth_env):
    """
    Exercise the real FastAPI app & SQLite DB on integration/assembly-dec10 to confirm:
    - Real /api/v1/workflows POST/GET/PUT save/reload works on nodes/edges
    - Member 1 authoritative /api/v1/baselines route and requirements_baseline persistence
      remain missing on integration/assembly-dec10 (explicit documented upstream blocker).
    """
    plan = analyze_offline(ECHO_PROMPT)
    gen = WorkflowGenerator()
    prepared_dict = {
        **plan.model_dump(mode="json"),
        "requirements_baseline": {"baseline_id": plan.baseline_id, "baseline_digest": plan.baseline_digest},
    }
    edges = [
        {
            "id": c.id,
            "source": c.source,
            "target": c.target,
            "sourceHandle": c.source_handle,
            "targetHandle": c.target_handle,
            "condition": c.condition,
        }
        for c in plan.connections
    ]
    dto = gen.generate(prepared_dict, explicit_connections=edges)
    rf = gen.to_react_flow(dto)
    canon = gen.to_workflow_definition(dto)
    assert dto.requirements_baseline.baseline_id == plan.baseline_id
    assert rf["requirements_baseline"]["baseline_digest"] == plan.baseline_digest
    assert canon["metadata"]["requirements_baseline"]["baseline_id"] == plan.baseline_id

    with TestClient(create_app()) as client:
        assert client.post("/api/v1/workflows", json={"name": "Anonymous"}).status_code == 401
        token = _sign_jwt(supabase_auth_env["priv1"])
        client.headers["Authorization"] = f"Bearer {token}"
        # Confirm the authoritative baseline routes are still unmounted.
        assert client.get(f"/api/v1/baselines/{plan.baseline_id}").status_code == 404
        assert client.post("/api/v1/workflows/generate", json=plan.model_dump(mode="json")).status_code == 503

        # Save Member 3 generated workflow via real POST /api/v1/workflows and reload
        saved = client.post("/api/v1/workflows", json=dto.model_dump(mode="json"))
        assert saved.status_code == 201
        wf = saved.json()
        reloaded = client.get(f"/api/v1/workflows/{wf['id']}").json()
        assert [n["type"] for n in reloaded["nodes"]] == ["Input", "Output"]
        # Documented M1 blocker: current assembly WorkflowRead omits requirements_baseline & revisions
        assert "requirements_baseline" not in reloaded
        assert client.delete(f"/api/v1/workflows/{wf['id']}").status_code in (200, 204)


def test_9_authorized_plan_adapter_hardening_rejects_corrupt_and_nonready_snapshots(monkeypatch, supabase_auth_env):
    """
    Verify Member1AuthorizedPlanAdapter.read fails closed on malformed, incomplete,
    non-ready, or tampered stored snapshots without masking genuine lookup DB outages,
    and ensures corrupted stored plans never reach official workflow generation.
    """
    ready_plan = analyze_offline(ECHO_PROMPT)
    ready_json = ready_plan.model_dump(mode="json")
    b_id = ready_plan.baseline_id
    b_digest = ready_plan.baseline_digest

    # 1. Valid ready plan succeeds and generates workflow (HTTP 201)
    # Explicit test-provider injection is intentional for adapter hardening; no automatic startup claims.
    app = create_app(authorized_baseline_registrar=_ReceiptOnlyTestRegistrar())
    app.state.authorized_plan_reader = Member1AuthorizedPlanAdapter(lookup_fn=lambda req, bid, bdig: ready_json)
    with TestClient(app) as client:
        ok = client.post("/api/v1/workflows/generate", json=ready_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert ok.status_code == 201

    # 11. Unconfigured reader on app.state still fails closed with HTTP 503
    unconf_app = create_app()
    with TestClient(unconf_app) as client:
        assert client.post("/api/v1/workflows/generate", json=ready_json).status_code == 503

    # 9. Cross-owner access preserved -> HTTP 403 PLAN_ACCESS_DENIED
    def deny_owner(req, bid, bdig):
        raise PermissionError("Cross-owner baseline access denied.")

    app.state.authorized_plan_reader = Member1AuthorizedPlanAdapter(lookup_fn=deny_owner)
    with TestClient(app) as client:
        res_403 = client.post("/api/v1/workflows/generate", json=ready_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="bob")})
        assert res_403.status_code == 403
        assert res_403.json()["detail"]["code"] == "PLAN_ACCESS_DENIED"

    # 10. Missing baseline preserved -> HTTP 404 AUTHORIZED_PLAN_NOT_FOUND
    app.state.authorized_plan_reader = Member1AuthorizedPlanAdapter(lookup_fn=lambda req, bid, bdig: None)
    with TestClient(app) as client:
        res_404 = client.post("/api/v1/workflows/generate", json=ready_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
        assert res_404.status_code == 404
        assert res_404.json()["detail"]["code"] == "AUTHORIZED_PLAN_NOT_FOUND"

    # 12. Genuine lookup / DB outage must NOT be masked as PermissionError
    def db_outage(req, bid, bdig):
        raise ConnectionError("Database connection lost")

    outage_adapter = Member1AuthorizedPlanAdapter(lookup_fn=db_outage)
    with pytest.raises(ConnectionError, match="Database connection lost"):
        outage_adapter.read(SimpleNamespace(headers={}), b_id, b_digest)

    # Corrupted, incomplete, non-ready, invalid-state, and digest-mismatched snapshots
    tampered_text = copy.deepcopy(ready_json)
    tampered_text["original_text"] = "Tampered requirement text"

    non_ready_status = copy.deepcopy(ready_json)
    non_ready_status["status"] = "needs_clarification"

    mismatched_plan_state = copy.deepcopy(ready_json)
    mismatched_plan_state["plan_state"] = "needs_clarification"

    none_plan_state = copy.deepcopy(ready_json)
    none_plan_state["plan_state"] = None

    invalid_flag = copy.deepcopy(ready_json)
    invalid_flag["is_valid"] = False

    contradictory_ready = copy.deepcopy(ready_json)
    contradictory_ready["contradictions"] = ["Contradictory instruction detected"]

    empty_tasks = copy.deepcopy(ready_json)
    empty_tasks["tasks"] = []

    wrong_schema = copy.deepcopy(ready_json)
    wrong_schema["schema_version"] = "1.0.0"

    wrong_digest = copy.deepcopy(ready_json)
    wrong_digest["baseline_digest"] = "0" * 64

    bad_snapshots = [
        "{{not-valid-json",
        {"plan_snapshot": "{{not-valid-json"},
        ["unexpected", "list"],
        12345,
        {},
        {"status": "ready"},
        {"project_objective": "Obj", "tasks": "not-a-list"},
        {"project_objective": "Obj", "is_valid": {"not": "bool"}},
        non_ready_status,
        mismatched_plan_state,
        none_plan_state,
        invalid_flag,
        contradictory_ready,
        empty_tasks,
        wrong_schema,
        wrong_digest,
        tampered_text,
    ]

    # Assert invalid stored snapshots NEVER reach official_generation.generate_verified_plan
    def fail_if_called(*args, **kwargs):
        pytest.fail("generate_verified_plan must never be invoked for invalid stored plans")

    monkeypatch.setattr("app.api.v1.endpoints.official_generation.generate_verified_plan", fail_if_called)

    with TestClient(app) as client:
        for bad in bad_snapshots:
            adapter = Member1AuthorizedPlanAdapter(lookup_fn=lambda req, bid, bdig, s=bad: s)
            with pytest.raises(PermissionError):
                adapter.read(SimpleNamespace(headers={"X-Principal-ID": "alice"}), b_id, b_digest)

            app.state.authorized_plan_reader = adapter
            resp = client.post("/api/v1/workflows/generate", json=ready_json, headers={"Authorization": "Bearer " + _sign_jwt(supabase_auth_env["priv1"], sub="alice")})
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "PLAN_ACCESS_DENIED"
