from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from utils.schema import CanonicalCampaignPlan, Finding


def build_client_email_and_internal_tasks(
    plan: CanonicalCampaignPlan,
    findings: List[Finding],
    days_to_launch: Optional[int],
) -> Tuple[str, str, Dict[str, List[str]]]:
    """
    Returns (client_email_subject, client_email_body, internal_tasks_by_owner).
    Groups client asks into Blockers vs. Clarifications (never auto-sent; zero internal fee/margin leaks)
    and routes internal agency tasks by owner with SLA dates.
    """
    open_findings = [f for f in findings if f.status == "open"]
    client_items = [f for f in open_findings if f.audience == "client" and f.ask]
    internal_items = [f for f in open_findings if f.audience == "internal"]

    level_order = {"blocker": 0, "warning": 1, "info": 2}
    client_items.sort(key=lambda f: (level_order.get(f.level, 9), f.line_id or ""))
    internal_items.sort(key=lambda f: (level_order.get(f.level, 9), f.needed_by or "9999-99-99", f.id))

    subject = (
        f"[ACTION REQUIRED - HUMAN APPROVAL PENDING] "
        f"{plan.campaign_name} ({plan.io_number or 'Pre-Launch QA'}) — Open Items Before Launch"
    )

    if days_to_launch is not None and days_to_launch >= 0:
        urgency_banner = f"With {days_to_launch} day(s) remaining before our {plan.start_date} launch, "
    elif days_to_launch is not None and days_to_launch < 0:
        urgency_banner = f"With our {plan.start_date} scheduled launch date {abs(days_to_launch)} day(s) past, "
    else:
        urgency_banner = "As part of our pre-launch verification, "

    body_lines = [
        "Hi Team,",
        "",
        f"{urgency_banner}we have reconciled the Signed IO, Media Plan, and latest instructions for {plan.campaign_name}. "
        "Below is a single consolidated list of items needed to finalize trafficking:",
        "",
    ]

    blockers = [f for f in client_items if f.level == "blocker"]
    warnings = [f for f in client_items if f.level != "blocker"]

    if blockers:
        body_lines.append("### 1. Launch Blockers (Required Before Activation)")
        for idx, b in enumerate(blockers, start=1):
            scope = f"[{b.line_id}] " if b.line_id else ""
            due = f" *(Needed by {b.needed_by})*" if b.needed_by else ""
            body_lines.append(f"{idx}. {scope}{b.ask}{due}")
        body_lines.append("")

    if warnings:
        section_num = "2" if blockers else "1"
        body_lines.append(f"### {section_num}. Clarifications & Confirmations")
        for idx, w in enumerate(warnings, start=1):
            scope = f"[{w.line_id}] " if w.line_id else ""
            advisory_tag = " (Advisory)" if w.advisory else ""
            due = f" *(Needed by {w.needed_by})*" if w.needed_by else ""
            body_lines.append(f"{idx}. {scope}{w.ask}{advisory_tag}{due}")
        body_lines.append("")

    if not blockers and not warnings:
        body_lines.append("All client-side specifications are confirmed and ready for trafficking.")
        body_lines.append("")

    body_lines.extend(["Best regards,", "Media Operations Team"])

    tasks_by_owner: Dict[str, List[str]] = defaultdict(list)
    for f in internal_items:
        owner_key = f.owner or "Account Management"
        due_str = f" [Due: {f.needed_by}]" if f.needed_by else ""
        action_str = f" -> {f.ask}" if f.ask else ""
        tasks_by_owner[owner_key].append(
            f"[{f.level.upper()}]{due_str} ({f.id}) {f.why}{action_str}"
        )

    # Also track internal follow-up ownership for open client blockers
    for b in blockers:
        tasks_by_owner["Account Management"].append(
            f"[CLIENT CHASE]{f' [Due: {b.needed_by}]' if b.needed_by else ''} ({b.id}) Follow up with client: {b.ask}"
        )

    return subject, "\n".join(body_lines), dict(tasks_by_owner)