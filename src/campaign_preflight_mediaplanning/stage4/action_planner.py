import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from campaign_preflight_mediaplanning.stage3.comparators_and_exposure import (
    _effective_line_geo_exclusions,
)
from campaign_preflight_mediaplanning.stage3.platform_parsers import (
    AdaptedEntity,
    adapt_platform_snapshot,
)
from campaign_preflight_mediaplanning.stage3_verifier import BUCKET_TIERS
from utils.schema import (
    CanonicalCampaignPlan,
    DiffFinding,
    FieldStatus,
    LineItem,
    PlatformSnapshot,
    RemediationAction,
    Stage3VerificationReport,
)


def _exposure_tier_and_amount(f: DiffFinding) -> Tuple[str, float]:
    if f.exposure is None:
        return ("none", 0.0)
    _, tier = BUCKET_TIERS.get(f.exposure.bucket, (9, "direct_financial_loss"))
    return (tier, round(f.exposure.expected_usd, 2))


def _resolve_patch_payload_for_finding(
    plan: CanonicalCampaignPlan,
    plan_line: LineItem,
    finding: DiffFinding,
    platform_caps: Dict[str, Any],
) -> Tuple[str, str, Any, str]:
    """
    Returns (safety_class, proposed_display_str, typed_patch_payload, rationale)
    for a single line-item mismatch finding without guessing business decisions.
    """
    fld = finding.field
    cap_key = f"{plan_line.platform.value}:{plan_line.channel.value}"
    caps = platform_caps.get(cap_key, {})

    if fld == "allocated_budget_usd":
        if not plan.budget_check_passed:
            return (
                "BLOCKED_ON_DECISION",
                "REQUIRES_BUDGET_RECONCILIATION",
                None,
                (
                    f"Plan line budgets fail IO ceiling check ({plan.budget_check_note}); "
                    "cannot auto-assign line budget until client/planner confirms cap split."
                ),
            )
        val = float(plan_line.allocated_budget_usd or 0.0)
        linked_note = f" (linked to {finding.related_finding_id})" if finding.related_finding_id else ""
        return (
            "READY_FOR_PATCH",
            f"${val:,.2f}",
            val,
            f"Align platform budget with reconciled Stage 1 allocation{linked_note}.",
        )

    if fld == "end_date" and plan_line.end_date:
        return (
            "READY_FOR_PATCH",
            plan_line.end_date,
            plan_line.end_date,
            f"Trim flight end_date to approved contract window ({plan_line.end_date}).",
        )

    if fld == "start_date" and plan_line.start_date:
        return (
            "READY_FOR_PATCH",
            plan_line.start_date,
            plan_line.start_date,
            f"Align flight start_date to approved contract window ({plan_line.start_date}).",
        )

    if fld == "bid_value_usd" and plan_line.bid_value_usd is not None:
        val = float(plan_line.bid_value_usd)
        return (
            "READY_FOR_PATCH",
            f"${val:,.2f}",
            val,
            "Set platform bid cap/target to approved media plan rate.",
        )

    if fld == "pacing_type" and plan_line.pacing_type:
        return (
            "READY_FOR_PATCH",
            plan_line.pacing_type,
            plan_line.pacing_type,
            "Set platform delivery pacing to approved plan specification.",
        )

    if fld == "geo_inclusions" and plan_line.geo_inclusions:
        incl = sorted(set(plan_line.geo_inclusions))
        return (
            "READY_FOR_PATCH",
            str(incl),
            incl,
            "Align targeted geographic inclusions with approved plan.",
        )

    if fld == "geo_exclusions":
        excl = sorted(_effective_line_geo_exclusions(plan, plan_line))
        return (
            "READY_FOR_PATCH",
            str(excl),
            excl,
            "Enforce channel-scoped and campaign-wide geographic exclusions.",
        )

    if fld == "age_range" and (plan_line.age_min is not None or plan_line.age_max is not None):
        payload = {"age_min": plan_line.age_min, "age_max": plan_line.age_max}
        return (
            "READY_FOR_PATCH",
            f"{plan_line.age_min}-{plan_line.age_max}",
            payload,
            "Restrict demographic targeting to approved age bracket.",
        )

    if fld == "landing_page_url":
        if not plan_line.landing_page_url:
            return (
                "BLOCKED_ON_DECISION",
                "AWAITING_CLIENT_URL",
                None,
                "Destination URL is missing in Stage 1/2; await client confirmation.",
            )
        return (
            "READY_FOR_PATCH",
            plan_line.landing_page_url,
            plan_line.landing_page_url,
            "Route ad destination traffic to latest approved landing page URL.",
        )

    if fld == "tracking":
        confirmed_tags = [
            {"type": t.type, "tag_id": t.tag_id}
            for t in plan_line.tracking
            if t.status == FieldStatus.CONFIRMED and t.tag_id
        ]
        has_pending = any(t.status != FieldStatus.CONFIRMED or not t.tag_id for t in plan_line.tracking)
        if not confirmed_tags or has_pending:
            return (
                "BLOCKED_ON_DECISION",
                "AWAITING_CONFIRMED_TAG_ID",
                None,
                "Required tracking pixel/tag ID is missing or pending client delivery.",
            )
        disp = ", ".join(f"{t['type']}:{t['tag_id']}" for t in confirmed_tags)
        return (
            "READY_FOR_PATCH",
            disp,
            confirmed_tags,
            "Bind latest confirmed conversion/attribution tag ID(s).",
        )

    if fld == "frequency_cap":
        obj_low = (plan_line.campaign_objective or "").lower()
        supported_objs = caps.get("supported_fcap_objectives")
        supports_fcap = caps.get("supports_frequency_cap", True)
        if supported_objs is not None:
            supports_fcap = any(so.lower() in obj_low for so in supported_objs)

        if not supports_fcap or plan_line.frequency_cap is None:
            return (
                "BLOCKED_ON_DECISION",
                "RESOLVE_OBJECTIVE_VS_FCAP",
                None,
                caps.get(
                    "reason_no_fcap",
                    "Frequency cap cannot be patched without changing buy type or optimization objective.",
                ),
            )
        fc = plan_line.frequency_cap
        payload = {"count": fc.count, "period": fc.period, "unit": fc.unit}
        return (
            "READY_FOR_PATCH",
            f"{fc.count}/{fc.period}",
            payload,
            f"Enforce approved {fc.count}/{fc.period} per-{fc.unit} frequency cap.",
        )

    return (
        "BLOCKED_ON_DECISION",
        f"HUMAN_REVIEW ({finding.expected})",
        None,
        f"Field '{fld}' requires human trafficking decision ({finding.source_attribution or finding.root_cause}).",
    )


def build_remediation_actions(
    plan: CanonicalCampaignPlan,
    gap_data: Dict[str, Any],
    stage3_report: Stage3VerificationReport,
    snapshots: List[PlatformSnapshot],
    platform_caps: Dict[str, Any],
) -> List[RemediationAction]:
    """Builds a deduplicated, safety-classified list of remediation actions from Stage 2 + Stage 3."""
    plan_lines: Dict[str, LineItem] = {li.line_id: li for li in plan.line_items}
    known_line_ids = list(plan_lines.keys())
    commission_pct = plan.agency_commission_pct or 0.0

    entity_meta_by_path: Dict[str, Tuple[str, str, AdaptedEntity]] = {}
    entity_meta_by_line: Dict[str, Tuple[str, str, AdaptedEntity]] = {}
    for snap in snapshots:
        adapted_list, _ = adapt_platform_snapshot(snap, known_line_ids, commission_pct)
        for ad in adapted_list:
            entity_meta_by_path[ad.entity_path] = (snap.platform, snap.account_id, ad)
            if ad.line_id:
                entity_meta_by_line[ad.line_id] = (snap.platform, snap.account_id, ad)

    stage2_decision = str(gap_data.get("decision", "hold")).lower()
    blocked_lines: Set[str] = set(gap_data.get("blocked_lines", []))
    if stage2_decision == "hold":
        blocked_lines.update(known_line_ids)

    actions: List[RemediationAction] = []
    seq = 1

    def _next_id(prefix: str) -> str:
        nonlocal seq
        aid = f"ACT-{seq:03d}-{prefix}"
        seq += 1
        return aid

    # 1. Emergency Quarantines: ACTIVE lines that are blocked in Stage 2
    quarantined_paths: Set[str] = set()
    for lid in plan.line_items:
        if lid.line_id not in blocked_lines:
            continue
        meta = entity_meta_by_line.get(lid.line_id)
        if not meta:
            continue
        plat, acct_id, ad = meta
        if ad.entity_status == "ACTIVE":
            quarantined_paths.add(ad.entity_path)
            blocker_ids = [
                f["id"]
                for f in gap_data.get("findings", [])
                if f.get("status") == "open"
                and f.get("level") == "blocker"
                and (f.get("line_id") in {lid.line_id, None})
            ]
            actions.append(
                RemediationAction(
                    action_id=_next_id("PAUSE"),
                    safety_class="PAUSE_IMMEDIATELY",
                    approval_status="staged_pending_human",
                    platform=plat,
                    account_id=acct_id,
                    entity_path=ad.entity_path,
                    entity_name=ad.raw_fields.get("entity_name"),
                    line_id=lid.line_id,
                    target_field="status",
                    current_platform_value="ACTIVE",
                    proposed_patch_value="PAUSED",
                    patch_payload="PAUSED",
                    finding_exposure_usd=float(ad.normalized_line.allocated_budget_usd or 0.0),
                    exposure_tier="direct_financial_loss",
                    linked_finding_ids=blocker_ids,
                    rationale=(
                        f"Stage 2 gate is '{stage2_decision.upper()}' with open blocker(s) "
                        f"{blocker_ids or ['HOLD']}; pause live entity immediately."
                    ),
                )
            )

    # 2. Process Stage 3 Findings (mismatches + actionable non-validatable items)
    export_gap_fields_seen: Set[str] = set()

    for f in stage3_report.findings:
        tier, amt = _exposure_tier_and_amount(f)
        meta = entity_meta_by_path.get(f.entity) or (
            entity_meta_by_line.get(f.line_id) if f.line_id else None
        )
        plat = meta[0] if meta else (f.entity.split(":", 1)[0] if ":" in f.entity else "CAMPAIGN")
        acct_id = meta[1] if meta else None
        ent_name = meta[2].raw_fields.get("entity_name") if meta else f.entity

        # 2A. Unplanned active entities
        if f.root_cause == "unplanned_entity":
            if f.entity_status == "ACTIVE" and f.entity not in quarantined_paths:
                quarantined_paths.add(f.entity)
                actions.append(
                    RemediationAction(
                        action_id=_next_id("PAUSE"),
                        safety_class="PAUSE_IMMEDIATELY",
                        approval_status="staged_pending_human",
                        platform=plat,
                        account_id=acct_id,
                        entity_path=f.entity,
                        entity_name=ent_name,
                        line_id=None,
                        target_field="status",
                        current_platform_value=f.entity_status,
                        proposed_patch_value="PAUSED",
                        patch_payload="PAUSED",
                        finding_exposure_usd=amt,
                        exposure_tier=tier,  # type: ignore[arg-type]
                        linked_finding_ids=[f.id],
                        rationale=(
                            "Unmapped entity not present in Stage 1 merged plan; "
                            "pause immediately pending owner verification."
                        ),
                    )
                )
            continue

        # 2B. Campaign-level Hard Cap breach
        if f.field == "total_approved_budget_usd" and f.status == "mismatch":
            actions.append(
                RemediationAction(
                    action_id=_next_id("DECIDE"),
                    safety_class="BLOCKED_ON_DECISION",
                    approval_status="deferred_to_human",
                    platform="CAMPAIGN",
                    account_id=None,
                    entity_path=f.entity,
                    entity_name=plan.campaign_name,
                    line_id=None,
                    target_field="total_approved_budget_usd",
                    current_platform_value=f.actual,
                    proposed_patch_value=f.expected,
                    patch_payload=None,
                    finding_exposure_usd=amt,
                    exposure_tier=tier,  # type: ignore[arg-type]
                    linked_finding_ids=[f.id],
                    rationale="Aggregate platform budgets exceed IO hard cap; human must choose line-level budget reductions or issue Change Order.",
                )
            )
            continue

        # 2C. Line-level mismatches
        if f.status == "mismatch" and f.line_id and f.line_id in plan_lines:
            s_class, prop_str, payload, reason = _resolve_patch_payload_for_finding(
                plan, plan_lines[f.line_id], f, platform_caps
            )
            default_app = "staged_pending_human" if s_class == "READY_FOR_PATCH" else "deferred_to_human"
            actions.append(
                RemediationAction(
                    action_id=_next_id("PATCH" if s_class == "READY_FOR_PATCH" else "DECIDE"),
                    safety_class=s_class,  # type: ignore[arg-type]
                    approval_status=default_app,  # type: ignore[arg-type]
                    platform=plat,
                    account_id=acct_id,
                    entity_path=f.entity,
                    entity_name=ent_name,
                    line_id=f.line_id,
                    target_field=f.field,
                    current_platform_value=f.actual,
                    proposed_patch_value=prop_str,
                    patch_payload=payload,
                    finding_exposure_usd=amt,
                    exposure_tier=tier,  # type: ignore[arg-type]
                    linked_finding_ids=[f.id],
                    rationale=reason,
                )
            )
            continue

        # 2D. Non-validatable items requiring human decision or manual QA
        if f.status == "not_validatable":
            if f.root_cause == "plan_feasibility":
                actions.append(
                    RemediationAction(
                        action_id=_next_id("DECIDE"),
                        safety_class="BLOCKED_ON_DECISION",
                        approval_status="deferred_to_human",
                        platform=plat,
                        account_id=acct_id,
                        entity_path=f.entity,
                        entity_name=ent_name,
                        line_id=f.line_id,
                        target_field=f.field,
                        current_platform_value=f.actual,
                        proposed_patch_value="CHANGE_OBJECTIVE_OR_WAIVE_CAP",
                        patch_payload=None,
                        finding_exposure_usd=0.0,
                        exposure_tier="none",
                        linked_finding_ids=[f.id],
                        rationale=f.not_validatable_reason or "Platform capability conflict requires planner decision.",
                    )
                )
            elif f.not_validatable_category == "pending_or_vague_plan":
                actions.append(
                    RemediationAction(
                        action_id=_next_id("DECIDE"),
                        safety_class="BLOCKED_ON_DECISION",
                        approval_status="deferred_to_human",
                        platform=plat,
                        account_id=acct_id,
                        entity_path=f.entity,
                        entity_name=ent_name,
                        line_id=f.line_id,
                        target_field=f.field,
                        current_platform_value=f.actual,
                        proposed_patch_value=f"RESOLVE_STAGE2 ({f.expected})",
                        patch_payload=None,
                        finding_exposure_usd=0.0,
                        exposure_tier="none",
                        linked_finding_ids=[f.id],
                        rationale=f.not_validatable_reason or "Pending Stage 1/2 input.",
                    )
                )
            elif f.not_validatable_category == "export_gap" and f.field not in export_gap_fields_seen:
                export_gap_fields_seen.add(f.field)
                actions.append(
                    RemediationAction(
                        action_id=_next_id("QA"),
                        safety_class="MANUAL_QA_CHECK",
                        approval_status="deferred_to_human",
                        platform="ALL_PLATFORMS",
                        account_id=None,
                        entity_path="EXPORT_SCHEMA",
                        entity_name="Platform Snapshot Export",
                        line_id=None,
                        target_field=f.field,
                        current_platform_value="not_exported",
                        proposed_patch_value="INCLUDE_COLUMN_IN_EXPORT_OR_VERIFY_IN_UI",
                        patch_payload=None,
                        finding_exposure_usd=0.0,
                        exposure_tier="none",
                        linked_finding_ids=[
                            x.id
                            for x in stage3_report.findings
                            if x.not_validatable_category == "export_gap" and x.field == f.field
                        ],
                        rationale=f.not_validatable_reason or f"Setting '{f.field}' omitted from platform snapshot export.",
                    )
                )

    # 3. Unchecked Contractual & Manual QA Controls from Stage 3 Coverage
    for ctrl in stage3_report.coverage.unchecked_contractual_controls:
        actions.append(
            RemediationAction(
                action_id=_next_id("QA"),
                safety_class="MANUAL_QA_CHECK",
                approval_status="deferred_to_human",
                platform="ALL_PLATFORMS",
                account_id=None,
                entity_path="CONTRACTUAL_CONTROL",
                entity_name=plan.campaign_name,
                line_id=None,
                target_field="manual_control",
                current_platform_value="not_in_snapshot",
                proposed_patch_value=f"VERIFY_UI: {ctrl}",
                patch_payload=None,
                finding_exposure_usd=0.0,
                exposure_tier="none",
                linked_finding_ids=[],
                rationale="Contractual or creative/UTM control cannot be verified via setup snapshot alone; manual Ad Ops QA required.",
            )
        )

    return actions