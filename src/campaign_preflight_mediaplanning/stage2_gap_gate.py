import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

SRC_DIR = Path(__file__).resolve().parents[1]
PKG_DIR = Path(__file__).resolve().parent
for p in (str(SRC_DIR), str(PKG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from campaign_preflight_mediaplanning.stage2.email_drafter import (
    build_client_email_and_internal_tasks,
)
from campaign_preflight_mediaplanning.stage2.free_text_auditor import (
    run_constrained_free_text_audit,
)
from campaign_preflight_mediaplanning.stage2.rules_engine import (
    compute_days_to_launch,
    run_deterministic_rules,
)
from models.pipeline_models import get_normalization_model
from utils.llm_interface import BaseLLM
from utils.schema import CanonicalCampaignPlan, Finding, GateResult

DEFAULT_PROMPT_PATH = SRC_DIR / "prompts" / "stage2_free_text_audit.md"


def _compute_plan_hash(plan_json_bytes: bytes) -> str:
    canonical_obj = json.loads(plan_json_bytes.decode("utf-8"))
    canonical_str = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()[:12]


def run_stage2_gap_gate(
    plan_json_path: str | Path = "unified_campaign_plan.json",
    output_json_path: str | Path = "stage2_gap_report.json",
    prompt_path: str | Path = DEFAULT_PROMPT_PATH,
    as_of_date: Optional[str] = None,
    config_path: Optional[str | Path] = None,
    llm: Optional[BaseLLM] = None,
    skip_llm: bool = False,
) -> GateResult:
    plan_path = Path(plan_json_path)
    if not plan_path.exists():
        raise FileNotFoundError(f"Stage 1 output not found at '{plan_path}'.")

    eval_date = as_of_date or date.today().isoformat()
    raw_bytes = plan_path.read_bytes()
    plan_hash = _compute_plan_hash(raw_bytes)
    plan = CanonicalCampaignPlan.model_validate_json(raw_bytes.decode("utf-8"))

    # Preserve human 'waived' statuses and detect newly resolved IDs from any prior gate run on the same output path
    out_path = Path(output_json_path)
    prior_findings: Dict[str, Finding] = {}
    if out_path.exists():
        try:
            prev = GateResult.model_validate_json(out_path.read_text(encoding="utf-8"))
            if prev.io_number == plan.io_number and prev.client_name == plan.client_name:
                prior_findings = {f.id: f for f in prev.findings}
        except Exception:
            prior_findings = {}

    days_left = compute_days_to_launch(plan.start_date, eval_date)
    rule_findings = run_deterministic_rules(
        plan, as_of_date=eval_date, config_path=config_path
    )

    llm_findings: List[Finding] = []
    if not skip_llm:
        active_llm = llm or get_normalization_model()
        prompt_template = Path(prompt_path).read_text(encoding="utf-8")
        raw_llm_findings = run_constrained_free_text_audit(
            plan, prompt_template, active_llm, consensus_runs=2
        )
        # Enforce Stage 2 advisory guardrail: LLM findings can never silently block a line
        for lf in raw_llm_findings:
            lf.layer = "llm"
            lf.advisory = True
            if lf.level == "blocker":
                lf.level = "warning"
            if not lf.owner:
                lf.owner = "Account Management"
            if not lf.needed_by:
                lf.needed_by = plan.start_date or eval_date
            llm_findings.append(lf)

    all_findings = rule_findings + llm_findings

    # Re-apply human waivers from prior runs
    for f in all_findings:
        prev_f = prior_findings.get(f.id)
        if prev_f and prev_f.status == "waived":
            f.status = "waived"
            f.waived_by = prev_f.waived_by

    current_open_ids = {f.id for f in all_findings if f.status == "open"}
    newly_resolved = sorted(
        fid
        for fid, prev_f in prior_findings.items()
        if prev_f.status == "open" and fid not in current_open_ids
    )

    # Line-level gating: isolate blocked lines so ready lines can proceed (partial_hold)
    blocked_line_set = {
        f.line_id
        for f in all_findings
        if f.status == "open" and f.level == "blocker" and not f.advisory and f.line_id
    }
    campaign_level_blockers = [
        f
        for f in all_findings
        if f.status == "open" and f.level == "blocker" and not f.advisory and f.line_id is None
    ]

    all_line_ids = [li.line_id for li in plan.line_items]
    if campaign_level_blockers:
        blocked_lines = list(all_line_ids)
        ready_lines = []
    else:
        blocked_lines = [lid for lid in all_line_ids if lid in blocked_line_set]
        ready_lines = [lid for lid in all_line_ids if lid not in blocked_line_set]

    open_warnings = [f for f in all_findings if f.status == "open" and f.level == "warning"]

    if blocked_lines and ready_lines:
        decision = "partial_hold"
    elif blocked_lines or campaign_level_blockers:
        decision = "hold"
    elif open_warnings:
        decision = "pass_with_warnings"
    else:
        decision = "pass"

    email_subject, email_body, tasks_by_owner = build_client_email_and_internal_tasks(
        plan, all_findings, days_left
    )

    result = GateResult(
        campaign_name=plan.campaign_name,
        client_name=plan.client_name,
        io_number=plan.io_number,
        plan_hash=plan_hash,
        as_of_date=eval_date,
        launch_date=plan.start_date,
        days_to_launch=days_left,
        decision=decision,  # type: ignore[arg-type]
        ready_lines=ready_lines,
        blocked_lines=blocked_lines,
        newly_resolved_ids=newly_resolved,
        findings=all_findings,
        client_email_subject=email_subject,
        client_email_body=email_body,
        internal_tasks_by_owner=tasks_by_owner,
    )

    out_path.write_text(json.dumps(result.model_dump(mode="json"), indent=2), encoding="utf-8")
    print(
        f"🚦 Stage 2 Decision: {decision.upper()} (as_of={eval_date}, plan_hash={plan_hash}) | "
        f"Ready: {ready_lines} | Blocked: {blocked_lines}"
    )
    if newly_resolved:
        print(f"✅ Newly resolved since prior run: {newly_resolved}")
    print(f"📄 Gap report saved to '{out_path}'")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stage 2: Client-Agnostic Launch Readiness & Gap Gate")
    parser.add_argument("--plan", default="unified_campaign_plan.json", help="Path to Stage 1 CanonicalCampaignPlan JSON")
    parser.add_argument("--output", default="stage2_gap_report.json", help="Output path for Stage 2 GateResult JSON")
    parser.add_argument("--as-of-date", default=None, help="Evaluation date YYYY-MM-DD (defaults to today's date)")
    parser.add_argument("--skip-llm", action="store_true", help="Run deterministic rules only without free-text LLM audit")
    args = parser.parse_args()

#-------------------------------
    parser.add_argument("--send-email", action="store_true", help="Interactively review, edit, and send client clarification email")
    parser.add_argument("--to", default=None, help="Default recipient email address(es) for --send-email")
    parser.add_argument("--dry-run-email", action="store_true", help="Test interactive email editing/approval without SMTP transmission")

    run_stage2_gap_gate(
        plan_json_path=args.plan,
        output_json_path=args.output,
        as_of_date=args.as_of_date,
        skip_llm=args.skip_llm,
    )

    if args.send_email or args.dry_run_email:
        from campaign_preflight_mediaplanning.stage2.email_sender import review_and_send_client_email

        review_and_send_client_email(
            gap_report_path=args.output,
            plan_json_path=args.plan,
            default_to=args.to,
            dry_run=args.dry_run_email,)


#     # 1. Stage 2 on Acme Cloud Corp (expected decision: HOLD)
# uv run python src/campaign_preflight_mediaplanning/stage2_gap_gate.py --plan unified_campaign_plan_acme.json --output stage2_gap_report_acme.json --as-of-date 2026-12-11

# # 2. Stage 2 on Zenith Foods (expected decision: PARTIAL_HOLD — 4 ready lines, dv360_ctv blocked)
# uv run python src/campaign_preflight_mediaplanning/stage2_gap_gate.py --plan unified_campaign_plan_zenith.json --output stage2_gap_report_zenith.json --as-of-date 2026-12-11