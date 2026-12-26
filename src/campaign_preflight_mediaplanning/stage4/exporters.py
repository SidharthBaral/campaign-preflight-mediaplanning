import csv
import sys
from pathlib import Path
from typing import List

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utils.schema import RemediationAction, Stage4RemediationReport


def write_ledger_csv(csv_path: Path, actions: List[RemediationAction]) -> None:
    headers = [
        "action_id",
        "safety_class",
        "approval_status",
        "approved_by",
        "platform",
        "account_id",
        "entity_path",
        "entity_name",
        "line_id",
        "target_field",
        "current_platform_value",
        "proposed_patch_value",
        "finding_exposure_usd",
        "exposure_tier",
        "linked_finding_ids",
        "rationale",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        for a in actions:
            writer.writerow(
                {
                    "action_id": a.action_id,
                    "safety_class": a.safety_class,
                    "approval_status": a.approval_status,
                    "approved_by": a.approved_by or "",
                    "platform": a.platform,
                    "account_id": a.account_id or "",
                    "entity_path": a.entity_path,
                    "entity_name": a.entity_name or "",
                    "line_id": a.line_id or "CAMPAIGN/UNPLANNED",
                    "target_field": a.target_field,
                    "current_platform_value": a.current_platform_value,
                    "proposed_patch_value": a.proposed_patch_value,
                    "finding_exposure_usd": f"{a.finding_exposure_usd:.2f}",
                    "exposure_tier": a.exposure_tier or "none",
                    "linked_finding_ids": ";".join(a.linked_finding_ids),
                    "rationale": a.rationale,
                }
            )


def render_certificate_markdown(report: Stage4RemediationReport) -> str:
    d = report.exposure_delta
    hash_badge = "VERIFIED" if report.plan_hash_verified else "MISMATCH WARNING"
    signer = report.approved_by or "Pending Human Reviewer (--non-interactive staging)"

    md: List[str] = [
        f"# Stage 4 Remediation Ledger & Launch Clearance Certificate: {report.campaign_name}",
        "",
        f"- **Client:** {report.client_name} | **IO:** `{report.io_number or 'N/A'}`",
        f"- **Certificate Verdict:** **`{report.certificate_status}`**",
        f"- **Approval Mode:** `{report.approval_mode}` | **Reviewer:** `{signer}` | **Generated:** `{report.generated_at_utc}`",
        f"- **Cross-Stage Plan Hash:** `{report.plan_hash}` (**{hash_badge}**) | **Stage 2 Gate:** `{report.stage2_decision.upper()}`",
        f"- **Cleared Launch Budget:** **${report.cleared_launch_budget_usd:,.2f}** | **Quarantined / Held Budget:** **${report.quarantined_budget_usd:,.2f}**",
    ]
    for note in report.integrity_notes:
        md.append(f"- **Integrity Note:** {note}")

    md.extend(
        [
            "",
            "## 1. Closed-Loop Dry-Run Re-Verification Scorecard (Before vs. After Patch)",
            "",
            "| Risk Metric | Pre-Patch (Stage 3) | Post-Patch (Dry-Run) | Net Risk Reduction / Delta |",
            "|---|---:|---:|---:|",
            f"| **Active Direct Loss Exposure ($)** | ${d.before_active_direct_loss_usd:,.2f} | **${d.after_active_direct_loss_usd:,.2f}** | **-${d.active_direct_loss_reduced_usd:,.2f}** |",
            f"| **Attribution / Measurement Risk ($)** | ${d.before_attribution_risk_usd:,.2f} | **${d.after_attribution_risk_usd:,.2f}** | **-${d.attribution_risk_reduced_usd:,.2f}** |",
            f"| **Latent (Paused) Exposure ($)** | ${d.before_latent_paused_loss_usd:,.2f} | **${d.after_latent_paused_loss_usd:,.2f}** | {d.latent_paused_loss_delta_usd:+,.2f} |",
            f"| **Active Compliance Flags** | {d.before_active_compliance_flags} | **{d.after_active_compliance_flags}** | {d.after_active_compliance_flags - d.before_active_compliance_flags:+d} |",
            f"| **Line-Item Field Mismatches** | {d.before_field_mismatches} | **{d.after_field_mismatches}** | {d.after_field_mismatches - d.before_field_mismatches:+d} |",
            "",
            "## 2. Per-Line Launch Clearance Summary",
            "",
            "| Line ID | Platform | Budget ($) | Stage 2 Gate | Post-Patch State | Residual Mismatches | Clearance Verdict | Notes |",
            "|---|---|---:|---|---|---:|---|---|",
        ]
    )
    for lc in report.line_clearances:
        md.append(
            f"| `{lc.line_id}` | `{lc.platform}:{lc.channel}` | ${lc.allocated_budget_usd:,.2f} "
            f"| `{lc.stage2_gate_status.upper()}` | `{lc.post_patch_entity_status}` | {lc.post_patch_mismatch_count} "
            f"| **`{lc.clearance_verdict}`** | {lc.notes} |"
        )

    def _render_action_table(title: str, subset: List[RemediationAction]) -> None:
        md.extend(["", f"## {title} ({len(subset)})", ""])
        if not subset:
            md.append("- None.")
            return
        md.extend(
            [
                "| Action ID | Approval | Entity | Field | Current Value | Proposed Patch / Action | Finding Risk ($) | Rationale |",
                "|---|---|---|---|---|---|---:|---|",
            ]
        )
        for a in subset:
            md.append(
                f"| `{a.action_id}` | `{a.approval_status}` | `{a.entity_path}` | `{a.target_field}` "
                f"| {a.current_platform_value} | **{a.proposed_patch_value}** | ${a.finding_exposure_usd:,.2f} | {a.rationale} |"
            )

    _render_action_table(
        "3. Emergency Quarantines — `PAUSE_IMMEDIATELY`",
        [a for a in report.actions if a.safety_class == "PAUSE_IMMEDIATELY"],
    )
    _render_action_table(
        "4. Deterministic Configuration Patches — `READY_FOR_PATCH`",
        [a for a in report.actions if a.safety_class == "READY_FOR_PATCH"],
    )
    _render_action_table(
        "5. Escalated Human Trade-Offs — `BLOCKED_ON_DECISION`",
        [a for a in report.actions if a.safety_class == "BLOCKED_ON_DECISION"],
    )
    _render_action_table(
        "6. Manual Ad Ops & Contractual QA Checklist — `MANUAL_QA_CHECK`",
        [a for a in report.actions if a.safety_class == "MANUAL_QA_CHECK"],
    )
    md.append("")
    return "\n".join(md)