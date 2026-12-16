from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.security import get_current_principal
from app.database.migration_runner import run_migrations
from app.database.session import get_db
from app.main import create_app
from app.models.workflow import WorkflowExecutionModel
from app.services.member4_execution_adapter import _input_digest
from app.services.member4_execution_bindings import M1ExecutionReceiptStore
from app.services.repair.receipt_verification import ImmutableTestDefinition, TerminalReceiptAssertions
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.workflow_service import WorkflowService
from tests.test_member4_m1_integration import INPUT_OUTPUT_EDGES, INPUT_OUTPUT_NODES
from tests.test_receipt_verification import make_definition
from tests.test_security import _sign_jwt, supabase_auth_env


def test_authorized_echo_receipts_and_assertions_after_restart(tmp_path, supabase_auth_env):
    url = f"sqlite:///{(tmp_path / 'verified-echo.db').as_posix()}"
    run_migrations(target_url=url)
    key = supabase_auth_env["priv1"]
    owner_token, other_token = _sign_jwt(key, sub="echo-owner"), _sign_jwt(key, sub="echo-other")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}

    def client_for(engine):
        app = create_app()

        def use_disposable_db():
            with Session(engine) as db:
                yield db

        app.dependency_overrides[get_db] = use_disposable_db
        return TestClient(app)

    engine = create_engine(url)
    evidence = []
    with client_for(engine) as client:
        assert client.get("/api/v1/health").status_code == 200
        graph = {"name": "Verified echo", "nodes": INPUT_OUTPUT_NODES, "edges": INPUT_OUTPUT_EDGES}
        assert client.post("/api/v1/workflows", json=graph).status_code == 401
        saved = client.post("/api/v1/workflows", json=graph, headers=owner_headers)
        assert saved.status_code == 201
        wf = saved.json()
        workflow, revision = wf["id"], wf["active_revision_id"]
        route = f"/api/v1/workflows/{workflow}/executions"
        echo_inputs = (
            "ordinary echo",
            "\u0d2e\u0d32\u0d2f\u0d3e\u0d33\u0d02 \U0001f680",
            "Hello, AgentForge!",
            "\u0d28\u0d2e\u0d38\u0d4d\u0d15\u0d3e\u0d30\u0d02",
            "Hello \U0001f60a\U0001f680",
            "Hello \u0d15\u0d47\u0d30\u0d33\u0d02 \U0001f60a",
        )
        for index, value in enumerate(echo_inputs):
            inputs = {"in1": value}
            payload = {"workflow_revision_id": revision, "idempotency_key": f"echo-{index}", "inputs": inputs}
            result = client.post(route, json=payload, headers=owner_headers)
            assert result.status_code == 200, result.text
            receipt = result.json()["receipt"]
            assert receipt["output_result"]["result"] == value
            assert receipt["input_digest"] == _input_digest(inputs)
            assert len(receipt["node_logs"]) == 2
            assert receipt["metrics"]["nodes_executed"] == 2
            assert client.post(route, json=payload, headers=owner_headers).json()["execution_id"] == receipt["execution_id"]
            evidence.append((value, inputs, receipt["execution_id"]))
    engine.dispose()

    engine = create_engine(url)
    with client_for(engine) as client, Session(engine) as db:
        owner = get_current_principal(f"Bearer {owner_token}")
        other = get_current_principal(f"Bearer {other_token}")
        assertions = TerminalReceiptAssertions(
            M1ExecutionReceiptStore(WorkflowService(db), inputs={}), evidence_source="member4_engine",
        )
        for value, inputs, run_id in evidence:
            receipt_path = f"/api/v1/member4-executions/{run_id}/receipt"
            assert client.get(receipt_path, headers=owner_headers).status_code == 200
            assert client.get(receipt_path, headers=other_headers).status_code == 403
            scope = RecoveryScope(workflow_id=workflow, workflow_revision_id=revision, execution_run_id=run_id)
            for expected in (value, "incorrect"):
                template = make_definition("echo", "result", expected)
                case = template.case.model_copy(update={"sample_input": inputs})
                definition = ImmutableTestDefinition(template.reference, compute_test_definition_digest(case), case)
                assert assertions.evaluate(owner, scope, definition).passed is (expected == value)
                assert assertions.evaluate(other, scope, definition) is None
                assert assertions.evaluate(owner, scope.model_copy(update={"workflow_revision_id": "wrong"}), definition) is None
                assert assertions.evaluate(owner, scope.model_copy(update={"execution_run_id": "missing"}), definition) is None
            row = db.get(WorkflowExecutionModel, run_id)
            assert row.is_trusted is True
            assert row.execution_duration == row.metrics["total_duration_ms"] / 1000
            row.is_trusted = False
            db.commit()
            assert assertions.evaluate(owner, scope, definition) is None
    engine.dispose()
