import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

SRC_DIR = Path(__file__).resolve().parents[1]
PKG_DIR = Path(__file__).resolve().parent
for p in (str(SRC_DIR), str(PKG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from utils.llm_interface import BaseLLM
from utils.schema import (
    AmendmentPropagationItem,
    BucketSummary,
    CanonicalCampaignPlan,
    CoverageReport,
    DiffFinding,
    Exposure,
    PlatformSnapshot,
    RootCauseSummary,
    Stage3VerificationReport,
    TextJudgeVerdict,
)
from campaign_preflight_mediaplanning.stage3.comparators_and_exposure import (
    _days_inclusive,
    compare_line_against_platform,
    load_platform_config,
)
from campaign_preflight_mediaplanning.stage3.platform_parsers import (
    AdaptedEntity,
    PlatformAdapterRegistry,
    adapt_platform_snapshot,
    build_default_platform_registry,
)

BUCKET_TIERS: Dict[str, Tuple[int, str]] = {
    "overspend": (1, "direct_financial_loss"),
    "underdelivery": (1, "direct_financial_loss"),
    "out_of_window": (1, "direct_financial_loss"),
    "off_target": (1, "direct_financial_loss"),
    "measurement": (2, "attribution_risk"),
}


def _collect_unchecked_contractual_controls(plan: CanonicalCampaignPlan) -> List[str]:
    """Derives unchecked manual/contractual requirements dynamically from the client's own plan & IO."""
    controls: List[str] = [
        "creatives (format, dimensions, durations)",
        "utm_template / utm_campaign",
    ]
    brand_safety = getattr(plan, "brand_safety_rules", None)
    if brand_safety:
        controls.append(f"brand_safety_rules ({'; '.join(brand_safety)})")
    else:
        controls.append("brand_safety_rules")

    daily_caps = [
        getattr(li, "daily_budget_cap_usd", None)
        for li in plan.line_items
        if getattr(li, "daily_budget_cap_usd", None)
    ]
    if daily_caps and plan.total_approved_budget_usd:
        controls.append(
            f"daily_budget_cap_usd (sum of daily caps=${sum(daily_caps):,.2f}/day vs. ${plan.total_approved_budget_usd:,.2f} IO cap)"
        )
    else:
        controls.append("daily_budget_cap_usd")

    for req in getattr(plan, "unverifiable_requirements", None) or []:
        controls.append(f"manual_requirement: {req}")
    return controls


def _link_related_budget_transfers(plan: CanonicalCampaignPlan, findings: List[DiffFinding]) -> None:
    """Links N-way budget transfers (1-to-1 swaps or 1-to-many splits) from the same amendment source."""
    by_line = {
        f.line_id: f
        for f in findings
        if f.field == "allocated_budget_usd" and f.status == "mismatch" and f.line_id
    }
    if len(by_line) < 2:
        return

    by_source: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
    for conflict in plan.cross_document_conflicts:
        if not (conflict.field_path.startswith("line_items[") and conflict.field_path.endswith("].allocated_budget_usd")):
            continue
        lid = conflict.field_path[len("line_items[") : -len("].allocated_budget_usd")]
        if lid not in by_line or not conflict.resolved_value:
            continue
        try:
            resolved_val = float(conflict.resolved_value)
            io_vals = [float(v.value) for v in conflict.values if v.source_type == "signed_io"] or [
                float(v.value) for v in conflict.values if v.source_type == "draft_plan"
            ]
            amend_srcs = [v.source_file for v in conflict.values if v.source_type not in {"signed_io", "draft_plan"}]
            if io_vals and amend_srcs:
                by_source[amend_srcs[0]].append((lid, round(resolved_val - io_vals[0], 2)))
        except ValueError:
            continue

    for src_file, entries in by_source.items():
        if len(entries) >= 2 and abs(sum(d for _, d in entries)) <= 0.01:
            donors = [f"{lid} (-${abs(d):,.2f})" for lid, d in entries if d < 0]
            recipients = [f"{lid} (+${d:,.2f})" for lid, d in entries if d > 0]
            linked_ids = [by_line[lid].id for lid, _ in entries]
            for lid, _ in entries:
                f_item = by_line[lid]
                others = [fid for fid in linked_ids if fid != f_item.id]
                f_item.related_finding_id = others[0] if others else None
                if f_item.exposure:
                    f_item.exposure.assumptions.append(
                        f"Linked to {', '.join(others)}: unapplied budget reallocation ({', '.join(donors)} -> {', '.join(recipients)} in {src_file})."
                    )


def _check_campaign_hard_cap(
    plan: CanonicalCampaignPlan,
    adapted_by_line: Dict[str, AdaptedEntity],
    findings: List[DiffFinding],
) -> None:
    """Checks aggregate active platform spend against campaign-level total_approved_budget_usd hard cap."""
    hard_cap = plan.total_approved_budget_usd
    if hard_cap is None or hard_cap <= 0:
        return

    tol_pct = (
        plan.contract_terms.budget_variance_tolerance_pct
        if plan.contract_terms and plan.contract_terms.budget_variance_tolerance_pct is not None
        else 0.0
    )
    active_spend = sum(
        (ent.normalized_line.allocated_budget_usd or 0.0)
        for ent in adapted_by_line.values()
        if ent.entity_status == "ACTIVE"
    )
    max_allowed = hard_cap * (1.0 + max(0.0, tol_pct) / 100.0)
    if active_spend <= max_allowed + 0.01:
        return

    line_overspend_sum = sum(
        f.exposure.expected_usd
        for f in findings
        if f.status == "mismatch"
        and f.field == "allocated_budget_usd"
        and f.exposure
        and f.exposure.bucket == "overspend"
        and not f.exposure.is_latent_paused
    )
    total_excess = round(active_spend - max_allowed, 2)
    unaccounted_excess = round(max(0.0, total_excess - line_overspend_sum), 2)
    if unaccounted_excess <= 0:
        return

    findings.append(
        DiffFinding(
            id="S3:CAMPAIGN:total_approved_budget_usd",
            line_id=None,
            field="total_approved_budget_usd",
            expected=f"${hard_cap:,.2f} (Hard Cap, {tol_pct}% tolerance)",
            actual=f"${active_spend:,.2f} across active platform lines",
            comparator="money",
            direction="over",
            root_cause="not_configured",
            source_attribution="Aggregate active line budgets exceed IO campaign ceiling",
            status="mismatch",
            entity=f"CAMPAIGN:{plan.io_number or plan.campaign_name}",
            entity_status="ACTIVE",
            exposure=Exposure(
                bucket="overspend",
                low_usd=unaccounted_excess,
                expected_usd=unaccounted_excess,
                high_usd=unaccounted_excess,
                basis="exact",
                bearer="agency",
                assumptions=[
                    f"Total active platform budgets (${active_spend:,.2f}) exceed campaign IO ceiling (${hard_cap:,.2f}) by ${total_excess:,.2f} (${unaccounted_excess:,.2f} incremental above line-level overspends)."
                ],
                formula_id="EXP_CAMPAIGN_HARD_CAP_V1.4",
                formula_version="1.4.0",
            ),
        )
    )


def _evaluate_amendment_propagation(
    plan: CanonicalCampaignPlan,
    findings: List[DiffFinding],
    matched_by_line: Dict[str, List[str]],
) -> List[AmendmentPropagationItem]:
    """
    Dynamically derives post-IO / post-plan amendments from Stage 1's cross_document_conflicts,
    supporting both line-item Signed IOs and summary-only Signed IOs (via draft_plan baseline fallback).
    """
    mismatch_by_line_field = {(f.line_id, f.field): f for f in findings if f.status == "mismatch"}
    nv_by_line_field = {(f.line_id, f.field): f for f in findings if f.status == "not_validatable"}

    items: List[AmendmentPropagationItem] = []
    seen_keys: Set[str] = set()

    # 1. Detect N-way budget transfers grouped by amendment source
    budget_by_source: Dict[str, List[Tuple[str, float, float]]] = defaultdict(list)
    for c in plan.cross_document_conflicts:
        if c.field_path.startswith("line_items[") and c.field_path.endswith("].allocated_budget_usd") and c.resolved_value:
            lid = c.field_path[len("line_items[") : -len("].allocated_budget_usd")]
            io_vals = [float(v.value) for v in c.values if v.source_type == "signed_io"] or [
                float(v.value) for v in c.values if v.source_type == "draft_plan"
            ]
            amend_srcs = [v.source_file for v in c.values if v.source_type not in {"signed_io", "draft_plan"}]
            if io_vals and amend_srcs:
                budget_by_source[amend_srcs[0]].append((lid, io_vals[0], float(c.resolved_value)))

    paired_lids: Set[str] = set()
    for src_file, entries in budget_by_source.items():
        if len(entries) >= 2 and abs(sum(round(res - io, 2) for _, io, res in entries)) <= 0.01:
            donors = [(lid, io, res) for lid, io, res in entries if res < io]
            recipients = [(lid, io, res) for lid, io, res in entries if res > io]
            total_shifted = round(sum(io - res for _, io, res in donors), 2)
            if total_shifted <= 0:
                continue

            for lid, _, _ in entries:
                paired_lids.add(lid)

            linked_fids = [
                mismatch_by_line_field[(lid, "allocated_budget_usd")].id
                for lid, _, _ in entries
                if (lid, "allocated_budget_usd") in mismatch_by_line_field
            ]
            donor_str = ", ".join(f"{lid} (${io:,.0f} -> ${res:,.0f})" for lid, io, res in donors)
            recip_str = ", ".join(f"{lid} (${io:,.0f} -> ${res:,.0f})" for lid, io, res in recipients)
            key = f"budget_transfer.{src_file}"
            seen_keys.add(key)
            items.append(
                AmendmentPropagationItem(
                    amendment_key=key,
                    description=f"Budget transfer: ${total_shifted:,.2f} shifted from {donor_str} to {recip_str}",
                    status="missed" if linked_fids else "applied",
                    linked_finding_ids=sorted(linked_fids),
                    evidence=(
                        f"Missed on {', '.join(sorted(linked_fids))}."
                        if linked_fids
                        else f"Applied across all {len(entries)} lines."
                    ),
                )
            )

    # 2. Derive remaining post-IO / post-plan field amendments from cross_document_conflicts
    grouped_by_field: Dict[str, List[Tuple[str, str, str, str]]] = defaultdict(list)
    for c in plan.cross_document_conflicts:
        if not c.resolved_value:
            continue
        io_vals = [v.value for v in c.values if v.source_type == "signed_io"] or [
            v.value for v in c.values if v.source_type == "draft_plan"
        ]
        amend_vals = [v for v in c.values if v.source_type not in {"signed_io", "draft_plan"}]
        if not io_vals or not amend_vals:
            continue
        if io_vals[0].strip() == c.resolved_value.strip():
            continue

        if c.field_path.startswith("line_items[") and "]." in c.field_path:
            lid_part, fld_part = c.field_path[len("line_items[") :].split("].", 1)
            if fld_part == "allocated_budget_usd" and lid_part in paired_lids:
                continue
            stage3_fld = "age_range" if fld_part in {"age_min", "age_max"} else fld_part
            grouped_by_field[stage3_fld].append((lid_part, io_vals[0], c.resolved_value, amend_vals[-1].source_file))

    for stage3_fld, entries in grouped_by_field.items():
        by_lid = {lid: (io_v, res_v, src_f) for lid, io_v, res_v, src_f in entries}
        all_lines_count = len(plan.line_items)
        matched_lids = [lid for lid in by_lid if stage3_fld in matched_by_line.get(lid, [])]
        missed_fids = [
            mismatch_by_line_field[(lid, stage3_fld)].id
            for lid in by_lid
            if (lid, stage3_fld) in mismatch_by_line_field
        ]
        nv_fids = [
            nv_by_line_field[(lid, stage3_fld)].id
            for lid in by_lid
            if (lid, stage3_fld) in nv_by_line_field
        ]

        sample_io, sample_res, sample_src = next(iter(by_lid.values()))
        scope_label = "all lines" if len(by_lid) == all_lines_count and all_lines_count > 1 else ", ".join(sorted(by_lid.keys()))
        key = f"{stage3_fld}.{scope_label.replace(', ', '_')}"
        if key in seen_keys:
            continue
        seen_keys.add(key)

        status_val = "partial" if (missed_fids and matched_lids) else ("missed" if missed_fids else "applied")
        items.append(
            AmendmentPropagationItem(
                amendment_key=key,
                description=f"Post-IO update on {stage3_fld} ({scope_label}): {sample_io} -> {sample_res} ({sample_src})",
                status=status_val,  # type: ignore[arg-type]
                linked_finding_ids=sorted(missed_fids),
                evidence=(
                    f"Applied on {len(matched_lids)}/{len(by_lid)} line(s); "
                    f"missed on {len(missed_fids)} line(s)"
                    + (f"; {len(nv_fids)} pending/not validatable." if nv_fids else ".")
                ),
            )
        )

    return items


def _build_root_cause_summary(
    findings: List[DiffFinding],
    total_active_direct_loss: float,
) -> List[RootCauseSummary]:
    groups: Dict[Tuple[str, str], List[DiffFinding]] = defaultdict(list)
    for f in findings:
        if f.status != "mismatch":
            continue
        detail = f.source_attribution or f.root_cause
        groups[(f.root_cause, detail)].append(f)

    summaries: List[RootCauseSummary] = []
    for (rc, detail), items in groups.items():
        lines = sorted({i.line_id or "UNPLANNED" for i in items})
        fields = sorted({i.field for i in items})

        active_loss = round(
            sum(
                i.exposure.expected_usd
                for i in items
                if i.exposure
                and not i.exposure.is_latent_paused
                and BUCKET_TIERS.get(i.exposure.bucket, (9, ""))[0] == 1
            ),
            2,
        )
        latent_loss = round(
            sum(
                i.exposure.expected_usd
                for i in items
                if i.exposure
                and i.exposure.is_latent_paused
                and BUCKET_TIERS.get(i.exposure.bucket, (9, ""))[0] == 1
            ),
            2,
        )
        attr_risk = round(
            sum(
                i.exposure.expected_usd
                for i in items
                if i.exposure and i.exposure.bucket == "measurement"
            ),
            2,
        )
        share_pct = round((active_loss / total_active_direct_loss * 100.0), 1) if total_active_direct_loss > 0 else 0.0

        summaries.append(
            RootCauseSummary(
                root_cause=rc,
                source_detail=detail,
                finding_count=len(items),
                affected_lines=lines,
                finding_ids=[i.id for i in items],
                active_direct_loss_usd=active_loss,
                latent_paused_loss_usd=latent_loss,
                attribution_risk_usd=attr_risk,
                loss_share_pct=share_pct,
                summary=(
                    f"{len(items)} finding(s) across {', '.join(fields)} on [{', '.join(lines)}] | "
                    f"Active Direct Loss: ${active_loss:,.2f} ({share_pct}%), Latent (Paused): ${latent_loss:,.2f}, Attribution Risk: ${attr_risk:,.2f}."
                ),
            )
        )
    summaries.sort(key=lambda s: (s.active_direct_loss_usd, s.attribution_risk_usd), reverse=True)
    return summaries


def _aggregate_exposure_buckets(findings: List[DiffFinding]) -> List[BucketSummary]:
    by_bucket: Dict[str, List[Exposure]] = defaultdict(list)
    for f in findings:
        if f.status == "mismatch" and f.exposure is not None:
            by_bucket[f.exposure.bucket].append(f.exposure)

    summaries: List[BucketSummary] = []
    for bucket, exps in by_bucket.items():
        active_exps = [e for e in exps if not e.is_latent_paused]
        paused_exps = [e for e in exps if e.is_latent_paused]

        low_sum = round(sum(e.low_usd for e in active_exps), 2)
        exp_sum = round(sum(e.expected_usd for e in active_exps), 2)
        high_sum = round(sum(e.high_usd for e in active_exps), 2)
        paused_sum = round(sum(e.expected_usd for e in paused_exps), 2)

        client_sum = round(sum(e.expected_usd for e in active_exps if e.bearer == "client"), 2)
        agency_sum = round(sum(e.expected_usd for e in active_exps if e.bearer == "agency"), 2)
        unverified_sum = round(sum(e.expected_usd for e in active_exps if e.bearer == "unverified_owner"), 2)

        seen_notes: Set[str] = set()
        unique_notes: List[str] = []
        for e in exps:
            for a in e.assumptions[:1]:
                if a not in seen_notes:
                    seen_notes.add(a)
                    unique_notes.append(a)

        _, tier_name = BUCKET_TIERS.get(bucket, (9, "direct_financial_loss"))
        summaries.append(
            BucketSummary(
                bucket=bucket,
                tier=tier_name,  # type: ignore[arg-type]
                finding_count=len(exps),
                active_low_usd=low_sum,
                active_expected_usd=exp_sum,
                active_high_usd=high_sum,
                latent_paused_expected_usd=paused_sum,
                client_expected_usd=client_sum,
                agency_expected_usd=agency_sum,
                unverified_expected_usd=unverified_sum,
                notes=unique_notes,
            )
        )
    summaries.sort(key=lambda b: (BUCKET_TIERS.get(b.bucket, (9, ""))[0], -b.active_expected_usd))
    return summaries


def _render_stage3_markdown(report: Stage3VerificationReport) -> str:
    md: List[str] = [
        f"# Stage 3 Ad-Server Verification & Financial Exposure Report: {report.campaign_name}",
        "",
        f"- **Client:** {report.client_name} | **IO:** `{report.io_number or 'N/A'}`",
        f"- **Verification Mode:** `{report.verification_mode}` (Recommended: `{report.recommended_mode}`) | **Stage 2 Launch Gate:** `{report.stage2_decision.upper()}`",
        f"- **Active Direct Loss Exposure:** **${report.total_active_direct_loss_usd:,.2f}** (Verified: **${report.verified_active_direct_loss_usd:,.2f}**, Unverified Owner: **${report.unverified_active_direct_loss_usd:,.2f}**) | **Latent (Paused):** ${report.total_latent_paused_loss_usd:,.2f} | **Attribution Risk:** ${report.total_attribution_risk_usd:,.2f} | **Active Compliance Flags:** {report.active_compliance_flag_count}",
        f"- **Validation Coverage:** {report.coverage.summary_text}",
        f"- **Unchecked Contractual & Snapshot Controls:** {', '.join(report.coverage.unchecked_contractual_controls)}",
    ]
    if report.gate_contradiction_alert:
        md.append(f"- **CRITICAL GATE ALERT:** {report.gate_contradiction_alert}")

    md.extend(
        [
            "",
            "## 1. Root-Cause Executive Summary",
            "",
            "| Root Cause | Source Detail | Findings | Active Direct Loss ($) | Share | Latent (Paused) ($) | Attribution Risk ($) |",
            "|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for rc in report.root_cause_summary:
        md.append(
            f"| `{rc.root_cause}` | {rc.source_detail} | {rc.finding_count} | **${rc.active_direct_loss_usd:,.2f}** "
            f"| {rc.loss_share_pct:.1f}% | ${rc.latent_paused_loss_usd:,.2f} | ${rc.attribution_risk_usd:,.2f} |"
        )

    md.extend(
        [
            "",
            "## 2. Financial Exposure by Risk Bucket (Tiered — Direct Loss vs. Attribution Risk)",
            "",
            "| Tier | Bucket | Findings | Active Low ($) | Active Expected ($) | Active High ($) | Latent (Paused) ($) | Client Borne ($) | Agency Borne ($) | Unverified ($) |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for b in report.exposure_by_bucket:
        md.append(
            f"| `{b.tier}` | `{b.bucket}` | {b.finding_count} | ${b.active_low_usd:,.2f} | **${b.active_expected_usd:,.2f}** "
            f"| ${b.active_high_usd:,.2f} | ${b.latent_paused_expected_usd:,.2f} | ${b.client_expected_usd:,.2f} "
            f"| ${b.agency_expected_usd:,.2f} | ${b.unverified_expected_usd:,.2f} |"
        )

    md.extend(
        [
            "",
            f"## 3. Post-IO Amendment Propagation Status ({len(report.amendment_propagation)} Amendments)",
            "",
        ]
    )
    if report.amendment_propagation:
        for item in report.amendment_propagation:
            linked = f" -> `{', '.join(item.linked_finding_ids)}`" if item.linked_finding_ids else ""
            md.append(f"- **[{item.status.upper()}]** {item.description}{linked} — *{item.evidence}*")
    else:
        md.append("- No post-IO amendments recorded in Stage 1.")

    md.extend(
        [
            "",
            "## 4. Platform Configuration Findings (Ranked by Tier, Compliance & Exposure)",
            "",
            "| Finding ID | Line | State | Field | Expected (Merged Plan) | Actual (Platform) | Attribution | Status | Exposure / Compliance |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for f in report.findings:
        rc = f"`{f.root_cause}`" + (f" ({f.source_attribution})" if f.source_attribution else "")
        parts: List[str] = []
        if f.exposure:
            latent_tag = " [IF ACTIVATED]" if f.exposure.is_latent_paused else ""
            mg_tag = " [MAKE-GOOD BREACH]" if f.exposure.make_good_breach else ""
            parts.append(f"${f.exposure.expected_usd:,.2f} (`{f.exposure.bucket}`, {f.exposure.basis}){latent_tag}{mg_tag}")
        if f.compliance_flag:
            parts.append(f"COMPLIANCE ({f.compliance_quantification}): {f.compliance_flag}")
        exp_str = " ; ".join(parts) if parts else (f.not_validatable_reason or "—")
        md.append(
            f"| `{f.id}` | `{f.line_id or 'UNPLANNED'}` | `{f.entity_status}` | `{f.field}` | {f.expected} | {f.actual} "
            f"| {rc} | `{f.status}` | {exp_str} |"
        )
    md.append("")
    return "\n".join(md)


def verify_platform_setup(
    unified_plan_path: str | Path,
    gap_report_path: str | Path,
    platform_sources: List[Union[Path, str, Dict[str, Any], PlatformSnapshot]],
    output_dir: str | Path = ".",
    prefix: str = "stage3",
    verification_mode: str = "pre_launch",
    config_path: Optional[str | Path] = None,
    parser_registry: Optional[PlatformAdapterRegistry] = None,
    llm_judge: Optional[BaseLLM] = None,
    empirical_geo_shares: Optional[Dict[str, float]] = None,
) -> Stage3VerificationReport:
    plan = CanonicalCampaignPlan.model_validate_json(
        Path(unified_plan_path).read_text(encoding="utf-8")
    )
    gap = json.loads(Path(gap_report_path).read_text(encoding="utf-8"))
    as_of_str = gap.get("as_of_date")

    cfg = load_platform_config(config_path)
    platform_caps = cfg.get("platforms", {})
    geo_priors = cfg.get("geo_population_priors", {})

    registry = parser_registry or build_default_platform_registry()
    known_line_ids = [li.line_id for li in plan.line_items]
    commission_pct = plan.agency_commission_pct or 0.0

    earliest_start = min((li.start_date for li in plan.line_items if li.start_date), default=None)
    latest_end = max((li.end_date for li in plan.line_items if li.end_date), default=None)
    campaign_days = max(_days_inclusive(earliest_start, latest_end), 1)
    recommended_mode = (
        "post_day_one_drift"
        if (as_of_str and earliest_start and as_of_str >= earliest_start)
        else verification_mode
    )

    all_adapted: List[AdaptedEntity] = []
    export_warnings: List[str] = []
    snapshot_meta: List[Dict[str, Any]] = []
    for src in platform_sources:
        snap = registry.parse_snapshot(src)
        snapshot_meta.append(
            {
                "platform": snap.platform,
                "account_id": snap.account_id,
                "snapshot_timestamp": snap.snapshot_timestamp,
                "export_includes_paused": snap.export_includes_paused,
                "export_date_range_complete": snap.export_date_range_complete,
            }
        )
        if as_of_str:
            snap_date_str = snap.snapshot_timestamp[:10]
            if snap_date_str > as_of_str:
                export_warnings.append(
                    f"[{snap.platform}] Snapshot timestamp ({snap.snapshot_timestamp}) is after Stage 2 as_of_date ({as_of_str}); confirm snapshot recency in production."
                )
            else:
                try:
                    d_asof = datetime.strptime(as_of_str[:10], "%Y-%m-%d").date()
                    d_snap = datetime.strptime(snap_date_str, "%Y-%m-%d").date()
                    age_days = (d_asof - d_snap).days
                    if age_days > 1:
                        export_warnings.append(
                            f"[{snap.platform}] Snapshot ({snap.snapshot_timestamp}) is {age_days} day(s) stale relative to as_of_date ({as_of_str})."
                        )
                except ValueError:
                    pass

        entities, warnings = adapt_platform_snapshot(snap, known_line_ids, commission_pct)
        all_adapted.extend(entities)
        export_warnings.extend(warnings)

    stage2_decision = gap.get("decision", "hold")
    stage2_blocked_ids: Set[str] = set(gap.get("blocked_lines", []))
    decision_low = stage2_decision.lower()

    if decision_low == "hold":
        violating_active = [e.entity_path for e in all_adapted if e.entity_status == "ACTIVE"]
    elif decision_low == "partial_hold":
        violating_active = [
            e.entity_path
            for e in all_adapted
            if e.entity_status == "ACTIVE" and (e.line_id is None or e.line_id in stage2_blocked_ids)
        ]
    else:
        violating_active = []

    gate_alert: Optional[str] = None
    if violating_active:
        if decision_low == "partial_hold":
            gate_alert = (
                f"Stage 2 decision is 'PARTIAL_HOLD' yet {len(violating_active)} blocked or unmapped platform entity(ies) "
                f"are LIVE/ACTIVE ({', '.join(violating_active)}). Pause unauthorized live delivery until blockers are cleared."
            )
        else:
            gate_alert = (
                f"Stage 2 decision is '{stage2_decision.upper()}' yet {len(violating_active)} platform entity(ies) "
                f"are LIVE/ACTIVE ({', '.join(violating_active)}). Pause live delivery until blockers are cleared."
            )

    stage2_vague_audience_lines: Set[str] = {
        f["line_id"]
        for f in gap.get("findings", [])
        if f.get("layer") == "llm" and f.get("line_id") and "target_audience" in f.get("field_path", "")
    }

    findings: List[DiffFinding] = []
    matched_by_line: Dict[str, List[str]] = {}
    total_matched = 0
    total_not_validatable = 0
    unplanned_count = 0
    judge_cache: Dict[str, TextJudgeVerdict] = {}

    adapted_by_line: Dict[str, AdaptedEntity] = {}
    for ent in all_adapted:
        if ent.line_id is None:
            unplanned_count += 1
            raw_entity_name = ent.raw_fields.get("entity_name", "unknown_entity")
            unplanned_budget = ent.normalized_line.allocated_budget_usd or 0.0
            budget_type = ent.raw_fields.get("budget_type", "unknown")
            is_unbounded = budget_type != "lifetime"
            findings.append(
                DiffFinding(
                    id=f"S3:UNPLANNED:{raw_entity_name}",
                    line_id=None,
                    field="entity_mapping",
                    expected="Not in approved media plan",
                    actual=f"{ent.entity_path} (status={ent.entity_status}, budget=${unplanned_budget:,.2f} [{budget_type}])",
                    comparator="entity",
                    direction="extra",
                    root_cause="unplanned_entity",
                    status="mismatch",
                    entity=ent.entity_path,
                    entity_status=ent.entity_status if ent.entity_status in {"ACTIVE", "PAUSED", "DRAFT"} else "UNKNOWN",  # type: ignore[arg-type]
                    exposure=Exposure(
                        bucket="overspend",
                        low_usd=0.0,
                        expected_usd=unplanned_budget,
                        high_usd=round(unplanned_budget * campaign_days, 2) if is_unbounded else unplanned_budget,
                        basis="unbounded" if is_unbounded else "exact",
                        bearer="unverified_owner",
                        assumptions=[
                            f"Entity '{raw_entity_name}' has no matching line_id in Stage 1 merged plan (budget_type='{budget_type}').",
                            f"Unbounded up to ${unplanned_budget * campaign_days:,.2f} ({campaign_days} campaign flight days) if budget is daily; confirm ownership before assigning cost to agency.",
                        ],
                        formula_id="EXP_UNPLANNED_ENTITY_V1.4",
                        formula_version="1.4.0",
                        is_uncapped=is_unbounded,
                        is_latent_paused=ent.entity_status == "PAUSED",
                    ),
                )
            )
        else:
            adapted_by_line[ent.line_id] = ent

    for plan_line in plan.line_items:
        ent = adapted_by_line.get(plan_line.line_id)
        if ent is None:
            total_not_validatable += 1
            findings.append(
                DiffFinding(
                    id=f"S3:{plan_line.line_id}:entity_missing",
                    line_id=plan_line.line_id,
                    field="entity_mapping",
                    expected=plan_line.line_id,
                    actual="Missing from platform export",
                    comparator="entity",
                    direction="missing",
                    root_cause="not_configured",
                    status="not_validatable",
                    not_validatable_category="export_gap",
                    not_validatable_reason="Line item has not yet been created in platform export.",
                    entity=f"{plan_line.platform.value}:MISSING",
                    entity_status="UNKNOWN",
                )
            )
            continue

        line_findings, matched_fields, nv = compare_line_against_platform(
            plan=plan,
            plan_line=plan_line,
            adapted=ent,
            platform_caps=platform_caps,
            geo_priors=geo_priors,
            stage2_blocked_ids=stage2_blocked_ids,
            stage2_vague_audience_lines=stage2_vague_audience_lines,
            llm_judge=llm_judge,
            judge_cache=judge_cache,
            empirical_geo_shares=empirical_geo_shares,
        )
        findings.extend(line_findings)
        matched_by_line[plan_line.line_id] = matched_fields
        total_matched += len(matched_fields)
        total_not_validatable += nv

    _link_related_budget_transfers(plan, findings)
    _check_campaign_hard_cap(plan, adapted_by_line, findings)

    def _sort_key(f: DiffFinding) -> Tuple[int, int, int, float, str]:
        if f.status != "mismatch":
            return (99, 1, 1, 0.0, f.id)
        tier_rank = BUCKET_TIERS.get(f.exposure.bucket, (9, ""))[0] if f.exposure else 8
        paused_rank = 1 if (f.exposure and f.exposure.is_latent_paused) else 0
        dollars = -(f.exposure.expected_usd if f.exposure else 0.0)
        return (0, tier_rank, paused_rank, dollars, f.id)

    findings.sort(key=_sort_key)

    nv_breakdown: Dict[str, int] = defaultdict(int)
    nv_by_cat: Dict[str, int] = defaultdict(int)
    field_mismatch_count = 0
    for f in findings:
        if f.status == "mismatch" and f.comparator != "entity":
            field_mismatch_count += 1
        elif f.status == "not_validatable":
            if f.not_validatable_reason:
                nv_breakdown[f.not_validatable_reason] += 1
            if f.not_validatable_category:
                nv_by_cat[f.not_validatable_category] += 1

    if nv_by_cat.get("export_gap", 0) > 0:
        export_warnings.append(
            f"Platform snapshots omitted {nv_by_cat['export_gap']} exportable setting(s) (e.g., pacing_type missing across all entities); ±25% pacing sensitivity applied."
        )

    total_field_eval = total_matched + field_mismatch_count + total_not_validatable
    coverage = CoverageReport(
        field_checks_evaluated=total_field_eval,
        matched_count=total_matched,
        field_mismatch_count=field_mismatch_count,
        not_validatable_count=total_not_validatable,
        not_validatable_by_category=dict(nv_by_cat),
        unplanned_entity_count=unplanned_count,
        unchecked_contractual_controls=_collect_unchecked_contractual_controls(plan),
        summary_text=(
            f"Evaluated {total_field_eval} line-item field checks ({total_matched} matched, {field_mismatch_count} field mismatches, "
            f"{total_not_validatable} not validatable [{dict(nv_by_cat)}]) plus {unplanned_count} unplanned entity check(s)."
        ),
        matched_fields_by_line=matched_by_line,
        not_validatable_breakdown=dict(nv_breakdown),
    )

    bucket_summaries = _aggregate_exposure_buckets(findings)
    total_active_direct_loss = round(
        sum(b.active_expected_usd for b in bucket_summaries if b.tier == "direct_financial_loss"), 2
    )
    unverified_active_loss = round(
        sum(b.unverified_expected_usd for b in bucket_summaries if b.tier == "direct_financial_loss"), 2
    )
    verified_active_loss = round(total_active_direct_loss - unverified_active_loss, 2)
    total_latent_paused_loss = round(
        sum(b.latent_paused_expected_usd for b in bucket_summaries if b.tier == "direct_financial_loss"), 2
    )
    total_attribution_risk = round(
        sum(b.active_expected_usd for b in bucket_summaries if b.tier == "attribution_risk"), 2
    )
    active_compliance_count = sum(
        1
        for f in findings
        if f.status == "mismatch" and f.compliance_flag and not (f.exposure and f.exposure.is_latent_paused)
    )

    report = Stage3VerificationReport(
        campaign_name=plan.campaign_name,
        client_name=plan.client_name,
        io_number=plan.io_number,
        plan_hash=gap.get("plan_hash"),
        verification_mode=verification_mode,  # type: ignore[arg-type]
        recommended_mode=recommended_mode,  # type: ignore[arg-type]
        stage2_decision=stage2_decision,
        gate_contradiction_alert=gate_alert,
        total_active_direct_loss_usd=total_active_direct_loss,
        verified_active_direct_loss_usd=verified_active_loss,
        unverified_active_direct_loss_usd=unverified_active_loss,
        total_latent_paused_loss_usd=total_latent_paused_loss,
        total_attribution_risk_usd=total_attribution_risk,
        active_compliance_flag_count=active_compliance_count,
        snapshot_metadata=snapshot_meta,
        export_warnings=export_warnings,
        coverage=coverage,
        amendment_propagation=_evaluate_amendment_propagation(plan, findings, matched_by_line),
        root_cause_summary=_build_root_cause_summary(findings, total_active_direct_loss),
        exposure_by_bucket=bucket_summaries,
        findings=findings,
    )

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_out = out_dir / f"{prefix}_verification_report.json"
    md_out = out_dir / f"{prefix}_verification_report.md"

    json_out.write_text(json.dumps(report.model_dump(mode="json"), indent=2), encoding="utf-8")
    md_out.write_text(_render_stage3_markdown(report), encoding="utf-8")
    print(f"🔍 Stage 3 Verification Complete! ({coverage.summary_text})")
    print(
        f"   • Active Direct Loss : ${total_active_direct_loss:,.2f} "
        f"(Verified: ${verified_active_loss:,.2f} | Unverified: ${unverified_active_loss:,.2f}) | "
        f"Latent (Paused): ${total_latent_paused_loss:,.2f} | Attribution Risk: ${total_attribution_risk:,.2f}"
    )
    print(f"   • Report JSON        : {json_out}")
    print(f"   • Report MD          : {md_out}")
    return report


if __name__ == "__main__":
    default_snapshots = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "acme_mock_snapshots.json"
    # parser = argparse.ArgumentParser(description="Stage 3: Ad-Server Verification & Financial Exposure Engine")
    # parser.add_argument("--plan", default="unified_campaign_plan_zenith.json", help="Path to Stage 1 CanonicalCampaignPlan JSON")
    # parser.add_argument("--gap", default="stage2_gap_report_zenith.json", help="Path to Stage 2 GateResult JSON")
    # parser.add_argument("--snapshots", default=str(default_snapshots), help="Path to platform snapshot JSON bundle or CSV export")
    # parser.add_argument("--output-dir", default=".", help="Directory for output JSON and Markdown reports")
    # parser.add_argument("--prefix", default="stage3_zenith", help="Filename prefix for generated reports")
    # parser.add_argument("--mode", default="pre_launch", choices=["pre_launch", "post_day_one_drift"], help="Verification mode")
    # args = parser.parse_args()

    parser = argparse.ArgumentParser(description="Stage 3: Ad-Server Verification & Financial Exposure Engine")
    parser.add_argument("--plan", default="unified_campaign_plan.json", help="Path to Stage 1 CanonicalCampaignPlan JSON")
    parser.add_argument("--gap", default="stage2_gap_report.json", help="Path to Stage 2 GateResult JSON")
    parser.add_argument("--snapshots", required=True, help="Path to platform snapshot JSON bundle or CSV export")
    parser.add_argument("--output-dir", default=".", help="Directory for output JSON and Markdown reports")
    parser.add_argument("--prefix", default="stage3", help="Filename prefix for generated reports")
    parser.add_argument("--mode", default="pre_launch", choices=["pre_launch", "post_day_one_drift"], help="Verification mode")
    args = parser.parse_args()

    snap_path = Path(args.snapshots)
    if snap_path.suffix.lower() == ".json":
        raw_loaded = json.loads(snap_path.read_text(encoding="utf-8"))
        platform_payloads = raw_loaded if isinstance(raw_loaded, list) else [raw_loaded]
    else:
        platform_payloads = [snap_path]

    verify_platform_setup(
        unified_plan_path=args.plan,
        gap_report_path=args.gap,
        platform_sources=platform_payloads,
        output_dir=args.output_dir,
        prefix=args.prefix,
        verification_mode=args.mode,
    )

# # 1. Stage 3 on Acme Cloud Corp
# uv run python src/campaign_preflight_mediaplanning/stage3_verifier.py --plan unified_campaign_plan_acme.json --gap stage2_gap_report_acme.json --snapshots tests/fixtures/acme_mock_snapshots.json --prefix stage3_acme_crop

# # 2. Stage 3 on Zenith Foods
# uv run python src/campaign_preflight_mediaplanning/stage3_verifier.py --plan unified_campaign_plan_zenith.json --gap stage2_gap_report_zenith.json --snapshots tests/fixtures/zenith_mock_snapshots.json --prefix stage3_zenith    