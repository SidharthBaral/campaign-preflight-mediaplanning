import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

SRC_DIR = Path(__file__).resolve().parents[1]
PKG_DIR = Path(__file__).resolve().parent
for p in (str(SRC_DIR), str(PKG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from campaign_preflight_mediaplanning.stage3.comparators_and_exposure import (
    load_platform_config,
)
from campaign_preflight_mediaplanning.stage3.platform_parsers import (
    PlatformAdapterRegistry,
    build_default_platform_registry,
)
from campaign_preflight_mediaplanning.stage4 import (
    apply_noninteractive_signoff,
    build_remediation_actions,
    render_certificate_markdown,
    run_dry_run_and_evaluate,
    run_interactive_hitl,
    write_ledger_csv,
)
from utils.schema import (
    CanonicalCampaignPlan,
    PlatformSnapshot,
    Stage3VerificationReport,
    Stage4RemediationReport,
)


def _compute_plan_hash(plan_path: Path) -> str:
    canonical_obj = json.loads(plan_path.read_text(encoding="utf-8"))
    canonical_str = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()[:12]


def run_stage4_remediation(
    unified_plan_path: str | Path,
    gap_report_path: str | Path,
    stage3_report_path: str | Path,
    platform_sources: List[Union[Path, str, Dict[str, Any], PlatformSnapshot]],
    output_dir: str | Path = ".",
    prefix: str = "stage4",
    config_path: Optional[str | Path] = None,
    parser_registry: Optional[PlatformAdapterRegistry] = None,
    interactive: bool = True,
    approved_by: Optional[str] = None,
) -> Stage4RemediationReport:
    plan_file = Path(unified_plan_path)
    gap_file = Path(gap_report_path)
    s3_file = Path(stage3_report_path)

    plan = CanonicalCampaignPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    gap_data = json.loads(gap_file.read_text(encoding="utf-8"))
    stage3_before = Stage3VerificationReport.model_validate_json(s3_file.read_text(encoding="utf-8"))

    # 1. Cross-stage plan_hash integrity check
    computed_hash = _compute_plan_hash(plan_file)
    s2_hash = gap_data.get("plan_hash")
    s3_hash = stage3_before.plan_hash
    integrity_notes: List[str] = []
    hash_ok = True
    if s2_hash and s2_hash != computed_hash:
        hash_ok = False
        integrity_notes.append(f"Stage 2 plan_hash ({s2_hash}) differs from Stage 1 plan ({computed_hash}).")
    if s3_hash and s3_hash != computed_hash:
        hash_ok = False
        integrity_notes.append(f"Stage 3 plan_hash ({s3_hash}) differs from Stage 1 plan ({computed_hash}).")

    cfg = load_platform_config(config_path)
    platform_caps = cfg.get("platforms", {})
    registry = parser_registry or build_default_platform_registry()
    snapshots: List[PlatformSnapshot] = [registry.parse_snapshot(src) for src in platform_sources]

    # 2. Safety-classified remediation planning
    actions = build_remediation_actions(plan, gap_data, stage3_before, snapshots, platform_caps)

    # 3. HITL approval & trade-off resolution
    working_plan = plan
    approval_mode = "non_interactive_staged"
    signer: Optional[str] = None

    if interactive:
        working_plan, actions, signer = run_interactive_hitl(plan, actions, reviewer_default=approved_by)
        approval_mode = "human_approved"
    elif approved_by:
        signer = approved_by
        approval_mode = "human_approved"
        actions = apply_noninteractive_signoff(actions, signer)

    # 4. Closed-loop dry-run re-verification & line clearance
    delta, line_clearances, cert_status, cleared_budget, quarantined_budget = run_dry_run_and_evaluate(
        working_plan=working_plan,
        gap_file=gap_file,
        gap_data=gap_data,
        stage3_before=stage3_before,
        snapshots=snapshots,
        actions=actions,
        approval_mode=approval_mode,
        hash_ok=hash_ok,
        config_path=config_path,
        registry=registry,
    )

    report = Stage4RemediationReport(
        campaign_name=working_plan.campaign_name,
        client_name=working_plan.client_name,
        io_number=working_plan.io_number,
        generated_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        plan_hash=computed_hash,
        plan_hash_verified=hash_ok,
        integrity_notes=integrity_notes,
        stage2_decision=str(gap_data.get("decision", "hold")).lower(),
        approval_mode=approval_mode,  # type: ignore[arg-type]
        approved_by=signer,
        certificate_status=cert_status,  # type: ignore[arg-type]
        cleared_launch_budget_usd=cleared_budget,
        quarantined_budget_usd=quarantined_budget,
        action_counts_by_class=dict(Counter(a.safety_class for a in actions)),
        exposure_delta=delta,
        line_clearances=line_clearances,
        actions=actions,
    )

    # 5. Export ledger CSV + Launch Clearance Certificate (JSON & Markdown)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_out = out_dir / f"{prefix}_remediation_ledger.csv"
    json_out = out_dir / f"{prefix}_launch_certificate.json"
    md_out = out_dir / f"{prefix}_launch_certificate.md"

    write_ledger_csv(csv_out, actions)
    json_out.write_text(json.dumps(report.model_dump(mode="json"), indent=2), encoding="utf-8")
    md_out.write_text(render_certificate_markdown(report), encoding="utf-8")

    print(f"\n🛡️  Stage 4 Remediation & Dry-Run Complete! Verdict: {cert_status}")
    print(
        f"   • Active Direct Loss : ${delta.before_active_direct_loss_usd:,.2f} -> ${delta.after_active_direct_loss_usd:,.2f} "
        f"(Reduced by ${delta.active_direct_loss_reduced_usd:,.2f})"
    )
    print(
        f"   • Attribution Risk   : ${delta.before_attribution_risk_usd:,.2f} -> ${delta.after_attribution_risk_usd:,.2f} "
        f"(Reduced by ${delta.attribution_risk_reduced_usd:,.2f})"
    )
    print(f"   • Cleared Budget     : ${cleared_budget:,.2f} | Quarantined/Held: ${quarantined_budget:,.2f}")
    print(f"   • Remediation CSV    : {csv_out}")
    print(f"   • Certificate JSON   : {json_out}")
    print(f"   • Certificate MD     : {md_out}")
    return report


if __name__ == "__main__":
    default_snapshots = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "zenith_mock_snapshots.json"
    parser = argparse.ArgumentParser(
        description="Stage 4: Vendor-Neutral HITL Remediation Ledger & Dry-Run Launch Certification Engine"
    )
    parser.add_argument("--plan", default="unified_campaign_plan_claude.json", help="Path to Stage 1 CanonicalCampaignPlan JSON")
    parser.add_argument("--gap", default="stage2_gap_report_claude.json", help="Path to Stage 2 GateResult JSON")
    parser.add_argument("--stage3", default="stage3_zenith_verification_report.json", help="Path to Stage 3 Verification Report JSON")
    parser.add_argument("--snapshots", default=str(default_snapshots), help="Path to platform snapshot JSON bundle or CSV export")
    parser.add_argument("--output-dir", default=".", help="Directory for Stage 4 ledger CSV and launch certificate")
    parser.add_argument("--prefix", default="stage4_zenith", help="Filename prefix for generated outputs")
    parser.add_argument("--non-interactive", action="store_true", help="Run without interactive questionary HITL prompts")
    parser.add_argument("--approved-by", default=None, help="Reviewer name/email (if provided with --non-interactive, signs off safe actions)")
    args = parser.parse_args()

    snap_path = Path(args.snapshots)
    if snap_path.suffix.lower() == ".json":
        raw_loaded = json.loads(snap_path.read_text(encoding="utf-8"))
        platform_payloads = raw_loaded if isinstance(raw_loaded, list) else [raw_loaded]
    else:
        platform_payloads = [snap_path]

    run_stage4_remediation(
        unified_plan_path=args.plan,
        gap_report_path=args.gap,
        stage3_report_path=args.stage3,
        platform_sources=platform_payloads,
        output_dir=args.output_dir,
        prefix=args.prefix,
        interactive=not args.non_interactive,
        approved_by=args.approved_by,
    )

    # uv run python src/campaign_preflight_mediaplanning/stage4_remediation.py --plan unified_campaign_plan_zenith.json --gap stage2_gap_report_zenith.json --stage3 stage3_zenith_verification_report.json --snapshots tests/fixtures/zenith_mock_snapshots.json --prefix stage4_zenith

    # uv run python src/campaign_preflight_mediaplanning/stage4_remediation.py --plan unified_campaign_plan_acme.json --gap stage2_gap_report_acme.json --stage3 stage3_acme_crop_verification_report.json --snapshots tests/fixtures/acme_mock_snapshots.json --prefix stage4_acme