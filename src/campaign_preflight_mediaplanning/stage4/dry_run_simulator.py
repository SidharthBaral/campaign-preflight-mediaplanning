import copy
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from campaign_preflight_mediaplanning.stage3.platform_parsers import (
    AdaptedEntity,
    PlatformAdapterRegistry,
    adapt_platform_snapshot,
)
from campaign_preflight_mediaplanning.stage3_verifier import verify_platform_setup
from utils.schema import (
    CanonicalCampaignPlan,
    ExposureDeltaSummary,
    LineClearanceStatus,
    PlatformSnapshot,
    RemediationAction,
    Stage3VerificationReport,
)


def apply_actions_to_snapshots(
    snapshots: List[PlatformSnapshot],
    actions: List[RemediationAction],
    plan: CanonicalCampaignPlan,
    include_staged: bool = True,
) -> List[PlatformSnapshot]:
    """
    Applies approved (and staged, when running dry-run preview) executable patches
    to a deep copy of the PlatformSnapshot list for Stage 3 re-verification.
    """
    patched_snaps = copy.deepcopy(snapshots)
    known_line_ids = [li.line_id for li in plan.line_items]
    commission_pct = plan.agency_commission_pct or 0.0

    allowed_statuses = {"approved", "staged_pending_human"} if include_staged else {"approved"}
    active_actions = [
        a
        for a in actions
        if a.safety_class in {"PAUSE_IMMEDIATELY", "READY_FOR_PATCH"}
        and a.approval_status in allowed_statuses
        and a.patch_payload is not None
    ]

    for snap in patched_snaps:
        gross_multiplier = (
            1.0 / (1.0 - (commission_pct / 100.0))
            if snap.budget_basis == "net" and commission_pct > 0
            else 1.0
        )
        adapted_list, _ = adapt_platform_snapshot(snap, known_line_ids, commission_pct)

        for raw_dict, ad in zip(snap.raw_entities, adapted_list):
            matching = [
                a
                for a in active_actions
                if a.entity_path == ad.entity_path
                or (a.line_id and ad.line_id == a.line_id and a.platform == snap.platform)
            ]
            for act in matching:
                fld = act.target_field
                val = act.patch_payload
                if fld == "status":
                    raw_dict["status"] = str(val)
                elif fld == "allocated_budget_usd":
                    raw_dict["allocated_budget_usd"] = round(float(val) / gross_multiplier, 2)
                elif fld == "bid_value_usd":
                    raw_dict["bid_value_usd"] = float(val)
                elif fld in {"start_date", "end_date", "pacing_type", "landing_page_url"}:
                    raw_dict[fld] = str(val)
                elif fld in {"geo_inclusions", "geo_exclusions"}:
                    raw_dict[fld] = list(val)
                elif fld == "age_range" and isinstance(val, dict):
                    raw_dict["age_min"] = val.get("age_min")
                    raw_dict["age_max"] = val.get("age_max")
                elif fld == "frequency_cap" and isinstance(val, dict):
                    raw_dict["frequency_cap"] = dict(val)
                elif fld == "tracking" and isinstance(val, list):
                    raw_dict["tracking"] = copy.deepcopy(val)

    return patched_snaps


def run_dry_run_and_evaluate(
    working_plan: CanonicalCampaignPlan,
    gap_file: Path,
    gap_data: Dict[str, Any],
    stage3_before: Stage3VerificationReport,
    snapshots: List[PlatformSnapshot],
    actions: List[RemediationAction],
    approval_mode: str,
    hash_ok: bool,
    config_path: Optional[str | Path],
    registry: PlatformAdapterRegistry,
) -> Tuple[ExposureDeltaSummary, List[LineClearanceStatus], str, float, float]:
    """
    Runs Stage 3 re-verification on the patched snapshots and computes:
    (exposure_delta, line_clearances, certificate_status, cleared_budget_usd, quarantined_budget_usd).
    """
    patched_snapshots = apply_actions_to_snapshots(
        snapshots,
        actions,
        working_plan,
        include_staged=(approval_mode == "non_interactive_staged"),
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_plan_path = Path(tmp_dir) / "working_plan.json"
        tmp_plan_path.write_text(
            json.dumps(working_plan.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        stage3_after = verify_platform_setup(
            unified_plan_path=tmp_plan_path,
            gap_report_path=gap_file,
            platform_sources=patched_snapshots,
            output_dir=tmp_dir,
            prefix="dryrun",
            verification_mode=stage3_before.verification_mode,
            config_path=config_path,
            parser_registry=registry,
        )

    delta = ExposureDeltaSummary(
        before_active_direct_loss_usd=stage3_before.total_active_direct_loss_usd,
        after_active_direct_loss_usd=stage3_after.total_active_direct_loss_usd,
        active_direct_loss_reduced_usd=round(
            stage3_before.total_active_direct_loss_usd - stage3_after.total_active_direct_loss_usd, 2
        ),
        before_latent_paused_loss_usd=stage3_before.total_latent_paused_loss_usd,
        after_latent_paused_loss_usd=stage3_after.total_latent_paused_loss_usd,
        latent_paused_loss_delta_usd=round(
            stage3_after.total_latent_paused_loss_usd - stage3_before.total_latent_paused_loss_usd, 2
        ),
        before_attribution_risk_usd=stage3_before.total_attribution_risk_usd,
        after_attribution_risk_usd=stage3_after.total_attribution_risk_usd,
        attribution_risk_reduced_usd=round(
            stage3_before.total_attribution_risk_usd - stage3_after.total_attribution_risk_usd, 2
        ),
        before_active_compliance_flags=stage3_before.active_compliance_flag_count,
        after_active_compliance_flags=stage3_after.active_compliance_flag_count,
        before_field_mismatches=stage3_before.coverage.field_mismatch_count,
        after_field_mismatches=stage3_after.coverage.field_mismatch_count,
    )

    stage2_decision = str(gap_data.get("decision", "hold")).lower()
    blocked_set: Set[str] = set(gap_data.get("blocked_lines", []))
    if stage2_decision == "hold":
        blocked_set.update(li.line_id for li in working_plan.line_items)

    known_lids = [li.line_id for li in working_plan.line_items]
    post_adapted_by_line: Dict[str, AdaptedEntity] = {}
    for psnap in patched_snapshots:
        ents, _ = adapt_platform_snapshot(psnap, known_lids, working_plan.agency_commission_pct or 0.0)
        for e in ents:
            if e.line_id:
                post_adapted_by_line[e.line_id] = e

    post_mismatches_by_line = Counter(
        f.line_id for f in stage3_after.findings if f.status == "mismatch" and f.line_id
    )

    line_clearances: List[LineClearanceStatus] = []
    cleared_budget = 0.0
    quarantined_budget = 0.0

    for li in working_plan.line_items:
        lid = li.line_id
        b_amt = float(li.allocated_budget_usd or 0.0)
        is_blocked = lid in blocked_set
        ent = post_adapted_by_line.get(lid)
        post_state = ent.entity_status if ent else "MISSING"
        rem_mismatches = post_mismatches_by_line.get(lid, 0)

        if is_blocked:
            quarantined_budget = round(quarantined_budget + b_amt, 2)
            if post_state == "PAUSED":
                verdict = "QUARANTINED_PAUSED"
                note = "Safely paused; held pending Stage 2 launch blocker resolution."
            else:
                verdict = "BLOCKED_RESIDUAL_MISMATCH"
                note = "Blocked in Stage 2 yet still not paused!"
        elif rem_mismatches > 0 or post_state != "ACTIVE":
            quarantined_budget = round(quarantined_budget + b_amt, 2)
            verdict = "BLOCKED_RESIDUAL_MISMATCH" if rem_mismatches > 0 else "QUARANTINED_PAUSED"
            note = (
                f"{rem_mismatches} unresolved mismatch(es) remain after patch."
                if rem_mismatches > 0
                else f"Entity state is {post_state}."
            )
        else:
            cleared_budget = round(cleared_budget + b_amt, 2)
            if approval_mode == "human_approved":
                verdict = "CLEARED_TO_LAUNCH"
                note = "0 mismatches post-patch; human sign-off recorded."
            else:
                verdict = "STAGED_CLEAN_AWAITING_SIGN_OFF"
                note = "0 mismatches in dry-run; awaiting human approval before ad-server execution."

        line_clearances.append(
            LineClearanceStatus(
                line_id=lid,
                platform=li.platform.value,
                channel=li.channel.value,
                allocated_budget_usd=b_amt,
                stage2_gate_status="blocked" if is_blocked else "ready",
                post_patch_entity_status=post_state,
                post_patch_mismatch_count=rem_mismatches,
                clearance_verdict=verdict,  # type: ignore[arg-type]
                notes=note,
            )
        )

    clean_active_risk = (
        stage3_after.total_active_direct_loss_usd == 0.0
        and stage3_after.total_attribution_risk_usd == 0.0
        and stage3_after.active_compliance_flag_count == 0
        and stage3_after.gate_contradiction_alert is None
        and hash_ok
    )
    ready_line_count = sum(
        1
        for lc in line_clearances
        if lc.clearance_verdict in {"CLEARED_TO_LAUNCH", "STAGED_CLEAN_AWAITING_SIGN_OFF"}
    )
    blocked_line_count = len(line_clearances) - ready_line_count

    if not clean_active_risk:
        cert_status = "RESIDUAL_RISK_REMAINS"
    elif ready_line_count == 0:
        cert_status = "QUARANTINED_HOLD"
    elif approval_mode != "human_approved":
        cert_status = "STAGED_PENDING_HUMAN_SIGN_OFF"
    elif blocked_line_count > 0:
        cert_status = "CERTIFIED_FOR_PARTIAL_LAUNCH"
    else:
        cert_status = "CERTIFIED_FOR_LAUNCH"

    return delta, line_clearances, cert_status, cleared_budget, quarantined_budget