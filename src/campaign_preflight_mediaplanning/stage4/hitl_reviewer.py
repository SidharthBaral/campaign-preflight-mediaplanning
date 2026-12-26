import sys
from pathlib import Path
from typing import List, Optional, Tuple

import questionary

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utils.schema import CanonicalCampaignPlan, RemediationAction


def run_interactive_hitl(
    plan: CanonicalCampaignPlan,
    actions: List[RemediationAction],
    reviewer_default: Optional[str] = None,
) -> Tuple[CanonicalCampaignPlan, List[RemediationAction], str]:
    """
    Two-step interactive HITL terminal workflow:
      Step A: Resolve ambiguous budget trade-offs if Stage 1 line sum breaches the IO cap.
      Step B: Toggle approval checkboxes on executable patches and capture reviewer sign-off.
    """
    working_plan = plan.model_copy(deep=True)
    reviewer = reviewer_default or (
        questionary.text(
            "Enter reviewer name/email for HITL remediation sign-off:",
            default="AdOps Reviewer",
        ).ask()
        or "AdOps Reviewer"
    )

    # Step A: Budget Hard-Cap Reconciliation (when Stage 1 plan sum != IO cap)
    if not working_plan.budget_check_passed and working_plan.total_approved_budget_usd:
        cap = working_plan.total_approved_budget_usd
        cur_sum = sum(li.allocated_budget_usd or 0.0 for li in working_plan.line_items)
        choice = questionary.select(
            f"[HITL Decision] Plan line budgets (${cur_sum:,.2f}) breach IO ceiling (${cap:,.2f}). How should Stage 4 handle budgets?",
            choices=[
                questionary.Choice(
                    "1. Keep entities PAUSED and defer budget split to client/planner (Safe Hold)",
                    value="defer",
                ),
                questionary.Choice(
                    f"2. Pro-rate line budgets proportionally to fit ${cap:,.2f} IO ceiling",
                    value="prorate",
                ),
            ],
        ).ask()

        if choice == "prorate" and cur_sum > 0:
            scale = cap / cur_sum
            running = 0.0
            for idx, li in enumerate(working_plan.line_items):
                if idx < len(working_plan.line_items) - 1:
                    new_b = round((li.allocated_budget_usd or 0.0) * scale, 2)
                    running += new_b
                else:
                    new_b = round(cap - running, 2)
                li.allocated_budget_usd = new_b
            working_plan.budget_check_passed = True
            working_plan.budget_check_note = f"HITL pro-rated to IO cap ${cap:,.2f} by {reviewer}"

            new_budgets = {li.line_id: li.allocated_budget_usd for li in working_plan.line_items}
            for act in actions:
                if act.target_field == "allocated_budget_usd" and act.line_id in new_budgets:
                    b_val = float(new_budgets[act.line_id] or 0.0)
                    act.safety_class = "READY_FOR_PATCH"
                    act.proposed_patch_value = f"${b_val:,.2f}"
                    act.patch_payload = b_val
                    act.approval_status = "staged_pending_human"
                    act.rationale = f"HITL pro-rated budget approved by {reviewer} to fit ${cap:,.2f} IO ceiling."
                elif act.target_field == "total_approved_budget_usd":
                    act.approval_status = "approved"
                    act.approved_by = reviewer
                    act.proposed_patch_value = f"RESOLVED_VIA_PRORATE (${cap:,.2f})"

    # Step B: Row-level checkbox approval on executable patches (PAUSE_IMMEDIATELY + READY_FOR_PATCH)
    executable = [
        (idx, a)
        for idx, a in enumerate(actions)
        if a.safety_class in {"PAUSE_IMMEDIATELY", "READY_FOR_PATCH"}
    ]
    if executable:
        choices = [
            questionary.Choice(
                title=(
                    f"[{a.safety_class}] {a.entity_path} | {a.target_field}: "
                    f"{a.current_platform_value} -> {a.proposed_patch_value} "
                    f"(${a.finding_exposure_usd:,.2f})"
                ),
                value=idx,
                checked=True,
            )
            for idx, a in executable
        ]
        selected = questionary.checkbox(
            "Approve remediation actions to execute (SPACE to toggle, ENTER to sign off):",
            choices=choices,
        ).ask()
        selected_set = set(selected if selected is not None else [idx for idx, _ in executable])
        for idx, a in executable:
            if idx in selected_set:
                a.approval_status = "approved"
                a.approved_by = reviewer
            else:
                a.approval_status = "rejected"
                a.approved_by = reviewer

    return working_plan, actions, reviewer


def apply_noninteractive_signoff(
    actions: List[RemediationAction],
    approved_by: str,
) -> List[RemediationAction]:
    """Marks executable actions as approved when --non-interactive is paired with --approved-by."""
    for a in actions:
        if a.safety_class in {"PAUSE_IMMEDIATELY", "READY_FOR_PATCH"}:
            a.approval_status = "approved"
            a.approved_by = approved_by
    return actions