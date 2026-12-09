"""Check the published M6/M5 snapshot validation boundary.

On Python 3.10, set MEMBER6_PYTHON to an existing Python 3.11+ executable
with Pydantic v2. Both pinned Git objects must be present locally.
"""

import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

from app.services.workflow import create_simple_execution_workflow, workflow_modifier
from app.services.workflow.repair import apply_repair


REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLISHED_SOURCES = {
    "24c45aaa08e966d6f5b94f22200d0dcc905a4d18": (
        "backend/app/services/repair",
        "backend/app/schemas/repair.py",
    ),
    "bbc65b700a94a84adc251bf49f4cd108281d55cd": (
        "backend/app/services/validation",
        "backend/app/schemas/validation.py",
        "shared/node_definitions.json",
    ),
}


def test_published_member6_snapshot_bridge_validates_member3_candidate(tmp_path):
    interpreter = os.environ.get("MEMBER6_PYTHON")
    if not interpreter:
        if sys.version_info < (3, 11):
            pytest.skip("M6 uses StrEnum. Set MEMBER6_PYTHON to Python 3.11+ with Pydantic v2.")
        interpreter = sys.executable

    for revision, paths in PUBLISHED_SOURCES.items():
        source = subprocess.check_output(["git", "archive", revision, *paths], cwd=REPO_ROOT)
        with tarfile.open(fileobj=io.BytesIO(source)) as archive:
            for entry in archive:
                if entry.isfile():
                    target = tmp_path / entry.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.extractfile(entry).read())

    base = create_simple_execution_workflow()
    candidate = apply_repair(
        {
            "base_workflow": base,
            "provenance": "offline interoperability test",
            "approved_policy": {
                "operations": ["update_configs"],
                "config_fields": {"Input": ["required", "placeholder"]},
            },
            "update_configs": [{"node_id": base.nodes[0].id, "config": {"required": False}}],
        },
        workflow_modifier,
    )
    result = subprocess.run(
        [interpreter, "-I", "-B", "-c", """
import json
import sys
sys.path.insert(0, ".")
from app.schemas.repair import VerificationStatus
from app.services.repair.graph_policy import read_graph
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation
from app.services.validation.workflow_validator import WorkflowValidator

snapshot = WorkflowSnapshot("offline-workflow", "offline-candidate", sys.stdin.read())
graph = read_graph(snapshot)
assert graph["nodes"][0]["config"]["required"] is False
bridge = Member5StructuralValidation(WorkflowValidator())
assert bridge.check(snapshot) == VerificationStatus.PASSED

graph["edges"][0]["target"] = "missing-node"
invalid = WorkflowSnapshot(snapshot.workflow_id, "offline-invalid", json.dumps(graph))
assert bridge.check(invalid) == VerificationStatus.FAILED
assert read_graph(snapshot)["edges"][0]["target"] != "missing-node"
"""],
        cwd=tmp_path / "backend",
        input=candidate.model_dump_json(),
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
