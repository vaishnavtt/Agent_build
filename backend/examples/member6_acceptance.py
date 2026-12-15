"""Run existing production-preparation boundary tests without live providers."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


# IDs correspond to the production acceptance register. The pytest selectors
# cover available boundaries; the remaining checks require the actual providers.
GATES = (
    ("01", "Live identity and cross-user access", "security"),
    ("02", "Immutable original requirements", "member2_authoritative_integration"),
    ("03", "Baseline-bound generation", "member2_authoritative_integration"),
    ("04", "Canonical graph persistence", "requirements_baseline_graph_preservation"),
    ("05", "Authorized saved-revision execution", "provider_receipt_assertions"),
    ("06", "Trusted terminal receipts", "provider_receipt_assertions"),
    ("07", "Registered reliability case execution", "member4_registered_case_preflight"),
    ("08", "Immutable case-definition and input digests", "receipt_verification"),
    ("09", "Actual assertion evaluation", "provider_receipt_assertions"),
    ("10", "Durable receipt-bound assertion persistence", "receipt_verification"),
    ("11", "Trusted failure evidence consumption", "member6_evidence_preparation"),
    ("12", "Original snapshot preservation", "repair_recovery_graph"),
    ("13", "Safe candidate generation", "repair_planning"),
    ("14", "Isolated candidate execution", "member4_authorized_execution_adapter"),
    ("15", "Actual failed-case rerun", "receipt_verification"),
    ("16", "Previously passing regression rerun", "receipt_verification"),
    ("17", "Concurrent and restart-safe attempt ceiling", "repair_integration"),
    ("18", "Atomic verification-backed promotion", "repair_recovery_graph"),
    ("19", "Failed regression prevents promotion", "repair_recovery_graph"),
    ("20", "Rollback respects newer active revision", "repair_recovery_graph"),
    ("21", "Authorized durable repair history", "repair_graph_history"),
    ("22", "Browser end-to-end recovery", "repair_composition_preflight"),
)
PINS = {
    "MEMBER6_PREP_M4_BACKEND": "ef11b5cf04ee29edf4b1e5c55f1367513f031989",
    "MEMBER6_PREP_M5_BACKEND": "a114aee5c0e09ee0ca1f89d36e9758d4ad16d283",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="Print the evidence plan without running tests.")
    args = parser.parse_args()
    for gate, name, suite in GATES:
        print(f"{gate} {name} | tests/test_{suite}.py | production acceptance pending", flush=True)
    if args.list:
        return 0
    backend = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    for name, expected in PINS.items():
        directory = env.get(name)
        if not directory:
            print(f"Blocked: set {name} to the approved backend checkout.")
            return 2
        source = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=directory, text=True, capture_output=True, check=False,
        )
        changes = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=directory, text=True, capture_output=True, check=False,
        )
        if source.returncode or source.stdout.strip() != expected or changes.returncode or changes.stdout:
            print(f"Blocked: {name} must be a clean checkout of {expected}.")
            return 2
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_DIAGNOSIS_MODEL"):
        env[name] = " "
    suites = sorted({f"tests/test_{suite}.py" for _, _, suite in GATES})
    with TemporaryDirectory(prefix="agentforge-acceptance-") as directory:
        env["DATABASE_URL"] = f"sqlite:///{(Path(directory) / 'acceptance.db').as_posix()}"
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", *suites],
            cwd=backend, env=env, check=False,
        )
    if result.returncode != 0:
        print("Boundary tests failed. Production acceptance remains blocked.")
        return result.returncode
    print("Boundary suite finished. Production acceptance requires authoritative provider evidence.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
