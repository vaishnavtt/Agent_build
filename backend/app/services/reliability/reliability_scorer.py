from typing import Dict, List, Optional

from app.schemas.reliability import (
    CategoryScoreDetail,
    ReliabilityCategory,
    ReliabilityScoreBreakdown,
    ScenarioResult,
)

CATEGORY_MAX_POINTS: Dict[ReliabilityCategory, float] = {
    "normal": 40.0,
    "robustness": 30.0,
    "edge": 30.0,
}

DEDUCTION_AMOUNTS = {
    "UNHANDLED_CRASH": 15.0,
    "TIMEOUT_VIOLATION": 10.0,
    "CORRUPTED_OUTPUT": 20.0,
}


class ReliabilityScorer:
    """Deterministic reliability scorer operating strictly on executed scenario results."""

    FORMULA_DESCRIPTION = (
        "Reliability Score = max(0, min(100, Normal(40) + Robustness(30) + Edge(30) - Deductions)). "
        "Each category is scored proportionally from completed scenarios that passed. "
        "Deductions: -15 per confirmed unhandled crash, -10 per timeout violation, -20 per corrupted output. "
        "A score is published only after every generated scenario has genuine PASSED or FAILED "
        "evidence; BLOCKED and NOT_RUN scenarios make the score incomplete and return None."
    )

    def score(
        self,
        results: List[ScenarioResult],
        *,
        require_validated_evidence: bool = False,
    ) -> ReliabilityScoreBreakdown:
        """Score terminal results, optionally requiring the controlled-path marker.

        The default keeps this small class usable as a deterministic formula
        calculator.  Reliability reports always opt in to the marker check so
        a caller-constructed ``ScenarioResult(status='PASSED')`` cannot turn
        into functional reliability evidence.
        """
        total_counts: Dict[ReliabilityCategory, int] = {"normal": 0, "robustness": 0, "edge": 0}
        completed_counts: Dict[ReliabilityCategory, int] = {"normal": 0, "robustness": 0, "edge": 0}
        passed_counts: Dict[ReliabilityCategory, int] = {"normal": 0, "robustness": 0, "edge": 0}
        failed_counts: Dict[ReliabilityCategory, int] = {"normal": 0, "robustness": 0, "edge": 0}
        blocked_counts: Dict[ReliabilityCategory, int] = {"normal": 0, "robustness": 0, "edge": 0}
        not_run_counts: Dict[ReliabilityCategory, int] = {"normal": 0, "robustness": 0, "edge": 0}

        unhandled_crashes = 0
        timeout_violations = 0
        corrupted_outputs = 0

        for res in results:
            cat = res.category
            total_counts[cat] += 1
            if res.status == "NOT_RUN":
                not_run_counts[cat] += 1
                continue
            if res.status == "BLOCKED":
                blocked_counts[cat] += 1
                continue
            if require_validated_evidence and not getattr(res, "_controlled_execution_evidence", False):
                # A terminal-looking status without Stage 2 validation is an
                # incomplete observation, not a completed execution.
                blocked_counts[cat] += 1
                continue

            completed_counts[cat] += 1
            if res.status == "PASSED":
                passed_counts[cat] += 1
            elif res.status == "FAILED":
                failed_counts[cat] += 1
                if res.critical_defect == "UNHANDLED_CRASH":
                    unhandled_crashes += 1
                elif res.critical_defect == "TIMEOUT_VIOLATION":
                    timeout_violations += 1
                elif res.critical_defect == "CORRUPTED_OUTPUT":
                    corrupted_outputs += 1

        total_executed = sum(completed_counts.values())

        category_details: Dict[ReliabilityCategory, CategoryScoreDetail] = {}
        earned_sum = 0.0

        for cat in ("normal", "robustness", "edge"):
            max_pts = CATEGORY_MAX_POINTS[cat]
            comp = completed_counts[cat]
            pas = passed_counts[cat]
            fail = failed_counts[cat]
            blocked = blocked_counts[cat]
            not_run = not_run_counts[cat]
            tot = total_counts[cat]

            if total_executed == 0 or comp == 0:
                earned: Optional[float] = None
            else:
                earned = round(max_pts * (pas / comp), 2)
                earned_sum += earned

            category_details[cat] = CategoryScoreDetail(
                completed=comp,
                passed=pas,
                failed=fail,
                blocked=blocked,
                not_run=not_run,
                total=tot,
                execution_coverage=round(comp / tot, 4) if tot else 1.0,
                max_points=max_pts,
                earned_points=earned,
            )

        total_deductions = (
            unhandled_crashes * DEDUCTION_AMOUNTS["UNHANDLED_CRASH"]
            + timeout_violations * DEDUCTION_AMOUNTS["TIMEOUT_VIOLATION"]
            + corrupted_outputs * DEDUCTION_AMOUNTS["CORRUPTED_OUTPUT"]
        )

        final_score: Optional[float] = None
        total_scenarios = sum(total_counts.values())
        is_complete = total_scenarios > 0 and total_executed == total_scenarios
        if is_complete:
            final_score = round(max(0.0, min(100.0, earned_sum - total_deductions)), 2)

        return ReliabilityScoreBreakdown(
            normal=category_details["normal"],
            robustness=category_details["robustness"],
            edge=category_details["edge"],
            unhandled_crashes=unhandled_crashes,
            timeout_violations=timeout_violations,
            corrupted_outputs=corrupted_outputs,
            total_deductions=total_deductions,
            final_score=final_score,
            execution_coverage=round(total_executed / total_scenarios, 4) if total_scenarios else 0.0,
            is_complete=is_complete,
            formula_description=self.FORMULA_DESCRIPTION,
        )
